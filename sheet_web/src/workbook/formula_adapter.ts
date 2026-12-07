import {
  cellKey,
  parseA1Cell,
  parseA1Range,
  type WorkbookPayload,
  type WorkbookSheet,
} from "./model";

export interface IFormulaEngine {
  rebuild(workbook: WorkbookPayload): void;
  evaluateCell(sheetId: string, r: number, c: number): unknown;
}

/**
 * Lightweight, zero-dependency offline formula evaluator implementing IFormulaEngine.
 * Supports SUM, AVERAGE/AVG, COUNT, COUNTA, MIN, MAX, IF, SUMIF, COUNTIF, ROUND, ABS,
 * CONCAT, arithmetic (+ - * / ^), comparisons (= <> < <= > >=), A1 ranges, and cross-sheet refs.
 * Designed behind IFormulaEngine so HyperFormula can be swapped in transparently if needed.
 */
export class OfflineFormulaEngine implements IFormulaEngine {
  private workbook: WorkbookPayload | null = null;
  private cache = new Map<string, unknown>();
  private visiting = new Set<string>();

  rebuild(workbook: WorkbookPayload): void {
    this.workbook = workbook;
    this.cache.clear();
    this.visiting.clear();
  }

  evaluateCell(sheetId: string, r: number, c: number): unknown {
    if (!this.workbook) return "";
    const cacheKey = `${sheetId}!${r}:${c}`;
    if (this.cache.has(cacheKey)) return this.cache.get(cacheKey);
    if (this.visiting.has(cacheKey)) return "#CYCLE!";

    const sheet = this.findSheet(sheetId);
    if (!sheet) return "#REF!";
    const cell = sheet.cells[cellKey(r, c)];
    if (!cell) return "";
    if (!cell.f) {
      const val = cell.v ?? "";
      this.cache.set(cacheKey, val);
      return val;
    }

    this.visiting.add(cacheKey);
    let result: unknown;
    try {
      result = this.evalExpression(cell.f.slice(1).trim(), sheet.sheet_id);
    } catch {
      result = "#ERROR!";
    } finally {
      this.visiting.delete(cacheKey);
    }
    this.cache.set(cacheKey, result);
    return result;
  }

  private findSheet(ref: string): WorkbookSheet | undefined {
    if (!this.workbook) return undefined;
    return this.workbook.sheets.find((s) => s.sheet_id === ref || s.name === ref);
  }

  private resolveRangeValues(expr: string, currentSheetId: string): unknown[] {
    const parsed = parseA1Range(expr);
    if (!parsed) return [];
    const sheet = parsed.sheet ? this.findSheet(parsed.sheet) : this.findSheet(currentSheetId);
    if (!sheet) return [];
    const values: unknown[] = [];
    for (let r = parsed.range.r1; r <= parsed.range.r2; r += 1) {
      for (let c = parsed.range.c1; c <= parsed.range.c2; c += 1) {
        values.push(this.evaluateCell(sheet.sheet_id, r, c));
      }
    }
    return values;
  }

  private evalExpression(raw: string, sheetId: string): unknown {
    const expr = stripOuterParens(raw.trim());
    if (!expr) return "";

    // String literal
    if (expr.startsWith('"') && expr.endsWith('"') && expr.length >= 2) {
      return expr.slice(1, -1).replace(/""/g, '"');
    }
    // Numeric literal
    if (/^-?\d+(\.\d+)?$/.test(expr)) {
      return Number(expr);
    }
    // Boolean literal
    if (/^(TRUE|FALSE)$/i.test(expr)) {
      return expr.toUpperCase() === "TRUE";
    }

    // Comparison operators (lowest precedence)
    for (const op of [">=", "<=", "<>", "!=", "=", ">", "<"]) {
      const idx = findTopLevelOp(expr, op);
      if (idx > 0) {
        const left = this.evalExpression(expr.slice(0, idx), sheetId);
        const right = this.evalExpression(expr.slice(idx + op.length), sheetId);
        return compareValues(left, right, op);
      }
    }

    // Addition / Subtraction (right-to-left scan for left associativity)
    const addIdx = findLastTopLevelAddSub(expr);
    if (addIdx > 0) {
      const left = toNumber(this.evalExpression(expr.slice(0, addIdx), sheetId));
      const right = toNumber(this.evalExpression(expr.slice(addIdx + 1), sheetId));
      return expr[addIdx] === "+" ? left + right : left - right;
    }

    // Multiplication / Division
    const mulIdx = findLastTopLevelChar(expr, ["*", "/"]);
    if (mulIdx > 0) {
      const left = toNumber(this.evalExpression(expr.slice(0, mulIdx), sheetId));
      const right = toNumber(this.evalExpression(expr.slice(mulIdx + 1), sheetId));
      if (expr[mulIdx] === "/") return right === 0 ? "#DIV/0!" : left / right;
      return left * right;
    }

    // Function call: NAME(arg1, arg2, ...)
    const fnMatch = /^([A-Za-z_][A-Za-z0-9_]*)\(([\s\S]*)\)$/.exec(expr);
    if (fnMatch) {
      return this.evalFunction(fnMatch[1].toUpperCase(), splitTopLevelArgs(fnMatch[2]), sheetId);
    }

    // Cell reference (with optional Sheet!)
    const bang = expr.indexOf("!");
    if (bang >= 0) {
      let sRef = expr.slice(0, bang).trim();
      if (sRef.startsWith("'") && sRef.endsWith("'")) sRef = sRef.slice(1, -1);
      const coord = parseA1Cell(expr.slice(bang + 1));
      const targetSheet = this.findSheet(sRef);
      if (targetSheet && coord) return this.evaluateCell(targetSheet.sheet_id, coord.r, coord.c);
      return "#REF!";
    }
    const coord = parseA1Cell(expr);
    if (coord) return this.evaluateCell(sheetId, coord.r, coord.c);

    return expr;
  }

  private evalFunction(name: string, args: string[], sheetId: string): unknown {
    const collectAll = (argList: string[]): unknown[] => {
      const out: unknown[] = [];
      for (const a of argList) {
        if (a.includes(":")) {
          out.push(...this.resolveRangeValues(a, sheetId));
        } else {
          out.push(this.evalExpression(a, sheetId));
        }
      }
      return out;
    };

    const collectNums = (argList: string[]): number[] =>
      collectAll(argList)
        .filter((v) => v !== "" && v !== null && v !== undefined && typeof v !== "boolean")
        .map((v) => Number(v))
        .filter((n) => Number.isFinite(n));

    switch (name) {
      case "SUM":
        return collectNums(args).reduce((acc, n) => acc + n, 0);
      case "AVERAGE":
      case "AVG": {
        const nums = collectNums(args);
        return nums.length ? nums.reduce((a, b) => a + b, 0) / nums.length : 0;
      }
      case "COUNT":
        return collectNums(args).length;
      case "COUNTA":
        return collectAll(args).filter((v) => v !== "" && v !== null && v !== undefined).length;
      case "MIN": {
        const nums = collectNums(args);
        return nums.length ? Math.min(...nums) : 0;
      }
      case "MAX": {
        const nums = collectNums(args);
        return nums.length ? Math.max(...nums) : 0;
      }
      case "ROUND": {
        const val = toNumber(this.evalExpression(args[0] ?? "0", sheetId));
        const digits = Math.trunc(toNumber(this.evalExpression(args[1] ?? "0", sheetId)));
        const factor = Math.pow(10, digits);
        return Math.round(val * factor) / factor;
      }
      case "ABS":
        return Math.abs(toNumber(this.evalExpression(args[0] ?? "0", sheetId)));
      case "IF": {
        const cond = this.evalExpression(args[0] ?? "FALSE", sheetId);
        const truthy = Boolean(cond) && cond !== 0 && cond !== "FALSE";
        return truthy
          ? this.evalExpression(args[1] ?? "TRUE", sheetId)
          : this.evalExpression(args[2] ?? "FALSE", sheetId);
      }
      case "COUNTIF": {
        const vals = this.resolveRangeValues(args[0] ?? "", sheetId);
        const crit = this.evalExpression(args[1] ?? "", sheetId);
        return vals.filter((v) => matchesCriteria(v, crit)).length;
      }
      case "SUMIF": {
        const critVals = this.resolveRangeValues(args[0] ?? "", sheetId);
        const crit = this.evalExpression(args[1] ?? "", sheetId);
        const sumVals = args[2] ? this.resolveRangeValues(args[2], sheetId) : critVals;
        let total = 0;
        for (let i = 0; i < critVals.length; i += 1) {
          if (matchesCriteria(critVals[i], crit)) total += toNumber(sumVals[i]);
        }
        return total;
      }
      case "CONCAT":
      case "CONCATENATE":
        return collectAll(args)
          .map((v) => (v === null || v === undefined ? "" : String(v)))
          .join("");
      default:
        return `#NAME?`;
    }
  }
}

function toNumber(v: unknown): number {
  if (typeof v === "number") return Number.isFinite(v) ? v : 0;
  if (typeof v === "boolean") return v ? 1 : 0;
  const n = Number(String(v ?? "").replace(/,/g, "").trim());
  return Number.isFinite(n) ? n : 0;
}

function compareValues(a: unknown, b: unknown, op: string): boolean {
  const numA = Number(a);
  const numB = Number(b);
  const bothNum =
    a !== "" && b !== "" && Number.isFinite(numA) && Number.isFinite(numB);
  const lhs = bothNum ? numA : String(a ?? "");
  const rhs = bothNum ? numB : String(b ?? "");
  switch (op) {
    case "=": return lhs === rhs;
    case "<>":
    case "!=": return lhs !== rhs;
    case ">": return lhs > rhs;
    case ">=": return lhs >= rhs;
    case "<": return lhs < rhs;
    case "<=": return lhs <= rhs;
    default: return false;
  }
}

function matchesCriteria(value: unknown, criteria: unknown): boolean {
  const s = String(criteria ?? "").trim();
  for (const op of [">=", "<=", "<>", "!=", ">", "<", "="]) {
    if (s.startsWith(op)) {
      return compareValues(value, s.slice(op.length).trim(), op);
    }
  }
  return compareValues(value, criteria, "=");
}

function stripOuterParens(expr: string): string {
  let out = expr;
  while (out.startsWith("(") && out.endsWith(")")) {
    let depth = 0;
    let wrapsWhole = true;
    for (let i = 0; i < out.length - 1; i += 1) {
      if (out[i] === "(") depth += 1;
      else if (out[i] === ")") {
        depth -= 1;
        if (depth === 0) {
          wrapsWhole = false;
          break;
        }
      }
    }
    if (!wrapsWhole) break;
    out = out.slice(1, -1).trim();
  }
  return out;
}

function findTopLevelOp(expr: string, op: string): number {
  let depth = 0;
  let inQuote = false;
  for (let i = 0; i <= expr.length - op.length; i += 1) {
    const ch = expr[i];
    if (ch === '"') inQuote = !inQuote;
    if (inQuote) continue;
    if (ch === "(") depth += 1;
    else if (ch === ")") depth -= 1;
    else if (depth === 0 && expr.slice(i, i + op.length) === op) {
      return i;
    }
  }
  return -1;
}

function findLastTopLevelAddSub(expr: string): number {
  let depth = 0;
  let inQuote = false;
  for (let i = expr.length - 1; i >= 1; i -= 1) {
    const ch = expr[i];
    if (ch === '"') inQuote = !inQuote;
    if (inQuote) continue;
    if (ch === ")") depth += 1;
    else if (ch === "(") depth -= 1;
    else if (depth === 0 && (ch === "+" || ch === "-")) {
      const prev = expr[i - 1];
      if (!"eE(+-*/,=<>!".includes(prev)) return i;
    }
  }
  return -1;
}

function findLastTopLevelChar(expr: string, targets: string[]): number {
  let depth = 0;
  let inQuote = false;
  for (let i = expr.length - 1; i >= 1; i -= 1) {
    const ch = expr[i];
    if (ch === '"') inQuote = !inQuote;
    if (inQuote) continue;
    if (ch === ")") depth += 1;
    else if (ch === "(") depth -= 1;
    else if (depth === 0 && targets.includes(ch)) return i;
  }
  return -1;
}

function splitTopLevelArgs(raw: string): string[] {
  const args: string[] = [];
  let depth = 0;
  let inQuote = false;
  let start = 0;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (ch === '"') inQuote = !inQuote;
    if (inQuote) continue;
    if (ch === "(") depth += 1;
    else if (ch === ")") depth -= 1;
    else if (ch === "," && depth === 0) {
      args.push(raw.slice(start, i).trim());
      start = i + 1;
    }
  }
  const tail = raw.slice(start).trim();
  if (tail || args.length > 0) args.push(tail);
  return args;
}

export function formatDisplayValue(value: unknown, fmt?: string): string {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "number" && fmt) {
    if (fmt.includes("%")) {
      const decimals = (fmt.split(".")[1]?.match(/0/g) ?? []).length;
      return `${(value * 100).toFixed(decimals)}%`;
    }
    const decimals = (fmt.split(".")[1]?.match(/0/g) ?? []).length;
    const formatted = value.toLocaleString("zh-CN", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals > 0 ? decimals : 2,
    });
    if (fmt.includes("¥") || fmt.includes("￥")) return `¥${formatted}`;
    if (fmt.includes("$")) return `$${formatted}`;
    return formatted;
  }
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  }
  return String(value);
}
