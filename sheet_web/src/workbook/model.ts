export interface CellCoord {
  r: number;
  c: number;
}

export interface CellRange {
  r1: number;
  c1: number;
  r2: number;
  c2: number;
}

export interface CellStyle {
  bold?: boolean;
  italic?: boolean;
  underline?: boolean;
  strike?: boolean;
  fontSize?: number;
  color?: string;
  bg?: string;
  align?: "left" | "center" | "right";
  valign?: "top" | "middle" | "bottom";
  wrap?: boolean;
  border?: "all" | "bottom" | "double-bottom";
}

export interface CellDocRef {
  path: string;
  title: string;
}

export interface WorkbookCell {
  v?: unknown;
  f?: string;
  fmt?: string;
  s?: string;
  doc_ref?: CellDocRef;
}

export interface WorkbookSheet {
  sheet_id: string;
  name: string;
  row_count: number;
  col_count: number;
  frozen: { rows: number; cols: number };
  col_widths: Record<string, number>;
  row_heights: Record<string, number>;
  merges: CellRange[];
  cells: Record<string, WorkbookCell>;
}

export interface WorkbookPayload {
  schema_version?: number;
  kind: "workbook";
  sheet_path: string;
  title: string;
  revision: string;
  active_sheet: string;
  sheets: WorkbookSheet[];
  styles: Record<string, CellStyle>;
  linked_docs?: Array<Record<string, unknown>>;
  read_only?: boolean;
}

const LEGACY_LIGHT_BACKGROUND_TOKENS: Record<string, string> = {
  "#F5F6F8": "var(--surface)",
  "#F0F2F5": "var(--grid-header-bg)",
  "#FAFBFD": "var(--surface-list)",
  "#FFFFFF": "var(--bg)",
};

function normalizeLegacyStyleTokens(styles: Record<string, CellStyle>): void {
  for (const style of Object.values(styles)) {
    const key = String(style.bg ?? "").trim().toUpperCase();
    const token = LEGACY_LIGHT_BACKGROUND_TOKENS[key];
    if (token) style.bg = token;
  }
}

export function cellKey(r: number, c: number): string {
  return `${r}:${c}`;
}

export function colToLetters(col: number): string {
  let n = col + 1;
  let out = "";
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

export function lettersToCol(letters: string): number {
  const clean = letters.trim().toUpperCase();
  let val = 0;
  for (let i = 0; i < clean.length; i += 1) {
    val = val * 26 + (clean.charCodeAt(i) - 64);
  }
  return val - 1;
}

export function rcToA1(r: number, c: number): string {
  return `${colToLetters(c)}${r + 1}`;
}

export function rangeToA1(range: CellRange): string {
  const norm = normalizeRange(range);
  if (norm.r1 === norm.r2 && norm.c1 === norm.c2) {
    return rcToA1(norm.r1, norm.c1);
  }
  return `${rcToA1(norm.r1, norm.c1)}:${rcToA1(norm.r2, norm.c2)}`;
}

export function parseA1Cell(ref: string): CellCoord | null {
  const match = /^\$?([A-Za-z]{1,3})\$?([1-9]\d{0,4})$/.exec(ref.trim());
  if (!match) return null;
  return { r: Number(match[2]) - 1, c: lettersToCol(match[1]) };
}

export function parseA1Range(expr: string): { sheet?: string; range: CellRange } | null {
  let raw = expr.trim();
  if (!raw) return null;
  let sheet: string | undefined;
  const bang = raw.indexOf("!");
  if (bang >= 0) {
    let left = raw.slice(0, bang).trim();
    if (left.startsWith("'") && left.endsWith("'") && left.length >= 2) {
      left = left.slice(1, -1).replace(/''/g, "'");
    }
    sheet = left || undefined;
    raw = raw.slice(bang + 1).trim();
  }
  const parts = raw.split(":");
  const start = parseA1Cell(parts[0] ?? "");
  if (!start) return null;
  const end = parts[1] ? parseA1Cell(parts[1]) : start;
  if (!end) return null;
  return { sheet, range: normalizeRange({ r1: start.r, c1: start.c, r2: end.r, c2: end.c }) };
}

export function normalizeRange(range: CellRange): CellRange {
  return {
    r1: Math.min(range.r1, range.r2),
    c1: Math.min(range.c1, range.c2),
    r2: Math.max(range.r1, range.r2),
    c2: Math.max(range.c1, range.c2),
  };
}

export function rangesOverlap(a: CellRange, b: CellRange): boolean {
  return !(a.r2 < b.r1 || b.r2 < a.r1 || a.c2 < b.c1 || b.c2 < a.c1);
}

/**
 * O(1) spatial index for merged cells within a sheet.
 */
export class MergeIndex {
  private readonly byCoord = new Map<string, CellRange>();
  private readonly origins = new Map<string, CellRange>();

  constructor(merges: CellRange[] = []) {
    for (const raw of merges) {
      const m = normalizeRange(raw);
      if (m.r1 === m.r2 && m.c1 === m.c2) continue;
      this.origins.set(cellKey(m.r1, m.c1), m);
      for (let r = m.r1; r <= m.r2; r += 1) {
        for (let c = m.c1; c <= m.c2; c += 1) {
          this.byCoord.set(cellKey(r, c), m);
        }
      }
    }
  }

  getMergeAt(r: number, c: number): CellRange | null {
    return this.byCoord.get(cellKey(r, c)) ?? null;
  }

  isOrigin(r: number, c: number): boolean {
    return this.origins.has(cellKey(r, c));
  }

  isCovered(r: number, c: number): boolean {
    const m = this.byCoord.get(cellKey(r, c));
    return m !== undefined && (m.r1 !== r || m.c1 !== c);
  }

  expandRange(raw: CellRange): CellRange {
    let box = normalizeRange(raw);
    let expanded = true;
    while (expanded) {
      expanded = false;
      for (const m of this.origins.values()) {
        if (!rangesOverlap(box, m)) continue;
        const next: CellRange = {
          r1: Math.min(box.r1, m.r1),
          c1: Math.min(box.c1, m.c1),
          r2: Math.max(box.r2, m.r2),
          c2: Math.max(box.c2, m.c2),
        };
        if (next.r1 !== box.r1 || next.c1 !== box.c1 || next.r2 !== box.r2 || next.c2 !== box.c2) {
          box = next;
          expanded = true;
        }
      }
    }
    return box;
  }

  hasAnyMergeIn(raw: CellRange): boolean {
    const box = normalizeRange(raw);
    for (const m of this.origins.values()) {
      if (rangesOverlap(box, m)) return true;
    }
    return false;
  }
}

interface HistorySnapshot {
  active_sheet: string;
  sheets: WorkbookSheet[];
  styles: Record<string, CellStyle>;
}

const MAX_UNDO = 40;

export class WorkbookModel {
  public data: WorkbookPayload;
  private undoStack: HistorySnapshot[] = [];
  private redoStack: HistorySnapshot[] = [];
  private mergeIndexes = new Map<string, MergeIndex>();

  constructor(payload: WorkbookPayload) {
    this.data = structuredClone(payload);
    if (!this.data.sheets || this.data.sheets.length === 0) {
      this.data.sheets = [
        {
          sheet_id: "s1",
          name: "Sheet1",
          row_count: 50,
          col_count: 16,
          frozen: { rows: 0, cols: 0 },
          col_widths: {},
          row_heights: {},
          merges: [],
          cells: {},
        },
      ];
    }
    if (!this.data.active_sheet) {
      this.data.active_sheet = this.data.sheets[0].sheet_id;
    }
    if (!this.data.styles) this.data.styles = {};
    normalizeLegacyStyleTokens(this.data.styles);
    this.rebuildMergeIndexes();
  }

  get activeSheet(): WorkbookSheet {
    return (
      this.data.sheets.find((s) => s.sheet_id === this.data.active_sheet) ??
      this.data.sheets[0]
    );
  }

  getMergeIndex(sheetId?: string): MergeIndex {
    const id = sheetId ?? this.activeSheet.sheet_id;
    let idx = this.mergeIndexes.get(id);
    if (!idx) {
      const sheet = this.data.sheets.find((s) => s.sheet_id === id);
      idx = new MergeIndex(sheet?.merges ?? []);
      this.mergeIndexes.set(id, idx);
    }
    return idx;
  }

  private rebuildMergeIndexes(): void {
    this.mergeIndexes.clear();
    for (const sheet of this.data.sheets) {
      this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
    }
  }

  private pushUndo(): void {
    this.undoStack.push({
      active_sheet: this.data.active_sheet,
      sheets: structuredClone(this.data.sheets),
      styles: structuredClone(this.data.styles),
    });
    if (this.undoStack.length > MAX_UNDO) this.undoStack.shift();
    this.redoStack = [];
  }

  get canUndo(): boolean {
    return this.undoStack.length > 0;
  }

  get canRedo(): boolean {
    return this.redoStack.length > 0;
  }

  undo(): boolean {
    const snap = this.undoStack.pop();
    if (!snap) return false;
    this.redoStack.push({
      active_sheet: this.data.active_sheet,
      sheets: structuredClone(this.data.sheets),
      styles: structuredClone(this.data.styles),
    });
    this.data.active_sheet = snap.active_sheet;
    this.data.sheets = snap.sheets;
    this.data.styles = snap.styles;
    this.rebuildMergeIndexes();
    return true;
  }

  redo(): boolean {
    const snap = this.redoStack.pop();
    if (!snap) return false;
    this.undoStack.push({
      active_sheet: this.data.active_sheet,
      sheets: structuredClone(this.data.sheets),
      styles: structuredClone(this.data.styles),
    });
    this.data.active_sheet = snap.active_sheet;
    this.data.sheets = snap.sheets;
    this.data.styles = snap.styles;
    this.rebuildMergeIndexes();
    return true;
  }

  setActiveSheet(sheetRef: string): boolean {
    const target = this.data.sheets.find(
      (s) => s.sheet_id === sheetRef || s.name === sheetRef,
    );
    if (!target) return false;
    this.data.active_sheet = target.sheet_id;
    return true;
  }

  setCellInput(r: number, c: number, rawInput: string): void {
    this.pushUndo();
    const sheet = this.activeSheet;
    const key = cellKey(r, c);
    const trimmed = rawInput.trim();
    const existing = sheet.cells[key] ? { ...sheet.cells[key] } : {};
    if (!trimmed) {
      delete existing.v;
      delete existing.f;
    } else if (trimmed.startsWith("=")) {
      existing.f = trimmed;
      delete existing.v;
    } else {
      delete existing.f;
      const num = Number(trimmed.replace(/,/g, ""));
      existing.v = trimmed !== "" && Number.isFinite(num) && !/^0\d+/.test(trimmed) ? num : rawInput;
    }
    if (Object.keys(existing).length === 0) {
      delete sheet.cells[key];
    } else {
      sheet.cells[key] = existing;
    }
    sheet.row_count = Math.max(sheet.row_count, r + 5);
    sheet.col_count = Math.max(sheet.col_count, c + 2);
  }

  mergeRange(raw: CellRange): boolean {
    const box = this.getMergeIndex().expandRange(raw);
    if (box.r1 === box.r2 && box.c1 === box.c2) return false;
    this.pushUndo();
    const sheet = this.activeSheet;
    sheet.merges = sheet.merges.filter((m) => !rangesOverlap(m, box));
    // Preserve top-left value; if empty, take first non-empty value inside box.
    const originKey = cellKey(box.r1, box.c1);
    let anchor = sheet.cells[originKey];
    for (let r = box.r1; r <= box.r2; r += 1) {
      for (let c = box.c1; c <= box.c2; c += 1) {
        if (r === box.r1 && c === box.c1) continue;
        const k = cellKey(r, c);
        if (!anchor && sheet.cells[k]) {
          anchor = { ...sheet.cells[k] };
        }
        delete sheet.cells[k];
      }
    }
    if (anchor) sheet.cells[originKey] = anchor;
    sheet.merges.push(box);
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
    return true;
  }

  unmergeRange(raw: CellRange): boolean {
    const box = normalizeRange(raw);
    const sheet = this.activeSheet;
    const before = sheet.merges.length;
    const remaining = sheet.merges.filter((m) => !rangesOverlap(m, box));
    if (remaining.length === before) return false;
    this.pushUndo();
    sheet.merges = remaining;
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
    return true;
  }

  applyStylePatch(range: CellRange, patch: Partial<CellStyle>): void {
    const box = normalizeRange(range);
    this.pushUndo();
    const sheet = this.activeSheet;
    for (let r = box.r1; r <= box.r2; r += 1) {
      for (let c = box.c1; c <= box.c2; c += 1) {
        if (this.getMergeIndex().isCovered(r, c)) continue;
        const k = cellKey(r, c);
        const cell = sheet.cells[k] ? { ...sheet.cells[k] } : {};
        const prev = cell.s ? { ...(this.data.styles[cell.s] ?? {}) } : {};
        const merged: CellStyle = { ...prev, ...patch };
        for (const [pk, pv] of Object.entries(merged)) {
          if (pv === undefined || pv === "" || pv === false) {
            delete (merged as Record<string, unknown>)[pk];
          }
        }
        if (Object.keys(merged).length === 0) {
          delete cell.s;
        } else {
          cell.s = this.internStyle(merged);
        }
        if (Object.keys(cell).length === 0) {
          delete sheet.cells[k];
        } else {
          sheet.cells[k] = cell;
        }
      }
    }
  }

  applyFormat(range: CellRange, fmt: string): void {
    const box = normalizeRange(range);
    this.pushUndo();
    const sheet = this.activeSheet;
    for (let r = box.r1; r <= box.r2; r += 1) {
      for (let c = box.c1; c <= box.c2; c += 1) {
        if (this.getMergeIndex().isCovered(r, c)) continue;
        const k = cellKey(r, c);
        const cell = sheet.cells[k] ? { ...sheet.cells[k] } : {};
        if (fmt) cell.fmt = fmt;
        else delete cell.fmt;
        if (Object.keys(cell).length === 0) delete sheet.cells[k];
        else sheet.cells[k] = cell;
      }
    }
  }

  clearFormatting(range: CellRange): void {
    const box = normalizeRange(range);
    this.pushUndo();
    const sheet = this.activeSheet;
    for (let r = box.r1; r <= box.r2; r += 1) {
      for (let c = box.c1; c <= box.c2; c += 1) {
        const k = cellKey(r, c);
        const cell = sheet.cells[k];
        if (!cell) continue;
        const next = { ...cell };
        delete next.s;
        delete next.fmt;
        if (Object.keys(next).length === 0) delete sheet.cells[k];
        else sheet.cells[k] = next;
      }
    }
  }

  applyCellStyleBatch(
    entries: Array<{ r: number; c: number; patch: Partial<CellStyle> }>,
  ): void {
    if (entries.length === 0) return;
    this.pushUndo();
    const sheet = this.activeSheet;
    const mergeIndex = this.getMergeIndex();
    for (const { r, c, patch } of entries) {
      if (mergeIndex.isCovered(r, c)) continue;
      const k = cellKey(r, c);
      const cell = sheet.cells[k] ? { ...sheet.cells[k] } : {};
      const prev = cell.s ? { ...(this.data.styles[cell.s] ?? {}) } : {};
      const merged: CellStyle = { ...prev, ...patch };
      for (const [pk, pv] of Object.entries(merged)) {
        if (pv === undefined || pv === "" || pv === false) {
          delete (merged as Record<string, unknown>)[pk];
        }
      }
      if (Object.keys(merged).length === 0) {
        delete cell.s;
      } else {
        cell.s = this.internStyle(merged);
      }
      if (Object.keys(cell).length === 0) delete sheet.cells[k];
      else sheet.cells[k] = cell;
    }
  }

  insertRow(at: number): void {
    const rowIdx = Math.max(0, Math.floor(at));
    this.pushUndo();
    const sheet = this.activeSheet;
    const nextCells: Record<string, WorkbookCell> = {};
    for (const [k, cell] of Object.entries(sheet.cells)) {
      const [rs, cs] = k.split(":");
      const r = Number(rs);
      const c = Number(cs);
      nextCells[cellKey(r >= rowIdx ? r + 1 : r, c)] = cell;
    }
    sheet.cells = nextCells;
    sheet.merges = sheet.merges.map((m) => ({
      r1: m.r1 >= rowIdx ? m.r1 + 1 : m.r1,
      c1: m.c1,
      r2: m.r2 >= rowIdx ? m.r2 + 1 : m.r2,
      c2: m.c2,
    }));
    sheet.row_count += 1;
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
  }

  deleteRow(at: number): void {
    const sheet = this.activeSheet;
    if (sheet.row_count <= 1) return;
    const rowIdx = Math.max(0, Math.min(sheet.row_count - 1, Math.floor(at)));
    this.pushUndo();
    const nextCells: Record<string, WorkbookCell> = {};
    for (const [k, cell] of Object.entries(sheet.cells)) {
      const [rs, cs] = k.split(":");
      const r = Number(rs);
      const c = Number(cs);
      if (r === rowIdx) continue;
      nextCells[cellKey(r > rowIdx ? r - 1 : r, c)] = cell;
    }
    sheet.cells = nextCells;
    sheet.merges = sheet.merges
      .filter((m) => !(m.r1 === rowIdx && m.r2 === rowIdx))
      .map((m) => ({
        r1: m.r1 > rowIdx ? m.r1 - 1 : m.r1,
        c1: m.c1,
        r2: m.r2 >= rowIdx ? m.r2 - 1 : m.r2,
        c2: m.c2,
      }))
      .filter((m) => m.r2 > m.r1 || m.c2 > m.c1);
    sheet.row_count = Math.max(1, sheet.row_count - 1);
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
  }

  insertCol(at: number): void {
    const colIdx = Math.max(0, Math.floor(at));
    this.pushUndo();
    const sheet = this.activeSheet;
    const nextCells: Record<string, WorkbookCell> = {};
    for (const [k, cell] of Object.entries(sheet.cells)) {
      const [rs, cs] = k.split(":");
      const r = Number(rs);
      const c = Number(cs);
      nextCells[cellKey(r, c >= colIdx ? c + 1 : c)] = cell;
    }
    sheet.cells = nextCells;
    const nextWidths: Record<string, number> = {};
    for (const [cs, w] of Object.entries(sheet.col_widths)) {
      const c = Number(cs);
      nextWidths[String(c >= colIdx ? c + 1 : c)] = w;
    }
    sheet.col_widths = nextWidths;
    sheet.merges = sheet.merges.map((m) => ({
      r1: m.r1,
      c1: m.c1 >= colIdx ? m.c1 + 1 : m.c1,
      r2: m.r2,
      c2: m.c2 >= colIdx ? m.c2 + 1 : m.c2,
    }));
    sheet.col_count += 1;
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
  }

  deleteCol(at: number): void {
    const sheet = this.activeSheet;
    if (sheet.col_count <= 1) return;
    const colIdx = Math.max(0, Math.min(sheet.col_count - 1, Math.floor(at)));
    this.pushUndo();
    const nextCells: Record<string, WorkbookCell> = {};
    for (const [k, cell] of Object.entries(sheet.cells)) {
      const [rs, cs] = k.split(":");
      const r = Number(rs);
      const c = Number(cs);
      if (c === colIdx) continue;
      nextCells[cellKey(r, c > colIdx ? c - 1 : c)] = cell;
    }
    sheet.cells = nextCells;
    const nextWidths: Record<string, number> = {};
    for (const [cs, w] of Object.entries(sheet.col_widths)) {
      const c = Number(cs);
      if (c === colIdx) continue;
      nextWidths[String(c > colIdx ? c - 1 : c)] = w;
    }
    sheet.col_widths = nextWidths;
    sheet.merges = sheet.merges
      .filter((m) => !(m.c1 === colIdx && m.c2 === colIdx))
      .map((m) => ({
        r1: m.r1,
        c1: m.c1 > colIdx ? m.c1 - 1 : m.c1,
        r2: m.r2,
        c2: m.c2 >= colIdx ? m.c2 - 1 : m.c2,
      }))
      .filter((m) => m.r2 > m.r1 || m.c2 > m.c1);
    sheet.col_count = Math.max(1, sheet.col_count - 1);
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
  }

  fillSelection(sourceRaw: CellRange, targetRaw: CellRange): boolean {
    const src = normalizeRange(sourceRaw);
    const dst = normalizeRange(targetRaw);
    if (dst.r1 === src.r1 && dst.r2 === src.r2 && dst.c1 === src.c1 && dst.c2 === src.c2) {
      return false;
    }
    this.pushUndo();
    const sheet = this.activeSheet;
    const srcRows = src.r2 - src.r1 + 1;
    const srcCols = src.c2 - src.c1 + 1;
    for (let r = dst.r1; r <= dst.r2; r += 1) {
      for (let c = dst.c1; c <= dst.c2; c += 1) {
        if (r >= src.r1 && r <= src.r2 && c >= src.c1 && c <= src.c2) continue;
        if (this.getMergeIndex().isCovered(r, c)) continue;
        const sr = src.r1 + (((r - src.r1) % srcRows) + srcRows) % srcRows;
        const sc = src.c1 + (((c - src.c1) % srcCols) + srcCols) % srcCols;
        const template = sheet.cells[cellKey(sr, sc)];
        if (!template) {
          delete sheet.cells[cellKey(r, c)];
          continue;
        }
        const next: WorkbookCell = { ...template };
        if (srcRows >= 2 && c >= src.c1 && c <= src.c2 && typeof template.v === "number" && !template.f) {
          const v0 = sheet.cells[cellKey(src.r1, sc)]?.v;
          const v1 = sheet.cells[cellKey(src.r1 + 1, sc)]?.v;
          if (typeof v0 === "number" && typeof v1 === "number") {
            const step = v1 - v0;
            next.v = v0 + step * (r - src.r1);
          }
        }
        sheet.cells[cellKey(r, c)] = next;
      }
    }
    sheet.row_count = Math.max(sheet.row_count, dst.r2 + 5);
    sheet.col_count = Math.max(sheet.col_count, dst.c2 + 2);
    return true;
  }

  setFrozen(rows: number, cols: number): void {
    this.pushUndo();
    this.activeSheet.frozen = {
      rows: Math.max(0, Math.min(20, rows)),
      cols: Math.max(0, Math.min(10, cols)),
    };
  }

  setColWidth(col: number, width: number): void {
    this.activeSheet.col_widths[String(col)] = Math.max(48, Math.min(500, Math.round(width)));
  }

  addSheet(name?: string): WorkbookSheet {
    this.pushUndo();
    let idx = this.data.sheets.length + 1;
    const ids = new Set(this.data.sheets.map((s) => s.sheet_id));
    while (ids.has(`s${idx}`)) idx += 1;
    const sheet: WorkbookSheet = {
      sheet_id: `s${idx}`,
      name: (name?.trim() || `Sheet${idx}`).slice(0, 64),
      row_count: 50,
      col_count: 16,
      frozen: { rows: 0, cols: 0 },
      col_widths: {},
      row_heights: {},
      merges: [],
      cells: {},
    };
    this.data.sheets.push(sheet);
    this.data.active_sheet = sheet.sheet_id;
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex([]));
    return sheet;
  }

  renameSheet(sheetId: string, newName: string): boolean {
    const clean = newName.trim().slice(0, 64);
    if (!clean) return false;
    const sheet = this.data.sheets.find((s) => s.sheet_id === sheetId);
    if (!sheet || sheet.name === clean) return false;
    this.pushUndo();
    sheet.name = clean;
    return true;
  }

  deleteSheet(sheetId: string): boolean {
    if (this.data.sheets.length <= 1) return false;
    const idx = this.data.sheets.findIndex((s) => s.sheet_id === sheetId);
    if (idx < 0) return false;
    this.pushUndo();
    this.data.sheets.splice(idx, 1);
    if (this.data.active_sheet === sheetId) {
      this.data.active_sheet = this.data.sheets[Math.max(0, idx - 1)].sheet_id;
    }
    this.mergeIndexes.delete(sheetId);
    return true;
  }

  pasteBlock(
    origin: CellCoord,
    cells: Array<{ dr: number; dc: number; value: string }>,
    merges: CellRange[],
  ): void {
    this.pushUndo();
    const sheet = this.activeSheet;
    for (const item of cells) {
      const r = origin.r + item.dr;
      const c = origin.c + item.dc;
      const key = cellKey(r, c);
      const trimmed = item.value.trim();
      if (!trimmed) {
        delete sheet.cells[key];
      } else if (trimmed.startsWith("=")) {
        sheet.cells[key] = { ...(sheet.cells[key] ?? {}), f: trimmed };
      } else {
        const num = Number(trimmed.replace(/,/g, ""));
        const val = Number.isFinite(num) && !/^0\d+/.test(trimmed) ? num : item.value;
        sheet.cells[key] = { ...(sheet.cells[key] ?? {}), v: val };
      }
      sheet.row_count = Math.max(sheet.row_count, r + 5);
      sheet.col_count = Math.max(sheet.col_count, c + 2);
    }
    for (const m of merges) {
      const shifted: CellRange = {
        r1: origin.r + m.r1,
        c1: origin.c + m.c1,
        r2: origin.r + m.r2,
        c2: origin.c + m.c2,
      };
      sheet.merges = sheet.merges.filter((ex) => !rangesOverlap(ex, shifted));
      sheet.merges.push(shifted);
    }
    this.mergeIndexes.set(sheet.sheet_id, new MergeIndex(sheet.merges));
  }

  private internStyle(style: CellStyle): string {
    const sig = JSON.stringify(style, Object.keys(style).sort());
    for (const [id, existing] of Object.entries(this.data.styles)) {
      if (JSON.stringify(existing, Object.keys(existing).sort()) === sig) {
        return id;
      }
    }
    let idx = Object.keys(this.data.styles).length + 1;
    while (this.data.styles[`st_${idx}`]) idx += 1;
    const id = `st_${idx}`;
    this.data.styles[id] = style;
    return id;
  }
}
