import { DEFAULT_WIDTHS } from "./fixtures";
import type { SheetAttachment, SheetColumn } from "./types";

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

export function attachmentItems(value: unknown): SheetAttachment[] {
  const items = Array.isArray(value) ? value : value ? [value] : [];
  return items
    .map((item): SheetAttachment | null => {
      if (!item || typeof item !== "object") return null;
      const record = item as Record<string, unknown>;
      const assetId = String(record.asset_id ?? "").trim();
      if (!assetId) return null;
      return {
        asset_id: assetId,
        name: String(record.name ?? assetId),
        size: Number(record.size ?? 0) || 0,
        mime: String(record.mime ?? ""),
      };
    })
    .filter((item): item is SheetAttachment => Boolean(item));
}

const PERCENT_HINTS = ["进度", "概率", "占比", "完成率", "比率", "progress", "percent", "rate"];

export function isPercentColumn(column: SheetColumn): boolean {
  if (column.type !== "number") return false;
  const label = `${column.column_id} ${column.name}`.toLowerCase();
  return PERCENT_HINTS.some((hint) => label.includes(hint));
}

export function formatCellValue(value: unknown, column: SheetColumn): string {
  if (value === null || value === undefined) return "";
  switch (column.type) {
    case "checkbox":
      return value ? "✓" : "";
    case "currency": {
      const number = Number(value);
      if (!Number.isFinite(number)) return rawCellText(value);
      const isWhole = Number.isInteger(number);
      return `¥${number.toLocaleString("zh-CN", {
        minimumFractionDigits: isWhole ? 0 : 2,
        maximumFractionDigits: 2,
      })}`;
    }
    case "number": {
      const number = Number(value);
      if (!Number.isFinite(number)) return rawCellText(value);
      const formatted = number.toLocaleString("zh-CN");
      return isPercentColumn(column) ? `${formatted}%` : formatted;
    }
    case "multi_select":
      return Array.isArray(value) ? value.map(rawCellText).join("、") : rawCellText(value);
    case "attachment":
      return attachmentItems(value)
        .map((item) => item.name)
        .join("、");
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
