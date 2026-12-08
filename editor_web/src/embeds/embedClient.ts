export interface SheetIndexItem {
  kind?: "record" | "workbook";
  path?: string;
  sheet_path?: string;
  title: string;
  revision: string;
  row_count?: number;
  column_count?: number;
  sheet_count?: number;
}

export interface RecordEmbedData {
  kind: "record";
  path: string;
  title: string;
  revision: string;
  view_id: string;
  view_name: string;
  views: Array<{ view_id: string; name: string }>;
  columns: Array<{ column_id: string; name: string; type?: string }>;
  rows: Array<Record<string, unknown>>;
  total_rows: number;
  truncated?: boolean;
}

export interface WorkbookEmbedData {
  kind: "workbook";
  path: string;
  title: string;
  revision: string;
  sheet_id: string;
  sheet_name: string;
  sheets: Array<{ sheet_id: string; name: string }>;
  range: string;
  merges: Array<{ range: string; r1: number; c1: number; r2: number; c2: number }>;
  rows: Array<{ row: number; cells: Record<string, { v?: unknown; f?: string; fmt?: string; s?: string }> }>;
  styles: Record<string, Record<string, unknown>>;
}

export type SheetEmbedData = RecordEmbedData | WorkbookEmbedData;

export function sheetIndexPath(item: SheetIndexItem): string {
  return String(item.sheet_path || item.path || "").trim();
}

export interface MetricResult {
  ok: boolean;
  kind: "record" | "workbook";
  path: string;
  title: string;
  display: string;
  raw_value: unknown;
  label: string;
  view?: string;
  sheet?: string;
  cell?: string;
}

export function deriveApiOrigin(assetBaseUrl: string): string {
  const clean = (assetBaseUrl || "").trim().replace(/\/+$/, "");
  if (!clean) return "";
  try {
    const u = new URL(clean);
    return u.origin;
  } catch {
    return clean.replace(/\/api\/wiki\/asset$/, "");
  }
}

async function requestJSON(
  url: string,
  init?: RequestInit,
): Promise<{ ok: boolean; status: number; data: unknown }> {
  if (window.QMXEditor?.requestAPI) {
    return window.QMXEditor.requestAPI({
      url,
      method: init?.method || "GET",
      body: typeof init?.body === "string" ? init.body : undefined,
    });
  }
  const res = await fetch(url, init);
  const data = await res.json().catch(() => null);
  return { ok: res.ok, status: res.status, data };
}

export async function fetchSheetIndexStrict(assetBaseUrl: string): Promise<SheetIndexItem[]> {
  const origin = deriveApiOrigin(assetBaseUrl);
  if (!origin) throw new Error("未连接到本地服务");
  const response = await requestJSON(`${origin}/api/sheet/index?limit=100`);
  if (!response.ok || !response.data || typeof response.data !== "object") {
    throw new Error(`加载工作区表格失败 (${response.status || "网络错误"})`);
  }
  const data = response.data as { items?: SheetIndexItem[] };
  return Array.isArray(data.items) ? data.items : [];
}

export async function fetchSheetIndex(assetBaseUrl: string): Promise<SheetIndexItem[]> {
  try {
    return await fetchSheetIndexStrict(assetBaseUrl);
  } catch {
    return [];
  }
}

export async function fetchEmbedData(
  assetBaseUrl: string,
  params: { path: string; view?: string; sheet?: string; range?: string },
): Promise<SheetEmbedData> {
  const origin = deriveApiOrigin(assetBaseUrl);
  if (!origin) throw new Error("未连接到本地服务");
  const qs = new URLSearchParams({ path: params.path });
  if (params.view) qs.set("view", params.view);
  if (params.sheet) qs.set("sheet", params.sheet);
  if (params.range) qs.set("range", params.range);
  const response = await requestJSON(`${origin}/api/sheet/embed?${qs.toString()}`);
  if (!response.ok) {
    throw new Error(`加载表格失败 (${response.status})`);
  }
  return response.data as SheetEmbedData;
}

export async function fetchMetricData(
  assetBaseUrl: string,
  params: { path: string; view?: string; agg?: string; col?: string; sheet?: string; cell?: string },
): Promise<MetricResult> {
  const origin = deriveApiOrigin(assetBaseUrl);
  if (!origin) throw new Error("未连接到本地服务");
  const qs = new URLSearchParams({ path: params.path });
  if (params.view) qs.set("view", params.view);
  if (params.agg) qs.set("agg", params.agg);
  if (params.col) qs.set("col", params.col);
  if (params.sheet) qs.set("sheet", params.sheet);
  if (params.cell) qs.set("cell", params.cell);
  const response = await requestJSON(`${origin}/api/sheet/metric?${qs.toString()}`);
  if (!response.ok) {
    throw new Error(`加载指标失败 (${response.status})`);
  }
  return response.data as MetricResult;
}

export async function saveEmbedCell(
  assetBaseUrl: string,
  payload: {
    path: string;
    base_revision: string;
    value: unknown;
    row_id?: string;
    column_id?: string;
    sheet?: string;
    cell_ref?: string;
  },
): Promise<{ ok: boolean; revision?: string; detail?: string }> {
  const origin = deriveApiOrigin(assetBaseUrl);
  if (!origin) return { ok: false, detail: "未连接到本地服务" };
  const response = await requestJSON(`${origin}/api/sheet/embed/cell`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = (response.data && typeof response.data === "object"
    ? response.data
    : {}) as Record<string, unknown>;
  if (!response.ok) {
    return { ok: false, detail: String(body.detail || `保存失败 (${response.status})`) };
  }
  return { ok: true, revision: String(body.revision || "") };
}
