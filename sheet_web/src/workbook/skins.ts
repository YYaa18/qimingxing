import { cellKey, normalizeRange, type CellRange, type CellStyle, type WorkbookModel } from "./model";

export type WorkbookSkinId = "finance" | "minimal" | "executive" | "clear";

export interface WorkbookSkinOption {
  id: WorkbookSkinId;
  label: string;
  desc: string;
}

export const WORKBOOK_SKINS: WorkbookSkinOption[] = [
  { id: "finance", label: "财务审计风", desc: "表头浅底 · 斑马纹 · 合计双底线" },
  { id: "minimal", label: "极简汇报风", desc: "留白透气 · 清晰底线 · 适合演示" },
  { id: "executive", label: "高对比看板风", desc: "深色强调表头 · 全边框 · 重点突出" },
  { id: "clear", label: "恢复默认样式", desc: "清除当前数据区所有颜色与边框" },
];

function detectUsedBounds(model: WorkbookModel): CellRange | null {
  const sheet = model.activeSheet;
  let r1 = Infinity;
  let c1 = Infinity;
  let r2 = -1;
  let c2 = -1;
  for (const [k, cell] of Object.entries(sheet.cells)) {
    if (cell.v === undefined && !cell.f && !cell.doc_ref) continue;
    const [rs, cs] = k.split(":");
    const r = Number(rs);
    const c = Number(cs);
    if (!Number.isInteger(r) || !Number.isInteger(c)) continue;
    if (r < r1) r1 = r;
    if (c < c1) c1 = c;
    if (r > r2) r2 = r;
    if (c > c2) c2 = c;
  }
  if (r2 < 0 || c2 < 0) return null;
  return { r1, c1, r2, c2 };
}

function isSummaryRow(model: WorkbookModel, r: number, c1: number, c2: number): boolean {
  const sheet = model.activeSheet;
  for (let c = c1; c <= c2; c += 1) {
    const cell = sheet.cells[cellKey(r, c)];
    if (!cell) continue;
    const f = String(cell.f ?? "").toUpperCase();
    if (f.includes("SUM(") || f.includes("AVERAGE(") || f.includes("AVG(")) return true;
    const v = String(cell.v ?? "").trim();
    if (/^(合计|总计|小计|汇总|total|subtotal|grand total)/i.test(v)) return true;
  }
  return false;
}

function isNumericCell(model: WorkbookModel, r: number, c: number): boolean {
  const cell = model.activeSheet.cells[cellKey(r, c)];
  if (!cell) return false;
  if (typeof cell.v === "number") return true;
  if (cell.f) return true;
  return false;
}

export function applyWorkbookSkin(
  model: WorkbookModel,
  skinId: WorkbookSkinId,
  selection?: CellRange,
): boolean {
  const selNorm = selection ? normalizeRange(selection) : null;
  const multiSelected =
    selNorm !== null && (selNorm.r2 > selNorm.r1 || selNorm.c2 > selNorm.c1);
  const target = multiSelected ? selNorm! : detectUsedBounds(model);
  if (!target) return false;

  if (skinId === "clear") {
    model.clearFormatting(target);
    return true;
  }

  const hasSummary =
    target.r2 > target.r1 && isSummaryRow(model, target.r2, target.c1, target.c2);

  const entries: Array<{ r: number; c: number; patch: Partial<CellStyle> }> = [];
  for (let r = target.r1; r <= target.r2; r += 1) {
    const isHeader = r === target.r1;
    const isTotal = hasSummary && r === target.r2;
    const isEvenData = !isHeader && !isTotal && (r - target.r1) % 2 === 0;

    for (let c = target.c1; c <= target.c2; c += 1) {
      const numeric = isNumericCell(model, r, c);
      let patch: Partial<CellStyle> = {
        bold: undefined,
        italic: undefined,
        underline: undefined,
        strike: undefined,
        color: undefined,
        bg: undefined,
        border: undefined,
        align: numeric && !isHeader ? "right" : undefined,
      };

      if (skinId === "finance") {
        if (isHeader) {
          patch = {
            ...patch,
            bold: true,
            bg: "var(--surface)",
            border: "bottom",
            align: numeric ? "right" : "left",
          };
        } else if (isTotal) {
          patch = {
            ...patch,
            bold: true,
            bg: "var(--accent-soft)",
            border: "double-bottom",
            align: numeric ? "right" : "left",
          };
        } else if (isEvenData) {
          patch = {
            ...patch,
            bg: "var(--surface-list)",
          };
        }
      } else if (skinId === "minimal") {
        if (isHeader) {
          patch = {
            ...patch,
            bold: true,
            border: "bottom",
            color: "var(--fg)",
          };
        } else if (isTotal) {
          patch = {
            ...patch,
            bold: true,
            border: "bottom",
          };
        }
      } else if (skinId === "executive") {
        if (isHeader) {
          patch = {
            ...patch,
            bold: true,
            bg: "var(--accent)",
            color: "#ffffff",
            border: "all",
            align: "center",
          };
        } else if (isTotal) {
          patch = {
            ...patch,
            bold: true,
            bg: "var(--accent-soft)",
            border: "double-bottom",
          };
        } else {
          patch = {
            ...patch,
            bg: isEvenData ? "var(--surface-list)" : undefined,
            border: "all",
          };
        }
      }
      entries.push({ r, c, patch });
    }
  }

  model.applyCellStyleBatch(entries);
  if (target.r1 === 0 && (skinId === "finance" || skinId === "executive")) {
    model.activeSheet.frozen = {
      rows: Math.max(1, model.activeSheet.frozen.rows),
      cols: model.activeSheet.frozen.cols,
    };
  }
  return true;
}
