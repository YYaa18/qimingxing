import { formatCellValue, isPercentColumn, rawCellText } from "./format";
import type {
  RelationTarget,
  SheetColumn,
  SheetPayload,
  SheetRow,
  SheetView,
} from "./types";

export const MAX_ALT_ROWS = 300;
export const MAX_GALLERY_CARDS = 120;
export const MAX_KANBAN_CARDS_PER_LANE = 40;
export const MAX_GANTT_MONTHS = 18;
export const MAX_LANES = 12;

export type ViewTone = "neutral" | "active" | "good" | "warn" | "risk";

export interface FieldValue {
  column: SheetColumn;
  value: unknown;
  display: string;
}

export interface KanbanCard {
  rowId: string;
  title: string;
  fields: FieldValue[];
  highlight: string;
  tone: ViewTone;
  groupValue: string;
}

export interface KanbanLane {
  key: string;
  label: string;
  count: number;
  total: string;
  cards: KanbanCard[];
  tone: ViewTone;
  truncated: boolean;
}

export interface KanbanModel {
  groupColumn: SheetColumn;
  titleColumn: SheetColumn;
  measureColumn?: SheetColumn;
  lanes: KanbanLane[];
  totalRows: number;
  shownRows: number;
  truncated: boolean;
}

export interface GanttRow {
  rowId: string;
  title: string;
  detail: string;
  startMs: number;
  endMs: number;
  startLabel: string;
  endLabel: string;
  leftPct: number;
  widthPct: number;
  isMilestone: boolean;
  tone: ViewTone;
}

export interface GanttGroup {
  key: string;
  label: string;
  tone: ViewTone;
  rows: GanttRow[];
}

export interface GanttMonth {
  key: string;
  label: string;
  startMs: number;
  endMs: number;
}

export interface GanttModel {
  groups: GanttGroup[];
  months: GanttMonth[];
  titleColumn?: SheetColumn;
  startColumn?: SheetColumn;
  endColumn?: SheetColumn;
  rangeLabel: string;
  todayPct: number | null;
  totalRows: number;
  shownRows: number;
  truncated: boolean;
  emptyReason: string;
}

export interface DashboardKpi {
  label: string;
  value: string;
  hint: string;
  tag: string;
  tone: ViewTone;
}

export interface DashboardBar {
  key: string;
  label: string;
  count: number;
  value: string;
  percent: number;
  sharePct: number;
  shareLabel: string;
  tone: ViewTone;
  isOther?: boolean;
  hiddenGroupCount?: number;
}

export interface DashboardTopRow {
  rowId: string;
  title: string;
  value: string;
  secondary: string;
  percent: number;
  tone: ViewTone;
}

export interface DashboardModel {
  kpis: DashboardKpi[];
  distribution: DashboardBar[];
  allDistribution: DashboardBar[];
  topRows: DashboardTopRow[];
  groupColumn?: SheetColumn;
  measureColumn?: SheetColumn;
  totalRows: number;
  totalGroupCount: number;
  totalMeasure: number;
  hasValidShare: boolean;
  denominatorLabel: string;
  emptyReason: string;
}

export interface GalleryCard {
  rowId: string;
  title: string;
  groupValue: string;
  tone: ViewTone;
  fields: FieldValue[];
  upstreamCount: number;
  downstreamCount: number;
}

export interface GalleryModel {
  cards: GalleryCard[];
  groupColumn: SheetColumn;
  titleColumn: SheetColumn;
  totalRows: number;
  shownRows: number;
  truncated: boolean;
}

export interface LineageItem {
  label: string;
  detail: string;
  kind: "doc" | "view" | "formula" | "relation" | "ai" | "script";
  tone: ViewTone;
}

export interface LineageModel {
  rowId: string;
  title: string;
  groupLabel: string;
  tone: ViewTone;
  fields: FieldValue[];
  upstream: LineageItem[];
  downstream: LineageItem[];
  jumps: number;
}

const GROUP_HINTS = [
  "状态",
  "阶段",
  "渠道",
  "优先级",
  "分类",
  "类型",
  "status",
  "stage",
  "channel",
  "priority",
  "category",
  "type",
];
const TITLE_HINTS = [
  "名称",
  "标题",
  "项目",
  "客户",
  "渠道",
  "任务",
  "主题",
  "name",
  "title",
  "project",
  "client",
  "task",
];
const RISK_WORDS = ["异常", "风险", "阻塞", "预警", "失败", "延期", "逾期", "取消", "暂停"];
const WARN_WORDS = ["待", "复盘", "确认", "草稿", "排队", "审核"];
const ACTIVE_WORDS = ["进行", "投放", "处理中", "执行中", "跟进", "活跃"];
const GOOD_WORDS = ["完成", "正常", "通过", "已确认", "已交付"];

export function resolveColumn(
  columns: SheetColumn[],
  requested?: string
): SheetColumn | undefined {
  const key = String(requested || "").trim();
  if (!key) return undefined;
  return columns.find(
    (column) =>
      column.column_id === key ||
      column.name === key ||
      (column as unknown as { title?: string }).title === key
  );
}

export function normalizeTone(text: string): ViewTone {
  const value = text.trim().toLowerCase();
  if (!value) return "neutral";
  if (RISK_WORDS.some((word) => value.includes(word.toLowerCase()))) return "risk";
  if (WARN_WORDS.some((word) => value.includes(word.toLowerCase()))) return "warn";
  if (ACTIVE_WORDS.some((word) => value.includes(word.toLowerCase()))) return "active";
  if (GOOD_WORDS.some((word) => value.includes(word.toLowerCase()))) return "good";
  return "neutral";
}

function numericValue(value: unknown): number | null {
  if (typeof value === "boolean") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string") {
    const text = value.replace(/[¥,\s]/g, "").replace(/%$/, "");
    if (!text) return null;
    const number = Number(text);
    return Number.isFinite(number) ? number : null;
  }
  return null;
}

function compactNumber(value: number, decimals = 1): string {
  const absolute = Math.abs(value);
  if (absolute >= 100_000_000) {
    return `${(value / 100_000_000).toFixed(decimals).replace(/\.0$/, "")}亿`;
  }
  if (absolute >= 10_000) {
    return `${(value / 10_000).toFixed(decimals).replace(/\.0$/, "")}万`;
  }
  const maximumFractionDigits = Number.isInteger(value) ? 0 : decimals;
  return value.toLocaleString("zh-CN", {
    minimumFractionDigits: 0,
    maximumFractionDigits,
  });
}

export function formatMetricValue(
  value: unknown,
  column: SheetColumn,
  relationTargets?: Record<string, RelationTarget[]>
): string {
  if (column.type === "relation") {
    const targets = relationTargets?.[column.column_id] ?? [];
    const ids = Array.isArray(value)
      ? value.map((item) => rawCellText(item)).filter(Boolean)
      : rawCellText(value)
          .split(/[、,，]/)
          .filter(Boolean);
    return (
      ids
        .map(
          (rowId) =>
            targets.find((target) => target.row_id === rowId)?.display || rowId
        )
        .join("、") || "—"
    );
  }
  const number = numericValue(value);
  if (
    number !== null &&
    ["currency", "number", "formula", "rollup"].includes(column.type)
  ) {
    if (column.type === "currency") {
      const isWhole = Number.isInteger(number);
      return `¥${number.toLocaleString("zh-CN", {
        minimumFractionDigits: isWhole ? 0 : 2,
        maximumFractionDigits: 2,
      })}`;
    }
    const formatted = compactNumber(number);
    return isPercentColumn(column) ? `${formatted}%` : formatted;
  }
  if (column.type === "checkbox") return value ? "已勾选" : "未勾选";
  return formatCellValue(value, column) || "—";
}

function normalizeMeasureTotal(total: number, column?: SheetColumn): number {
  if (!Number.isFinite(total)) return 0;
  if (column?.type === "currency") {
    const cents = Math.round(total * 100);
    return cents === 0 ? 0 : cents / 100;
  }
  const rounded = Math.round(total * 1_000_000) / 1_000_000;
  return Math.abs(rounded) < 1e-9 ? 0 : rounded;
}

function formatSum(value: number, column: SheetColumn): string {
  if (column.type === "currency") {
    const isWhole = Number.isInteger(value);
    return `¥${value.toLocaleString("zh-CN", {
      minimumFractionDigits: isWhole ? 0 : 2,
      maximumFractionDigits: 2,
    })}`;
  }
  const formatted = Number.isInteger(value)
    ? value.toLocaleString("zh-CN")
    : compactNumber(value);
  return isPercentColumn(column) ? `${formatted}%` : formatted;
}

function dateMs(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value > 10_000_000_000 ? value : value * 1000;
  }
  const text = rawCellText(value).trim();
  if (!text) return null;
  const match = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/.exec(text);
  if (match) {
    const ms = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
    return Number.isFinite(ms) ? ms : null;
  }
  const parsed = Date.parse(text);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatDate(ms: number): string {
  const date = new Date(ms);
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(
    2,
    "0"
  )}-${String(date.getUTCDate()).padStart(2, "0")}`;
}

function startOfMonth(ms: number): number {
  const date = new Date(ms);
  return Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1);
}

function nextMonth(ms: number): number {
  const date = new Date(ms);
  return Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 1);
}

function monthLabel(ms: number): string {
  const date = new Date(ms);
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, "0")}`;
}

function groupValue(row: SheetRow, column: SheetColumn): string {
  const value = row[column.column_id];
  if (Array.isArray(value)) {
    const first = value.map(rawCellText).find((item) => item.trim());
    return first?.trim() || "未填写";
  }
  if (typeof value === "boolean") return value ? "已勾选" : "未勾选";
  return rawCellText(value).trim() || "未填写";
}

function groupKey(value: string, column: SheetColumn): string {
  if (column.type === "checkbox") {
    return value === "已勾选" ? "true" : "false";
  }
  return value;
}

function laneTone(label: string, column: SheetColumn): ViewTone {
  if (column.type === "checkbox") return label === "已勾选" ? "good" : "neutral";
  return normalizeTone(label);
}

export function resolveGroupColumn(
  columns: SheetColumn[],
  view?: SheetView
): SheetColumn {
  const configured = resolveColumn(columns, view?.group_by);
  if (configured) return configured;
  const candidates = columns.filter((column) =>
    ["select", "multi_select", "checkbox"].includes(column.type)
  );
  const hinted = candidates.find((column) =>
    GROUP_HINTS.some((hint) => column.name.toLowerCase().includes(hint.toLowerCase()))
  );
  return hinted ?? candidates[0] ?? columns[0] ?? fallbackColumn("group");
}

export function resolveTitleColumn(
  columns: SheetColumn[],
  view?: SheetView,
  exclude: SheetColumn[] = []
): SheetColumn {
  const configured = resolveColumn(columns, view?.title_column);
  if (configured) return configured;
  const remaining = columns.filter(
    (column) => !exclude.some((item) => item.column_id === column.column_id)
  );
  const textColumns = remaining.filter((column) =>
    ["text", "long_text", "url", "wikilink"].includes(column.type)
  );
  const hinted = textColumns.find((column) =>
    TITLE_HINTS.some((hint) => column.name.toLowerCase().includes(hint.toLowerCase()))
  );
  return hinted ?? textColumns[0] ?? remaining[0] ?? columns[0] ?? fallbackColumn("title");
}

export function resolveMeasureColumn(
  columns: SheetColumn[],
  view?: SheetView
): SheetColumn | undefined {
  const configured = resolveColumn(columns, view?.measure_column);
  if (configured) return configured;
  return (
    columns.find((column) => column.type === "currency") ??
    columns.find((column) => ["number", "formula", "rollup"].includes(column.type))
  );
}

function fallbackColumn(id: string): SheetColumn {
  return { column_id: id, name: id, type: "text" };
}

function resolveFieldColumns(
  columns: SheetColumn[],
  excluded: SheetColumn[],
  requested?: string[]
): SheetColumn[] {
  if (Array.isArray(requested) && requested.length > 0) {
    const resolved = requested
      .map((key) => resolveColumn(columns, key))
      .filter((column): column is SheetColumn => Boolean(column));
    if (resolved.length > 0) return resolved.slice(0, 5);
  }
  const priority = [
    "currency",
    "number",
    "date",
    "select",
    "multi_select",
    "text",
    "long_text",
    "checkbox",
    "formula",
    "url",
    "wikilink",
    "relation",
    "lookup",
    "rollup",
    "ai",
  ];
  const ordered = columns
    .filter(
      (column) =>
        !excluded.some((item) => item.column_id === column.column_id) &&
        priority.includes(column.type)
    )
    .sort((left, right) => priority.indexOf(left.type) - priority.indexOf(right.type));
  const selected: SheetColumn[] = [];
  for (const column of ordered) {
    if (selected.some((item) => item.type === column.type)) continue;
    selected.push(column);
    if (selected.length >= 4) break;
  }
  return selected;
}

function fieldValues(
  row: SheetRow,
  columns: SheetColumn[],
  relationTargets?: Record<string, RelationTarget[]>
): FieldValue[] {
  return columns.map((column) => ({
    column,
    value: row[column.column_id],
    display: formatMetricValue(row[column.column_id], column, relationTargets),
  }));
}

function cardTitle(row: SheetRow, column: SheetColumn): string {
  return rawCellText(row[column.column_id]).trim() || row.row_id;
}

function descriptionForRow(
  row: SheetRow,
  columns: SheetColumn[],
  view?: SheetView
): string {
  const configured = resolveColumn(columns, view?.description_column);
  if (configured) {
    return rawCellText(row[configured.column_id]).trim();
  }
  const candidate = columns.find((column) =>
    ["long_text", "ai"].includes(column.type)
  );
  if (!candidate) return "";
  const text = rawCellText(row[candidate.column_id]).trim();
  return text.length > 96 ? `${text.slice(0, 96)}…` : text;
}

function sumForRows(rows: SheetRow[], column?: SheetColumn): number {
  if (!column) return 0;
  return rows.reduce((total, row) => {
    const value = numericValue(row[column.column_id]);
    return value === null ? total : total + value;
  }, 0);
}

function laneLabels(
  rows: SheetRow[],
  column: SheetColumn
): Array<{ key: string; label: string }> {
  if (column.type === "checkbox") {
    return [
      { key: "true", label: "已勾选" },
      { key: "false", label: "未勾选" },
    ];
  }
  const values = new Map<string, number>();
  for (const row of rows) {
    const label = groupValue(row, column);
    values.set(label, (values.get(label) ?? 0) + 1);
  }
  const labels: string[] = [];
  if (Array.isArray(column.options)) {
    for (const option of column.options) {
      if (!labels.includes(option)) labels.push(option);
    }
  }
  const extras = Array.from(values.entries())
    .filter(([label]) => !labels.includes(label))
    .sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0]))
    .map(([label]) => label);
  labels.push(...extras);
  if (!labels.includes("未填写") && values.has("未填写")) labels.push("未填写");
  return labels.map((label) => ({ key: groupKey(label, column), label }));
}

export function buildKanbanModel(
  payload: SheetPayload,
  rows: SheetRow[],
  view?: SheetView
): KanbanModel {
  const columns = payload.schema?.columns ?? [];
  const groupColumn = resolveGroupColumn(columns, view);
  const titleColumn = resolveTitleColumn(columns, view, [groupColumn]);
  const measureColumn = resolveMeasureColumn(columns, view);
  const fields = resolveFieldColumns(columns, [groupColumn, titleColumn], view?.card_fields);
  const allLabels = laneLabels(rows, groupColumn);
  const labels = allLabels.slice(0, MAX_LANES);
  const lanes: KanbanLane[] = labels.map(({ key, label }) => {
    const laneRows = rows.filter(
      (row) => groupKey(groupValue(row, groupColumn), groupColumn) === key
    );
    const cards = laneRows.slice(0, MAX_KANBAN_CARDS_PER_LANE).map((row) => ({
      rowId: row.row_id,
      title: cardTitle(row, titleColumn),
      fields: fieldValues(row, fields, payload.relation_targets),
      highlight: descriptionForRow(row, columns, view),
      tone: normalizeTone(groupValue(row, groupColumn)),
      groupValue: groupValue(row, groupColumn),
    }));
    return {
      key,
      label,
      count: laneRows.length,
      total: measureColumn
        ? formatSum(sumForRows(laneRows, measureColumn), measureColumn)
        : "",
      cards,
      tone: laneTone(label, groupColumn),
      truncated: laneRows.length > cards.length,
    };
  });
  const shownRows = lanes.reduce((total, lane) => total + lane.cards.length, 0);
  return {
    groupColumn,
    titleColumn,
    measureColumn,
    lanes,
    totalRows: rows.length,
    shownRows,
    truncated:
      rows.length > MAX_ALT_ROWS ||
      allLabels.length > MAX_LANES ||
      lanes.some((lane) => lane.truncated),
  };
}

function resolveDateColumns(
  columns: SheetColumn[],
  view?: SheetView
): { start?: SheetColumn; end?: SheetColumn } {
  const configuredStart = resolveColumn(columns, view?.start_column);
  const configuredEnd = resolveColumn(columns, view?.end_column);
  const dates = columns.filter((column) => column.type === "date");
  const startHints = ["开始", "起始", "start", "begin"];
  const endHints = ["结束", "截止", "到期", "完成", "end", "due", "finish"];
  const start =
    configuredStart ??
    dates.find((column) =>
      startHints.some((hint) => column.name.toLowerCase().includes(hint.toLowerCase()))
    ) ??
    dates[0];
  const end =
    configuredEnd ??
    dates.find(
      (column) =>
        column.column_id !== start?.column_id &&
        endHints.some((hint) => column.name.toLowerCase().includes(hint.toLowerCase()))
    ) ??
    dates.find((column) => column.column_id !== start?.column_id) ??
    start;
  return { start, end };
}

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, value));
}

export function buildGanttModel(
  payload: SheetPayload,
  rows: SheetRow[],
  view?: SheetView
): GanttModel {
  const columns = payload.schema?.columns ?? [];
  const { start, end } = resolveDateColumns(columns, view);
  const visibleRows = rows.slice(0, MAX_ALT_ROWS);
  if (!start) {
    return {
      groups: [],
      months: [],
      startColumn: undefined,
      endColumn: undefined,
      rangeLabel: "",
      todayPct: null,
      totalRows: rows.length,
      shownRows: 0,
      truncated: false,
      emptyReason: "这张表还没有日期列，无法生成甘特时间线。",
    };
  }
  const dated: Array<{
    row: SheetRow;
    startMs: number;
    endMs: number;
  }> = [];
  for (const row of visibleRows) {
    const startMs = dateMs(row[start.column_id]);
    const endRaw = end ? dateMs(row[end.column_id]) : startMs;
    const endMs = endRaw ?? startMs;
    if (startMs === null || endMs === null) continue;
    dated.push({
      row,
      startMs: Math.min(startMs, endMs),
      endMs: Math.max(startMs, endMs),
    });
  }
  if (dated.length === 0) {
    return {
      groups: [],
      months: [],
      startColumn: start,
      endColumn: end,
      rangeLabel: "",
      todayPct: null,
      totalRows: rows.length,
      shownRows: 0,
      truncated: false,
      emptyReason: "日期列里还没有可识别的时间值。",
    };
  }
  dated.sort(
    (left, right) => left.startMs - right.startMs || left.endMs - right.endMs
  );
  const minStart = Math.min(...dated.map((item) => item.startMs));
  const maxEnd = Math.max(...dated.map((item) => item.endMs));
  const rangeStart = startOfMonth(minStart);
  let rangeEnd = nextMonth(maxEnd);
  const monthCount =
    (new Date(rangeEnd).getUTCFullYear() - new Date(rangeStart).getUTCFullYear()) * 12 +
    new Date(rangeEnd).getUTCMonth() -
    new Date(rangeStart).getUTCMonth();
  const truncated = rows.length > visibleRows.length || monthCount > MAX_GANTT_MONTHS;
  if (monthCount > MAX_GANTT_MONTHS) {
    const startDate = new Date(rangeStart);
    rangeEnd = Date.UTC(
      startDate.getUTCFullYear(),
      startDate.getUTCMonth() + MAX_GANTT_MONTHS,
      1
    );
  }
  const months: GanttMonth[] = [];
  for (let cursor = rangeStart; cursor < rangeEnd; cursor = nextMonth(cursor)) {
    months.push({
      key: monthLabel(cursor),
      label: monthLabel(cursor),
      startMs: cursor,
      endMs: nextMonth(cursor),
    });
  }
  const rangeMs = Math.max(1, rangeEnd - rangeStart);
  const groupColumn = resolveGroupColumn(columns, view);
  const titleColumn = resolveTitleColumn(columns, view, [groupColumn]);
  const groups: GanttGroup[] = [];
  for (const item of dated) {
    const label = groupValue(item.row, groupColumn);
    let group = groups.find((entry) => entry.label === label);
    if (!group) {
      group = { key: groupKey(label, groupColumn), label, tone: laneTone(label, groupColumn), rows: [] };
      groups.push(group);
    }
    const leftPct = clampPercent(((item.startMs - rangeStart) / rangeMs) * 100);
    const rightPct = clampPercent(((item.endMs + 86_400_000 - rangeStart) / rangeMs) * 100);
    const widthPct = Math.max(0.8, rightPct - leftPct);
    const isMilestone = item.startMs === item.endMs || start.column_id === end?.column_id;
    const durationDays = Math.max(
      1,
      Math.round((item.endMs - item.startMs) / 86_400_000) + 1
    );
    group.rows.push({
      rowId: item.row.row_id,
      title: cardTitle(item.row, titleColumn),
      detail: isMilestone
        ? `${formatDate(item.startMs)} · 里程碑`
        : `${formatDate(item.startMs)} → ${formatDate(item.endMs)} · ${durationDays} 天`,
      startMs: item.startMs,
      endMs: item.endMs,
      startLabel: formatDate(item.startMs),
      endLabel: formatDate(item.endMs),
      leftPct,
      widthPct: Math.min(widthPct, 100 - leftPct),
      isMilestone,
      tone: normalizeTone(label),
    });
  }
  const today = Date.now();
  const todayPct =
    today >= rangeStart && today <= rangeEnd
      ? clampPercent(((today - rangeStart) / rangeMs) * 100)
      : null;
  return {
    groups,
    months,
    titleColumn,
    startColumn: start,
    endColumn: end,
    rangeLabel: `${formatDate(rangeStart)} ~ ${formatDate(rangeEnd - 86_400_000)}`,
    todayPct,
    totalRows: rows.length,
    shownRows: dated.length,
    truncated,
    emptyReason: "",
  };
}

function dateSpanLabel(rows: SheetRow[], columns: SheetColumn[]): string {
  const values: number[] = [];
  for (const column of columns) {
    for (const row of rows) {
      const value = dateMs(row[column.column_id]);
      if (value !== null) values.push(value);
    }
  }
  if (values.length === 0) return "";
  return `${formatDate(Math.min(...values))} ~ ${formatDate(Math.max(...values))}`;
}

function numericColumns(rows: SheetRow[], columns: SheetColumn[]): SheetColumn[] {
  return columns.filter((column) => {
    if (!["number", "currency", "formula", "rollup"].includes(column.type)) return false;
    return rows.some((row) => numericValue(row[column.column_id]) !== null);
  });
}

export function buildDashboardModel(
  payload: SheetPayload,
  rows: SheetRow[],
  view?: SheetView
): DashboardModel {
  const columns = payload.schema?.columns ?? [];
  const numeric = numericColumns(rows, columns);
  const groupColumn = resolveGroupColumn(columns, view);
  const titleColumn = resolveTitleColumn(columns, view, [groupColumn]);
  const measureColumn = resolveMeasureColumn(columns, view);
  const kpis: DashboardKpi[] = [
    {
      label: "记录总数",
      value: rows.length.toLocaleString("zh-CN"),
      hint: `${columns.length} 列 · ${payload.views?.length ?? 0} 个视图`,
      tag: "当前范围",
      tone: "neutral",
    },
  ];
  for (const column of numeric) {
    if (kpis.length >= 4) break;
    const values = rows
      .map((row) => numericValue(row[column.column_id]))
      .filter((value): value is number => value !== null);
    if (values.length === 0) continue;
    const useSum = column.type === "currency";
    const rawValue = useSum
      ? values.reduce((total, item) => total + item, 0)
      : values.reduce((total, item) => total + item, 0) / values.length;
    const value = useSum ? normalizeMeasureTotal(rawValue, column) : rawValue;
    kpis.push({
      label: `${column.name} ${useSum ? "合计" : "平均"}`,
      value: formatSum(value, column),
      hint: `${values.length} 条有值`,
      tag: useSum ? "合计" : "均值",
      tone: "neutral",
    });
  }
  if (kpis.length < 4 && groupColumn) {
    const labels = new Set(rows.map((row) => groupValue(row, groupColumn)));
    kpis.push({
      label: `${groupColumn.name} 分组`,
      value: `${labels.size}`,
      hint: `按「${groupColumn.name}」统计`,
      tag: "分组",
      tone: "neutral",
    });
  }
  if (kpis.length < 4) {
    const dates = columns.filter((column) => column.type === "date");
    const span = dateSpanLabel(rows, dates);
    if (span) {
      kpis.push({
        label: "日期范围",
        value: span,
        hint: `${dates.length} 个日期字段`,
        tag: "时间",
        tone: "neutral",
      });
    }
  }
  interface RawGroupStat {
    key: string;
    label: string;
    count: number;
    measureTotal: number;
    tone: ViewTone;
    isOther?: boolean;
    hiddenGroupCount?: number;
  }

  let allStats: RawGroupStat[] = [];
  if (rows.length > 0) {
    const groupCounts = new Map<string, number>();
    const groupMeasures = new Map<string, number>();
    for (const row of rows) {
      const label = groupValue(row, groupColumn);
      const key = groupKey(label, groupColumn);
      groupCounts.set(key, (groupCounts.get(key) ?? 0) + 1);
      if (measureColumn) {
        const num = numericValue(row[measureColumn.column_id]);
        if (num !== null) {
          groupMeasures.set(key, (groupMeasures.get(key) ?? 0) + num);
        }
      }
    }
    const allLanes = laneLabels(rows, groupColumn);
    allStats = allLanes.map((lane) => {
      const count = groupCounts.get(lane.key) ?? 0;
      const measureTotal = measureColumn
        ? normalizeMeasureTotal(groupMeasures.get(lane.key) ?? 0, measureColumn)
        : count;
      return {
        key: lane.key,
        label: lane.label,
        count,
        measureTotal,
        tone: laneTone(lane.label, groupColumn),
      };
    });
  }

  const totalMeasure = normalizeMeasureTotal(
    allStats.reduce((sum, item) => sum + item.measureTotal, 0),
    measureColumn
  );
  const hasValidShare = rows.length > 0 && totalMeasure > 0;

  const toDashboardBar = (item: RawGroupStat, maxMeasure: number): DashboardBar => {
    const sharePct = hasValidShare ? Math.round((item.measureTotal / totalMeasure) * 100) : 0;
    const shareLabel = hasValidShare ? `${sharePct}%` : "—";
    const percent =
      maxMeasure > 0 && item.measureTotal > 0
        ? clampPercent((item.measureTotal / maxMeasure) * 100)
        : 0;
    return {
      key: item.key,
      label: item.label,
      count: item.count,
      value: measureColumn
        ? formatSum(item.measureTotal, measureColumn)
        : `${item.count} 条`,
      percent,
      sharePct,
      shareLabel,
      tone: item.tone,
      ...(item.isOther ? { isOther: true, hiddenGroupCount: item.hiddenGroupCount } : {}),
    };
  };

  const allMaxMeasure = Math.max(0, ...allStats.map((item) => item.measureTotal));
  const allDistribution = allStats.map((item) => toDashboardBar(item, allMaxMeasure));

  let visibleStats: RawGroupStat[];
  if (allStats.length > MAX_LANES) {
    const keepCount = Math.max(1, MAX_LANES - 1);
    const head = allStats.slice(0, keepCount);
    const tail = allStats.slice(keepCount);
    const otherCount = tail.reduce((sum, item) => sum + item.count, 0);
    const otherMeasure = normalizeMeasureTotal(
      tail.reduce((sum, item) => sum + item.measureTotal, 0),
      measureColumn
    );
    visibleStats = [
      ...head,
      {
        key: "__other__",
        label: `其他（${tail.length} 组）`,
        count: otherCount,
        measureTotal: otherMeasure,
        tone: "neutral",
        isOther: true,
        hiddenGroupCount: tail.length,
      },
    ];
  } else {
    visibleStats = allStats;
  }
  const visibleMaxMeasure = Math.max(0, ...visibleStats.map((item) => item.measureTotal));
  const distribution = visibleStats.map((item) => toDashboardBar(item, visibleMaxMeasure));

  const denominatorLabel =
    rows.length === 0
      ? "当前视图没有匹配的记录"
      : measureColumn
      ? hasValidShare
        ? `按「${measureColumn.name}」统计 · 分母为全部 ${rows.length.toLocaleString("zh-CN")} 条筛选记录合计 ${formatSum(totalMeasure, measureColumn)}`
        : `按「${measureColumn.name}」统计 · 当前合计为 ${formatSum(totalMeasure, measureColumn)}，暂不计算占比`
      : `按记录数统计 · 分母为全部 ${rows.length.toLocaleString("zh-CN")} 条筛选记录`;
  const topRows: DashboardTopRow[] = [];
  if (measureColumn) {
    const sorted = [...rows]
      .filter((row) => numericValue(row[measureColumn.column_id]) !== null)
      .sort(
        (left, right) =>
          (numericValue(right[measureColumn.column_id]) ?? 0) -
          (numericValue(left[measureColumn.column_id]) ?? 0)
      )
      .slice(0, 6);
    const max = Math.max(
      0,
      ...sorted.map((row) => numericValue(row[measureColumn.column_id]) ?? 0)
    );
    const secondary = numeric.find((column) => column.column_id !== measureColumn.column_id);
    for (const row of sorted) {
      const value = normalizeMeasureTotal(
        numericValue(row[measureColumn.column_id]) ?? 0,
        measureColumn
      );
      const shareText = hasValidShare
        ? `占比 ${((value / totalMeasure) * 100).toFixed(1)}%`
        : "";
      const extraText = secondary
        ? `${secondary.name} ${formatMetricValue(
            row[secondary.column_id],
            secondary,
            payload.relation_targets
          )}`
        : groupValue(row, groupColumn);
      topRows.push({
        rowId: row.row_id,
        title: cardTitle(row, titleColumn),
        value: formatMetricValue(
          row[measureColumn.column_id],
          measureColumn,
          payload.relation_targets
        ),
        secondary: [shareText, extraText].filter(Boolean).join(" · "),
        percent: max > 0 && value > 0 ? clampPercent((value / max) * 100) : 0,
        tone: normalizeTone(groupValue(row, groupColumn)),
      });
    }
  }
  return {
    kpis,
    distribution,
    allDistribution,
    topRows,
    groupColumn,
    measureColumn,
    totalRows: rows.length,
    totalGroupCount: allStats.length,
    totalMeasure,
    hasValidShare,
    denominatorLabel,
    emptyReason: rows.length === 0 ? "当前视图没有匹配的记录。" : "",
  };
}

function lineageCounts(
  row: SheetRow,
  columns: SheetColumn[],
  viewCount: number
): { upstream: number; downstream: number } {
  let upstream = 0;
  let downstream = viewCount;
  for (const column of columns) {
    const value = row[column.column_id];
    if (value === null || value === undefined || value === "") continue;
    if (column.type === "wikilink") {
      upstream += 1;
      downstream += 1;
    } else if (["relation", "url", "formula", "ai"].includes(column.type)) {
      upstream += 1;
    }
  }
  return { upstream, downstream };
}

export function buildGalleryModel(
  payload: SheetPayload,
  rows: SheetRow[],
  view?: SheetView
): GalleryModel {
  const columns = payload.schema?.columns ?? [];
  const groupColumn = resolveGroupColumn(columns, view);
  const titleColumn = resolveTitleColumn(columns, view, [groupColumn]);
  const fields = resolveFieldColumns(columns, [groupColumn, titleColumn], view?.card_fields);
  const visibleRows = rows.slice(0, MAX_GALLERY_CARDS);
  const viewCount = payload.views?.length ?? 0;
  const cards = visibleRows.map((row) => {
    const counts = lineageCounts(row, columns, viewCount);
    return {
      rowId: row.row_id,
      title: cardTitle(row, titleColumn),
      groupValue: groupValue(row, groupColumn),
      tone: normalizeTone(groupValue(row, groupColumn)),
      fields: fieldValues(row, fields, payload.relation_targets),
      upstreamCount: counts.upstream,
      downstreamCount: counts.downstream,
    };
  });
  return {
    cards,
    groupColumn,
    titleColumn,
    totalRows: rows.length,
    shownRows: cards.length,
    truncated: rows.length > visibleRows.length,
  };
}

function stripWikilink(value: string): string {
  const text = value.trim();
  if (text.startsWith("[[") && text.endsWith("]]")) return text.slice(2, -2);
  return text;
}

export function buildLineageModel(
  payload: SheetPayload,
  row: SheetRow,
  view?: SheetView
): LineageModel | null {
  if (!row) return null;
  const columns = payload.schema?.columns ?? [];
  const groupColumn = resolveGroupColumn(columns, view);
  const titleColumn = resolveTitleColumn(columns, view, [groupColumn]);
  const upstream: LineageItem[] = [];
  const downstream: LineageItem[] = [];
  for (const column of columns) {
    const value = row[column.column_id];
    if (value === null || value === undefined || value === "") continue;
    if (column.type === "wikilink") {
      const target = stripWikilink(rawCellText(value));
      if (target) {
        upstream.push({
          label: target,
          detail: `来自「${column.name}」的双链`,
          kind: "doc",
          tone: "neutral",
        });
        downstream.push({
          label: target,
          detail: "双链引用 / 文档嵌入",
          kind: "doc",
          tone: "neutral",
        });
      }
    } else if (column.type === "relation") {
      const targets = payload.relation_targets?.[column.column_id] ?? [];
      const ids = Array.isArray(value)
        ? value.map((item) => rawCellText(item)).filter(Boolean)
        : rawCellText(value)
            .split(/[、,，]/)
            .map((item) => item.trim())
            .filter(Boolean);
      const displayLabel = ids
        .map((rowId) => targets.find((target) => target.row_id === rowId)?.display || rowId)
        .join("、");
      upstream.push({
        label: displayLabel || rawCellText(value),
        detail: `跨表关联 · ${column.name}`,
        kind: "relation",
        tone: "neutral",
      });
    } else if (column.type === "formula") {
      upstream.push({
        label: column.name,
        detail: column.formula ? `公式：${column.formula}` : "公式字段计算",
        kind: "formula",
        tone: "neutral",
      });
    } else if (column.type === "ai") {
      upstream.push({
        label: column.name,
        detail: rawCellText(value),
        kind: "ai",
        tone: "neutral",
      });
    } else if (column.type === "url") {
      upstream.push({
        label: column.name,
        detail: rawCellText(value),
        kind: "doc",
        tone: "neutral",
      });
    }
  }
  for (const viewItem of payload.views ?? []) {
    downstream.push({
      label: viewItem.name,
      detail: `${viewItem.type || "table"} 视图`,
      kind: "view",
      tone: "neutral",
    });
  }
  const currentFields = [
    titleColumn,
    groupColumn,
    ...resolveFieldColumns(columns, [titleColumn, groupColumn], view?.card_fields).slice(0, 3),
  ].filter(
    (column, index, list) =>
      list.findIndex((item) => item.column_id === column.column_id) === index
  );
  return {
    rowId: row.row_id,
    title: cardTitle(row, titleColumn),
    groupLabel: groupValue(row, groupColumn),
    tone: normalizeTone(groupValue(row, groupColumn)),
    fields: fieldValues(row, currentFields, payload.relation_targets),
    upstream,
    downstream,
    jumps: upstream.length + downstream.length,
  };
}
