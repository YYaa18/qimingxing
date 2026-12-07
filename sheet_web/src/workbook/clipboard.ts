import {
  cellKey,
  MergeIndex,
  normalizeRange,
  type CellRange,
  type WorkbookSheet,
} from "./model";

export interface ParsedClipboardBlock {
  cells: Array<{ dr: number; dc: number; value: string }>;
  merges: CellRange[];
}

/**
 * Parse HTML `<table>` from Excel / Feishu / WPS clipboard, preserving `rowspan` and `colspan`.
 */
export function parseClipboardHTML(html: string): ParsedClipboardBlock | null {
  if (!html || !html.toLowerCase().includes("<table")) return null;
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, "text/html");
  const table = doc.querySelector("table");
  if (!table) return null;

  const rows = Array.from(table.querySelectorAll("tr"));
  if (rows.length === 0) return null;

  const occupied = new Set<string>();
  const cells: Array<{ dr: number; dc: number; value: string }> = [];
  const merges: CellRange[] = [];

  rows.forEach((tr, r) => {
    let c = 0;
    const tds = Array.from(tr.children).filter(
      (el) => el.tagName === "TD" || el.tagName === "TH",
    );
    for (const td of tds) {
      while (occupied.has(cellKey(r, c))) c += 1;
      const rowSpan = Math.max(1, Number(td.getAttribute("rowspan") || "1") || 1);
      const colSpan = Math.max(1, Number(td.getAttribute("colspan") || "1") || 1);
      const text = (td.textContent ?? "").replace(/\r\n/g, "\n").trim();
      cells.push({ dr: r, dc: c, value: text });
      for (let rr = r; rr < r + rowSpan; rr += 1) {
        for (let cc = c; cc < c + colSpan; cc += 1) {
          occupied.add(cellKey(rr, cc));
        }
      }
      if (rowSpan > 1 || colSpan > 1) {
        merges.push({ r1: r, c1: c, r2: r + rowSpan - 1, c2: c + colSpan - 1 });
      }
      c += colSpan;
    }
  });

  return { cells, merges };
}

export function parseClipboardTSV(text: string): ParsedClipboardBlock {
  const lines = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();
  const cells: Array<{ dr: number; dc: number; value: string }> = [];
  lines.forEach((line, r) => {
    const cols = line.split("\t");
    cols.forEach((val, c) => {
      cells.push({ dr: r, dc: c, value: val });
    });
  });
  return { cells, merges: [] };
}

export function serializeRangeToTSV(
  sheet: WorkbookSheet,
  rawRange: CellRange,
  getDisplay: (r: number, c: number) => string,
): string {
  const box = normalizeRange(rawRange);
  const lines: string[] = [];
  for (let r = box.r1; r <= box.r2; r += 1) {
    const row: string[] = [];
    for (let c = box.c1; c <= box.c2; c += 1) {
      row.push(getDisplay(r, c).replace(/\t/g, " ").replace(/\n/g, " "));
    }
    lines.push(row.join("\t"));
  }
  return lines.join("\n");
}

export function serializeRangeToHTML(
  sheet: WorkbookSheet,
  rawRange: CellRange,
  getDisplay: (r: number, c: number) => string,
): string {
  const box = normalizeRange(rawRange);
  const mergeIndex = new MergeIndex(sheet.merges);
  const parts: string[] = ["<table><tbody>"];
  for (let r = box.r1; r <= box.r2; r += 1) {
    parts.push("<tr>");
    for (let c = box.c1; c <= box.c2; c += 1) {
      if (mergeIndex.isCovered(r, c)) continue;
      const m = mergeIndex.getMergeAt(r, c);
      let attrs = "";
      if (m) {
        const rs = Math.min(m.r2, box.r2) - r + 1;
        const cs = Math.min(m.c2, box.c2) - c + 1;
        if (rs > 1) attrs += ` rowspan="${rs}"`;
        if (cs > 1) attrs += ` colspan="${cs}"`;
      }
      const escaped = getDisplay(r, c)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
      parts.push(`<td${attrs}>${escaped}</td>`);
    }
    parts.push("</tr>");
  }
  parts.push("</tbody></table>");
  return parts.join("");
}
