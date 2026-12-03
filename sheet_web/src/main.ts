import "./styles.css";

import { buildFixture } from "./fixtures";
import { formatCellValue, rawCellText } from "./format";
import { VirtualSheetGrid } from "./grid";
import {
  proposalHighlights,
  proposalOpLines,
  type SheetProposal,
} from "./proposals";
import {
  scriptSignature,
  type SheetScriptInfo,
  type SheetScriptsPayload,
} from "./scripts";
import type {
  IncomingBridgeMessage,
  OutgoingBridgeMessage,
  SheetColumn,
  SheetPayload,
  SheetRow,
  SheetSelection,
  SheetView,
} from "./types";

declare global {
  interface Window {
    webkit?: {
      messageHandlers?: {
        qmxSheet?: {
          postMessage: (message: unknown) => void;
        };
      };
    };
    QMXSheet?: {
      receive: (message: IncomingBridgeMessage) => void;
    };
  }
}

type DrawerKind = "row" | "fields" | "ai" | "proposals" | "scripts";

function byId<T extends HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`Missing element #${id}`);
  return node as T;
}

const hostAvailable = Boolean(window.webkit?.messageHandlers?.qmxSheet);

const titleEl = byId<HTMLElement>("sheet-title");
const metaEl = byId<HTMLElement>("sheet-meta");
const viewTabsEl = byId<HTMLElement>("view-tabs");
const searchEl = byId<HTMLInputElement>("grid-search");
const fieldsButton = byId<HTMLButtonElement>("fields-button");
const proposalsButton = byId<HTMLButtonElement>("proposals-button");
const scriptsButton = byId<HTMLButtonElement>("scripts-button");
const aiButton = byId<HTMLButtonElement>("ai-button");
const addRowButton = byId<HTMLButtonElement>("add-row-button");
const largeTableNotice = byId<HTMLElement>("large-table-notice");
const loadingState = byId<HTMLElement>("loading-state");
const rowDetailEl = byId<HTMLElement>("row-detail");
const fieldPanelEl = byId<HTMLElement>("field-panel");
const aiPanelEl = byId<HTMLElement>("ai-panel");
const proposalPanelEl = byId<HTMLElement>("proposal-panel");
const scriptPanelEl = byId<HTMLElement>("script-panel");
const unsavedDot = byId<HTMLElement>("unsaved-dot");
const saveLabel = byId<HTMLElement>("save-label");
const revisionLabel = byId<HTMLElement>("revision-label");
const rowCountLabel = byId<HTMLElement>("row-count-label");
const toastEl = byId<HTMLElement>("toast");

let payload: SheetPayload | null = null;
let activeView = "all";
let dirty = false;
let readOnly = false;
let activeDrawer: DrawerKind | null = null;
let proposals: SheetProposal[] = [];
let proposalBusyId = "";
let scriptPayload: SheetScriptsPayload = { scripts: [], recipes: [] };
let scriptBusyKey = "";
const selectedScriptKeys = new Set<string>();
const scriptParameterValues: Record<string, Record<string, string>> = {};
let scriptLastResult = "";
let scriptCharts: string[] = [];
let batchQueue: Array<{
  key: string;
  kind: "script" | "recipe";
  script: SheetScriptInfo;
}> = [];
let batchRunning = false;
let batchSuccess = 0;
let batchFailed = 0;
let batchCurrentKey = "";
let batchNotes: string[] = [];
let contextTimer: number | undefined;
let searchTimer: number | undefined;
let toastTimer: number | undefined;
let bridgeWaitTimer: number | undefined;

const grid = new VirtualSheetGrid(byId<HTMLElement>("grid-root"), {
  onSelectionChange: () => {
    updateAiContextLabel();
    scheduleContextChanged();
  },
  onOpenRow: (rowId) => openRowDetail(rowId),
});

function postToHost(message: OutgoingBridgeMessage): void {
  window.webkit?.messageHandlers?.qmxSheet?.postMessage(message);
}

function scheduleContextChanged(): void {
  if (!payload) return;
  if (contextTimer) window.clearTimeout(contextTimer);
  contextTimer = window.setTimeout(() => {
    if (!payload) return;
    postToHost({
      type: "sheet.context_changed",
      sheet_path: payload.sheet_path,
      sheet_title: payload.title,
      sheet_revision: payload.revision,
      active_view: activeView,
      dirty,
      sheet_schema: { columns: payload.schema.columns },
      sheet_selection: grid.getSelection(),
      sample_rows: grid.getSampleRows(8),
      bound_scripts: [],
    });
  }, 260);
}

function setTheme(theme: "light" | "dark"): void {
  document.documentElement.dataset.theme = theme;
}

function showLoading(label: string): void {
  loadingState.innerHTML = `<span class="loading-dot"></span><span>${escapeText(
    label
  )}</span>`;
  loadingState.classList.remove("hidden");
}

function hideLoading(): void {
  loadingState.classList.add("hidden");
}

function escapeText(value: string): string {
  return value.replace(/[&<>"']/g, (character) => {
    switch (character) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case '"':
        return "&quot;";
      case "'":
        return "&#39;";
      default:
        return character;
    }
  });
}

function currentViews(): SheetView[] {
  if (payload?.views && payload.views.length > 0) return payload.views;
  return [{ view_id: "all", name: "全部", type: "table" }];
}

function activeViewDefinition(): SheetView | undefined {
  return currentViews().find((view) => view.view_id === activeView);
}

function renderViewTabs(): void {
  const views = currentViews();
  viewTabsEl.innerHTML = views
    .map(
      (view) =>
        `<button class="view-tab${
          view.view_id === activeView ? " is-active" : ""
        }" type="button" data-view-id="${escapeText(view.view_id)}">${escapeText(
          view.name
        )}</button>`
    )
    .join("");
}

function applyView(viewId: string, silent = false): boolean {
  if (!payload) return false;
  const view = currentViews().find((item) => item.view_id === viewId);
  if (!view) return false;
  if (view.type && view.type !== "table") {
    if (!silent) toast(`${view.name} 视图将在后续阶段接入`);
    return false;
  }
  activeView = view.view_id;
  grid.setFilters(view.filters);
  renderViewTabs();
  updateStatus();
  if (!silent) scheduleContextChanged();
  return true;
}

function updateStatus(): void {
  if (!payload) return;
  unsavedDot.classList.toggle("hidden", !dirty);
  saveLabel.textContent = readOnly ? "只读" : dirty ? "未保存" : "已保存";
  revisionLabel.textContent = payload.revision
    ? `rev ${payload.revision.slice(0, 12)}`
    : "";
  rowCountLabel.textContent = `显示 ${grid.getRows().length} / ${payload.rows.length} 行`;
}

function setDirty(value: boolean): void {
  dirty = value;
  updateStatus();
}

function maybeShowLargeTableNotice(): void {
  if (!payload) return;
  const large = payload.rows.length > 50000;
  largeTableNotice.classList.toggle("hidden", !large);
  if (large) {
    largeTableNotice.textContent = `大表模式 · ${payload.rows.length.toLocaleString(
      "zh-CN"
    )} 行：仅渲染可视区域；建议使用筛选、视图或脚本。`;
  }
}

function loadPayload(next: SheetPayload): void {
  payload = next;
  activeView = next.active_view || next.views?.[0]?.view_id || "all";
  dirty = false;
  readOnly = Boolean(next.read_only);
  proposals = [];
  proposalBusyId = "";
  scriptPayload = { scripts: [], recipes: [] };
  scriptBusyKey = "";
  scriptLastResult = "";
  scriptCharts = [];
  selectedScriptKeys.clear();
  for (const key of Object.keys(scriptParameterValues)) {
    delete scriptParameterValues[key];
  }
  batchQueue = [];
  batchRunning = false;
  batchSuccess = 0;
  batchFailed = 0;
  batchCurrentKey = "";
  batchNotes = [];
  scriptsButton.textContent = "脚本配方";
  updateProposalsButton();
  if (activeDrawer === "proposals" || activeDrawer === "scripts") closeDrawers();
  setTheme(next.theme ?? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));

  titleEl.textContent = next.title || "智能表格";
  metaEl.textContent = `${next.rows.length.toLocaleString("zh-CN")} 行 · ${
    next.schema.columns.length
  } 列`;
  searchEl.value = "";
  grid.setData(next);
  const view = activeViewDefinition();
  if (view && (!view.type || view.type === "table")) {
    grid.setFilters(view.filters);
  } else {
    activeView = "all";
    grid.setFilters([]);
  }
  renderViewTabs();
  updateStatus();
  maybeShowLargeTableNotice();
  hideLoading();
  if (bridgeWaitTimer) window.clearTimeout(bridgeWaitTimer);
  scheduleContextChanged();
}

function openRowDetail(rowId: string): void {
  if (!payload) return;
  const row = payload.rows.find((item) => item.row_id === rowId);
  if (!row) return;
  const fields = payload.schema.columns
    .map((column) => {
      const value = formatDetailValue(row[column.column_id], column);
      const numeric =
        column.type === "number" || column.type === "currency" || column.type === "formula";
      return `<div class="detail-row">
        <div class="detail-label">${escapeText(column.name)}</div>
        <div class="detail-value${numeric ? " is-number" : ""}">${escapeText(
          value
        )}</div>
      </div>`;
    })
    .join("");
  rowDetailEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">行详情</span>
      <span class="sheet-drawer-subtitle">${escapeText(row.row_id)}</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="drawer-body">${fields || '<div class="ai-empty">没有可展示的字段。</div>'}</div>
  `;
  openDrawer("row");
}

function formatDetailValue(value: unknown, column: SheetColumn): string {
  if (column.type === "checkbox") return value ? "✓ 已勾选" : "未勾选";
  if (column.type === "multi_select") return rawCellText(value);
  if (column.type === "long_text") return rawCellText(value);
  return formatCellValue(value, column) || "—";
}

function buildFieldsPanel(): void {
  if (!payload) return;
  const items = payload.schema.columns
    .map(
      (column) => `<div class="field-item">
        <span class="field-name">${escapeText(column.name)}</span>
        <span class="field-type">${escapeText(String(column.type))}</span>
        <span class="field-id">${escapeText(column.column_id)}</span>
      </div>`
    )
    .join("");
  fieldPanelEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">字段</span>
      <span class="sheet-drawer-subtitle">${payload.schema.columns.length} 列</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="drawer-body">${items || '<div class="ai-empty">尚未声明字段。</div>'}</div>
  `;
}

function buildAiPanel(): void {
  aiPanelEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">协同 ⌘J</span>
      <span class="sheet-drawer-subtitle" id="ai-context-label">未选择</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="ai-messages" id="ai-messages">
      <div class="ai-empty">选中单元格或整行，描述你想做的修改。AI 会以 Inline Diff 呈现，确认后才落盘。</div>
    </div>
    <div class="ai-composer">
      <textarea id="ai-input" rows="1" placeholder="描述你想做的修改…"></textarea>
      <button class="ai-send" id="ai-send" type="button">发送</button>
    </div>
  `;
  const sendButton = aiPanelEl.querySelector<HTMLButtonElement>("#ai-send");
  const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
  if (sendButton) sendButton.addEventListener("click", sendAiPrompt);
  if (input) {
    input.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        sendAiPrompt();
      }
    });
  }
  updateAiContextLabel();
}

function aiMessagesEl(): HTMLElement | null {
  return aiPanelEl.querySelector<HTMLElement>("#ai-messages");
}

function appendAiMessage(text: string, role: "user" | "system"): void {
  const messages = aiMessagesEl();
  if (!messages) return;
  const empty = messages.querySelector(".ai-empty");
  if (empty) empty.remove();
  const item = document.createElement("div");
  item.className = `ai-message ${role}`;
  item.textContent = text;
  messages.appendChild(item);
  messages.scrollTop = messages.scrollHeight;
}

function updateAiContextLabel(): void {
  const label = aiPanelEl.querySelector<HTMLElement>("#ai-context-label");
  if (!label) return;
  const selection = grid.getSelection();
  if (selection.row_ids.length === 0) {
    label.textContent = "未选择";
    return;
  }
  const column = selection.column_ids[0] ?? "";
  label.textContent = `${selection.row_ids[0]}${column ? ` · ${column}` : ""}`;
}

function sendAiPrompt(): void {
  const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
  const prompt = input?.value.trim() ?? "";
  if (!prompt) {
    toast("先输入你想让 AI 做什么");
    return;
  }
  appendAiMessage(prompt, "user");
  appendAiMessage(
    "已记录请求。写回能力接入后，这里会展示可逐项接受或拒绝的 Inline Diff。",
    "system"
  );
  postToHost({
    type: "sheet.ask_ai",
    prompt,
    selection: grid.getSelection(),
    sample_rows: grid.getSampleRows(8),
  });
  if (input) {
    input.value = "";
    input.focus();
  }
}

function updateProposalsButton(): void {
  proposalsButton.textContent = proposals.length
    ? `AI 提案 · ${proposals.length}`
    : "AI 提案";
  proposalsButton.classList.toggle("has-proposals", proposals.length > 0);
}

function requestProposals(): void {
  if (!payload) return;
  if (!hostAvailable) {
    toast("需要桌面宿主连接才能查看 AI 提案");
    return;
  }
  postToHost({
    type: "sheet.refresh_proposals",
    sheet_path: payload.sheet_path,
  });
}

function renderProposals(): void {
  const header = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">AI 提案</span>
      <span class="sheet-drawer-subtitle">${proposals.length} 项待审阅</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>`;
  const body = proposals.length
    ? proposals
        .map((proposal) => {
          const busy = proposalBusyId === proposal.proposal_id;
          const ops = proposalOpLines(proposal)
            .map((line) => `<div class="proposal-op">${escapeText(line)}</div>`)
            .join("");
          const title = proposal.summary || "AI 修改提案";
          const base = proposal.base_revision
            ? ` · base ${escapeText(proposal.base_revision.slice(0, 12))}`
            : "";
          return `
            <div class="proposal-card">
              <div class="proposal-title">${escapeText(title)}</div>
              <div class="proposal-meta">${proposal.ops.length} 项操作${base}</div>
              <div class="proposal-ops">${ops || '<div class="proposal-op">空提案</div>'}</div>
              <div class="proposal-actions">
                <button class="proposal-button" type="button" data-proposal-reject="${escapeText(
                  proposal.proposal_id
                )}"${busy ? " disabled" : ""}>拒绝</button>
                <button class="proposal-button primary" type="button" data-proposal-apply="${escapeText(
                  proposal.proposal_id
                )}"${busy ? " disabled" : ""}>${busy ? "处理中…" : "接受"}</button>
              </div>
            </div>`;
        })
        .join("")
    : `<div class="ai-empty">没有待审阅的 AI 提案。修改提案会出现在这里。</div>
       <button class="proposal-refresh" type="button" data-refresh-proposals>刷新提案</button>`;
  proposalPanelEl.innerHTML = `${header}<div class="drawer-body proposal-body">${body}</div>`;
}

function toggleProposalsPanel(): void {
  if (!payload) return;
  if (activeDrawer === "proposals") {
    closeDrawers();
    return;
  }
  renderProposals();
  openDrawer("proposals");
  requestProposals();
}

function applyProposal(proposalId: string): void {
  if (!proposalId || proposalBusyId) return;
  proposalBusyId = proposalId;
  renderProposals();
  postToHost({ type: "sheet.apply_proposal", proposal_id: proposalId });
}

function rejectProposal(proposalId: string): void {
  if (!proposalId || proposalBusyId) return;
  proposalBusyId = proposalId;
  renderProposals();
  postToHost({ type: "sheet.reject_proposal", proposal_id: proposalId });
}

function updateScriptsButton(): void {
  const total = scriptPayload.scripts.length + scriptPayload.recipes.length;
  scriptsButton.textContent = total ? `脚本配方 · ${total}` : "脚本配方";
  scriptsButton.classList.toggle("has-proposals", total > 0);
}

function requestScripts(): void {
  if (!payload) return;
  if (!hostAvailable) {
    toast("需要桌面宿主连接才能查看脚本配方");
    return;
  }
  postToHost({ type: "sheet.refresh_scripts", sheet_path: payload.sheet_path });
}

function makeScriptKey(script: SheetScriptInfo, kind: "script" | "recipe"): string {
  return `${kind}:${kind === "recipe" ? script.recipe_slug : script.script_id}`;
}

function parameterInputValue(script: SheetScriptInfo, key: string, name: string): string {
  const override = scriptParameterValues[key]?.[name];
  if (override !== undefined) return override;
  const value = script.parameters[name];
  if (value === undefined || value === null) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function scriptParametersFor(script: SheetScriptInfo, key: string): Record<string, unknown> {
  const values = scriptParameterValues[key] ?? {};
  const result: Record<string, unknown> = {};
  for (const name of Object.keys(script.parameters ?? {})) {
    const defaultValue = script.parameters[name];
    if (values[name] === undefined) {
      result[name] = defaultValue;
      continue;
    }
    const raw = values[name];
    if (typeof defaultValue === "number") {
      const parsed = Number(raw);
      result[name] = Number.isFinite(parsed) ? parsed : raw;
    } else if (typeof defaultValue === "boolean") {
      result[name] = raw === "true" || raw === "1";
    } else if (defaultValue !== null && typeof defaultValue === "object") {
      try {
        result[name] = JSON.parse(raw);
      } catch {
        result[name] = raw;
      }
    } else {
      result[name] = raw;
    }
  }
  return result;
}

function scriptRow(script: SheetScriptInfo, kind: "script" | "recipe"): string {
  const key = makeScriptKey(script, kind);
  const scriptKey = kind === "recipe" ? script.recipe_slug : script.script_id;
  const busy = scriptBusyKey === key || batchCurrentKey === key;
  const selected = selectedScriptKeys.has(key);
  const paramNames = Object.keys(script.parameters ?? {});
  const params = paramNames.length
    ? `<details class="script-params-wrap">
         <summary>参数 (${paramNames.length})</summary>
         <div class="script-params">
           ${paramNames
             .map(
               (name) => `<label class="script-param">
                 <span>${escapeText(name)}</span>
                 <input type="text" data-param-script="${escapeText(key)}" data-param-name="${escapeText(
                   name
                 )}" value="${escapeText(parameterInputValue(script, key, name))}" />
               </label>`
             )
             .join("")}
         </div>
       </details>`
    : "";
  return `
    <div class="script-row${selected ? " is-selected" : ""}">
      <input class="script-select" type="checkbox" data-select-key="${escapeText(
        key
      )}"${selected ? " checked" : ""}${batchRunning ? " disabled" : ""} aria-label="选择脚本" />
      <div class="script-info">
        <div class="script-name">${escapeText(script.name || scriptKey)}</div>
        <div class="script-meta">${escapeText(scriptSignature(script))}</div>
        ${script.description ? `<div class="script-description">${escapeText(script.description)}</div>` : ""}
        ${params}
      </div>
      <div class="script-actions">
        ${
          kind === "script"
            ? `<button class="script-promote" type="button" data-promote-script="${escapeText(
                script.script_id
              )}"${busy ? " disabled" : ""}>升级为配方</button>`
            : ""
        }
        <button class="script-run" type="button" ${
          kind === "recipe"
            ? `data-run-recipe="${escapeText(script.recipe_slug)}"`
            : `data-run-script="${escapeText(script.script_id)}"`
        }${busy ? " disabled" : ""}>${busy ? "运行中…" : "运行"}</button>
      </div>
    </div>`;
}

function extractChartImages(metadata: Record<string, unknown>): string[] {
  const raw = metadata.charts;
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) =>
      item && typeof item === "object"
        ? (item as { data_url?: unknown }).data_url
        : null
    )
    .filter(
      (value): value is string =>
        typeof value === "string" && value.startsWith("data:image/")
    )
    .slice(0, 3);
}

function renderScripts(): void {
  const header = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">脚本配方</span>
      <span class="sheet-drawer-subtitle">${scriptPayload.scripts.length + scriptPayload.recipes.length} 个</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>`;
  const batchBar =
    selectedScriptKeys.size > 0 || batchRunning
      ? `<div class="script-batch-bar">
           <span>已选 ${selectedScriptKeys.size} 项${
             batchRunning
               ? ` · 运行中（成功 ${batchSuccess} / 失败 ${batchFailed}）`
               : ""
           }</span>
           <button class="script-batch-run" type="button" data-run-batch${
             batchRunning ? " disabled" : ""
           }>批量运行</button>
           <button class="script-batch-clear" type="button" data-clear-scripts${
             batchRunning ? " disabled" : ""
           }>清空</button>
         </div>`
      : "";
  const sections: string[] = [];
  if (scriptPayload.scripts.length > 0) {
    sections.push(`
      <div class="script-section">
        <div class="script-section-title">表内脚本</div>
        ${scriptPayload.scripts.map((item) => scriptRow(item, "script")).join("")}
      </div>`);
  }
  if (scriptPayload.recipes.length > 0) {
    sections.push(`
      <div class="script-section">
        <div class="script-section-title">复用配方</div>
        ${scriptPayload.recipes.map((item) => scriptRow(item, "recipe")).join("")}
      </div>`);
  }
  const charts = scriptCharts.length
    ? `<div class="script-charts">${scriptCharts
        .map(
          (src, index) =>
            `<img src="${escapeText(src)}" alt="脚本图表 ${index + 1}" loading="lazy" />`
        )
        .join("")}</div>`
    : "";
  const lastResult =
    scriptLastResult || charts
      ? `<div class="script-last-result">${
          scriptLastResult ? `<div>${escapeText(scriptLastResult)}</div>` : ""
        }${charts}</div>`
      : "";
  const body = sections.length
    ? `${batchBar}${lastResult}${sections.join("")}
       <button class="proposal-refresh" type="button" data-refresh-scripts>刷新脚本列表</button>
       <div class="script-hint">脚本在 Seatbelt 沙箱中运行，结果会进入 AI 提案队列。</div>`
    : `<div class="ai-empty">当前表还没有保存的脚本或匹配配方。</div>
       <button class="proposal-refresh" type="button" data-refresh-scripts>刷新脚本列表</button>`;
  scriptPanelEl.innerHTML = `${header}<div class="drawer-body script-body">${body}</div>`;
}

function toggleScriptsPanel(): void {
  if (!payload) return;
  if (activeDrawer === "scripts") {
    closeDrawers();
    return;
  }
  renderScripts();
  openDrawer("scripts");
  requestScripts();
}

function postRunScript(script: SheetScriptInfo, kind: "script" | "recipe"): void {
  if (!payload) return;
  const key = makeScriptKey(script, kind);
  const scriptKey = kind === "recipe" ? script.recipe_slug : script.script_id;
  postToHost({
    type: "sheet.run_script",
    sheet_path: payload.sheet_path,
    base_revision: payload.revision,
    ...(kind === "recipe"
      ? { recipe_slug: scriptKey }
      : { script_id: scriptKey }),
    timeout_sec: 60,
    parameters: scriptParametersFor(script, key),
  });
}

function runScript(scriptKey: string, kind: "script" | "recipe"): void {
  if (!payload || !scriptKey || scriptBusyKey || batchRunning) return;
  const script = (kind === "recipe" ? scriptPayload.recipes : scriptPayload.scripts).find(
    (item) => (kind === "recipe" ? item.recipe_slug : item.script_id) === scriptKey
  );
  if (!script) return;
  scriptBusyKey = makeScriptKey(script, kind);
  scriptLastResult = "";
  scriptCharts = [];
  renderScripts();
  postRunScript(script, kind);
}

function runSelectedScripts(): void {
  if (!payload || batchRunning) return;
  const items: Array<{
    key: string;
    kind: "script" | "recipe";
    script: SheetScriptInfo;
  }> = [];
  for (const script of scriptPayload.scripts) {
    const key = makeScriptKey(script, "script");
    if (selectedScriptKeys.has(key)) items.push({ key, kind: "script", script });
  }
  for (const script of scriptPayload.recipes) {
    const key = makeScriptKey(script, "recipe");
    if (selectedScriptKeys.has(key)) items.push({ key, kind: "recipe", script });
  }
  if (items.length === 0) {
    toast("先选择要运行的脚本或配方");
    return;
  }
  batchQueue = items;
  batchRunning = true;
  batchSuccess = 0;
  batchFailed = 0;
  batchCurrentKey = "";
  batchNotes = [];
  scriptLastResult = "";
  scriptCharts = [];
  selectedScriptKeys.clear();
  renderScripts();
  runNextBatchItem();
}

function runNextBatchItem(): void {
  if (!batchRunning) return;
  const item = batchQueue.shift();
  if (!item) {
    batchRunning = false;
    batchCurrentKey = "";
    scriptLastResult = [
      `批量完成：成功 ${batchSuccess} / 失败 ${batchFailed}`,
      ...batchNotes,
    ].join("\n");
    renderScripts();
    toast(scriptLastResult);
    requestProposals();
    return;
  }
  batchCurrentKey = item.key;
  renderScripts();
  postRunScript(item.script, item.kind);
}

function promoteScript(script: SheetScriptInfo): void {
  if (!payload || scriptBusyKey || batchRunning) return;
  scriptBusyKey = `promote:${script.script_id}`;
  renderScripts();
  postToHost({
    type: "sheet.promote_script",
    sheet_path: payload.sheet_path,
    script_id: script.script_id,
    recipe_slug: script.script_id,
    expected_columns: script.expected_columns,
  });
}

function openDrawer(kind: DrawerKind): void {
  activeDrawer = kind;
  const panels: Array<[DrawerKind, HTMLElement]> = [
    ["row", rowDetailEl],
    ["fields", fieldPanelEl],
    ["ai", aiPanelEl],
    ["proposals", proposalPanelEl],
    ["scripts", scriptPanelEl],
  ];
  panels.forEach(([name, element]) => {
    const active = name === kind;
    element.classList.toggle("hidden", false);
    element.classList.toggle("is-open", active);
    if (!active) element.setAttribute("aria-hidden", "true");
    else element.removeAttribute("aria-hidden");
  });
  if (kind === "ai") {
    const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
    window.setTimeout(() => input?.focus(), 40);
  }
}

function closeDrawers(): void {
  activeDrawer = null;
  [rowDetailEl, fieldPanelEl, aiPanelEl, proposalPanelEl, scriptPanelEl].forEach((element) => {
    element.classList.remove("is-open");
    element.setAttribute("aria-hidden", "true");
  });
}

function toggleFieldsDrawer(): void {
  if (!payload) return;
  if (activeDrawer === "fields") {
    closeDrawers();
    return;
  }
  buildFieldsPanel();
  openDrawer("fields");
}

function toggleAiPanel(): void {
  if (!payload) return;
  if (activeDrawer === "ai") {
    closeDrawers();
    return;
  }
  if (!aiPanelEl.querySelector("#ai-input")) buildAiPanel();
  openDrawer("ai");
}

function toast(message: string): void {
  toastEl.textContent = message;
  toastEl.classList.remove("hidden");
  window.requestAnimationFrame(() => toastEl.classList.add("is-visible"));
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    toastEl.classList.remove("is-visible");
    window.setTimeout(() => toastEl.classList.add("hidden"), 160);
  }, 2200);
}

function bindToolbar(): void {
  searchEl.addEventListener("input", () => {
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      grid.setSearch(searchEl.value);
      updateStatus();
      scheduleContextChanged();
    }, 160);
  });

  viewTabsEl.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>("[data-view-id]");
    if (!target) return;
    applyView(target.dataset.viewId ?? "");
  });

  fieldsButton.addEventListener("click", toggleFieldsDrawer);
  proposalsButton.addEventListener("click", toggleProposalsPanel);
  scriptsButton.addEventListener("click", toggleScriptsPanel);
  aiButton.addEventListener("click", toggleAiPanel);

  scriptPanelEl.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-run-script],[data-run-recipe],[data-refresh-scripts],[data-run-batch],[data-clear-scripts],[data-promote-script]"
    );
    if (!target) return;
    if (target.dataset.runScript) {
      runScript(target.dataset.runScript, "script");
    } else if (target.dataset.runRecipe) {
      runScript(target.dataset.runRecipe, "recipe");
    } else if (target.dataset.promoteScript) {
      const script = scriptPayload.scripts.find(
        (item) => item.script_id === target.dataset.promoteScript
      );
      if (script) promoteScript(script);
    } else if (target.hasAttribute("data-run-batch")) {
      runSelectedScripts();
    } else if (target.hasAttribute("data-clear-scripts")) {
      selectedScriptKeys.clear();
      renderScripts();
    } else if (target.hasAttribute("data-refresh-scripts")) {
      requestScripts();
    }
  });

  scriptPanelEl.addEventListener("change", (event) => {
    const input = (event.target as HTMLElement).closest<HTMLInputElement>(
      "[data-select-key]"
    );
    if (!input) return;
    const key = input.dataset.selectKey ?? "";
    if (!key) return;
    if (input.checked) selectedScriptKeys.add(key);
    else selectedScriptKeys.delete(key);
    renderScripts();
  });

  scriptPanelEl.addEventListener("input", (event) => {
    const input = (event.target as HTMLElement).closest<HTMLInputElement>(
      "[data-param-script]"
    );
    if (!input) return;
    const key = input.dataset.paramScript ?? "";
    const name = input.dataset.paramName ?? "";
    if (!key || !name) return;
    scriptParameterValues[key] = {
      ...(scriptParameterValues[key] ?? {}),
      [name]: input.value,
    };
  });

  proposalPanelEl.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-proposal-apply],[data-proposal-reject],[data-refresh-proposals]"
    );
    if (!target) return;
    if (target.dataset.proposalApply) {
      applyProposal(target.dataset.proposalApply);
    } else if (target.dataset.proposalReject) {
      rejectProposal(target.dataset.proposalReject);
    } else if (target.hasAttribute("data-refresh-proposals")) {
      requestProposals();
    }
  });

  addRowButton.addEventListener("click", () => {
    toast(
      readOnly
        ? "当前为只读视图。"
        : "当前界面暂不支持直接编辑；AI 提案审阅将在后续版本接入。"
    );
  });

  document.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    if (target.closest("[data-close-drawer]")) {
      closeDrawers();
    }
  });

  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "j") {
      event.preventDefault();
      toggleAiPanel();
      return;
    }
    if (event.key === "Escape" && activeDrawer) {
      event.preventDefault();
      closeDrawers();
    }
  });
}

function fixtureFromUrl(): SheetPayload {
  const params = new URLSearchParams(window.location.search);
  const parse = (key: string, fallback: number, min: number, max: number): number => {
    const raw = Number(params.get(key));
    if (!Number.isFinite(raw)) return fallback;
    return Math.max(min, Math.min(max, Math.floor(raw)));
  };
  const rows = parse("rows", 1000, 0, 100000);
  const columns = parse("cols", 30, 1, 60);
  const title = params.get("title") || "项目跟踪 · Demo";
  return buildFixture(rows, columns, title);
}

function handleHostMessage(message: IncomingBridgeMessage): void {
  switch (message.type) {
    case "sheet.load": {
      const { type: _type, ...rest } = message;
      loadPayload(rest as SheetPayload);
      break;
    }
    case "sheet.set_theme":
      setTheme(message.theme);
      break;
    case "sheet.mark_saved":
      if (payload) {
        payload.revision = message.revision;
        setDirty(false);
        updateStatus();
        scheduleContextChanged();
      }
      break;
    case "sheet.focus_row":
      grid.scrollToRow(message.row_id);
      openRowDetail(message.row_id);
      break;
    case "sheet.set_view":
      applyView(message.view_id);
      break;
    case "sheet.set_read_only":
      readOnly = message.read_only;
      updateStatus();
      break;
    case "sheet.proposals": {
      const previousCount = proposals.length;
      const incoming = Array.isArray(message.proposals) ? message.proposals : [];
      const currentRevision = payload?.revision ?? "";
      proposals = currentRevision
        ? incoming.filter(
            (proposal) =>
              !proposal.base_revision ||
              proposal.base_revision === currentRevision
          )
        : incoming;
      if (
        proposalBusyId &&
        !proposals.some((proposal) => proposal.proposal_id === proposalBusyId)
      ) {
        proposalBusyId = "";
      }
      grid.setProposalHighlights(proposalHighlights(proposals));
      updateProposalsButton();
      if (activeDrawer === "proposals") {
        renderProposals();
      } else if (previousCount === 0 && proposals.length > 0) {
        toast(`有 ${proposals.length} 项 AI 提案待审阅`);
      }
      break;
    }
    case "sheet.scripts": {
      scriptPayload = {
        scripts: Array.isArray(message.scripts) ? message.scripts : [],
        recipes: Array.isArray(message.recipes) ? message.recipes : [],
      };
      const available = new Set(
        [
          ...scriptPayload.scripts.map((item) => makeScriptKey(item, "script")),
          ...scriptPayload.recipes.map((item) => makeScriptKey(item, "recipe")),
        ]
      );
      for (const key of Array.from(selectedScriptKeys)) {
        if (!available.has(key)) selectedScriptKeys.delete(key);
      }
      updateScriptsButton();
      if (activeDrawer === "scripts") renderScripts();
      break;
    }
    case "sheet.script_result": {
      const metadata = message.metadata ?? {};
      const action = String(metadata.action ?? "");
      const summaryText = String(metadata.summary_text ?? "").trim();
      const chartCount = Number(metadata.chart_count ?? 0);
      const detail = summaryText
        ? ` · ${summaryText}`
        : chartCount > 0
          ? ` · ${chartCount} 张图表`
          : "";
      if (action === "promote") {
        scriptBusyKey = "";
        scriptLastResult = message.message;
        toast(message.message || "已升级为配方");
        if (message.ok) requestScripts();
        if (activeDrawer === "scripts") renderScripts();
        break;
      }
      if (batchRunning) {
        if (message.ok) batchSuccess += 1;
        else batchFailed += 1;
        scriptCharts = [...scriptCharts, ...extractChartImages(metadata)].slice(0, 6);
        const note = `${message.message || (message.ok ? "脚本完成" : "脚本失败")}${detail}`;
        batchNotes.push(note);
        scriptLastResult = note;
        batchCurrentKey = "";
        if (activeDrawer === "scripts") renderScripts();
        runNextBatchItem();
        break;
      }
      scriptBusyKey = "";
      scriptCharts = extractChartImages(metadata);
      scriptLastResult = `${message.message || (message.ok ? "脚本运行完成" : "脚本运行失败")}${detail}`;
      if (activeDrawer === "scripts") renderScripts();
      toast(scriptLastResult);
      if (message.ok) requestProposals();
      break;
    }
    case "sheet.proposal_result":
      proposalBusyId = "";
      if (message.ok) {
        proposals = proposals.filter(
          (proposal) => proposal.proposal_id !== message.proposal_id
        );
        grid.setProposalHighlights(proposalHighlights(proposals));
        updateProposalsButton();
        if (activeDrawer === "proposals") renderProposals();
        toast(message.message || "提案已处理");
      } else {
        if (activeDrawer === "proposals") renderProposals();
        toast(message.message || "提案处理失败");
      }
      break;
    default:
      break;
  }
}

function bootstrap(): void {
  window.QMXSheet = { receive: handleHostMessage };
  bindToolbar();
  setTheme(window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  postToHost({ type: "sheet.ready" });

  if (hostAvailable) {
    showLoading("等待宿主载入智能表…");
    bridgeWaitTimer = window.setTimeout(() => {
      if (!payload) {
        showLoading("等待宿主载入智能表…（可用 ?rows=1000 本地预览）");
      }
    }, 4000);
  } else {
    loadPayload(fixtureFromUrl());
  }
}

bootstrap();
