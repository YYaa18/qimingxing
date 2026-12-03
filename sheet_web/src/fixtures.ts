import type { SheetColumn, SheetColumnType, SheetPayload, SheetRow, SheetView } from "./types";

const STATUSES = ["未开始", "进行中", "待确认", "已完成", "已阻塞"];
const OWNERS = ["林舟", "陈默", "苏禾", "周野", "顾言", "叶青"];
const TAGS = ["重点", "常规", "跟进", "复盘", "客户"];
const PRIORITIES = ["P0", "P1", "P2"];
const CHANNELS = ["直销", "渠道", "自助", "合作"];
const REGIONS = ["华东", "华南", "华北", "西南", "海外"];
const PROJECT_PREFIXES = ["星河", "远山", "潮汐", "灯塔", "青石", "云帆", "松间", "长街"];

const BASE_COLUMNS: SheetColumn[] = [
  { column_id: "name", name: "项目名称", type: "text", width: 220 },
  { column_id: "status", name: "状态", type: "select", width: 120, options: STATUSES },
  { column_id: "owner", name: "负责人", type: "select", width: 110, options: OWNERS },
  { column_id: "amount", name: "金额", type: "currency", width: 132 },
  { column_id: "progress", name: "进度", type: "number", width: 96 },
  { column_id: "due_date", name: "截止日期", type: "date", width: 124 },
  { column_id: "done", name: "已完成", type: "checkbox", width: 88 },
  { column_id: "link", name: "关联文档", type: "wikilink", width: 220 },
];

const EXTRA_TEMPLATES: Array<{
  name: string;
  type: SheetColumnType;
  options?: string[];
  width?: number;
}> = [
  { name: "客户", type: "text", width: 150 },
  { name: "备注", type: "long_text", width: 280 },
  { name: "优先级", type: "select", options: PRIORITIES, width: 100 },
  { name: "开始日期", type: "date", width: 124 },
  { name: "预算工时", type: "number", width: 110 },
  { name: "成本", type: "currency", width: 132 },
  { name: "已归档", type: "checkbox", width: 88 },
  { name: "官网", type: "url", width: 200 },
  { name: "关联表", type: "relation", width: 170 },
  { name: "AI 摘要", type: "ai", width: 220 },
  { name: "税额", type: "formula", width: 120 },
  { name: "标签", type: "multi_select", options: TAGS, width: 160 },
  { name: "渠道", type: "select", options: CHANNELS, width: 110 },
  { name: "区域", type: "select", options: REGIONS, width: 110 },
  { name: "客单价", type: "currency", width: 132 },
  { name: "续约概率", type: "number", width: 110 },
  { name: "下次跟进", type: "date", width: 124 },
  { name: "重点客户", type: "checkbox", width: 88 },
  { name: "来源链接", type: "url", width: 200 },
  { name: "关联主题", type: "wikilink", width: 220 },
  { name: "阶段说明", type: "long_text", width: 280 },
  { name: "负责人备注", type: "text", width: 180 },
];

const DEFAULT_WIDTHS: Record<string, number> = {
  text: 160,
  long_text: 280,
  select: 120,
  multi_select: 160,
  date: 124,
  number: 100,
  currency: 132,
  checkbox: 88,
  url: 200,
  wikilink: 220,
  ai: 220,
  formula: 120,
  relation: 170,
};

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function isoDate(seed: number): string {
  return `2026-${pad((seed % 12) + 1)}-${pad((seed % 28) + 1)}`;
}

function optionAt(options: string[] | undefined, seed: number, fallback = ""): string {
  if (!options || options.length === 0) return fallback;
  return options[seed % options.length];
}

function buildColumns(columnCount: number): SheetColumn[] {
  const safeCount = clamp(Math.floor(columnCount), 1, 60);
  if (safeCount <= BASE_COLUMNS.length) {
    return BASE_COLUMNS.slice(0, safeCount).map((column) => ({ ...column }));
  }
  const columns = BASE_COLUMNS.map((column) => ({ ...column }));
  const extraCount = safeCount - columns.length;
  for (let index = 0; index < extraCount; index += 1) {
    const template = EXTRA_TEMPLATES[index % EXTRA_TEMPLATES.length];
    columns.push({
      column_id: `c${index + 1}`,
      name: template.name,
      type: template.type,
      options: template.options ? [...template.options] : undefined,
      width: template.width,
    });
  }
  return columns;
}

function buildCellValue(column: SheetColumn, rowIndex: number, columnIndex: number): unknown {
  const seed = rowIndex + 1;
  switch (column.column_id) {
    case "name":
      return `项目 ${String(seed).padStart(3, "0")} · ${
        PROJECT_PREFIXES[seed % PROJECT_PREFIXES.length]
      }`;
    case "status":
      return optionAt(STATUSES, seed);
    case "owner":
      return optionAt(OWNERS, seed * 3);
    case "amount":
      return (((seed * 137) % 90000) + 1000).toFixed(2);
    case "progress":
      return (seed * 7) % 101;
    case "due_date":
      return isoDate(seed);
    case "done":
      return seed % 4 === 0;
    case "link":
      return `[[topics/project-${(seed % 50) + 1}.md]]`;
    default:
      break;
  }

  switch (column.type) {
    case "select":
      return optionAt(column.options, seed + columnIndex, `选项 ${(seed % 3) + 1}`);
    case "multi_select":
      return [
        optionAt(column.options, seed, TAGS[0]),
        optionAt(column.options, seed + 2, TAGS[1]),
      ];
    case "date":
      return isoDate(seed + columnIndex);
    case "number":
      return (seed * (columnIndex + 3)) % 1000;
    case "currency":
      return (((seed * (columnIndex + 11)) % 50000) + 500).toFixed(2);
    case "checkbox":
      return (seed + columnIndex) % 3 === 0;
    case "url":
      return `https://example.com/projects/${(seed % 200) + 1}`;
    case "wikilink":
      return `[[topics/topic-${(seed % 80) + 1}.md]]`;
    case "relation":
      return `客户档案 · ${(seed % 40) + 1}`;
    case "ai":
      return `建议：${["优先跟进", "维持节奏", "补充资料", "等待反馈"][seed % 4]}`;
    case "formula":
      return (((seed * 13) % 5000) / 100).toFixed(2);
    case "long_text":
      return `第 ${seed} 行：${
        [
          "本周已完成需求确认，等待排期。",
          "客户反馈良好，准备下一轮演示。",
          "预算审批中，预计下周更新。",
          "需要补充竞品对比材料。",
        ][seed % 4]
      }`;
    default:
      break;
  }

  if (column.name === "客户") {
    return `客户 ${String.fromCharCode(65 + (seed % 26))}${(seed % 99) + 1}`;
  }
  if (column.name === "渠道") return optionAt(CHANNELS, seed);
  if (column.name === "区域") return optionAt(REGIONS, seed);
  if (column.name === "负责人备注") return `跟进人 ${optionAt(OWNERS, seed)}`;
  if (column.name === "阶段说明") {
    return `阶段 ${(seed % 5) + 1}：${
      ["需求确认", "方案评审", "商务谈判", "交付实施", "回款跟进"][seed % 5]
    }`;
  }
  return `样本 ${seed}`;
}

function buildRow(rowIndex: number, columns: SheetColumn[]): SheetRow {
  const row: SheetRow = { row_id: `r${String(rowIndex + 1).padStart(6, "0")}` };
  columns.forEach((column, columnIndex) => {
    row[column.column_id] = buildCellValue(column, rowIndex, columnIndex);
  });
  return row;
}

function buildViews(): SheetView[] {
  return [
    { view_id: "all", name: "全部", type: "table" },
    {
      view_id: "active",
      name: "进行中",
      type: "table",
      filters: [{ column: "status", op: "eq", value: "进行中" }],
    },
    {
      view_id: "done",
      name: "已完成",
      type: "table",
      filters: [{ column: "done", op: "eq", value: true }],
    },
    { view_id: "board", name: "看板", type: "kanban" },
    { view_id: "gantt", name: "甘特", type: "gantt" },
  ];
}

export function buildFixture(
  rowCount = 1000,
  columnCount = 30,
  title = "项目跟踪 · Demo"
): SheetPayload {
  const rows = clamp(Math.floor(rowCount), 0, 100000);
  const columns = buildColumns(columnCount);
  return {
    sheet_path: "projects.qtable.json",
    title,
    revision: `demo${String(rows).padStart(8, "0")}`,
    schema: { columns },
    views: buildViews(),
    rows: Array.from({ length: rows }, (_, index) => buildRow(index, columns)),
    active_view: "all",
    theme: "light",
    read_only: false,
  };
}

export { buildColumns, DEFAULT_WIDTHS };
