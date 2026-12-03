import { DEFAULT_WIDTHS } from "./fixtures";
import type { SheetColumn } from "./types";

export function rawCellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(rawCellText).join("、");
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function formatCellValue(value: unknown, column: SheetColumn): string {
  if (value === null || value === undefined) return "";
  switch (column.type) {
    case "checkbox":
      return value ? "✓" : "";
    case "currency": {
      const number = Number(value);
      if (!Number.isFinite(number)) return rawCellText(value);
      return `¥${number.toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })}`;
    }
    case "number": {
      const number = Number(value);
      if (!Number.isFinite(number)) return rawCellText(value);
      return number.toLocaleString("zh-CN");
    }
    case "multi_select":
      return Array.isArray(value) ? value.map(rawCellText).join("、") : rawCellText(value);
    case "long_text": {
      const text = rawCellText(value);
      return text.length > 120 ? `${text.slice(0, 120)}…` : text;
    }
    case "url":
      return rawCellText(value).replace(/^https?:\/\//i, "");
    case "wikilink": {
      const text = rawCellText(value).trim();
      if (text.startsWith("[[") && text.endsWith("]]")) {
        return text.slice(2, -2);
      }
      return text;
    }
    default:
      return rawCellText(value);
  }
}

export function columnWidth(column: SheetColumn): number {
  const width = Number(column.width ?? DEFAULT_WIDTHS[column.type] ?? 160);
  if (!Number.isFinite(width)) return 160;
  return Math.max(72, Math.min(420, width));
}
