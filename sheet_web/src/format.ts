import { DEFAULT_WIDTHS } from "./fixtures";
import type { SheetAttachment, SheetColumn } from "./types";

export function rawCellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  const atts = attachmentItems(value);
  if (atts.length > 0) {
    return atts.map((item) => item.name).join("、");
  }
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

function parseAttachmentSource(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (
      (trimmed.startsWith("[") && trimmed.endsWith("]")) ||
      (trimmed.startsWith("{") && trimmed.endsWith("}"))
    ) {
      try {
        const parsed = JSON.parse(trimmed);
        return Array.isArray(parsed) ? parsed : parsed ? [parsed] : [];
      } catch {
        return [];
      }
    }
    return [];
  }
  return value ? [value] : [];
}

export function attachmentItems(value: unknown): SheetAttachment[] {
  const items = parseAttachmentSource(value);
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

export function formatAttachmentSize(size?: number): string {
  const bytes = Number(size ?? 0);
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function attachmentIconSvg(item: Pick<SheetAttachment, "name" | "mime">): string {
  const mime = String(item.mime || "").toLowerCase();
  const ext = String(item.name || "").split(".").pop()?.toLowerCase() ?? "";
  if (mime.startsWith("image/") || ["png", "jpg", "jpeg", "gif", "webp", "svg", "heic"].includes(ext)) {
    return `<svg class="cell-att-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" rx="2" fill="none" stroke="currentColor" stroke-width="1.3"/><circle cx="5.7" cy="6" r="1.1" fill="currentColor"/><path d="M2.5 11.5 6.2 8.2l2.6 2.3 1.9-1.6 2.8 2.6" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  }
  if (mime.includes("pdf") || ext === "pdf" || mime.startsWith("text/") || ["md", "txt", "doc", "docx"].includes(ext)) {
    return `<svg class="cell-att-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M4.5 2.5h4.75L12.5 5.75V13.5h-8V2.5Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9 2.5V6h3.5M6 8.5h4M6 11h2.8" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>`;
  }
  if (["xls", "xlsx", "csv", "numbers"].includes(ext)) {
    return `<svg class="cell-att-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><rect x="2.2" y="2.5" width="11.6" height="11" rx="1.8" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M2.2 6h11.6M2.2 9.8h11.6M6.5 6v7.5" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>`;
  }
  return `<svg class="cell-att-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M11.6 4.8 6.4 10a1.7 1.7 0 0 1-2.4-2.4l5.7-5.7a2.9 2.9 0 0 1 4.1 4.1l-6.1 6.1a4 4 0 0 1-5.7-5.7l5.2-5.2" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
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

export const FIELD_TYPE_LABELS: Record<string, string> = {
  text: "文本",
  long_text: "长文本",
  select: "单选",
  multi_select: "多选",
  date: "日期",
  number: "数字",
  currency: "货币",
  percent: "百分比",
  checkbox: "复选框",
  url: "链接",
  email: "邮箱",
  wikilink: "文档引用",
  ai: "AI 生成",
  formula: "公式",
  relation: "关联表",
  lookup: "查找引用",
  rollup: "汇总",
  attachment: "附件",
};

export function fieldTypeLabel(type: string): string {
  return FIELD_TYPE_LABELS[String(type || "").trim()] ?? String(type || "文本");
}

export const FIELD_TYPE_ICONS: Record<string, string> = {
  text: "T",
  long_text: "¶",
  select: "▾",
  multi_select: "▤",
  date: "◷",
  number: "#",
  currency: "¥",
  percent: "%",
  checkbox: "☑",
  url: "↗",
  email: "@",
  wikilink: "📄",
  doc: "📄",
  ai: "✦",
  formula: "fx",
  relation: "⇄",
  lookup: "⌕",
  rollup: "∑",
  attachment: "📎",
};

export function fieldTypeIcon(type: string): string {
  return FIELD_TYPE_ICONS[String(type || "").trim()] ?? "T";
}

export function pillPaletteTone(label: string): string {
  const s = String(label || "").trim().toLowerCase();
  if (!s) return "neutral";
  if (/完成|通过|已支付|正常|高分|done|pass|ok|approved/.test(s)) return "good";
  if (/进行中|处理中|排队|审核|in.?progress|active|running/.test(s)) return "active";
  if (/待审|待确认|警告|中|pending|review|warn/.test(s)) return "warn";
  if (/失败|阻塞|延期|高|紧急|风险|fail|block|urgent|risk|error/.test(s)) return "risk";
  let hash = 0;
  for (let i = 0; i < s.length; i += 1) {
    hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
  }
  const palette = ["blue", "purple", "cyan", "teal", "amber", "rose"];
  return palette[hash % palette.length];
}

export const VIEW_TYPE_LABELS: Record<string, string> = {
  table: "主表格",
  kanban: "看板泳道",
  gantt: "甘特时间线",
  dashboard: "汇总仪表盘",
  gallery: "画廊与血缘",
};

export function viewTypeLabel(type: string): string {
  return VIEW_TYPE_LABELS[String(type || "").trim()] ?? "主表格";
}

export const AGGREGATE_LABELS: Record<string, string> = {
  sum: "求和",
  avg: "平均值",
  min: "最小值",
  max: "最大值",
  count: "计数",
};

export function aggregateLabel(aggregate: string): string {
  return AGGREGATE_LABELS[String(aggregate || "").trim()] ?? String(aggregate || "求和");
}

export function columnWidth(column: SheetColumn): number {
  const width = Number(column.width ?? DEFAULT_WIDTHS[column.type] ?? 160);
  if (!Number.isFinite(width)) return 160;
  return Math.max(72, Math.min(420, width));
}
