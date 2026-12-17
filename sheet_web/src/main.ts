import "./styles.css";
import "./workbook/styles.css";

import { SheetHostBridge } from "./core/bridge";
import { createPresentationView, isValidPresentation } from "./presentation";
import type { SheetDataScope, SheetPresentationPayload } from "./types";
import {
  canRunTaskStatus,
  canUserTransitionTaskStatus,
  clearPendingRowTask,
  collectPendingRowTaskIds,
  findInvalidTaskStatusOps,
  isAutonomousTaskSheet,
  isRowRunningStatus,
  renderTaskHistorySection,
  resolveTaskStatusColumnId,
  restorePendingRowTasks,
} from "./tasks/task_controls";
import {
  closeSchedulePicker,
  openSchedulePickerPopover,
} from "./tasks/schedule_picker";
import type { SheetEnvelope } from "./core/engine";
import { ToolbarDropdownController } from "./core/toolbar";
import { WorkbookEngine } from "./workbook/workbook_engine";
import { buildFixture } from "./fixtures";
import {
  aggregateLabel,
  attachmentIconSvg,
  attachmentItems,
  formatAttachmentSize,
  fieldTypeLabel,
  formatCellValue,
  rawCellText,
  viewTypeLabel,
} from "./format";
import { VirtualSheetGrid } from "./grid";
import {
  proposalHighlights,
  proposalOpLines,
  type SheetProposal,
} from "./proposals";
import {
  scriptSignature,
  scriptStatusLine,
  type SheetScriptInfo,
  type SheetScriptsPayload,
} from "./scripts";
import {
  buildDashboardModel,
  buildGalleryModel,
  buildGanttModel,
  buildKanbanModel,
  buildLineageModel,
  formatMetricValue,
  type DashboardModel,
  type GalleryModel,
  type GanttModel,
  type KanbanModel,
  type LineageItem,
  type LineageModel,
  type ViewTone,
} from "./views";
import type {
  IncomingBridgeMessage,
  OutgoingBridgeMessage,
  SheetColumn,
  SheetPayload,
  SheetRenderMode,
  SheetRow,
  SheetSelection,
  SheetView,
  SheetFilter,
} from "./types";

type DrawerKind = "row" | "fields" | "ai" | "proposals" | "scripts" | "views";

function byId<T extends HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`Missing element #${id}`);
  return node as T;
}

const hostBridge = new SheetHostBridge();
const hostAvailable = hostBridge.hostAvailable;

const toolbarEl = document.querySelector<HTMLElement>(".sheet-toolbar")!;
const dropdownController = new ToolbarDropdownController(toolbarEl);
const titleEl = byId<HTMLElement>("sheet-title");
const metaEl = byId<HTMLElement>("sheet-meta");
const viewMenuLabelEl = byId<HTMLElement>("view-menu-label");
const modeMenuLabelEl = byId<HTMLElement>("mode-menu-label");
const toolsBadgeEl = byId<HTMLElement>("tools-badge");
const fieldsMenuMetaEl = byId<HTMLElement>("fields-menu-meta");
const proposalsMenuButton = byId<HTMLButtonElement>("proposals-menu-button");
const proposalsMenuMetaEl = byId<HTMLElement>("proposals-menu-meta");
const scriptsMenuMetaEl = byId<HTMLElement>("scripts-menu-meta");
const viewTabsEl = byId<HTMLElement>("view-tabs");
const renderModeTabsEl = byId<HTMLElement>("render-mode-tabs");
const renderModeContextEl = byId<HTMLElement>("render-mode-context");
const gridRootEl = byId<HTMLElement>("grid-root");
const altViewRootEl = byId<HTMLElement>("alt-view-root");
const workbookRootEl = document.getElementById("workbook-root");
let activeKind: "record" | "workbook" = "record";
let workbookEngine: WorkbookEngine | null = null;
const searchEl = byId<HTMLInputElement>("grid-search");
const undoButton = byId<HTMLButtonElement>("undo-button");
const redoButton = byId<HTMLButtonElement>("redo-button");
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
const viewPanelEl = byId<HTMLElement>("view-panel");
const unsavedDot = byId<HTMLElement>("unsaved-dot");
const saveLabel = byId<HTMLElement>("save-label");
const revisionLabel = byId<HTMLElement>("revision-label");
const rowCountLabel = byId<HTMLElement>("row-count-label");
const toastEl = byId<HTMLElement>("toast");

let payload: SheetPayload | null = null;
let activeView = "all";
let activeRenderMode: SheetRenderMode = "table";
let aiFilterActive = false;
let aiFilterLabel = "";
let altSelectedRowId = "";
let lineageOpen = true;
let dashboardShowAllGroups = false;
let dirty = false;
let readOnly = false;
let activeDrawer: DrawerKind | null = null;
let openDetailRowId = "";
interface DetailSelectOption {
  value: string;
  label: string;
}
interface DetailSelectMenu {
  element: HTMLElement;
  anchor: HTMLButtonElement;
  options: DetailSelectOption[];
  activeIndex: number;
  onPointerDown: (event: PointerEvent) => void;
}
let detailSelectMenu: DetailSelectMenu | null = null;
let pendingFocusRowId = "";
let proposals: SheetProposal[] = [];
let proposalBusyId = "";
let saveBusy = false;
type HistoryEntry = {
  label: string;
  undoOps: Array<Record<string, unknown>>;
  redoOps: Array<Record<string, unknown>>;
};
let undoStack: HistoryEntry[] = [];
let redoStack: HistoryEntry[] = [];
let pendingHistory: {
  entry: HistoryEntry;
  mode: "push" | "undo" | "redo";
} | null = null;
let aiFillBusy = "";
let suppressAltClickUntil = 0;
let ganttDrag: {
  bar: HTMLElement;
  track: HTMLElement;
  pointerId: number;
  startX: number;
  startMs: number;
  endMs: number;
  rangeStart: number;
  rangeEnd: number;
  trackWidth: number;
  moved: boolean;
} | null = null;
type ViewDraft = { mode: "add" | "edit"; viewId: string };
let viewDraft: ViewDraft | null = null;
type ScriptDraft = {
  mode: "add" | "edit";
  scriptId: string;
  name: string;
  description: string;
  expectedColumns: string;
  code: string;
};
let scriptDraft: ScriptDraft | null = null;
type FieldDraft = { mode: "add" | "edit"; columnId: string };
let fieldDraft: FieldDraft | null = null;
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
let aiBusy = false;
let aiRequestId = "";
let aiBubbleEl: HTMLElement | null = null;
let aiStreamEl: HTMLElement | null = null;
let aiStreamBuffer = "";
let aiStatusEl: HTMLElement | null = null;
let aiHistory: Array<{ role: "user" | "assistant"; content: string }> = [];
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
  onEditCell: (rowId, columnId, value) => {
    const row = payload?.rows.find((item) => item.row_id === rowId);
    const oldValue = row?.[columnId];
    if (JSON.stringify(oldValue) === JSON.stringify(value)) return;
    const redoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value }],
      },
    ];
    const undoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value: oldValue ?? "" }],
      },
    ];
    saveOps(redoOps, "已更新单元格", {
      label: "编辑单元格",
      undoOps,
      redoOps,
    });
  },
  onBulkEdit: (updates, label) => applyBulkUpdates(updates, label),
  onAddColumn: () => openAddFieldDrawer(),
  onEditColumn: (columnId) => openEditFieldDrawer(columnId),
  onAddRow: () => insertNewRow({}, true),
  onDeleteRow: (rowId) => {
    if (!rowId || readOnly) return;
    if (!window.confirm("删除这一行？服务端会先保留快照。")) return;
    saveOps([{ op: "delete_rows", row_ids: [rowId] }], "已删除行");
  },
  onAskAI: (prefill) => openAiPanelWithPrefill(prefill),
  onClearFilters: () => {
    clearActiveAiFilter(true);
  },
  onOpenDoc: (docTarget) => {
    postToHost({
      type: "sheet.open_doc",
      doc_path: docTarget,
      title: "",
    });
  },
  onOpenAttachment: (assetId, name) => {
    if (!assetId) return;
    postToHost({
      type: "sheet.open_attachment",
      asset_id: assetId,
      name: name || assetId,
    });
  },
  onPickAttachment: (rowId, columnId) => {
    if (!payload || !rowId || !columnId) return;
    if (!hostAvailable) {
      toast("需要桌面宿主连接才能选择附件");
      return;
    }
    postToHost({
      type: "sheet.pick_attachment",
      sheet_path: payload.sheet_path,
      row_id: rowId,
      column_id: columnId,
    });
  },
  onRunRowTask: (rowId) => dispatchRowTask("run", rowId),
  onCancelRowTask: (rowId) => dispatchRowTask("cancel", rowId),
  onToast: (message) => toast(message),
});

function postToHost(message: OutgoingBridgeMessage | Record<string, unknown>): void {
  hostBridge.post(message);
}

const pendingRowTaskIds = new Set<string>();

function refreshOpenRowTaskHistoryPanel(): void {
  if (!payload || activeDrawer !== "row" || !openDetailRowId) return;
  if (!isAutonomousTaskSheet(payload)) return;
  const row = payload.rows.find((item) => item.row_id === openDetailRowId);
  if (!row) return;
  const panelEl = rowDetailEl.querySelector<HTMLElement>(".task-history-panel");
  if (!panelEl) return;
  const statusColId = resolveTaskStatusColumnId(payload.schema.columns);
  const wrapper = document.createElement("div");
  wrapper.innerHTML = renderTaskHistorySection(
    row,
    statusColId,
    pendingRowTaskIds.has(row.row_id),
  );
  const nextPanel = wrapper.firstElementChild;
  if (nextPanel) panelEl.replaceWith(nextPanel);
}

function dispatchRowTask(action: "run" | "cancel", rowId: string): void {
  const cleanRowId = rowId.trim();
  if (!payload || !cleanRowId) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  if (pendingRowTaskIds.has(cleanRowId)) {
    toast("该任务请求正在处理中…");
    return;
  }
  if (action === "run") {
    const row = payload.rows.find((item) => item.row_id === cleanRowId);
    const statusColId = resolveTaskStatusColumnId(payload.schema.columns);
    const status = row?.[statusColId] ?? "待办";
    if (isRowRunningStatus(status)) {
      toast("该自主任务正在执行中");
      return;
    }
    if (!canRunTaskStatus(status)) {
      toast("已完成任务不能直接运行，请新建任务行。");
      return;
    }
  }
  pendingRowTaskIds.add(cleanRowId);
  grid.setPendingTaskRows(pendingRowTaskIds);
  refreshOpenRowTaskHistoryPanel();
  postToHost({
    type: action === "run" ? "sheet.run_row_task" : "sheet.cancel_row_task",
    sheet_path: payload.sheet_path,
    row_id: cleanRowId,
  });
  toast(action === "run" ? "已派发 AI 自主任务…" : "正在停止自主任务…");
}

function emitToolbarState(): void {
  if (!hostAvailable) return;
  if (activeKind === "workbook") {
    postToHost({ type: "sheet.toolbar_state", kind: "workbook" });
    return;
  }
  if (!payload) return;
  const allViews = currentViews();
  const filterViews = allViews.filter(
    (view) =>
      !view.type ||
      view.type === "table" ||
      (Array.isArray(view.filters) && view.filters.length > 0) ||
      (Array.isArray(view.row_ids) && view.row_ids.length > 0)
  );
  const views = filterViews.length > 0 ? filterViews : allViews;
  const currentView = views.find((v) => v.view_id === activeView) ?? views[0];
  const modeSpec = RENDER_MODES.find((m) => m.id === activeRenderMode) ?? RENDER_MODES[0];
  postToHost({
    type: "sheet.toolbar_state",
    kind: "record",
    active_view_id: currentView?.view_id ?? "all",
    active_view_name: currentView?.name ?? "全部",
    views: views.map((v) => ({ view_id: v.view_id, name: v.name })),
    render_mode: activeRenderMode,
    render_mode_label: modeSpec.label,
    column_count: payload.schema.columns.length,
    proposal_count: proposals.length,
    script_count: scriptPayload.scripts.length + scriptPayload.recipes.length,
    can_undo: undoStack.length > 0 && !saveBusy,
    can_redo: redoStack.length > 0 && !saveBusy,
    ai_filter_active: aiFilterActive,
    ai_filter_label: aiFilterLabel,
    read_only: readOnly,
    dirty,
  });
}

function scheduleContextChanged(): void {
  if (!payload) return;
  if (contextTimer) window.clearTimeout(contextTimer);
  contextTimer = window.setTimeout(() => {
    if (!payload) return;
    let sampleRows = grid.getSampleRows(8);
    if (
      altSelectedRowId &&
      !sampleRows.some((row) => row.row_id === altSelectedRowId)
    ) {
      const selectedRow = payload.rows.find((row) => row.row_id === altSelectedRowId);
      if (selectedRow) sampleRows = [selectedRow, ...sampleRows].slice(0, 8);
    }
    postToHost({
      type: "sheet.context_changed",
      sheet_path: payload.sheet_path,
      sheet_title: payload.title,
      sheet_revision: payload.revision,
      active_view: activeView,
      dirty,
      sheet_schema: { columns: payload.schema.columns },
      sheet_selection: currentSelection(),
      sample_rows: sampleRows,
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

const RENDER_MODES: Array<{ id: SheetRenderMode; label: string }> = [
  { id: "table", label: "主表格" },
  { id: "kanban", label: "看板泳道" },
  { id: "gantt", label: "甘特时间线" },
  { id: "dashboard", label: "汇总仪表盘" },
  { id: "gallery", label: "画廊与血缘" },
];

function normalizeRenderMode(value: unknown): SheetRenderMode {
  const mode = String(value || "").toLowerCase();
  if (mode === "kanban" || mode === "gantt" || mode === "dashboard" || mode === "gallery") {
    return mode;
  }
  return "table";
}

function renderModeBar(): void {
  const activeSpec = RENDER_MODES.find((mode) => mode.id === activeRenderMode) ?? RENDER_MODES[0];
  modeMenuLabelEl.textContent = activeSpec.label;
  emitToolbarState();
  renderModeTabsEl.innerHTML = RENDER_MODES.map((mode) => {
    const active = activeRenderMode === mode.id;
    return `<button class="toolbar-menu-item${
      active ? " is-active" : ""
    }" type="button" role="menuitem" data-render-mode="${mode.id}" aria-pressed="${active}">
      <span class="menu-item-check">${active ? "✓" : ""}</span>
      <span class="menu-item-label">${mode.label}</span>
    </button>`;
  }).join("");
}

function setRenderContext(chips: string[]): void {
  const actionChips = chips.filter((chip) => chip.trimStart().startsWith("<button"));
  renderModeContextEl.innerHTML = actionChips.join("");
}

function tableRenderContext(): string[] {
  if (!aiFilterActive) return [];
  const label = aiFilterLabel ? `AI 筛选：${escapeText(aiFilterLabel)}` : "AI 筛选中";
  return [
    `<button class="render-context-action is-filter-clear" type="button" data-clear-ai-filter title="点击清除筛选并显示全部行">${label} · 显示全部 ×</button>`,
  ];
}

function clearActiveAiFilter(notify = false): void {
  if (!payload) return;
  aiFilterActive = false;
  aiFilterLabel = "";
  searchEl.value = "";
  grid.setSearch("");
  const view = activeViewDefinition();
  grid.setRowIdFilter(
    Array.isArray(view?.row_ids) && view.row_ids.length > 0 ? view.row_ids : null
  );
  grid.setFilters(view?.filters ?? []);
  grid.setSort(view?.sort?.column ?? "", view?.sort?.direction ?? "asc");
  if (activeRenderMode !== "table") {
    renderAltView();
  } else {
    setRenderContext(tableRenderContext());
  }
  updateStatus();
  scheduleContextChanged();
  if (notify) toast("已清除筛选，显示全部行");
}

function applyRenderMode(mode: SheetRenderMode, silent = false): void {
  if (!payload) return;
  activeRenderMode = mode;
  const isAlt = mode !== "table";
  gridRootEl.classList.toggle("hidden", isAlt);
  altViewRootEl.classList.toggle("hidden", !isAlt);
  if (isAlt) {
    const rows = grid.getRows();
    if (!altSelectedRowId || !rows.some((row) => row.row_id === altSelectedRowId)) {
      altSelectedRowId = grid.getSelection().row_ids[0] || rows[0]?.row_id || "";
    }
    renderAltView();
  } else {
    if (altSelectedRowId) {
      grid.scrollToRow(altSelectedRowId);
    } else {
      updateStatus();
    }
    setRenderContext(tableRenderContext());
  }
  renderModeBar();
  updateStatus();
  if (!silent) scheduleContextChanged();
}

function selectionForRow(rowId: string): SheetSelection {
  const row = payload?.rows.find((item) => item.row_id === rowId);
  const column = payload?.schema.columns[0];
  if (!row || !column) {
    return { row_ids: [], column_ids: [], cell_range: "", selected_text: "" };
  }
  const text = formatMetricValue(row[column.column_id], column);
  return {
    row_ids: [rowId],
    column_ids: [column.column_id],
    cell_range: `${rowId}!${column.column_id}`,
    selected_text: text === "—" ? "" : text,
  };
}

function currentSelection(): SheetSelection {
  if (activeRenderMode !== "table" && altSelectedRowId) {
    return selectionForRow(altSelectedRowId);
  }
  return grid.getSelection();
}

function renderViewTabs(): void {
  const allViews = currentViews();
  const filterViews = allViews.filter(
    (view) =>
      !view.type ||
      view.type === "table" ||
      (Array.isArray(view.filters) && view.filters.length > 0) ||
      (Array.isArray(view.row_ids) && view.row_ids.length > 0)
  );
  const views = filterViews.length > 0 ? filterViews : allViews;
  const current = views.find((view) => view.view_id === activeView) ?? views[0];
  viewMenuLabelEl.textContent = current?.name ?? "全部";
  emitToolbarState();
  viewTabsEl.innerHTML =
    views
      .map((view) => {
        const active = view.view_id === activeView;
        return `<button class="toolbar-menu-item${
          active ? " is-active" : ""
        }" type="button" role="menuitem" data-view-id="${escapeText(view.view_id)}">
          <span class="menu-item-check">${active ? "✓" : ""}</span>
          <span class="menu-item-label">${escapeText(view.name)}</span>
        </button>`;
      })
      .join("") +
    `<div class="toolbar-menu-divider" role="separator"></div>
     <button class="toolbar-menu-item" type="button" role="menuitem" data-view-add title="新建视图">
       <span class="menu-item-check">+</span>
       <span class="menu-item-label">新建视图</span>
     </button>
     <button class="toolbar-menu-item" type="button" role="menuitem" data-view-manage title="管理视图">
       <span class="menu-item-check">⋯</span>
       <span class="menu-item-label">管理视图…</span>
     </button>`;
}

function applyView(viewId: string, silent = false): boolean {
  if (!payload) return false;
  const view = currentViews().find((item) => item.view_id === viewId);
  if (!view) return false;
  activeView = view.view_id;
  aiFilterActive = false;
  aiFilterLabel = "";
  grid.setRowIdFilter(
    Array.isArray(view.row_ids) && view.row_ids.length > 0 ? view.row_ids : null
  );
  grid.setFilters(view.filters);
  grid.setSort(view.sort?.column ?? "", view.sort?.direction ?? "asc");
  renderViewTabs();
  applyRenderMode(normalizeRenderMode(view.type), true);
  if (!silent) scheduleContextChanged();
  return true;
}

function updateStatus(): void {
  if (!payload) return;
  const saveStateEl = document.getElementById("save-state");
  const showSaveState = readOnly || dirty;
  saveStateEl?.classList.toggle("hidden", !showSaveState);
  unsavedDot.classList.toggle("hidden", !dirty);
  saveLabel.textContent = readOnly ? "只读" : dirty ? "未保存" : "";
  revisionLabel.textContent = "";
  revisionLabel.classList.add("hidden");
  if (payload.revision) {
    rowCountLabel.title = `版本 ${payload.revision.slice(0, 12)}`;
  }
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
  const sameSheet = Boolean(payload && payload.sheet_path === next.sheet_path);
  const preservedMode = sameSheet ? activeRenderMode : null;
  const preservedView = sameSheet ? activeView : "";
  const preservedSearch = sameSheet ? searchEl.value : "";
  const preservedDetailRowId = sameSheet && activeDrawer === "row" ? openDetailRowId : "";
  if (!sameSheet) {
    undoStack = [];
    redoStack = [];
    pendingHistory = null;
  }
  payload = next;
  const nextViews = next.views?.length
    ? next.views
    : [{ view_id: "all", name: "全部", type: "table" }];
  activeView =
    (preservedView && nextViews.some((view) => view.view_id === preservedView)
      ? preservedView
      : "") ||
    next.active_view ||
    nextViews[0]?.view_id ||
    "all";
  activeRenderMode = preservedMode ?? "table";
  if (!sameSheet) {
    altSelectedRowId = "";
    lineageOpen = true;
  }
  dirty = false;
  readOnly = Boolean(next.read_only);
  proposals = [];
  proposalBusyId = "";
  if (!sameSheet) {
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
    aiBusy = false;
    aiRequestId = "";
    aiBubbleEl = null;
    aiStreamEl = null;
    aiStatusEl = null;
    aiHistory = [];
    const aiMessages = aiMessagesEl();
    if (aiMessages) {
      aiMessages.innerHTML =
        '<div class="ai-empty">选中单元格或整行，描述你想做的修改。AI 会先给出回答；修改会进入提案队列，确认后才落盘。</div>';
    }
    updateScriptsButton();
    closeDrawers();
  } else if (activeDrawer === "fields" || activeDrawer === "views") {
    closeDrawers();
  } else if (activeDrawer === "row") {
    if (
      preservedDetailRowId &&
      next.rows.some((row) => row.row_id === preservedDetailRowId)
    ) {
      openRowDetail(preservedDetailRowId);
    } else {
      closeDrawers();
    }
  }
  saveBusy = false;
  aiFillBusy = "";
  fieldDraft = null;
  viewDraft = null;
  if (!sameSheet) scriptDraft = null;
  updateProposalsButton();
  setTheme(next.theme ?? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));

  titleEl.textContent = next.title || "智能表格";
  metaEl.textContent = `${next.rows.length.toLocaleString("zh-CN")} 行 · ${
    next.schema.columns.length
  } 列`;
  fieldsMenuMetaEl.textContent = `${next.schema.columns.length} 列`;
  searchEl.value = preservedSearch;
  grid.setData(next);
  grid.setReadOnly(readOnly);
  if (preservedSearch) grid.setSearch(preservedSearch);
  const view = activeViewDefinition();
  grid.setRowIdFilter(
    Array.isArray(view?.row_ids) && view.row_ids.length > 0 ? view.row_ids : null
  );
  grid.setFilters(view?.filters ?? []);
  grid.setSort(view?.sort?.column ?? "", view?.sort?.direction ?? "asc");
  renderViewTabs();
  applyRenderMode(preservedMode ?? normalizeRenderMode(view?.type), true);
  if (pendingFocusRowId && next.rows.some((row) => row.row_id === pendingFocusRowId)) {
    const focusId = pendingFocusRowId;
    pendingFocusRowId = "";
    if (activeRenderMode === "table") {
      grid.scrollToRow(focusId);
    } else {
      altSelectedRowId = focusId;
      renderAltView();
    }
  } else {
    pendingFocusRowId = "";
  }
  maybeShowLargeTableNotice();
  hideLoading();
  updateUndoButtons();
  if (bridgeWaitTimer) window.clearTimeout(bridgeWaitTimer);
  scheduleContextChanged();
}

function toneClass(tone: ViewTone): string {
  return `tone-${tone}`;
}

function escapeAttr(value: string): string {
  return escapeText(value);
}

function renderFieldLine(field: { column: SheetColumn; value?: unknown; display: string }): string {
  const attachments = attachmentItems(field.value);
  if (field.column.type === "attachment" || attachments.length > 0) {
    const chips = attachments
      .slice(0, 2)
      .map((att) => {
        const sizeText = formatAttachmentSize(att.size);
        const tip = sizeText ? `点击打开附件：${att.name} (${sizeText})` : `点击打开附件：${att.name}`;
        return `<button type="button" class="cell-att-chip" data-open-attachment="${escapeAttr(
          att.asset_id
        )}" data-attachment-name="${escapeAttr(att.name)}" title="${escapeAttr(
          tip
        )}">${attachmentIconSvg(att)}<span class="cell-att-name">${escapeText(
          att.name
        )}</span></button>`;
      })
      .join("");
    const more =
      attachments.length > 2
        ? `<span class="cell-att-more">+${attachments.length - 2}</span>`
        : "";
    return `<div class="view-field">
      <span class="view-field-label">${escapeText(field.column.name)}</span>
      <span class="view-field-value cell-attachments-wrap">${
        chips || `<span class="attachment-empty">—</span>`
      }${more}</span>
    </div>`;
  }
  return `<div class="view-field">
    <span class="view-field-label">${escapeText(field.column.name)}</span>
    <span class="view-field-value">${escapeText(field.display)}</span>
  </div>`;
}

function truncatedNote(text: string): string {
  return text ? `<div class="alt-note">${escapeText(text)}</div>` : "";
}

function renderEmptyView(
  title: string,
  reason: string,
  options?: { suggestAddColumn?: boolean }
): string {
  const isEmptySheet = (payload?.rows.length ?? 0) === 0;
  const actions: string[] = [];
  if (!readOnly && isEmptySheet) {
    actions.push(
      `<button class="grid-empty-btn primary" type="button" data-alt-action="add-row">+ 添加第一行</button>`
    );
  }
  if (!readOnly && options?.suggestAddColumn) {
    actions.push(
      `<button class="grid-empty-btn" type="button" data-alt-action="add-col">+ 新增字段列</button>`
    );
  }
  actions.push(
    `<button class="grid-empty-btn" type="button" data-alt-action="to-table">切换至主表格</button>`
  );
  if (!readOnly && isEmptySheet) {
    actions.push(
      `<button class="grid-empty-btn accent" type="button" data-alt-action="ask-ai">⌘J 让 AI 生成数据</button>`
    );
  }
  return `<section class="alt-empty-view">
    <div class="alt-empty-card">
      <span class="alt-empty-kicker">${escapeText(title)}</span>
      <p>${escapeText(reason)}</p>
      <div class="alt-empty-actions">${actions.join("")}</div>
    </div>
  </section>`;
}

function renderKanban(model: KanbanModel): string {
  if (model.lanes.length === 0) {
    setRenderContext(["看板泳道", "0 张卡片"]);
    return renderEmptyView("看板泳道", "当前视图没有可用于分组的记录。", {
      suggestAddColumn: true,
    });
  }
  setRenderContext([
    `泳道：${escapeText(model.groupColumn.name)} (${model.lanes.length})`,
    `卡片：${model.shownRows.toLocaleString("zh-CN")} / ${model.totalRows.toLocaleString(
      "zh-CN"
    )}`,
  ]);
  const lanes = model.lanes
    .map((lane) => {
      const cards = lane.cards
        .map(
          (card) => `<article class="kanban-card ${toneClass(card.tone)}" data-row-id="${escapeAttr(
            card.rowId
          )}" draggable="${readOnly ? "false" : "true"}" tabindex="0" role="button" aria-label="打开 ${escapeAttr(
            card.title
          )} 的详情">
            <div class="kanban-card-top">
              <h3>${escapeText(card.title)}</h3>
              <span class="kanban-card-open">详情</span>
            </div>
            <div class="kanban-card-fields">
              ${card.fields.map(renderFieldLine).join("")}
            </div>
            ${
              card.highlight
                ? `<p class="kanban-card-note">${escapeText(card.highlight)}</p>`
                : ""
            }
          </article>`
        )
        .join("");
      return `<section class="kanban-lane" data-kanban-lane data-group-column="${escapeAttr(
        model.groupColumn.column_id
      )}" data-group-value="${escapeAttr(lane.label)}">
        <header class="kanban-lane-header">
          <div class="kanban-lane-title">
            <span class="tone-dot ${toneClass(lane.tone)}"></span>
            <span>${escapeText(lane.label)}</span>
            <span class="view-count">${lane.count}</span>
          </div>
          ${lane.total ? `<span class="kanban-lane-total">${escapeText(lane.total)}</span>` : ""}
        </header>
        <div class="kanban-lane-cards">
          ${cards}
          <button class="kanban-add" type="button" data-add-row="${escapeAttr(
            lane.key
          )}" data-add-row-column="${escapeAttr(
            model.groupColumn.column_id
          )}" data-add-row-value="${escapeAttr(lane.label)}">
            <span>+ 新建记录</span>
            <span>添加至「${escapeText(lane.label)}」泳道</span>
          </button>
        </div>
        ${lane.truncated ? '<div class="kanban-lane-note">仅显示前 40 张卡片</div>' : ""}
      </section>`;
    })
    .join("");
  return `<section class="kanban-view">
    ${truncatedNote(
      model.truncated ? "数据量较大，看板仅渲染部分卡片；请用筛选缩小范围。" : ""
    )}
    <div class="kanban-board" style="grid-template-columns: repeat(${model.lanes.length}, minmax(212px, 1fr))">
      ${lanes}
    </div>
  </section>`;
}

function renderGantt(model: GanttModel): string {
  if (model.emptyReason) {
    setRenderContext(["甘特时间线", `${model.totalRows} 行`]);
    return renderEmptyView("甘特时间线", model.emptyReason, {
      suggestAddColumn: true,
    });
  }
  const singleDate = model.startColumn?.column_id === model.endColumn?.column_id;
  setRenderContext(
    [
      singleDate
        ? `日期：${escapeText(model.startColumn?.name ?? "截止日期")}（里程碑）`
        : `起止：${escapeText(model.startColumn?.name ?? "开始")} ~ ${escapeText(
            model.endColumn?.name ?? "结束"
          )}`,
      model.rangeLabel ? escapeText(model.rangeLabel) : "",
      `${model.shownRows.toLocaleString("zh-CN")} 条`,
    ].filter(Boolean)
  );
  const currentMonth = new Date().toISOString().slice(0, 7);
  const monthCells = model.months
    .map(
      (month) => `<div class="gantt-month${
        month.key === currentMonth ? " is-current" : ""
      }" title="${escapeAttr(
        month.key === currentMonth ? `${month.label}（本月）` : month.label
      )}">${escapeText(month.label)}</div>`
    )
    .join("");
  const todayMarker =
    model.todayPct === null
      ? ""
      : `<span class="gantt-today-marker" style="left:${model.todayPct.toFixed(2)}%"></span>`;
  const rangeStart = model.months[0]?.startMs ?? 0;
  const rangeEnd = model.months[model.months.length - 1]?.endMs ?? rangeStart;
  const startColumnId = model.startColumn?.column_id ?? "";
  const endColumnId = model.endColumn?.column_id ?? "";
  const groups = model.groups
    .map((group) => {
      const rows = group.rows
        .map(
          (row) => `<div class="gantt-row-label" data-row-id="${escapeAttr(
            row.rowId
          )}" tabindex="0" role="button" aria-label="打开 ${escapeAttr(row.title)} 的详情">
            <span class="gantt-row-title">${escapeText(row.title)}</span>
            <span class="gantt-row-meta">${escapeText(row.startLabel)}</span>
          </div>
          <div class="gantt-row-track">
            ${
              model.todayPct === null
                ? ""
                : `<span class="gantt-today-line" style="left:${model.todayPct.toFixed(
                    2
                  )}%"></span>`
            }
            ${
              row.isMilestone
                ? `<button class="gantt-milestone ${toneClass(row.tone)}${
                    row.leftPct > 76 ? " is-label-left" : ""
                  }" type="button" data-row-id="${escapeAttr(
                    row.rowId
                  )}" data-start-ms="${row.startMs}" data-end-ms="${
                    row.endMs
                  }" style="left:${row.leftPct.toFixed(2)}%" title="${escapeAttr(
                    `${row.title} · ${row.detail}`
                  )}">
                    <span class="gantt-milestone-dot"></span>
                    <span class="gantt-milestone-label">${escapeText(row.title)}</span>
                  </button>`
                : `<button class="gantt-bar ${toneClass(row.tone)}" type="button" data-row-id="${escapeAttr(
                    row.rowId
                  )}" data-start-ms="${row.startMs}" data-end-ms="${
                    row.endMs
                  }" style="left:${row.leftPct.toFixed(2)}%;width:${row.widthPct.toFixed(
                    2
                  )}%" title="${escapeAttr(`${row.title} · ${row.detail}`)}">
                    <span class="gantt-bar-title">${escapeText(row.title)}</span>
                    <span class="gantt-bar-meta">${escapeText(row.endLabel)}</span>
                  </button>`
            }
          </div>`
        )
        .join("");
      return `<div class="gantt-group-label">
          <span class="tone-dot ${toneClass(group.tone)}"></span>
          <span>${escapeText(group.label)}</span>
          <span class="view-count">${group.rows.length} 条</span>
        </div>
        <div class="gantt-group-track"></div>
        ${rows}`;
    })
    .join("");
  return `<section class="gantt-view">
    ${truncatedNote(model.truncated ? "时间范围或记录较多，甘特仅显示前 300 行与 18 个月。" : "")}
    <div class="gantt-scroll">
      <div class="gantt-grid" data-range-start="${rangeStart}" data-range-end="${rangeEnd}" data-start-column="${escapeAttr(
        startColumnId
      )}" data-end-column="${escapeAttr(endColumnId)}" style="--month-count:${
        model.months.length
      }">
        <div class="gantt-corner">${escapeText(model.titleColumn?.name ?? "记录")}</div>
        <div class="gantt-months">${monthCells}${todayMarker}</div>
        ${groups}
      </div>
    </div>
  </section>`;
}

function renderDashboard(model: DashboardModel): string {
  if (model.emptyReason) {
    setRenderContext(["汇总仪表盘", `${model.totalRows} 行`]);
    return renderEmptyView("汇总仪表盘", model.emptyReason);
  }
  setRenderContext([
    `范围：${model.totalRows.toLocaleString("zh-CN")} 条记录`,
    model.groupColumn ? `分组：${escapeText(model.groupColumn.name)}` : "",
    model.measureColumn ? `度量：${escapeText(model.measureColumn.name)}` : "",
  ].filter(Boolean));
  const kpis = model.kpis
    .map(
      (kpi) => `<article class="dash-kpi ${toneClass(kpi.tone)}">
        <div class="dash-kpi-top">
          <span>${escapeText(kpi.label)}</span>
        </div>
        <div class="dash-kpi-value">${escapeText(kpi.value)}</div>
        <div class="dash-kpi-hint">${escapeText(kpi.hint)}</div>
      </article>`
    )
    .join("");
  const hasOverflowGroups = model.totalGroupCount > model.distribution.length;
  const activeBars =
    hasOverflowGroups && dashboardShowAllGroups
      ? model.allDistribution
      : model.distribution;
  const distribution = activeBars
    .map(
      (item) => `<div class="dash-bar-row">
        <div class="dash-bar-label">
          <span class="tone-dot ${toneClass(item.tone)}"></span>
          <span>${escapeText(item.label)}</span>
          <span class="view-count">${item.count}</span>
        </div>
        <div class="dash-bar-track">
          <div class="dash-bar-fill ${toneClass(item.tone)}" style="width:${item.percent.toFixed(
            2
          )}%"></div>
        </div>
        <span class="dash-bar-value">${escapeText(item.value)}${
          model.hasValidShare ? ` · ${escapeText(item.shareLabel)}` : " · 占比 —"
        }</span>
      </div>`
    )
    .join("");
  const toggleGroupsButton = hasOverflowGroups
    ? `<button class="dash-panel-meta" type="button" data-toggle-dashboard-all-groups="1" style="cursor:pointer;background:none;border:0;color:inherit;text-decoration:underline;">${
        dashboardShowAllGroups
          ? `收起（共 ${model.totalGroupCount} 组）`
          : `共 ${model.totalGroupCount} 组 · 查看全部`
      }</button>`
    : `<span class="dash-panel-meta">${model.totalGroupCount} 组</span>`;
  const topRows = model.topRows
    .map(
      (row) => `<button class="dash-top-row" type="button" data-row-id="${escapeAttr(
        row.rowId
      )}">
        <div class="dash-top-main">
          <span class="dash-top-title">${escapeText(row.title)}</span>
          <span class="dash-top-secondary">${escapeText(row.secondary)}</span>
        </div>
        <div class="dash-top-bar"><span class="${toneClass(
          row.tone
        )}" style="width:${row.percent.toFixed(2)}%"></span></div>
        <span class="dash-top-value">${escapeText(row.value)}</span>
      </button>`
    )
    .join("");
  return `<section class="dashboard-view">
    <div class="dash-kpis">${kpis}</div>
    <div class="dash-panels">
      <section class="dash-panel">
        <header class="dash-panel-header">
          <div>
            <h2>${escapeText(model.groupColumn?.name ?? "分组")}分布</h2>
            <p>${escapeText(model.denominatorLabel)}</p>
          </div>
          ${toggleGroupsButton}
        </header>
        <div class="dash-bars">${
          distribution || '<div class="alt-inline-empty">没有可统计的分组。</div>'
        }</div>
      </section>
      <section class="dash-panel">
        <header class="dash-panel-header">
          <div>
            <h2>重点记录</h2>
            <p>按${escapeText(model.measureColumn?.name ?? "数值字段")}排序 · Top ${
              model.topRows.length
            }</p>
          </div>
        </header>
        <div class="dash-top-rows">${
          topRows || '<div class="alt-inline-empty">当前范围没有可排序的数值。</div>'
        }</div>
      </section>
    </div>
  </section>`;
}

function lineageKindLabel(kind: LineageItem["kind"]): string {
  switch (kind) {
    case "doc":
      return "文档";
    case "view":
      return "视图";
    case "formula":
      return "公式";
    case "relation":
      return "关联";
    case "ai":
      return "AI";
    case "script":
      return "脚本";
    default:
      return "来源";
  }
}

function renderLineageItems(items: LineageItem[]): string {
  if (items.length === 0) {
    return '<div class="alt-inline-empty">暂无关联。</div>';
  }
  return items
    .slice(0, 8)
    .map(
      (item) => `<div class="lineage-item ${toneClass(item.tone)}">
        <div class="lineage-item-top">
          <span class="lineage-item-label">${escapeText(item.label)}</span>
          <span class="lineage-kind">${lineageKindLabel(item.kind)}</span>
        </div>
        <span class="lineage-item-detail">${escapeText(item.detail)}</span>
      </div>`
    )
    .join("");
}

function renderLineageRail(lineage: LineageModel | null): string {
  if (!lineage) {
    return `<aside class="lineage-rail">
      <header class="lineage-header">
        <div><h2>数据血缘链路</h2><p>选择一张卡片查看上下游。</p></div>
      </header>
      <div class="alt-inline-empty">尚未选择记录。</div>
    </aside>`;
  }
  const externalDownstream = lineage.downstream.filter((item) => item.kind !== "view");
  const viewDownstream = lineage.downstream.filter((item) => item.kind === "view");
  const externalHops = lineage.upstream.length + externalDownstream.length;
  const viewSummary =
    viewDownstream.length > 0
      ? `<div class="lineage-views-summary">
          <span class="lineage-views-label">同表视图</span>
          <span class="lineage-views-list">${viewDownstream
            .map((item) => escapeText(item.label))
            .join(" · ")}</span>
        </div>`
      : "";
  return `<aside class="lineage-rail">
    <header class="lineage-header">
      <div>
        <h2>数据血缘链路</h2>
        <p>${escapeText(lineage.title)}</p>
      </div>
      <span class="lineage-jumps">${externalHops} 条引用</span>
    </header>
    <section class="lineage-section">
      <h3>1 · 上游来源与计算</h3>
      ${renderLineageItems(lineage.upstream)}
    </section>
    <div class="lineage-connector"></div>
    <section class="lineage-section">
      <h3>2 · 当前记录</h3>
      <div class="lineage-current ${toneClass(lineage.tone)}">
        <div class="lineage-current-top">
          <span>${escapeText(lineage.title)}</span>
          <span class="lineage-current-status"><span class="tone-dot ${toneClass(
            lineage.tone
          )}"></span>${escapeText(lineage.groupLabel)}</span>
        </div>
      </div>
    </section>
    <div class="lineage-connector"></div>
    <section class="lineage-section">
      <h3>3 · 下游引用</h3>
      ${
        externalDownstream.length > 0
          ? renderLineageItems(externalDownstream)
          : '<div class="alt-inline-empty">暂无外部文档或跨表引用。</div>'
      }
      ${viewSummary}
    </section>
  </aside>`;
}

function renderGallery(model: GalleryModel): string {
  if (model.cards.length === 0) {
    setRenderContext(["画廊与血缘", "0 张卡片"]);
    return renderEmptyView("画廊与血缘", "当前视图没有匹配的记录。");
  }
  const selected =
    model.cards.find((card) => card.rowId === altSelectedRowId) ?? model.cards[0];
  altSelectedRowId = selected.rowId;
  const selectedRow = payload?.rows.find((row) => row.row_id === selected.rowId);
  const lineage =
    payload && selectedRow
      ? buildLineageModel(payload, selectedRow, activeViewDefinition())
      : null;
  setRenderContext([
    `卡片：${model.shownRows.toLocaleString("zh-CN")} / ${model.totalRows.toLocaleString(
      "zh-CN"
    )}`,
    `<button class="render-context-action" type="button" data-toggle-lineage>${
      lineageOpen ? "收起血缘" : "展开血缘"
    }</button>`,
  ]);
  const cards = model.cards
    .map(
      (card) => `<article class="gallery-card${card.rowId === selected.rowId ? " is-selected" : ""} ${
        toneClass(card.tone)
      }" data-row-id="${escapeAttr(card.rowId)}" tabindex="0" role="button" aria-selected="${
        card.rowId === selected.rowId
      }">
        <div class="gallery-card-top">
          <span class="gallery-group"><span class="tone-dot ${toneClass(
            card.tone
          )}"></span>${escapeText(card.groupValue)}</span>
        </div>
        <h3>${escapeText(card.title)}</h3>
        <div class="gallery-card-fields">${card.fields.map(renderFieldLine).join("")}</div>
        <footer class="gallery-card-footer">
          <span>上游 ${card.upstreamCount} · 下游 ${card.downstreamCount}</span>
          <button class="gallery-detail" type="button" data-open-row="${escapeAttr(
            card.rowId
          )}">详情</button>
        </footer>
      </article>`
    )
    .join("");
  return `<section class="gallery-view${lineageOpen ? "" : " is-lineage-collapsed"}">
    <div class="gallery-grid-wrap">
      ${truncatedNote(
        model.truncated ? "记录较多，画廊仅显示前 120 张卡片；请用筛选缩小范围。" : ""
      )}
      <div class="gallery-grid">${cards}
        <button class="gallery-add" type="button" data-add-row="">
          <span>+ 新建记录</span>
          <span>创建后可建立跨表关联与血缘引用</span>
        </button>
      </div>
    </div>
    ${lineageOpen ? renderLineageRail(lineage) : ""}
  </section>`;
}

function renderAltView(): void {
  if (!payload) return;
  const rows = grid.getRows();
  const view = activeViewDefinition();
  if (activeRenderMode === "kanban") {
    altViewRootEl.innerHTML = renderKanban(buildKanbanModel(payload, rows, view));
  } else if (activeRenderMode === "gantt") {
    altViewRootEl.innerHTML = renderGantt(buildGanttModel(payload, rows, view));
  } else if (activeRenderMode === "dashboard") {
    altViewRootEl.innerHTML = renderDashboard(buildDashboardModel(payload, rows, view));
  } else if (activeRenderMode === "gallery") {
    altViewRootEl.innerHTML = renderGallery(buildGalleryModel(payload, rows, view));
  }
}

function isDerivedFieldType(type: string): boolean {
  return ["formula", "lookup", "rollup", "ai"].includes(type);
}

function renderDetailFieldControl(
  row: SheetRow,
  column: SheetColumn,
  rawValue: unknown
): string {
  const colIdAttr = escapeAttr(column.column_id);
  const rowIdAttr = escapeAttr(row.row_id);
  const numeric =
    column.type === "number" ||
    column.type === "currency" ||
    column.type === "formula" ||
    column.type === "rollup";
  const derived = isDerivedFieldType(column.type);

  if (readOnly || derived) {
    const value = formatDetailValue(rawValue, column);
    const badge = derived
      ? `<span class="detail-readonly-badge">${column.type === "ai" ? "AI 列" : "自动计算"}</span>`
      : "";
    return `<div class="detail-value${numeric ? " is-number" : ""}">${escapeText(
      value
    )}${badge}</div>`;
  }

  if (column.type === "checkbox") {
    const checked = Boolean(rawValue);
    return `<label class="detail-checkbox-wrap">
      <input type="checkbox" class="detail-checkbox" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}"${
        checked ? " checked" : ""
      } />
      <span>${checked ? "已勾选" : "未勾选"}</span>
    </label>`;
  }

  if (column.type === "select") {
    const current = rawCellText(rawValue);
    const options = Array.isArray(column.options) ? [...column.options] : [];
    if (current && !options.includes(current)) options.unshift(current);
    return `<button type="button" class="detail-input detail-select-editor" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" data-value="${escapeAttr(current)}" aria-haspopup="listbox" aria-expanded="false">${escapeText(current || "未选择")}</button>`;
  }

  if (column.type === "relation") {
    const targets = payload?.relation_targets?.[column.column_id] ?? [];
    const currentIds = Array.isArray(rawValue)
      ? rawValue.map((item) => rawCellText(item))
      : [rawCellText(rawValue)];
    const currentId = currentIds[0] ?? "";
    const label = targets.find((target) => target.row_id === currentId)?.display || currentId || "未关联";
    return `<button type="button" class="detail-input detail-select-editor" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" data-value="${escapeAttr(currentId)}" aria-haspopup="listbox" aria-expanded="false">${escapeText(label)}</button>`;
  }

  if (column.type === "long_text") {
    return `<textarea class="detail-textarea" rows="4" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" placeholder="输入内容…">${escapeText(
      rawCellText(rawValue)
    )}</textarea>`;
  }

  const rawText = rawCellText(rawValue);
  if (column.type === "wikilink" || column.type === "doc") {
    const linkBody = rawText.trim().replace(/^\[\[|\]\]$/g, "").trim();
    const pipeIndex = linkBody.indexOf("|");
    const docPath = (pipeIndex >= 0 ? linkBody.slice(0, pipeIndex) : linkBody).trim();
    const docLabel = (pipeIndex >= 0 ? linkBody.slice(pipeIndex + 1) : linkBody).trim() || docPath;
    if (docPath) {
      return `<div class="detail-doc-field">
        <div class="detail-doc-row">
          <button type="button" class="cell-doc-chip detail-doc-chip-btn" data-doc-target="${escapeAttr(docPath)}" title="点击侧滑预览关联活文档"><svg class="task-doc-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M4.5 2.5h4.75L12.5 5.75V13.5h-8V2.5Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9 2.5V6h3.5M6 8.5h4M6 11h2.8" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg><span>${escapeText(docLabel)}</span></button>
          <button type="button" class="detail-doc-edit-toggle" data-toggle-doc-edit aria-expanded="false">修改</button>
        </div>
        <input type="text" class="detail-input detail-doc-raw-input hidden" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" value="${escapeAttr(
          rawText
        )}" placeholder="输入或粘贴文档路径…" />
      </div>`;
    }
    return `<input type="text" class="detail-input" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" value="${escapeAttr(
      rawText
    )}" placeholder="输入或粘贴文档路径…" />`;
  }
  if (
    isAutonomousTaskSheet(payload) &&
    (column.column_id === "schedule_expr" || column.name === "定时规则")
  ) {
    return `<button type="button" class="detail-input detail-schedule-trigger" data-schedule-row="${rowIdAttr}" data-schedule-col="${colIdAttr}" data-schedule-val="${escapeAttr(rawText)}"><span>${escapeText(rawText || "点击配置定时规则…")}</span><span>⏱</span></button>`;
  }
  const inputType = column.type === "date" ? "date" : "text";
  const inputVal = column.type === "date" ? rawText.slice(0, 10) : rawText;
  const inputMode =
    column.type === "number" || column.type === "currency"
      ? ' inputmode="decimal"'
      : "";
  const placeholder =
    column.type === "multi_select"
      ? "多个标签用逗号分隔"
      : column.type === "url"
        ? "https://..."
        : "输入内容…";
  return `<input type="${inputType}" class="detail-input${
    numeric ? " is-number" : ""
  }" data-detail-row="${rowIdAttr}" data-detail-col="${colIdAttr}" value="${escapeAttr(
    inputVal
  )}"${inputMode} placeholder="${placeholder}" />`;
}

function openRowDetail(rowId: string): void {
  closeDetailSelectMenu();
  if (!payload) return;
  const row = payload.rows.find((item) => item.row_id === rowId);
  if (!row) return;
  openDetailRowId = rowId;
  const rowAnnotations = Array.isArray(row.annotations)
    ? (row.annotations as Array<Record<string, unknown>>)
    : [];
  const fields = payload.schema.columns
    .map((column) => {
      const rawValue = row[column.column_id];
      if (column.type === "attachment") {
        const attachments = attachmentItems(rawValue);
        const items = attachments
          .map(
            (item, index) => `<span class="attachment-chip">
              <button type="button" class="attachment-open" data-open-attachment="${escapeAttr(
                item.asset_id
              )}" data-attachment-name="${escapeAttr(item.name)}">${escapeText(
                item.name
              )}</button>
              <span class="attachment-size">${escapeText(
                formatFileSize(item.size ?? 0)
              )}</span>
              ${
                readOnly
                  ? ""
                  : `<button type="button" class="attachment-remove" data-remove-attachment="${escapeAttr(
                      row.row_id
                    )}" data-attachment-column="${escapeAttr(
                      column.column_id
                    )}" data-attachment-index="${index}" aria-label="移除附件">×</button>`
              }
            </span>`
          )
          .join("");
        return `<div class="detail-row">
          <div class="detail-label" title="${escapeAttr(fieldTypeLabel(column.type))}">${escapeText(
            column.name
          )}</div>
          <div class="detail-value">${
            items || `<span class="attachment-empty">未添加附件</span>`
          }</div>
        </div>
        ${
          readOnly
            ? ""
            : `<div class="detail-attachment-actions">
                 <button type="button" data-upload-attachment="${escapeAttr(
                   row.row_id
                 )}" data-attachment-column="${escapeAttr(
                   column.column_id
                 )}">+ 上传附件</button>
               </div>`
        }`;
      }
      const annotations = rowAnnotations
        .map((item, index) => ({ item, index }))
        .filter(({ item }) => item.column_id === column.column_id)
        .map(
          ({ item, index }) => `<div class="detail-annotation">
            <span>${escapeText(String(item.note ?? ""))}</span>
            ${
              readOnly
                ? ""
                : `<button type="button" data-delete-annotation="${escapeAttr(
                    row.row_id
                  )}" data-annotation-column="${escapeAttr(
                    column.column_id
                  )}" data-annotation-index="${index}" aria-label="删除批注">×</button>`
            }
          </div>`
        )
        .join("");
      return `<div class="detail-row">
        <div class="detail-label" title="${escapeAttr(fieldTypeLabel(column.type))}">${escapeText(
          column.name
        )}</div>
        ${renderDetailFieldControl(row, column, rawValue)}
      </div>${annotations ? `<div class="detail-annotations">${annotations}</div>` : ""}`;
    })
    .join("");
  const annotationForm = readOnly
    ? ""
    : `<div class="annotation-form">
        <div class="annotation-form-title">字段批注</div>
        <select id="annotation-column" aria-label="批注字段">
          ${payload.schema.columns
            .map(
              (column) =>
                `<option value="${escapeAttr(column.column_id)}">${escapeText(
                  column.name
                )}</option>`
            )
            .join("")}
        </select>
        <textarea id="annotation-note" placeholder="添加批注…" aria-label="批注内容"></textarea>
        <button type="button" data-add-annotation="${escapeAttr(
          row.row_id
        )}">添加批注</button>
      </div>`;
  const taskSheet = isAutonomousTaskSheet(payload);
  const firstColId = payload.schema.columns[0]?.column_id ?? "";
  const primaryTitle = firstColId ? rawCellText(row[firstColId]).trim() : "";
  const drawerHeading = primaryTitle || (taskSheet ? "任务详情" : "行详情");
  const statusColId = resolveTaskStatusColumnId(payload.schema.columns);
  const taskHistoryHtml = taskSheet
    ? renderTaskHistorySection(row, statusColId, pendingRowTaskIds.has(row.row_id))
    : "";
  rowDetailEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">${escapeText(drawerHeading)}</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="drawer-body">
      ${taskHistoryHtml}
      ${fields || '<div class="ai-empty">没有可展示的字段。</div>'}
      ${annotationForm}
      ${
        readOnly
          ? ""
          : `<div class="row-detail-actions">
               <button class="row-delete-button" type="button" data-delete-row="${escapeText(
                 row.row_id
               )}">删除这一行</button>
             </div>`
      }
    </div>
  `;
  openDrawer("row");
}

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatRelationValue(column: SheetColumn, value: unknown): string {
  const targets = payload?.relation_targets?.[column.column_id] ?? [];
  const ids = Array.isArray(value)
    ? value.map((item) => rawCellText(item)).filter(Boolean)
    : rawCellText(value)
        .split(/[、,，]/)
        .filter(Boolean);
  return ids
    .map((rowId) => targets.find((target) => target.row_id === rowId)?.display || rowId)
    .join("、");
}

function formatDetailValue(value: unknown, column: SheetColumn): string {
  if (column.type === "checkbox") return value ? "✓ 已勾选" : "未勾选";
  if (column.type === "multi_select") return rawCellText(value);
  if (column.type === "long_text") return rawCellText(value);
  if (column.type === "relation") return formatRelationValue(column, value) || "—";
  return formatCellValue(value, column) || "—";
}

function closeDetailSelectMenu(): void {
  closeSchedulePicker();
  const menu = detailSelectMenu;
  if (!menu) return;
  detailSelectMenu = null;
  menu.anchor.setAttribute("aria-expanded", "false");
  menu.element.remove();
  document.removeEventListener("pointerdown", menu.onPointerDown, true);
}

function detailSelectOptions(column: SheetColumn, current: string): DetailSelectOption[] {
  if (column.type === "relation") {
    const targets = (payload?.relation_targets?.[column.column_id] ?? []).slice(0, 500);
    const options: DetailSelectOption[] = [
      { value: "", label: "未关联" },
      ...targets.map((target) => ({ value: target.row_id, label: target.display || target.row_id })),
    ];
    if (current && !options.some((option) => option.value === current)) {
      options.push({ value: current, label: current });
    }
    return options;
  }
  const values = Array.isArray(column.options) ? [...column.options] : [];
  if (current && !values.includes(current)) values.unshift(current);
  return [{ value: "", label: "未选择" }, ...values.map((value) => ({ value, label: value }))];
}

function openDetailSelectMenu(anchor: HTMLButtonElement, column: SheetColumn): void {
  closeDetailSelectMenu();
  const current = anchor.dataset.value ?? "";
  const options = detailSelectOptions(column, current);
  if (
    payload &&
    isAutonomousTaskSheet(payload) &&
    (column.column_id === "status" || column.name === "状态")
  ) {
    const allowed = options.filter(
      (option) => option.value === current || canUserTransitionTaskStatus(current, option.value),
    );
    options.splice(0, options.length, ...allowed);
  }
  const element = document.createElement("div");
  const menuId = `detail-select-menu-${Date.now()}`;
  element.className = "cell-select-menu";
  element.id = menuId;
  element.setAttribute("role", "listbox");
  element.setAttribute("aria-label", `${column.name}选项`);
  anchor.setAttribute("aria-controls", menuId);
  anchor.setAttribute("aria-expanded", "true");
  const selectedIndex = Math.max(0, options.findIndex((option) => option.value === current));
  const buttons = options.map((option, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.id = `${menuId}-${index}`;
    button.className = "cell-select-option";
    button.dataset.value = option.value;
    button.textContent = option.label;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(index === selectedIndex));
    button.classList.toggle("is-selected", index === selectedIndex);
    button.addEventListener("mousedown", (event) => event.preventDefault());
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      closeDetailSelectMenu();
      anchor.dataset.value = option.value;
      anchor.textContent = option.label;
      anchor.dispatchEvent(new Event("change", { bubbles: true }));
    });
    element.appendChild(button);
    return button;
  });
  const onPointerDown = (event: PointerEvent): void => {
    const target = event.target as Node;
    if (!element.contains(target) && !anchor.contains(target)) closeDetailSelectMenu();
  };
  document.addEventListener("pointerdown", onPointerDown, true);
  document.body.appendChild(element);
  detailSelectMenu = { element, anchor, options, activeIndex: selectedIndex, onPointerDown };
  const rect = anchor.getBoundingClientRect();
  const width = Math.max(rect.width || 180, 180);
  element.style.width = `${width}px`;
  const height = Math.min(element.scrollHeight || 240, 240);
  const left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - width - 8));
  let top = rect.bottom + 3;
  if (top + height > window.innerHeight - 8) top = Math.max(8, rect.top - height - 3);
  element.style.left = `${left}px`;
  element.style.top = `${top}px`;
  buttons[selectedIndex]?.scrollIntoView?.({ block: "nearest" });
}

function moveDetailSelectMenu(delta: number): void {
  const menu = detailSelectMenu;
  if (!menu || menu.options.length === 0) return;
  menu.activeIndex = (menu.activeIndex + delta + menu.options.length) % menu.options.length;
  const buttons = Array.from(menu.element.querySelectorAll<HTMLButtonElement>(".cell-select-option"));
  buttons.forEach((button, index) => {
    const selected = index === menu.activeIndex;
    button.classList.toggle("is-selected", selected);
    button.setAttribute("aria-selected", String(selected));
  });
  menu.anchor.setAttribute("aria-activedescendant", buttons[menu.activeIndex]?.id ?? "");
  buttons[menu.activeIndex]?.scrollIntoView?.({ block: "nearest" });
}

function chooseDetailSelectMenu(): void {
  const menu = detailSelectMenu;
  if (!menu) return;
  const option = menu.options[menu.activeIndex];
  closeDetailSelectMenu();
  if (!option) return;
  menu.anchor.dataset.value = option.value;
  menu.anchor.textContent = option.label;
  menu.anchor.dispatchEvent(new Event("change", { bubbles: true }));
}

const FIELD_TYPES = [
  "text",
  "long_text",
  "select",
  "multi_select",
  "date",
  "number",
  "currency",
  "checkbox",
  "url",
  "wikilink",
  "ai",
  "formula",
  "relation",
  "lookup",
  "rollup",
  "attachment",
];

function nextColumnId(): string {
  const existing = new Set(
    (payload?.schema.columns ?? []).map((column) => column.column_id)
  );
  let index = (payload?.schema.columns.length ?? 0) + 1;
  while (existing.has(`c_${index}`)) index += 1;
  return `c_${index}`;
}

function nextRowId(): string {
  const existing = new Set((payload?.rows ?? []).map((row) => row.row_id));
  let index = (payload?.rows.length ?? 0) + 1;
  while (existing.has(`row_${index}`)) index += 1;
  return `row_${index}`;
}

function insertNewRow(
  initialValues: Record<string, unknown> = {},
  switchToTableIfEmpty = false
): void {
  if (!payload) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  const rowId = nextRowId();
  const row: Record<string, unknown> = { row_id: rowId, ...initialValues };
  if (
    switchToTableIfEmpty &&
    activeRenderMode !== "table" &&
    (payload.rows.length === 0 || activeRenderMode === "dashboard")
  ) {
    applyRenderMode("table");
  }
  pendingFocusRowId = rowId;
  const redoOps = [{ op: "insert_rows", rows: [row] }];
  const undoOps = [{ op: "delete_rows", row_ids: [rowId] }];
  saveOps(redoOps, "已新增一行", {
    label: "新增行",
    undoOps,
    redoOps,
  });
}

function fieldTypeOptions(selected: string): string {
  return FIELD_TYPES.map(
    (type) =>
      `<option value="${type}"${type === selected ? " selected" : ""}>${escapeText(
        fieldTypeLabel(type)
      )}</option>`
  ).join("");
}

function buildFieldsPanel(): void {
  if (!payload) return;
  const columns = payload.schema.columns;
  const draft = fieldDraft;
  const editing = draft?.mode === "edit"
    ? columns.find((column) => column.column_id === draft.columnId)
    : undefined;
  const draftName = editing?.name ?? "";
  const draftType = editing?.type ?? "text";
  const draftOptions = Array.isArray(editing?.options)
    ? editing.options.join("、")
    : "";
  const draftFormula = editing?.formula ?? "";
  const rawAi = editing?.ai as unknown;
  const draftAiPrompt =
    typeof rawAi === "string"
      ? rawAi
      : rawAi && typeof rawAi === "object"
        ? String(
            (rawAi as Record<string, unknown>).prompt ??
              (rawAi as Record<string, unknown>).instruction ??
              ""
          )
        : "";
  const relationConfig =
    editing?.relation && typeof editing.relation === "object"
      ? (editing.relation as Record<string, unknown>)
      : {};
  const lookupConfig =
    editing?.lookup && typeof editing.lookup === "object"
      ? (editing.lookup as Record<string, unknown>)
      : {};
  const rollupConfig =
    editing?.rollup && typeof editing.rollup === "object"
      ? (editing.rollup as Record<string, unknown>)
      : {};
  const relationTable = String(relationConfig.table_path ?? "");
  const relationDisplay = String(relationConfig.display_column ?? "");
  const relationColumn = String(
    lookupConfig.relation_column ?? rollupConfig.relation_column ?? ""
  );
  const targetColumn = String(
    lookupConfig.target_column ?? rollupConfig.target_column ?? ""
  );
  const aggregate = String(rollupConfig.aggregate ?? "sum");
  const configClass = (types: string[]): string =>
    types.includes(String(draftType)) ? " is-visible" : "";
  const form = draft
    ? `<div class="field-form">
        <div class="field-form-title">${draft.mode === "add" ? "新增字段" : "编辑字段"}</div>
        <div class="field-form-row">
          <label for="field-name">名称</label>
          <input id="field-name" value="${escapeAttr(draftName)}" placeholder="字段名称" />
        </div>
        <div class="field-form-row">
          <label for="field-type">类型</label>
          <select id="field-type">${fieldTypeOptions(draftType)}</select>
        </div>
        <div class="field-form-row field-config${configClass([
          "select",
          "multi_select",
        ])}">
          <label for="field-options">选项</label>
          <input id="field-options" value="${escapeAttr(
            draftOptions
          )}" placeholder="多个选项用逗号或顿号分隔" />
        </div>
        <div class="field-form-row field-config${configClass(["formula"])}">
          <label for="field-formula">公式</label>
          <input id="field-formula" value="${escapeAttr(
            draftFormula
          )}" placeholder="如 =单价 * 数量" />
        </div>
        <div class="field-form-row field-config${configClass(["ai"])}">
          <label for="field-ai">AI 提示</label>
          <input id="field-ai" value="${escapeAttr(
            draftAiPrompt
          )}" placeholder="填写 AI 生成规则或提示词" />
        </div>
        <div class="field-form-row field-config${configClass([
          "relation",
        ])}">
          <label for="field-relation-table">关联表</label>
          <input id="field-relation-table" value="${escapeAttr(
            relationTable
          )}" placeholder="suppliers.qtable.json" />
        </div>
        <div class="field-form-row field-config${configClass([
          "relation",
        ])}">
          <label for="field-relation-display">显示列</label>
          <input id="field-relation-display" value="${escapeAttr(
            relationDisplay
          )}" placeholder="name" />
        </div>
        <div class="field-form-row field-config${configClass([
          "lookup",
          "rollup",
        ])}">
          <label for="field-relation-column">关联列</label>
          <input id="field-relation-column" value="${escapeAttr(
            relationColumn
          )}" placeholder="关联列 ID" />
        </div>
        <div class="field-form-row field-config${configClass([
          "lookup",
          "rollup",
        ])}">
          <label for="field-target-column">目标列</label>
          <input id="field-target-column" value="${escapeAttr(
            targetColumn
          )}" placeholder="目标列 ID 或名称" />
        </div>
        <div class="field-form-row field-config${configClass(["rollup"])}">
          <label for="field-aggregate">聚合</label>
          <select id="field-aggregate">${["sum", "avg", "min", "max", "count"]
            .map(
              (item) =>
                `<option value="${item}"${
                  item === aggregate ? " selected" : ""
                }>${escapeText(aggregateLabel(item))}</option>`
            )
            .join("")}</select>
        </div>
        <div class="field-form-actions">
          <button class="field-cancel" type="button" data-field-cancel>取消</button>
          <button class="field-save" type="button" data-field-save>保存字段</button>
        </div>
      </div>`
    : "";
  const items = columns
    .map(
      (column) => `<div class="field-item">
        <div class="field-item-main" title="字段 ID: ${escapeAttr(column.column_id)}">
          <span class="field-name">${escapeText(column.name)}</span>
          <span class="field-type">${escapeText(fieldTypeLabel(String(column.type)))}</span>
        </div>
        <div class="field-item-actions">
          ${
            column.type === "ai"
              ? `<button type="button" data-ai-fill="${escapeAttr(
                  column.column_id
                )}"${aiFillBusy === column.column_id ? " disabled" : ""}>${
                  aiFillBusy === column.column_id ? "生成中…" : "生成"
                }</button>`
              : ""
          }
          <button type="button" data-field-edit="${escapeAttr(
            column.column_id
          )}">编辑</button>
          <button type="button" data-field-delete="${escapeAttr(
            column.column_id
          )}"${columns.length <= 1 ? ' disabled title="表格至少保留一列"' : ""}>删除</button>
        </div>
      </div>`
    )
    .join("");
  fieldPanelEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">字段</span>
      <span class="sheet-drawer-subtitle">${columns.length} 列</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="drawer-body">
      ${form}
      <button class="field-add" type="button" data-field-add>+ 新增字段</button>
      ${items || '<div class="ai-empty">尚未声明字段。</div>'}
    </div>
  `;
}

function nextViewId(): string {
  const existing = new Set(currentViews().map((view) => view.view_id));
  let index = currentViews().length + 1;
  while (existing.has(`view_${index}`)) index += 1;
  return `view_${index}`;
}

function viewColumnOptions(selected: string, blankLabel: string): string {
  const columns = payload?.schema.columns ?? [];
  return (
    `<option value="">${blankLabel}</option>` +
    columns
      .map(
        (column) =>
          `<option value="${escapeAttr(column.column_id)}"${
            column.column_id === selected ? " selected" : ""
          }>${escapeText(column.name)}</option>`
      )
      .join("")
  );
}

function filterOperatorOptions(selected: string): string {
  const options: Array<[string, string]> = [
    ["eq", "等于"],
    ["ne", "不等于"],
    ["contains", "包含"],
    ["not_contains", "不包含"],
    ["gt", "大于"],
    ["gte", "大于等于"],
    ["lt", "小于"],
    ["lte", "小于等于"],
    ["is_empty", "为空"],
    ["is_not_empty", "不为空"],
    ["in", "属于"],
    ["not_in", "不属于"],
  ];
  return options
    .map(
      ([value, label]) =>
        `<option value="${value}"${
          value === selected ? " selected" : ""
        }>${label}</option>`
    )
    .join("");
}

function viewFilterRow(filter?: SheetFilter): string {
  return `<div class="view-filter-row">
    <select class="filter-column" aria-label="筛选字段">${viewColumnOptions(
      filter?.column ?? "",
      "选择字段"
    )}</select>
    <select class="filter-op" aria-label="筛选条件">${filterOperatorOptions(
      String(filter?.op ?? "eq")
    )}</select>
    <input class="filter-value" value="${escapeAttr(
      filter?.value === undefined || filter?.value === null
        ? ""
        : String(filter.value)
    )}" placeholder="值" aria-label="筛选值" />
    <button type="button" data-remove-filter aria-label="移除筛选">×</button>
  </div>`;
}

function buildViewsPanel(): void {
  if (!payload) return;
  const views = currentViews();
  const draft = viewDraft;
  const editing = draft?.mode === "edit"
    ? views.find((view) => view.view_id === draft.viewId)
    : undefined;
  const viewName = editing?.name ?? "新视图";
  const viewType = normalizeRenderMode(editing?.type);
  const groupBy = String(editing?.group_by ?? "");
  const titleColumn = String(editing?.title_column ?? "");
  const startColumn = String(editing?.start_column ?? "");
  const endColumn = String(editing?.end_column ?? "");
  const measureColumn = String(editing?.measure_column ?? "");
  const cardFields = Array.isArray(editing?.card_fields)
    ? editing.card_fields.join(", ")
    : "";
  const filters = Array.isArray(editing?.filters) ? editing.filters : [];
  const sortColumn = editing?.sort?.column ?? "";
  const sortDirection = editing?.sort?.direction ?? "asc";
  const viewConfigClass = (modes: SheetRenderMode[]): string =>
    modes.includes(viewType) ? " is-visible" : "";
  const form = draft
    ? `<div class="field-form">
        <div class="field-form-title">${draft.mode === "add" ? "新建视图" : "编辑视图"}</div>
        <div class="field-form-row">
          <label for="view-name">名称</label>
          <input id="view-name" value="${escapeAttr(viewName)}" placeholder="视图名称" />
        </div>
        <div class="field-form-row">
          <label for="view-type">类型</label>
          <select id="view-type">
            ${[
              ["table", "主表格"],
              ["kanban", "看板泳道"],
              ["gantt", "甘特时间线"],
              ["dashboard", "汇总仪表盘"],
              ["gallery", "画廊与血缘"],
            ]
              .map(
                ([value, label]) =>
                  `<option value="${value}"${
                    value === viewType ? " selected" : ""
                  }>${label}</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field-form-row view-config${viewConfigClass([
          "kanban",
          "gantt",
          "dashboard",
          "gallery",
        ])}">
          <label for="view-group">分组列</label>
          <select id="view-group">${viewColumnOptions(groupBy, "自动 / 不分组")}</select>
        </div>
        <div class="field-form-row view-config${viewConfigClass([
          "kanban",
          "gantt",
          "gallery",
        ])}">
          <label for="view-title">标题列</label>
          <select id="view-title">${viewColumnOptions(titleColumn, "自动")}</select>
        </div>
        <div class="field-form-row view-config${viewConfigClass(["gantt"])}">
          <label for="view-start">开始列</label>
          <select id="view-start">${viewColumnOptions(startColumn, "自动")}</select>
        </div>
        <div class="field-form-row view-config${viewConfigClass(["gantt"])}">
          <label for="view-end">结束列</label>
          <select id="view-end">${viewColumnOptions(endColumn, "自动")}</select>
        </div>
        <div class="field-form-row view-config${viewConfigClass(["dashboard"])}">
          <label for="view-measure">度量列</label>
          <select id="view-measure">${viewColumnOptions(measureColumn, "自动")}</select>
        </div>
        <div class="field-form-row view-config${viewConfigClass([
          "kanban",
          "gallery",
        ])}">
          <label for="view-cards">卡片字段</label>
          <input id="view-cards" value="${escapeAttr(
            cardFields
          )}" placeholder="字段名称或 ID，逗号分隔" />
        </div>
        <div class="view-filter-section">
          <div class="view-filter-heading">
            <span>筛选条件</span>
            <button type="button" data-add-filter>+ 添加</button>
          </div>
          <div id="view-filter-rows">${filters.map(viewFilterRow).join("")}</div>
        </div>
        <div class="field-form-row">
          <label for="view-sort-column">排序</label>
          <div class="view-sort-row">
            <select id="view-sort-column">${viewColumnOptions(
              sortColumn,
              "不排序"
            )}</select>
            <select id="view-sort-direction">
              <option value="asc"${
                sortDirection === "asc" ? " selected" : ""
              }>升序</option>
              <option value="desc"${
                sortDirection === "desc" ? " selected" : ""
              }>降序</option>
            </select>
          </div>
        </div>
        <div class="field-form-actions">
          <button class="field-cancel" type="button" data-view-cancel>取消</button>
          <button class="field-save" type="button" data-view-save>保存视图</button>
        </div>
      </div>`
    : "";
  const items = views
    .map(
      (view) => `<div class="view-item">
        <div class="view-item-main">
          <span class="view-item-name">${escapeText(view.name)}</span>
          <span class="view-item-type">${escapeText(
            viewTypeLabel(normalizeRenderMode(view.type))
          )}${view.view_id === activeView ? " · 当前" : ""}</span>
        </div>
        <div class="view-item-actions">
          <button type="button" data-view-edit="${escapeAttr(
            view.view_id
          )}">编辑</button>
          <button type="button" data-view-delete="${escapeAttr(
            view.view_id
          )}"${views.length <= 1 ? " disabled" : ""}>删除</button>
        </div>
      </div>`
    )
    .join("");
  viewPanelEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">视图</span>
      <span class="sheet-drawer-subtitle">${views.length} 个</span>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="drawer-body">
      ${form}
      <button class="field-add" type="button" data-view-add-panel>+ 新建视图</button>
      ${items}
    </div>
  `;
}

function openViewPanel(mode: "manage" | "add" | "edit", viewId = ""): void {
  if (!payload) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  viewDraft =
    mode === "manage"
      ? null
      : {
          mode: mode === "add" ? "add" : "edit",
          viewId: mode === "add" ? nextViewId() : viewId,
        };
  buildViewsPanel();
  openDrawer("views");
  if (mode !== "manage") {
    window.setTimeout(() => {
      const input = viewPanelEl.querySelector<HTMLInputElement>("#view-name");
      input?.focus();
      input?.select();
    }, 40);
  }
}

function stripAiBracketCitations(raw: string): string {
  return raw
    .replace(/^\s*\[(neutral|thinking|happy|curious|serious|excited|confused|surprised|empathetic|focused|calm|sad|angry|warm)\]\s*/i, "")
    .replace(/\[EMOTION[^\]]*\]\s*/gi, "")
    .replace(/(?<![a-zA-Z0-9_)\]])\s*\[(?:\d+(?:\.\d+)*(?:\s*[,;、，\-–—]\s*\d+(?:\.\d+)*)*)\](?!\()/g, "")
    .replace(/\s*【\d+†[^】]+】/g, "")
    .replace(/ ([。，；：）、])/g, "$1");
}

function renderInlineAiMarkdown(raw: string): string {
  const escaped = escapeText(raw);
  return escaped
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
}

function renderAiMarkdown(raw: string): string {
  const text = stripAiBracketCitations(raw || "").replace(/\r\n/g, "\n").trim();
  if (!text) return "";
  const lines = text.split("\n");
  const blocks: string[] = [];
  let inCode = false;
  let codeLines: string[] = [];
  let listItems: string[] = [];
  let paraLines: string[] = [];

  const flushPara = () => {
    if (paraLines.length === 0) return;
    blocks.push(`<p>${paraLines.map((l) => renderInlineAiMarkdown(l)).join("<br/>")}</p>`);
    paraLines = [];
  };
  const flushList = () => {
    if (listItems.length === 0) return;
    blocks.push(`<ul>${listItems.map((i) => `<li>${renderInlineAiMarkdown(i)}</li>`).join("")}</ul>`);
    listItems = [];
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed.startsWith("```")) {
      if (!inCode) {
        flushPara();
        flushList();
        inCode = true;
        codeLines = [];
      } else {
        blocks.push(`<pre><code>${escapeText(codeLines.join("\n"))}</code></pre>`);
        inCode = false;
        codeLines = [];
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }
    if (!trimmed) {
      flushPara();
      flushList();
      continue;
    }
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushPara();
      flushList();
      blocks.push(`<h4>${renderInlineAiMarkdown(headingMatch[2])}</h4>`);
      continue;
    }
    const listMatch = trimmed.match(/^(?:[-*•]|\d+\.)\s+(.+)$/);
    if (listMatch) {
      flushPara();
      listItems.push(listMatch[1]);
      continue;
    }
    flushList();
    paraLines.push(line);
  }
  if (inCode && codeLines.length > 0) {
    blocks.push(`<pre><code>${escapeText(codeLines.join("\n"))}</code></pre>`);
  }
  flushPara();
  flushList();
  return blocks.join("");
}

const AI_QUICK_PROMPTS = [
  { label: "设计表头与示例数据", prompt: "请帮我为这张表格设计合理的字段列，并生成 5 条高质量示例数据" },
  { label: "按关键列汇总分析", prompt: "请按当前表格的关键维度做一份简明汇总分析，指出核心趋势" },
  { label: "检查缺失与异常值", prompt: "请检查当前表格中的缺失值、重复项或明显异常数据，并给出修复建议" },
];

function buildAiPanel(): void {
  aiPanelEl.innerHTML = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">协同 ⌘J</span>
      <span class="sheet-drawer-subtitle" id="ai-context-label">未选择</span>
      <button class="ai-clear-btn hidden" id="ai-clear-button" type="button" title="清空当前会话">清空</button>
      <button class="sheet-drawer-close" type="button" data-close-drawer aria-label="关闭">×</button>
    </div>
    <div class="ai-messages" id="ai-messages">
      <div class="ai-empty">
        <div>选中单元格或整行，描述你想做的修改。AI 会先给出回答；表结构与数据变更会进入提案队列，确认后落盘。</div>
        <div class="ai-empty-chips">
          ${AI_QUICK_PROMPTS.map(
            (item, idx) =>
              `<button class="ai-chip-btn" type="button" data-ai-quick="${idx}">${escapeText(item.label)}</button>`
          ).join("")}
        </div>
      </div>
    </div>
    <div class="ai-composer">
      <textarea id="ai-input" rows="1" placeholder="描述你想做的修改… (Enter 发送，Shift+Enter 换行)"></textarea>
      <button class="ai-send" id="ai-send" type="button">发送</button>
    </div>
  `;
  const sendButton = aiPanelEl.querySelector<HTMLButtonElement>("#ai-send");
  const clearButton = aiPanelEl.querySelector<HTMLButtonElement>("#ai-clear-button");
  const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
  if (sendButton) sendButton.addEventListener("click", sendAiPrompt);
  if (clearButton) {
    clearButton.addEventListener("click", () => {
      if (aiBusy) return;
      aiHistory = [];
      aiBubbleEl = null;
      aiStreamEl = null;
      aiStreamBuffer = "";
      aiStatusEl = null;
      buildAiPanel();
    });
  }
  aiPanelEl.querySelectorAll<HTMLButtonElement>("[data-ai-quick]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.aiQuick ?? -1);
      const item = AI_QUICK_PROMPTS[idx];
      if (!item || !input) return;
      input.value = item.prompt;
      input.focus();
      if (hostAvailable && !aiBusy) {
        sendAiPrompt();
      }
    });
  });
  if (input) {
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendAiPrompt();
      }
    });
  }
  updateAiContextLabel();
}

function openAddFieldDrawer(): void {
  if (!payload) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  fieldDraft = { mode: "add", columnId: nextColumnId() };
  buildFieldsPanel();
  openDrawer("fields");
  window.setTimeout(() => {
    fieldPanelEl.querySelector<HTMLInputElement>("#field-name")?.focus();
  }, 40);
}

function openEditFieldDrawer(columnId: string): void {
  if (!payload || !columnId) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  fieldDraft = { mode: "edit", columnId };
  buildFieldsPanel();
  openDrawer("fields");
  window.setTimeout(() => {
    const input = fieldPanelEl.querySelector<HTMLInputElement>("#field-name");
    input?.focus();
    input?.select();
  }, 40);
}

function openAiPanelWithPrefill(prefill?: string): void {
  if (!payload) return;
  if (hostAvailable) {
    postToHost({
      type: "sheet.open_ai_drawer",
      prompt: prefill ?? "",
      toggle: false,
      handled_locally: true,
    });
  }
  if (!aiPanelEl.querySelector("#ai-input")) buildAiPanel();
  openDrawer("ai");
  const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
  if (input) {
    if (prefill) input.value = prefill;
    window.setTimeout(() => {
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }, 40);
  }
}

function aiMessagesEl(): HTMLElement | null {
  return aiPanelEl.querySelector<HTMLElement>("#ai-messages");
}

function appendAiMessage(
  text: string,
  role: "user" | "system" | "assistant"
): HTMLElement | null {
  const messages = aiMessagesEl();
  if (!messages) return null;
  const empty = messages.querySelector(".ai-empty");
  if (empty) empty.remove();
  aiPanelEl.querySelector<HTMLElement>("#ai-clear-button")?.classList.remove("hidden");
  const item = document.createElement("div");
  item.className = `ai-message ${role}`;
  item.textContent = text;
  messages.appendChild(item);
  messages.scrollTop = messages.scrollHeight;
  return item;
}

function updateAiContextLabel(): void {
  const label = aiPanelEl.querySelector<HTMLElement>("#ai-context-label");
  if (!label) return;
  const selection = currentSelection();
  if (selection.row_ids.length === 0) {
    label.textContent = "未选择";
    return;
  }
  const column = selection.column_ids[0] ?? "";
  label.textContent = `${selection.row_ids[0]}${column ? ` · ${column}` : ""}`;
}

function setAiBusy(busy: boolean): void {
  aiBusy = busy;
  const button = aiPanelEl.querySelector<HTMLButtonElement>("#ai-send");
  if (button) {
    button.disabled = busy;
    button.textContent = busy ? "生成中…" : "发送";
  }
}

function startAssistantBubble(): void {
  const bubble = appendAiMessage("", "assistant");
  if (!bubble) return;
  bubble.classList.add("is-streaming");
  const status = document.createElement("div");
  status.className = "ai-status";
  status.textContent = "正在思考…";
  const text = document.createElement("div");
  text.className = "ai-text";
  bubble.appendChild(status);
  bubble.appendChild(text);
  aiBubbleEl = bubble;
  aiStatusEl = status;
  aiStreamEl = text;
  aiStreamBuffer = "";
}

let lastPresentationSnapshot: { payload: SheetPresentationPayload; text: string } | null = null;
let aiRequestScopeKey = "";
let aiRequestSheetPath = "";

function currentDataScope(): SheetDataScope {
  return {
    ...grid.getScopeState(),
    has_unsaved_edits: dirty,
  };
}

function scopeKeyFor(scope: SheetDataScope): string {
  return JSON.stringify({
    filters: scope.filters,
    search: scope.search,
    row_ids: scope.row_ids,
    view: activeView,
  });
}

function finishAssistantBubble(
  message: string,
  ok: boolean,
  diffStaged = false,
  presentation?: SheetPresentationPayload | null,
  staleScope = false
): void {
  if (!aiBubbleEl) startAssistantBubble();
  if (!aiBubbleEl) return;
  if (aiStatusEl) {
    aiStatusEl.remove();
    aiStatusEl = null;
  }
  const finalRaw = (message || aiStreamBuffer).trim();
  if (staleScope && ok) {
    const staleNotice = document.createElement("div");
    staleNotice.className = "ai-pres-stale";
    staleNotice.textContent = "筛选条件已变更，本轮结果为变更前口径；如需按当前筛选重算请重新提问。";
    aiBubbleEl.appendChild(staleNotice);
  }
  if (ok && isValidPresentation(presentation)) {
    if (aiStreamEl) {
      aiStreamEl.textContent = "";
      aiStreamEl.classList.add("hidden");
    }
    const viewEl = createPresentationView(
      presentation,
      finalRaw,
      {
        onFocusRows: (rowIds, label) => {
          if (rowIds.length === 0) return;
          if (aiRequestSheetPath && payload && payload.sheet_path !== aiRequestSheetPath) return;
          grid.setRowIdFilter(rowIds);
          aiFilterActive = true;
          aiFilterLabel = label ? `${label}（${rowIds.length} 条）` : `已定位 ${rowIds.length} 条原行`;
          updateStatus();
          toast(`已定位 ${rowIds.length} 条原行`);
        },
        onFollowUpPrompt: (followPrompt) => {
          const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
          if (input) {
            input.value = followPrompt;
            sendAiPrompt();
          }
        },
        onCopyMarkdown: (md) => {
          if (navigator.clipboard?.writeText) {
            navigator.clipboard.writeText(md).then(
              () => toast("已复制到剪贴板"),
              () => toast("复制失败")
            );
          } else {
            toast("当前环境不支持剪贴板复制");
          }
        },
        onToast: toast,
      },
      lastPresentationSnapshot
    );
    aiBubbleEl.appendChild(viewEl);
    lastPresentationSnapshot = { payload: presentation, text: finalRaw };
  } else if (aiStreamEl) {
    if (!finalRaw) {
      aiStreamEl.textContent = ok ? "已完成。" : "生成失败。";
    } else if (ok) {
      aiStreamEl.innerHTML = renderAiMarkdown(finalRaw);
    } else {
      aiStreamEl.textContent = finalRaw;
    }
  }
  if (ok && diffStaged) {
    const cta = document.createElement("button");
    cta.type = "button";
    cta.className = "ai-proposal-cta";
    cta.textContent = "查看并应用提案 →";
    cta.addEventListener("click", () => {
      openDrawer("proposals");
      requestProposals();
    });
    aiBubbleEl.appendChild(cta);
  }
  aiBubbleEl.classList.remove("is-streaming");
  aiBubbleEl.classList.toggle("is-error", !ok);
  aiBubbleEl = null;
  aiStreamEl = null;
  aiStreamBuffer = "";
}

function sendAiPrompt(): void {
  const input = aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input");
  const prompt = input?.value.trim() ?? "";
  if (!prompt) {
    toast("先输入你想让 AI 做什么");
    return;
  }
  if (aiBusy) {
    toast("上一轮还在生成，请稍候");
    return;
  }
  if (!payload) return;
  if (!hostAvailable) {
    toast("需要桌面宿主连接才能使用表内 AI");
    return;
  }
  const history = aiHistory.slice(-8);
  aiRequestId = `ai_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  appendAiMessage(prompt, "user");
  aiHistory.push({ role: "user", content: prompt });
  startAssistantBubble();
  setAiBusy(true);
  const dataScope = currentDataScope();
  aiRequestScopeKey = scopeKeyFor(dataScope);
  aiRequestSheetPath = payload.sheet_path;
  postToHost({
    type: "sheet.ask_ai",
    request_id: aiRequestId,
    sheet_path: payload.sheet_path,
    base_revision: payload.revision,
    prompt,
    selection: currentSelection(),
    data_scope: dataScope,
    sample_rows: grid.getSampleRows(8),
    active_view: activeView,
    history,
  });
  if (input) {
    input.value = "";
    input.focus();
  }
}

function updateToolsBadge(): void {
  const scriptTotal = scriptPayload.scripts.length + scriptPayload.recipes.length;
  if (scriptTotal > 0) {
    toolsBadgeEl.textContent = String(scriptTotal);
    toolsBadgeEl.classList.remove("hidden");
  } else {
    toolsBadgeEl.textContent = "";
    toolsBadgeEl.classList.add("hidden");
  }
}

function updateProposalsButton(): void {
  const count = proposals.length;
  proposalsButton.textContent = count ? `AI 提案 · ${count}` : "AI 提案";
  proposalsButton.classList.toggle("has-proposals", count > 0);
  proposalsButton.classList.toggle("hidden", count === 0);
  proposalsMenuMetaEl.textContent = count > 0 ? `${count} 待审阅` : "";
  emitToolbarState();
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

function fillAIColumn(columnId: string): void {
  if (!payload || !columnId) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  if (aiFillBusy) {
    toast("已有 AI 列正在生成");
    return;
  }
  if (!hostAvailable) {
    toast("需要桌面宿主连接才能生成 AI 列");
    return;
  }
  aiFillBusy = columnId;
  buildFieldsPanel();
  const selection = currentSelection();
  toast("正在生成 AI 列…");
  postToHost({
    type: "sheet.ai_fill",
    sheet_path: payload.sheet_path,
    base_revision: payload.revision,
    column_id: columnId,
    row_ids: selection.row_ids,
    limit: 20,
  });
}

function saveOps(
  ops: Array<Record<string, unknown>>,
  successMessage = "已保存",
  history?: HistoryEntry,
  historyMode: "push" | "undo" | "redo" = "push"
): boolean {
  if (!payload) return false;
  if (readOnly) {
    toast("当前为只读视图");
    return false;
  }
  if (saveBusy) {
    toast("正在保存，请稍候");
    return false;
  }
  const invalidTaskStatus = findInvalidTaskStatusOps(payload, ops);
  if (invalidTaskStatus) {
    toast(invalidTaskStatus);
    return false;
  }
  if (!hostAvailable) {
    toast("需要桌面宿主连接才能编辑");
    return false;
  }
  saveBusy = true;
  pendingHistory = history ? { entry: history, mode: historyMode } : null;
  toast("正在保存…");
  postToHost({
    type: "sheet.save_ops",
    sheet_path: payload.sheet_path,
    base_revision: payload.revision,
    ops,
  });
  // Keep the message available to the save-result handler for one turn.
  pendingSaveMessage = successMessage;
  return true;
}

function applyBulkUpdates(
  updates: Array<{ rowId: string; columnId: string; value: unknown }>,
  label: string
): void {
  if (!payload || updates.length === 0) return;
  const rows = new Map(payload.rows.map((row) => [row.row_id, row] as const));
  const changes: Array<{
    row_id: string;
    column_id: string;
    oldValue: unknown;
    newValue: unknown;
  }> = [];
  for (const update of updates) {
    const row = rows.get(update.rowId);
    if (!row) continue;
    const oldValue = row[update.columnId];
    if (JSON.stringify(oldValue) === JSON.stringify(update.value)) continue;
    changes.push({
      row_id: update.rowId,
      column_id: update.columnId,
      oldValue,
      newValue: update.value,
    });
  }
  if (changes.length === 0) return;
  const redoOps = [
    {
      op: "update_cells",
      cells: changes.map((change) => ({
        row_id: change.row_id,
        column_id: change.column_id,
        value: change.newValue,
      })),
    },
  ];
  const undoOps = [
    {
      op: "update_cells",
      cells: changes.map((change) => ({
        row_id: change.row_id,
        column_id: change.column_id,
        value: change.oldValue ?? "",
      })),
    },
  ];
  saveOps(redoOps, `已${label}`, {
    label,
    undoOps,
    redoOps,
  });
}

function updateUndoButtons(): void {
  undoButton.disabled = undoStack.length === 0 || saveBusy;
  redoButton.disabled = redoStack.length === 0 || saveBusy;
  emitToolbarState();
}

function undoLast(): void {
  if (saveBusy) return;
  const entry = undoStack.pop();
  if (!entry) return;
  if (!saveOps(entry.undoOps, `已撤销：${entry.label}`, entry, "undo")) {
    undoStack.push(entry);
    updateUndoButtons();
  }
}

function redoLast(): void {
  if (saveBusy) return;
  const entry = redoStack.pop();
  if (!entry) return;
  if (!saveOps(entry.redoOps, `已重做：${entry.label}`, entry, "redo")) {
    redoStack.push(entry);
    updateUndoButtons();
  }
}

let pendingSaveMessage = "已保存";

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
  scriptsMenuMetaEl.textContent = total > 0 ? `${total}` : "";
  updateToolsBadge();
  emitToolbarState();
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
  const needsApproval = Boolean(script.needs_approval);
  const approving = scriptBusyKey === `approve:${key}`;
  const selected = selectedScriptKeys.has(key);
  const statusLine = scriptStatusLine(script);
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
        ${
          statusLine
            ? `<div class="script-status${needsApproval ? " needs-approval" : ""}">${escapeText(
                statusLine
              )}</div>`
            : ""
        }
        ${script.description ? `<div class="script-description">${escapeText(script.description)}</div>` : ""}
        ${params}
      </div>
      <div class="script-actions">
        ${
          kind === "script"
            ? `<button class="script-edit" type="button" data-edit-script="${escapeText(
                script.script_id
              )}"${busy ? " disabled" : ""}>编辑</button>`
            : ""
        }
        <button class="script-delete" type="button" data-delete-script="${escapeText(
          scriptKey
        )}" data-script-kind="${kind}"${busy ? " disabled" : ""}>删除</button>
        ${
          needsApproval
            ? `<button class="script-approve" type="button" data-approve-script="${escapeText(
                scriptKey
              )}" data-approve-kind="${kind}"${approving ? " disabled" : ""}>${
                approving ? "审批中…" : "审批"
              }</button>`
            : ""
        }
        ${
          kind === "script"
            ? `<button class="script-promote" type="button" data-promote-script="${escapeText(
                script.script_id
              )}"${busy || needsApproval ? " disabled" : ""}>升级为配方</button>`
            : ""
        }
        <button class="script-run" type="button" ${
          kind === "recipe"
            ? `data-run-recipe="${escapeText(script.recipe_slug)}"`
            : `data-run-script="${escapeText(script.script_id)}"`
        }${busy || needsApproval ? " disabled" : ""}>${
          busy ? "运行中…" : needsApproval ? "需审批" : "运行"
        }</button>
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

function nextScriptId(): string {
  const existing = new Set(scriptPayload.scripts.map((script) => script.script_id));
  let index = scriptPayload.scripts.length + 1;
  while (existing.has(`script_${index}`)) index += 1;
  return `script_${index}`;
}

function scriptEditorForm(): string {
  const draft = scriptDraft;
  if (!draft) return "";
  return `<div class="script-editor">
    <div class="field-form-title">${draft.mode === "add" ? "新建脚本" : "编辑脚本"}</div>
    <div class="field-form-row">
      <label for="script-name">名称</label>
      <input id="script-name" value="${escapeAttr(draft.name)}" placeholder="脚本名称" />
    </div>
    <div class="field-form-row">
      <label for="script-id">脚本 ID</label>
      <input id="script-id" value="${escapeAttr(
        draft.scriptId
      )}" placeholder="script_id"${draft.mode === "edit" ? " disabled" : ""} />
    </div>
    <div class="field-form-row">
      <label for="script-columns">预期列</label>
      <input id="script-columns" value="${escapeAttr(
        draft.expectedColumns
      )}" placeholder="名称, 金额" />
    </div>
    <div class="field-form-row">
      <label for="script-description">说明</label>
      <input id="script-description" value="${escapeAttr(
        draft.description
      )}" placeholder="可选" />
    </div>
    <textarea id="script-code" class="script-code" spellcheck="false" aria-label="脚本代码">${escapeText(
      draft.code
    )}</textarea>
    <div class="field-form-actions">
      <button class="field-cancel" type="button" data-cancel-script>取消</button>
      <button class="field-save" type="button" data-save-script>${
        draft.mode === "add" ? "创建脚本" : "保存脚本"
      }</button>
    </div>
  </div>`;
}

function startScriptEditor(mode: "add" | "edit", script?: SheetScriptInfo): void {
  if (!payload) return;
  if (readOnly) {
    toast("当前为只读视图");
    return;
  }
  scriptDraft =
    mode === "edit" && script
      ? {
          mode: "edit",
          scriptId: script.script_id,
          name: script.name,
          description: script.description,
          expectedColumns: script.expected_columns.join(", "),
          code: script.code ?? "",
        }
      : {
          mode: "add",
          scriptId: nextScriptId(),
          name: "新表格脚本",
          description: "",
          expectedColumns: "",
          code: `import json
import os

with open(json.loads(os.environ["QMX_INPUT_PATHS"])[0], encoding="utf-8") as handle:
    snapshot = json.load(handle)

out_dir = os.environ["QMX_OUT_DIR"]
with open(os.path.join(out_dir, "output_diff.json"), "w", encoding="utf-8") as handle:
    json.dump({"summary": "脚本结果", "ops": []}, handle, ensure_ascii=False)
`,
        };
  renderScripts();
}

function saveScriptDraft(): void {
  if (!payload || !scriptDraft || scriptBusyKey) return;
  const name =
    scriptPanelEl.querySelector<HTMLInputElement>("#script-name")?.value.trim() ?? "";
  const scriptId =
    (scriptPanelEl.querySelector<HTMLInputElement>("#script-id")?.value.trim() ?? "") ||
    scriptDraft.scriptId ||
    nextScriptId();
  const expectedColumns = (
    scriptPanelEl.querySelector<HTMLInputElement>("#script-columns")?.value ?? ""
  )
    .split(/[,，、]/)
    .map((item) => item.trim())
    .filter(Boolean);
  const description =
    scriptPanelEl.querySelector<HTMLInputElement>("#script-description")?.value.trim() ??
    "";
  const code =
    scriptPanelEl.querySelector<HTMLTextAreaElement>("#script-code")?.value ?? "";
  if (!name || !code.trim()) {
    toast("脚本名称和代码不能为空");
    return;
  }
  scriptBusyKey = `save:${scriptId}`;
  renderScripts();
  postToHost({
    type: "sheet.save_script",
    sheet_path: payload.sheet_path,
    script_id: scriptId,
    name,
    code,
    description,
    expected_columns: expectedColumns,
  });
}

function deleteScript(scriptKey: string, kind: "script" | "recipe"): void {
  if (!payload || scriptBusyKey) return;
  if (!window.confirm(`删除${kind === "recipe" ? "配方" : "脚本"}「${scriptKey}」？`)) {
    return;
  }
  scriptBusyKey = `delete:${kind}:${scriptKey}`;
  renderScripts();
  postToHost({
    type: "sheet.delete_script",
    sheet_path: payload.sheet_path,
    ...(kind === "recipe" ? { recipe_slug: scriptKey } : { script_id: scriptKey }),
  });
}

function renderScripts(): void {
  const header = `
    <div class="sheet-drawer-header">
      <span class="sheet-drawer-title">脚本配方</span>
      <span class="sheet-drawer-subtitle">${scriptPayload.scripts.length + scriptPayload.recipes.length} 个</span>
      <button class="script-new" type="button" data-new-script>+ 新建</button>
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
  const body = `${scriptEditorForm()}${
    sections.length
      ? `${batchBar}${lastResult}${sections.join("")}
       <button class="proposal-refresh" type="button" data-refresh-scripts>刷新脚本列表</button>
       <div class="script-hint">脚本在 Seatbelt 沙箱中运行，结果会进入 AI 提案队列。</div>`
      : `<div class="ai-empty">当前表还没有保存的脚本或匹配配方。</div>
       <button class="proposal-refresh" type="button" data-refresh-scripts>刷新脚本列表</button>`
  }`;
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
  if (script.needs_approval) {
    toast("脚本内容已变化，请先审批");
    return;
  }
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
  if (item.script.needs_approval) {
    batchFailed += 1;
    batchNotes.push(`${item.script.name}: 需要重新审批`);
    runNextBatchItem();
    return;
  }
  renderScripts();
  postRunScript(item.script, item.kind);
}

function approveScript(scriptKey: string, kind: "script" | "recipe"): void {
  if (!payload || !scriptKey || scriptBusyKey) return;
  const key = `${kind}:${scriptKey}`;
  scriptBusyKey = `approve:${key}`;
  renderScripts();
  postToHost({
    type: "sheet.approve_script",
    sheet_path: payload.sheet_path,
    ...(kind === "recipe" ? { recipe_slug: scriptKey } : { script_id: scriptKey }),
  });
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
    ["views", viewPanelEl],
  ];
  panels.forEach(([name, element]) => {
    const active = name === kind;
    element.classList.remove("hidden");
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
  closeDetailSelectMenu();
  activeDrawer = null;
  openDetailRowId = "";
  [rowDetailEl, fieldPanelEl, aiPanelEl, proposalPanelEl, scriptPanelEl, viewPanelEl].forEach(
    (element) => {
      element.classList.remove("is-open");
      element.setAttribute("aria-hidden", "true");
    }
  );
}

function toggleFieldsDrawer(): void {
  if (!payload) return;
  if (activeDrawer === "fields") {
    closeDrawers();
    return;
  }
  fieldDraft = null;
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
  window.setTimeout(() => {
    aiPanelEl.querySelector<HTMLTextAreaElement>("#ai-input")?.focus();
  }, 40);
}

function hideToast(): void {
  if (toastTimer) {
    window.clearTimeout(toastTimer);
    toastTimer = undefined;
  }
  toastEl.classList.remove("is-visible");
  toastEl.setAttribute("aria-hidden", "true");
}

function toast(message: string): void {
  toastEl.textContent = message;
  toastEl.classList.remove("hidden");
  toastEl.removeAttribute("aria-hidden");
  toastEl.classList.add("is-visible");
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    hideToast();
  }, 4200);
}

function bindToolbar(): void {
  searchEl.addEventListener("input", () => {
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      grid.setSearch(searchEl.value);
      if (activeRenderMode !== "table") {
        if (
          altSelectedRowId &&
          !grid.getRows().some((row) => row.row_id === altSelectedRowId)
        ) {
          altSelectedRowId = "";
        }
        renderAltView();
      }
      updateStatus();
      scheduleContextChanged();
    }, 160);
  });

  searchEl.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (searchEl.value) {
      event.preventDefault();
      if (searchTimer) window.clearTimeout(searchTimer);
      searchEl.value = "";
      grid.setSearch("");
      if (activeRenderMode !== "table") renderAltView();
      updateStatus();
      scheduleContextChanged();
    }
    searchEl.blur();
  });

  renderModeTabsEl.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>("[data-render-mode]");
    if (!target) return;
    const mode = normalizeRenderMode(target.dataset.renderMode);
    if (mode !== activeRenderMode) applyRenderMode(mode);
  });

  renderModeContextEl.addEventListener("click", (event) => {
    const targetEl = event.target as HTMLElement;
    if (targetEl.closest("[data-clear-ai-filter]")) {
      clearActiveAiFilter(true);
      return;
    }
    const target = targetEl.closest<HTMLElement>(
      "[data-toggle-lineage]"
    );
    if (!target) return;
    lineageOpen = !lineageOpen;
    renderAltView();
  });

  altViewRootEl.addEventListener("dragstart", (event) => {
    if (readOnly) return;
    const card = (event.target as HTMLElement).closest<HTMLElement>(".kanban-card");
    if (!card) return;
    const rowId = card.dataset.rowId ?? "";
    if (!rowId) return;
    card.classList.add("is-dragging");
    event.dataTransfer?.setData("text/plain", rowId);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
  });

  altViewRootEl.addEventListener("dragend", () => {
    altViewRootEl
      .querySelectorAll(".is-dragging")
      .forEach((node) => node.classList.remove("is-dragging"));
    altViewRootEl
      .querySelectorAll(".is-drop-target")
      .forEach((node) => node.classList.remove("is-drop-target"));
  });

  altViewRootEl.addEventListener("dragover", (event) => {
    if (readOnly) return;
    const lane = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-kanban-lane]"
    );
    if (!lane) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    lane.classList.add("is-drop-target");
  });

  altViewRootEl.addEventListener("dragleave", (event) => {
    const lane = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-kanban-lane]"
    );
    if (!lane) return;
    const related = event.relatedTarget as Node | null;
    if (!related || !lane.contains(related)) lane.classList.remove("is-drop-target");
  });

  altViewRootEl.addEventListener("drop", (event) => {
    if (readOnly) return;
    const lane = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-kanban-lane]"
    );
    if (!lane) return;
    event.preventDefault();
    lane.classList.remove("is-drop-target");
    const rowId =
      event.dataTransfer?.getData("text/plain") ||
      altViewRootEl.querySelector<HTMLElement>(".kanban-card.is-dragging")?.dataset
        .rowId ||
      "";
    const columnId = lane.dataset.groupColumn ?? "";
    const laneValue = lane.dataset.groupValue ?? "";
    if (!rowId || !columnId || !payload) return;
    const column = payload.schema.columns.find(
      (item) => item.column_id === columnId
    );
    const row = payload.rows.find((item) => item.row_id === rowId);
    if (!column || !row) return;
    const current = row[columnId];
    if (Array.isArray(current)) {
      if (current.map((item) => String(item)).includes(laneValue)) return;
    } else if (String(current ?? "") === laneValue) {
      return;
    }
    const isTaskStatusLane =
      isAutonomousTaskSheet(payload) &&
      (column.column_id === "status" || column.name === "状态");
    if (isTaskStatusLane && isRowRunningStatus(laneValue)) {
      altViewRootEl
        .querySelectorAll(".is-dragging")
        .forEach((node) => node.classList.remove("is-dragging"));
      if (isRowRunningStatus(current)) {
        toast("该自主任务正在执行中");
        return;
      }
      const draggedCard = altViewRootEl.querySelector<HTMLElement>(
        `.kanban-card[data-row-id="${rowId}"]`
      );
      draggedCard?.classList.add("is-pending-run");
      dispatchRowTask("run", rowId);
      return;
    }
    let next: unknown = laneValue === "未填写" ? "" : laneValue;
    if (column.type === "checkbox") next = laneValue === "已勾选";
    else if (column.type === "multi_select") next = laneValue ? [laneValue] : [];
    const redoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value: next }],
      },
    ];
    const undoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value: current ?? "" }],
      },
    ];
    saveOps(redoOps, `已移动到「${laneValue}」`, {
      label: "移动卡片",
      undoOps,
      redoOps,
    });
    altViewRootEl
      .querySelectorAll(".is-dragging")
      .forEach((node) => node.classList.remove("is-dragging"));
  });

  altViewRootEl.addEventListener("pointerdown", (event) => {
    if (readOnly || event.button !== 0) return;
    const bar = (event.target as HTMLElement).closest<HTMLElement>(".gantt-bar");
    if (!bar) return;
    const track = bar.closest<HTMLElement>(".gantt-row-track");
    const grid = bar.closest<HTMLElement>("[data-range-start]");
    if (!track || !grid) return;
    const startMs = Number(bar.dataset.startMs);
    const endMs = Number(bar.dataset.endMs);
    const rangeStart = Number(grid.dataset.rangeStart);
    const rangeEnd = Number(grid.dataset.rangeEnd);
    if (
      !Number.isFinite(startMs) ||
      !Number.isFinite(endMs) ||
      !Number.isFinite(rangeStart) ||
      !Number.isFinite(rangeEnd) ||
      rangeEnd <= rangeStart
    ) {
      return;
    }
    ganttDrag = {
      bar,
      track,
      pointerId: event.pointerId,
      startX: event.clientX,
      startMs,
      endMs,
      rangeStart,
      rangeEnd,
      trackWidth: Math.max(1, track.getBoundingClientRect().width),
      moved: false,
    };
    bar.setPointerCapture(event.pointerId);
    bar.classList.add("is-dragging");
    event.preventDefault();
  });

  altViewRootEl.addEventListener("pointermove", (event) => {
    const drag = ganttDrag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const deltaX = event.clientX - drag.startX;
    if (!drag.moved && Math.abs(deltaX) < 3) return;
    drag.moved = true;
    const totalMs = drag.rangeEnd - drag.rangeStart;
    const dayMs = 86_400_000;
    const deltaDays = Math.round((deltaX / drag.trackWidth) * (totalMs / dayMs));
    const duration = drag.endMs - drag.startMs;
    let nextStart = drag.startMs + deltaDays * dayMs;
    nextStart = Math.max(
      drag.rangeStart,
      Math.min(drag.rangeStart + totalMs - duration, nextStart)
    );
    const nextEnd = nextStart + duration;
    drag.bar.style.left = `${(((nextStart - drag.rangeStart) / totalMs) * 100).toFixed(2)}%`;
    drag.bar.style.width = `${Math.max(
      0.8,
      ((nextEnd - nextStart) / totalMs) * 100
    ).toFixed(2)}%`;
    drag.bar.dataset.pendingStartMs = String(nextStart);
    drag.bar.dataset.pendingEndMs = String(nextEnd);
  });

  const finishGanttDrag = (event: PointerEvent): void => {
    const drag = ganttDrag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    ganttDrag = null;
    drag.bar.classList.remove("is-dragging");
    try {
      drag.bar.releasePointerCapture(event.pointerId);
    } catch {
      // Pointer capture may already be released.
    }
    if (!drag.moved) return;
    suppressAltClickUntil = Date.now() + 350;
    const nextStart = Number(drag.bar.dataset.pendingStartMs);
    const nextEnd = Number(drag.bar.dataset.pendingEndMs);
    const grid = drag.bar.closest<HTMLElement>("[data-range-start]");
    const startColumn = grid?.dataset.startColumn ?? "";
    const endColumn = grid?.dataset.endColumn ?? "";
    const rowId = drag.bar.dataset.rowId ?? "";
    if (
      !rowId ||
      !startColumn ||
      !payload ||
      !Number.isFinite(nextStart) ||
      !Number.isFinite(nextEnd)
    ) {
      return;
    }
    const date = (value: number): string =>
      new Date(value).toISOString().slice(0, 10);
    const cells =
      endColumn && endColumn !== startColumn
        ? [
            { row_id: rowId, column_id: startColumn, value: date(nextStart) },
            { row_id: rowId, column_id: endColumn, value: date(nextEnd) },
          ]
        : [{ row_id: rowId, column_id: startColumn, value: date(nextStart) }];
    const row = payload.rows.find((item) => item.row_id === rowId);
    const undoOps = [
      {
        op: "update_cells",
        cells: cells.map((cell) => ({
          row_id: cell.row_id,
          column_id: cell.column_id,
          value: row?.[cell.column_id] ?? "",
        })),
      },
    ];
    const redoOps = [{ op: "update_cells", cells }];
    saveOps(redoOps, "已调整时间", {
      label: "调整甘特时间",
      undoOps,
      redoOps,
    });
  };

  altViewRootEl.addEventListener("pointerup", finishGanttDrag);
  altViewRootEl.addEventListener("pointercancel", (event) => {
    const drag = ganttDrag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    ganttDrag = null;
    drag.bar.classList.remove("is-dragging");
  });

  altViewRootEl.addEventListener("click", (event) => {
    if (Date.now() < suppressAltClickUntil) return;
    const target = event.target as HTMLElement;
    if (target.closest("[data-toggle-lineage]")) {
      lineageOpen = !lineageOpen;
      renderAltView();
      return;
    }
    if (target.closest("[data-toggle-dashboard-all-groups]")) {
      dashboardShowAllGroups = !dashboardShowAllGroups;
      renderAltView();
      return;
    }
    const openAtt = target.closest<HTMLElement>("[data-open-attachment]");
    if (openAtt) {
      event.preventDefault();
      event.stopPropagation();
      const assetId = (openAtt.dataset.openAttachment ?? "").trim();
      if (assetId) {
        postToHost({
          type: "sheet.open_attachment",
          asset_id: assetId,
          name: openAtt.dataset.attachmentName ?? assetId,
        });
      }
      return;
    }
    const detail = target.closest<HTMLElement>("[data-open-row]");
    if (detail) {
      event.stopPropagation();
      const rowId = detail.dataset.openRow ?? "";
      if (rowId) openRowDetail(rowId);
      return;
    }
    const altAction = target.closest<HTMLElement>("[data-alt-action]");
    if (altAction) {
      const action = altAction.dataset.altAction;
      if (action === "to-table") applyRenderMode("table");
      else if (action === "add-row") insertNewRow({}, true);
      else if (action === "add-col") openAddFieldDrawer();
      else if (action === "ask-ai") {
        openAiPanelWithPrefill("请帮我为这张表格设计合理的字段列并生成 5 条示例数据");
      }
      return;
    }
    const add = target.closest<HTMLElement>("[data-add-row]");
    if (add) {
      const row: Record<string, unknown> = {};
      const columnId = add.dataset.addRowColumn ?? "";
      const value = add.dataset.addRowValue ?? "";
      if (
        payload &&
        isAutonomousTaskSheet(payload) &&
        (columnId === "status" || payload.schema.columns.find((item) => item.column_id === columnId)?.name === "状态") &&
        value !== "待办"
      ) {
        toast("请先创建到「待办」泳道，再运行或推进任务。");
        return;
      }
      if (columnId && value && value !== "未填写") {
        const column = payload?.schema.columns.find(
          (item) => item.column_id === columnId
        );
        row[columnId] =
          column?.type === "checkbox"
            ? value === "已勾选"
            : column?.type === "multi_select"
              ? [value]
              : value;
      }
      insertNewRow(row, false);
      return;
    }
    const rowTarget = target.closest<HTMLElement>("[data-row-id]");
    if (!rowTarget) return;
    const rowId = rowTarget.dataset.rowId ?? "";
    if (!rowId) return;
    altSelectedRowId = rowId;
    scheduleContextChanged();
    if (activeRenderMode === "gallery") {
      renderAltView();
    } else {
      openRowDetail(rowId);
    }
  });

  altViewRootEl.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const target = (event.target as HTMLElement).closest<HTMLElement>("[data-row-id]");
    if (!target || target.closest("button")) return;
    event.preventDefault();
    target.click();
  });

  viewTabsEl.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    if (target.closest("[data-view-add]")) {
      openViewPanel("add");
      return;
    }
    if (target.closest("[data-view-manage]")) {
      openViewPanel("manage");
      return;
    }
    const viewTarget = target.closest<HTMLElement>("[data-view-id]");
    if (!viewTarget) return;
    applyView(viewTarget.dataset.viewId ?? "");
  });

  viewPanelEl.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    if (target.closest("[data-add-filter]")) {
      viewPanelEl
        .querySelector("#view-filter-rows")
        ?.insertAdjacentHTML("beforeend", viewFilterRow());
      return;
    }
    if (target.closest("[data-remove-filter]")) {
      target.closest(".view-filter-row")?.remove();
      return;
    }
    const add = target.closest<HTMLElement>("[data-view-add-panel]");
    if (add) {
      viewDraft = { mode: "add", viewId: nextViewId() };
      buildViewsPanel();
      window.setTimeout(() => {
        const input = viewPanelEl.querySelector<HTMLInputElement>("#view-name");
        input?.focus();
        input?.select();
      }, 20);
      return;
    }
    const edit = target.closest<HTMLElement>("[data-view-edit]");
    if (edit) {
      viewDraft = { mode: "edit", viewId: edit.dataset.viewEdit ?? "" };
      buildViewsPanel();
      window.setTimeout(() => {
        const input = viewPanelEl.querySelector<HTMLInputElement>("#view-name");
        input?.focus();
        input?.select();
      }, 20);
      return;
    }
    const cancel = target.closest<HTMLElement>("[data-view-cancel]");
    if (cancel) {
      viewDraft = null;
      buildViewsPanel();
      return;
    }
    const remove = target.closest<HTMLElement>("[data-view-delete]");
    if (remove) {
      const viewId = remove.dataset.viewDelete ?? "";
      const remaining = currentViews().filter((view) => view.view_id !== viewId);
      if (remaining.length === 0) {
        toast("至少保留一个视图");
        return;
      }
      if (!window.confirm(`删除视图「${
        currentViews().find((view) => view.view_id === viewId)?.name ?? viewId
      }」？`)) {
        return;
      }
      if (activeView === viewId) {
        activeView = remaining[0].view_id;
        activeRenderMode = normalizeRenderMode(remaining[0].type);
      }
      viewDraft = null;
      saveOps([{ op: "delete_view", view_id: viewId }], "已删除视图");
      return;
    }
    const save = target.closest<HTMLElement>("[data-view-save]");
    if (!save || !viewDraft || !payload) return;
    const name =
      viewPanelEl.querySelector<HTMLInputElement>("#view-name")?.value.trim() ??
      "";
    if (!name) {
      toast("视图名称不能为空");
      return;
    }
    const type = normalizeRenderMode(
      viewPanelEl.querySelector<HTMLSelectElement>("#view-type")?.value
    );
    const existing = viewDraft.mode === "edit"
      ? currentViews().find((view) => view.view_id === viewDraft?.viewId)
      : undefined;
    const view: Record<string, unknown> = {
      view_id: viewDraft.viewId,
      name,
      type,
      filters: existing?.filters ?? [],
    };
    const groupBy =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-group")?.value ?? "";
    const titleColumn =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-title")?.value ?? "";
    const startColumn =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-start")?.value ?? "";
    const endColumn =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-end")?.value ?? "";
    const measureColumn =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-measure")?.value ?? "";
    const cardFields = (
      viewPanelEl.querySelector<HTMLInputElement>("#view-cards")?.value ?? ""
    )
      .split(/[,，、]/)
      .map((item) => item.trim())
      .filter(Boolean);
    const filters: SheetFilter[] = [];
    viewPanelEl
      .querySelectorAll<HTMLElement>(".view-filter-row")
      .forEach((filterRow) => {
        const column =
          filterRow.querySelector<HTMLSelectElement>(".filter-column")?.value ?? "";
        const op =
          filterRow.querySelector<HTMLSelectElement>(".filter-op")?.value ?? "eq";
        const rawValue =
          filterRow.querySelector<HTMLInputElement>(".filter-value")?.value ?? "";
        if (!column) return;
        const filter: SheetFilter = { column, op };
        if (!["is_empty", "is_not_empty"].includes(op)) {
          filter.value =
            op === "in" || op === "not_in"
              ? rawValue
                  .split(/[,，、]/)
                  .map((item) => item.trim())
                  .filter(Boolean)
              : rawValue;
        }
        filters.push(filter);
      });
    const sortColumn =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-sort-column")?.value ?? "";
    const sortDirection =
      viewPanelEl.querySelector<HTMLSelectElement>("#view-sort-direction")?.value ===
      "desc"
        ? "desc"
        : "asc";
    view.filters = filters;
    if (sortColumn) view.sort = { column: sortColumn, direction: sortDirection };
    if (groupBy) view.group_by = groupBy;
    if (titleColumn) view.title_column = titleColumn;
    if (startColumn) view.start_column = startColumn;
    if (endColumn) view.end_column = endColumn;
    if (measureColumn) view.measure_column = measureColumn;
    if (cardFields.length > 0) view.card_fields = cardFields;
    activeView = viewDraft.viewId;
    activeRenderMode = type;
    saveOps([{ op: "set_view", view }], "已保存视图");
  });

  viewPanelEl.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLSelectElement) || target.id !== "view-type") return;
    const mode = normalizeRenderMode(target.value);
    const setVisible = (id: string, visible: boolean): void => {
      const node = viewPanelEl.querySelector<HTMLElement>(`#${id}`);
      node?.closest(".field-form-row")?.classList.toggle("is-visible", visible);
    };
    setVisible("view-group", ["kanban", "gantt", "dashboard", "gallery"].includes(mode));
    setVisible("view-title", ["kanban", "gantt", "gallery"].includes(mode));
    setVisible("view-start", mode === "gantt");
    setVisible("view-end", mode === "gantt");
    setVisible("view-measure", mode === "dashboard");
    setVisible("view-cards", ["kanban", "gallery"].includes(mode));
  });

  viewPanelEl.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    const target = event.target as HTMLElement;
    if (target instanceof HTMLInputElement && target.closest(".field-form")) {
      event.preventDefault();
      viewPanelEl.querySelector<HTMLButtonElement>("[data-view-save]")?.click();
    }
  });

  fieldsButton.addEventListener("click", toggleFieldsDrawer);
  proposalsButton.addEventListener("click", toggleProposalsPanel);
  proposalsMenuButton.addEventListener("click", toggleProposalsPanel);
  scriptsButton.addEventListener("click", toggleScriptsPanel);
  aiButton.addEventListener("click", toggleAiPanel);
  undoButton.addEventListener("click", undoLast);
  redoButton.addEventListener("click", redoLast);

  document.addEventListener("keydown", (event) => {
    if (!(event.metaKey || event.ctrlKey) || event.altKey) return;
    const target = event.target as HTMLElement | null;
    if (
      target?.closest("input, textarea, select, [contenteditable='true']")
    ) {
      return;
    }
    const key = event.key.toLowerCase();
    if (key === "z") {
      event.preventDefault();
      if (event.shiftKey) redoLast();
      else undoLast();
    } else if (key === "y") {
      event.preventDefault();
      redoLast();
    }
  });

  rowDetailEl.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    const taskRunBtn = target.closest<HTMLElement>("[data-task-run]");
    if (taskRunBtn) {
      dispatchRowTask("run", taskRunBtn.dataset.taskRun ?? "");
      return;
    }
    const taskCancelBtn = target.closest<HTMLElement>("[data-task-cancel]");
    if (taskCancelBtn) {
      dispatchRowTask("cancel", taskCancelBtn.dataset.taskCancel ?? "");
      return;
    }
    const scheduleBtn = target.closest<HTMLButtonElement>(".detail-schedule-trigger");
    if (scheduleBtn && payload && !readOnly) {
      const rid = (scheduleBtn.dataset.scheduleRow ?? "").trim();
      const cid = (scheduleBtn.dataset.scheduleCol ?? "").trim();
      const currentRule = scheduleBtn.dataset.scheduleVal ?? "";
      if (rid && cid) {
        openSchedulePickerPopover({
          anchor: scheduleBtn,
          initialValue: currentRule,
          onApply: (nextRule) => {
            if (nextRule === currentRule) return;
            const redoOps = [
              { op: "update_cells", cells: [{ row_id: rid, column_id: cid, value: nextRule }] },
            ];
            const undoOps = [
              { op: "update_cells", cells: [{ row_id: rid, column_id: cid, value: currentRule }] },
            ];
            saveOps(redoOps, nextRule ? `已设置定时规则：${nextRule}` : "已清空定时规则", {
              label: "设置定时规则",
              undoOps,
              redoOps,
            });
          },
        });
      }
      return;
    }
    const toggleDocEdit = target.closest<HTMLButtonElement>("[data-toggle-doc-edit]");
    if (toggleDocEdit) {
      const container = toggleDocEdit.closest(".detail-doc-field");
      const rawInput = container?.querySelector<HTMLInputElement>(".detail-doc-raw-input");
      if (rawInput) {
        const opening = rawInput.classList.contains("hidden");
        rawInput.classList.toggle("hidden", !opening);
        toggleDocEdit.setAttribute("aria-expanded", String(opening));
        toggleDocEdit.textContent = opening ? "收起" : "修改";
        if (opening) {
          rawInput.focus();
          rawInput.select();
        }
      }
      return;
    }
    const docBtn = target.closest<HTMLElement>(".cell-doc-chip[data-doc-target]");
    if (docBtn) {
      const docTarget = (docBtn.dataset.docTarget ?? "").trim();
      if (docTarget) {
        postToHost({ type: "sheet.open_doc", doc_path: docTarget, title: "" });
      }
      return;
    }
    const detailSelect = target.closest<HTMLButtonElement>(".detail-select-editor");
    if (detailSelect) {
      if (!payload || readOnly) return;
      const column = payload.schema.columns.find((item) => item.column_id === detailSelect.dataset.detailCol);
      if (!column) return;
      if (detailSelectMenu?.anchor === detailSelect) {
        closeDetailSelectMenu();
        return;
      }
      openDetailSelectMenu(detailSelect, column);
      return;
    }
    const upload = target.closest<HTMLElement>("[data-upload-attachment]");
    if (upload) {
      const rowId = upload.dataset.uploadAttachment ?? "";
      const columnId = upload.dataset.attachmentColumn ?? "";
      if (!payload || !rowId || !columnId) return;
      if (!hostAvailable) {
        toast("需要桌面宿主连接才能选择附件");
        return;
      }
      postToHost({
        type: "sheet.pick_attachment",
        sheet_path: payload.sheet_path,
        row_id: rowId,
        column_id: columnId,
      });
      return;
    }
    const open = target.closest<HTMLElement>("[data-open-attachment]");
    if (open) {
      const assetId = open.dataset.openAttachment ?? "";
      if (!assetId) return;
      postToHost({
        type: "sheet.open_attachment",
        asset_id: assetId,
        name: open.dataset.attachmentName ?? assetId,
      });
      return;
    }
    const remove = target.closest<HTMLElement>("[data-remove-attachment]");
    if (remove) {
      const rowId = remove.dataset.removeAttachment ?? "";
      const columnId = remove.dataset.attachmentColumn ?? "";
      const index = Number(remove.dataset.attachmentIndex ?? "-1");
      const row = payload?.rows.find((item) => item.row_id === rowId);
      if (!row || !columnId || !Number.isInteger(index) || index < 0) return;
      const previous = attachmentItems(row[columnId]);
      const remaining = previous.filter((_, itemIndex) => itemIndex !== index);
      const redoOps = [
        {
          op: "update_cells",
          cells: [{ row_id: rowId, column_id: columnId, value: remaining }],
        },
      ];
      const undoOps = [
        {
          op: "update_cells",
          cells: [{ row_id: rowId, column_id: columnId, value: previous }],
        },
      ];
      saveOps(redoOps, "已移除附件", {
        label: "移除附件",
        undoOps,
        redoOps,
      });
      return;
    }
    const addAnnotation = target.closest<HTMLElement>("[data-add-annotation]");
    if (addAnnotation) {
      const rowId = addAnnotation.dataset.addAnnotation ?? "";
      const columnId =
        rowDetailEl.querySelector<HTMLSelectElement>("#annotation-column")?.value ?? "";
      const note =
        rowDetailEl.querySelector<HTMLTextAreaElement>("#annotation-note")?.value.trim() ??
        "";
      if (!rowId || !columnId) return;
      if (!note) {
        toast("批注内容不能为空");
        return;
      }
      saveOps(
        [
          {
            op: "annotate_cells",
            cells: [{ row_id: rowId, column_id: columnId, kind: "note", note }],
          },
        ],
        "已添加批注"
      );
      return;
    }
    const deleteAnnotation = target.closest<HTMLElement>(
      "[data-delete-annotation]"
    );
    if (deleteAnnotation) {
      const rowId = deleteAnnotation.dataset.deleteAnnotation ?? "";
      const columnId = deleteAnnotation.dataset.annotationColumn ?? "";
      const index = Number(deleteAnnotation.dataset.annotationIndex ?? "-1");
      if (!rowId || !columnId || !Number.isInteger(index) || index < 0) return;
      saveOps(
        [
          {
            op: "delete_annotation",
            row_id: rowId,
            column_id: columnId,
            index,
          },
        ],
        "已删除批注"
      );
      return;
    }
    const deleteRow = target.closest<HTMLElement>("[data-delete-row]");
    if (!deleteRow) return;
    const rowId = deleteRow.dataset.deleteRow ?? "";
    if (!rowId) return;
    if (!window.confirm("删除这一行？服务端会先保留快照。")) return;
    saveOps([{ op: "delete_rows", row_ids: [rowId] }], "已删除行");
  });

  rowDetailEl.addEventListener("change", (event) => {
    const control = (event.target as HTMLElement).closest<
      HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement | HTMLButtonElement
    >("[data-detail-col]");
    if (!control || !payload || readOnly) return;
    const rowId = control.dataset.detailRow ?? "";
    const columnId = control.dataset.detailCol ?? "";
    const row = payload.rows.find((item) => item.row_id === rowId);
    const column = payload.schema.columns.find((item) => item.column_id === columnId);
    if (!row || !column || isDerivedFieldType(column.type)) return;

    let next: unknown;
    if (column.type === "checkbox" && control instanceof HTMLInputElement) {
      next = control.checked;
    } else {
      const raw = control instanceof HTMLButtonElement ? control.dataset.value ?? "" : control.value;
      if (column.type === "number" || column.type === "currency") {
        const cleaned = raw.replace(/[¥￥,\s]/g, "");
        if (cleaned === "") {
          next = "";
        } else {
          const parsed = Number(cleaned);
          if (!Number.isFinite(parsed)) {
            toast("请输入有效的数字");
            control.value = rawCellText(row[columnId]);
            return;
          }
          next = column.type === "currency" ? cleaned : parsed;
        }
      } else if (column.type === "multi_select") {
        next = raw
          .split(/[、,，]/)
          .map((item) => item.trim())
          .filter(Boolean);
      } else {
        next = raw;
      }
    }

    const oldValue = row[columnId];
    if (JSON.stringify(oldValue) === JSON.stringify(next)) return;
    const redoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value: next }],
      },
    ];
    const undoOps = [
      {
        op: "update_cells",
        cells: [{ row_id: rowId, column_id: columnId, value: oldValue ?? "" }],
      },
    ];
    saveOps(redoOps, "已更新字段值", {
      label: "编辑行详情",
      undoOps,
      redoOps,
    });
  });

  rowDetailEl.addEventListener("keydown", (event) => {
    const target = event.target as HTMLElement;
    if (target instanceof HTMLButtonElement && target.classList.contains("detail-select-editor")) {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeDetailSelectMenu();
        return;
      }
      if (!detailSelectMenu) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        event.stopPropagation();
        moveDetailSelectMenu(event.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        event.stopPropagation();
        chooseDetailSelectMenu();
        return;
      }
    }
    if (event.key !== "Enter") return;
    if (target instanceof HTMLInputElement && target.hasAttribute("data-detail-col")) {
      event.preventDefault();
      target.blur();
    }
  });

  fieldPanelEl.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    const add = target.closest<HTMLElement>("[data-field-add]");
    if (add) {
      if (readOnly) {
        toast("当前为只读视图");
        return;
      }
      fieldDraft = { mode: "add", columnId: nextColumnId() };
      buildFieldsPanel();
      window.setTimeout(() => {
        fieldPanelEl.querySelector<HTMLInputElement>("#field-name")?.focus();
      }, 20);
      return;
    }
    const fill = target.closest<HTMLElement>("[data-ai-fill]");
    if (fill) {
      fillAIColumn(fill.dataset.aiFill ?? "");
      return;
    }
    const edit = target.closest<HTMLElement>("[data-field-edit]");
    if (edit) {
      const columnId = edit.dataset.fieldEdit ?? "";
      if (!columnId) return;
      if (readOnly) {
        toast("当前为只读视图");
        return;
      }
      fieldDraft = { mode: "edit", columnId };
      buildFieldsPanel();
      window.setTimeout(() => {
        const input = fieldPanelEl.querySelector<HTMLInputElement>("#field-name");
        input?.focus();
        input?.select();
      }, 20);
      return;
    }
    const cancel = target.closest<HTMLElement>("[data-field-cancel]");
    if (cancel) {
      fieldDraft = null;
      buildFieldsPanel();
      return;
    }
    const remove = target.closest<HTMLElement>("[data-field-delete]");
    if (remove) {
      if ((payload?.schema.columns.length ?? 0) <= 1) {
        toast("表格至少保留一列");
        return;
      }
      const columnId = remove.dataset.fieldDelete ?? "";
      const column = payload?.schema.columns.find(
        (item) => item.column_id === columnId
      );
      if (!column) return;
      if (!window.confirm(`删除字段「${column.name}」？服务端会先保留快照。`)) return;
      fieldDraft = null;
      saveOps([{ op: "delete_column", column_id: columnId }], "已删除字段");
      return;
    }
    const save = target.closest<HTMLElement>("[data-field-save]");
    if (!save) return;
    if (!fieldDraft || !payload) return;
    const name =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-name")?.value.trim() ??
      "";
    if (!name) {
      toast("字段名称不能为空");
      return;
    }
    const type =
      fieldPanelEl.querySelector<HTMLSelectElement>("#field-type")?.value ||
      "text";
    const options = (
      fieldPanelEl.querySelector<HTMLInputElement>("#field-options")?.value ?? ""
    )
      .split(/[,，、]/)
      .map((item) => item.trim())
      .filter(Boolean);
    const formula =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-formula")?.value.trim() ??
      "";
    const aiPrompt =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-ai")?.value.trim() ?? "";
    const editingColumn = payload.schema.columns.find(
      (column) => column.column_id === fieldDraft?.columnId
    );
    const existingAi = editingColumn?.ai;
    const aiConfig =
      type === "ai"
        ? {
            ...(existingAi && typeof existingAi === "object" ? existingAi : {}),
            prompt: aiPrompt,
          }
        : null;
    const relationTable =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-relation-table")?.value.trim() ??
      "";
    const relationDisplay =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-relation-display")?.value.trim() ??
      "";
    const relationColumn =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-relation-column")?.value.trim() ??
      "";
    const targetColumn =
      fieldPanelEl.querySelector<HTMLInputElement>("#field-target-column")?.value.trim() ??
      "";
    const aggregate =
      fieldPanelEl.querySelector<HTMLSelectElement>("#field-aggregate")?.value ||
      "sum";
    const relationConfig =
      type === "relation" && relationTable
        ? {
            table_path: relationTable,
            display_column: relationDisplay || "name",
          }
        : null;
    const lookupConfig =
      type === "lookup" && relationColumn
        ? {
            relation_column: relationColumn,
            target_column: targetColumn,
          }
        : null;
    const rollupConfig =
      type === "rollup" && relationColumn
        ? {
            relation_column: relationColumn,
            target_column: targetColumn,
            aggregate,
          }
        : null;
    if (fieldDraft.mode === "add") {
      const column: Record<string, unknown> = {
        column_id: (fieldDraft.columnId || "").trim() || nextColumnId(),
        name,
        type,
      };
      if ((type === "select" || type === "multi_select") && options.length > 0) {
        column.options = options;
      }
      if (type === "formula" && formula) column.formula = formula;
      if (aiConfig) column.ai = aiConfig;
      if (relationConfig) column.relation = relationConfig;
      if (lookupConfig) column.lookup = lookupConfig;
      if (rollupConfig) column.rollup = rollupConfig;
      saveOps([{ op: "add_column", column }], "已新增字段");
    } else {
      const patch: Record<string, unknown> = {
        name,
        type,
        options:
          type === "select" || type === "multi_select" ? options : [],
      };
      patch.formula = type === "formula" ? formula : "";
      if (aiConfig) patch.ai = aiConfig;
      if (relationConfig) patch.relation = relationConfig;
      if (lookupConfig) patch.lookup = lookupConfig;
      if (rollupConfig) patch.rollup = rollupConfig;
      saveOps(
        [
          {
            op: "update_column",
            column_id: fieldDraft.columnId,
            patch,
          },
        ],
        "已更新字段"
      );
    }
  });

  fieldPanelEl.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLSelectElement) || target.id !== "field-type") return;
    const type = target.value;
    const setVisible = (id: string, visible: boolean): void => {
      const field = fieldPanelEl.querySelector<HTMLElement>(`#${id}`);
      field?.closest(".field-form-row")?.classList.toggle("is-visible", visible);
    };
    setVisible("field-options", type === "select" || type === "multi_select");
    setVisible("field-formula", type === "formula");
    setVisible("field-ai", type === "ai");
    setVisible("field-relation-table", type === "relation");
    setVisible("field-relation-display", type === "relation");
    setVisible("field-relation-column", type === "lookup" || type === "rollup");
    setVisible("field-target-column", type === "lookup" || type === "rollup");
    setVisible("field-aggregate", type === "rollup");
  });

  fieldPanelEl.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    const target = event.target as HTMLElement;
    if (target instanceof HTMLInputElement && target.closest(".field-form")) {
      event.preventDefault();
      fieldPanelEl.querySelector<HTMLButtonElement>("[data-field-save]")?.click();
    }
  });

  scriptPanelEl.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-run-script],[data-run-recipe],[data-refresh-scripts],[data-run-batch],[data-clear-scripts],[data-promote-script],[data-approve-script],[data-new-script],[data-edit-script],[data-delete-script],[data-save-script],[data-cancel-script]"
    );
    if (!target) return;
    if (target.hasAttribute("data-new-script")) {
      startScriptEditor("add");
      return;
    }
    if (target.dataset.editScript) {
      const script = scriptPayload.scripts.find(
        (item) => item.script_id === target.dataset.editScript
      );
      if (script) startScriptEditor("edit", script);
      return;
    }
    if (target.dataset.deleteScript) {
      deleteScript(
        target.dataset.deleteScript,
        target.dataset.scriptKind === "recipe" ? "recipe" : "script"
      );
      return;
    }
    if (target.hasAttribute("data-save-script")) {
      saveScriptDraft();
      return;
    }
    if (target.hasAttribute("data-cancel-script")) {
      scriptDraft = null;
      renderScripts();
      return;
    }
    if (target.dataset.runScript) {
      runScript(target.dataset.runScript, "script");
    } else if (target.dataset.runRecipe) {
      runScript(target.dataset.runRecipe, "recipe");
    } else if (target.dataset.approveScript) {
      approveScript(
        target.dataset.approveScript,
        target.dataset.approveKind === "recipe" ? "recipe" : "script"
      );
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
    insertNewRow({}, true);
  });

  document.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    if (target.closest("[data-close-drawer]")) {
      closeDrawers();
    }
  });

  toastEl.addEventListener("click", () => hideToast());
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "j") {
      event.preventDefault();
      toggleAiPanel();
      return;
    }
    if (event.key === "Escape") {
      if (activeDrawer) {
        event.preventDefault();
        closeDrawers();
      } else if (toastEl.classList.contains("is-visible")) {
        event.preventDefault();
        hideToast();
      }
    }
  });
}

function fixtureFromUrl(): SheetPayload {
  const params = new URLSearchParams(window.location.search);
  const parse = (key: string, fallback: number, min: number, max: number): number => {
    const param = params.get(key);
    if (param === null || param.trim() === "") return fallback;
    const raw = Number(param);
    if (!Number.isFinite(raw)) return fallback;
    return Math.max(min, Math.min(max, Math.floor(raw)));
  };
  const rows = parse("rows", 24, 0, 100000);
  const columns = parse("cols", 9, 1, 60);
  const title = params.get("title") || "项目跟踪 · Demo";
  const payload = buildFixture(rows, columns, title);
  const themeParam = params.get("theme");
  if (themeParam === "dark" || themeParam === "light") {
    payload.theme = themeParam;
  }
  return payload;
}

function isWorkbookEnvelope(raw: Record<string, unknown>): boolean {
  const kind = String(raw.kind ?? "").toLowerCase();
  const path = String(raw.sheet_path ?? "").toLowerCase();
  return kind === "workbook" || path.endsWith(".qsheet.json");
}

function mountWorkbookMode(envelope: SheetEnvelope): void {
  activeKind = "workbook";
  emitToolbarState();
  toolbarEl.classList.add("hidden");
  document.querySelector<HTMLElement>(".sheet-statusbar")?.classList.add("hidden");
  gridRootEl.classList.add("hidden");
  altViewRootEl.classList.add("hidden");
  largeTableNotice.classList.add("hidden");
  closeDrawers();
  hideLoading();
  if (workbookRootEl) {
    workbookRootEl.classList.remove("hidden");
    if (!workbookEngine) {
      workbookEngine = new WorkbookEngine({
        postMessage: (msg) => postToHost(msg),
        showToast: (text) => toast(text),
        onDimensionsChanged: (rows, columns) => {
          metaEl.textContent = `${rows.toLocaleString("zh-CN")} 行 · ${columns.toLocaleString("zh-CN")} 列`;
        },
      });
      workbookEngine.mount(workbookRootEl);
    }
    workbookEngine.load(envelope);
    requestAnimationFrame(() => hideLoading());
  }
}

function leaveWorkbookMode(): void {
  if (activeKind !== "workbook") return;
  activeKind = "record";
  toolbarEl.classList.remove("hidden");
  document.querySelector<HTMLElement>(".sheet-statusbar")?.classList.remove("hidden");
  workbookRootEl?.classList.add("hidden");
}

function handleHostMessage(message: IncomingBridgeMessage): void {
  const rawMsg = message as unknown as Record<string, unknown>;
  if (activeKind === "workbook" && workbookEngine && rawMsg.type !== "sheet.load" && rawMsg.type !== "sheet.set_theme") {
    if (workbookEngine.handleMessage(message)) return;
  }
  if (rawMsg.type === "sheet.toolbar_action") {
    const act = String(rawMsg.action ?? "");
    switch (act) {
      case "set_view":
        applyView(String(rawMsg.view_id ?? ""));
        break;
      case "add_view":
        openViewPanel("add");
        break;
      case "manage_views":
        openViewPanel("manage");
        break;
      case "set_render_mode":
        applyRenderMode(normalizeRenderMode(rawMsg.render_mode));
        break;
      case "search": {
        const q = String(rawMsg.query ?? "");
        searchEl.value = q;
        grid.setSearch(q);
        if (activeRenderMode !== "table") renderAltView();
        updateStatus();
        scheduleContextChanged();
        break;
      }
      case "open_fields":
        toggleFieldsDrawer();
        break;
      case "open_proposals":
        toggleProposalsPanel();
        break;
      case "open_scripts":
        toggleScriptsPanel();
        break;
      case "undo":
        undoLast();
        break;
      case "redo":
        redoLast();
        break;
      case "add_row":
        insertNewRow({}, true);
        break;
      case "clear_ai_filter":
        clearActiveAiFilter(true);
        break;
      default:
        break;
    }
    emitToolbarState();
    return;
  }
  switch (message.type) {
    case "sheet.load": {
      const { type: _type, ...rest } = message;
      const nextSheetPath = String((rest as { sheet_path?: string }).sheet_path ?? "");
      if (aiRequestId && payload && nextSheetPath && nextSheetPath !== payload.sheet_path) {
        postToHost({ type: "sheet.cancel_ai", request_id: aiRequestId });
        aiRequestId = "";
        aiRequestScopeKey = "";
        aiRequestSheetPath = "";
        setAiBusy(false);
      }
      if (isWorkbookEnvelope(rest as unknown as Record<string, unknown>)) {
        mountWorkbookMode(rest as unknown as SheetEnvelope);
        break;
      }
      leaveWorkbookMode();
      loadPayload(rest as SheetPayload);
      break;
    }
    case "sheet.toggle_ai_panel":
      toggleAiPanel();
      break;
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
    case "sheet.clear_filter":
      clearActiveAiFilter(true);
      break;
    case "sheet.set_render_mode":
      applyRenderMode(normalizeRenderMode(message.render_mode));
      break;
    case "sheet.apply_filter": {
      if (!payload) break;
      if (message.clear) {
        clearActiveAiFilter(true);
        break;
      }
      if (message.view_id) {
        applyView(message.view_id, true);
      }
      if (Array.isArray(message.row_ids)) {
        grid.setRowIdFilter(message.row_ids);
      } else if (message.filters !== undefined || message.search !== undefined) {
        grid.setRowIdFilter(null);
      }
      if (Array.isArray(message.filters)) {
        grid.setFilters(message.filters);
      }
      if (typeof message.search === "string") {
        searchEl.value = message.search;
        grid.setSearch(message.search);
      }
      if (message.sort === null) {
        grid.clearSort();
      } else if (message.sort && message.sort.column) {
        grid.setSort(
          message.sort.column,
          message.sort.direction === "desc" ? "desc" : "asc"
        );
      }
      const hasFilter =
        Array.isArray(message.row_ids) ||
        (Array.isArray(message.filters) && message.filters.length > 0) ||
        (typeof message.search === "string" && message.search.trim().length > 0);
      aiFilterActive = hasFilter;
      aiFilterLabel = hasFilter ? String(message.label || "").trim() : "";
      if (message.render_mode) {
        applyRenderMode(normalizeRenderMode(message.render_mode), true);
      } else if (activeRenderMode !== "table") {
        renderAltView();
      } else {
        setRenderContext(tableRenderContext());
      }
      if (message.focus_row_id) {
        if (activeRenderMode === "table") {
          grid.scrollToRow(message.focus_row_id);
        } else {
          altSelectedRowId = message.focus_row_id;
          renderAltView();
        }
      }
      updateStatus();
      scheduleContextChanged();
      const shown = grid.getRows().length;
      const total = payload.rows.length;
      toast(
        aiFilterLabel
          ? `${aiFilterLabel}：已显示 ${shown} / ${total} 行`
          : `已筛选显示 ${shown} / ${total} 行`
      );
      break;
    }
    case "sheet.set_read_only":
      readOnly = message.read_only;
      grid.setReadOnly(readOnly);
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
      if (action === "save_script" || action === "delete_script") {
        scriptBusyKey = "";
        scriptDraft = null;
        scriptLastResult = message.message;
        toast(
          message.message ||
            (message.ok ? "脚本已保存" : "脚本操作失败")
        );
        if (message.ok) requestScripts();
        if (activeDrawer === "scripts") renderScripts();
        break;
      }
      if (action === "approve") {
        scriptBusyKey = "";
        scriptLastResult = message.message;
        toast(message.message || "已审批脚本");
        if (message.ok) requestScripts();
        if (activeDrawer === "scripts") renderScripts();
        break;
      }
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
    case "sheet.ai_meta": {
      if (message.request_id !== aiRequestId) break;
      if (aiStatusEl) {
        const parts = [
          message.facts_count > 0 ? `记忆 ${message.facts_count}` : "",
          message.wiki_count > 0 ? `知识 ${message.wiki_count}` : "",
          message.tools_enabled ? "工具已启用" : "",
        ].filter(Boolean);
        if (parts.length > 0) aiStatusEl.textContent = parts.join(" · ");
      }
      break;
    }
    case "sheet.ai_status": {
      if (message.request_id !== aiRequestId) break;
      if (aiStatusEl) {
        aiStatusEl.textContent = message.label || message.status || "正在处理…";
      }
      break;
    }
    case "sheet.ai_chunk": {
      if (message.request_id !== aiRequestId) break;
      if (!aiStreamEl) startAssistantBubble();
      if (aiStatusEl) aiStatusEl.textContent = "正在生成…";
      if (aiStreamEl) {
        aiStreamBuffer += message.text;
        aiStreamEl.innerHTML = renderAiMarkdown(aiStreamBuffer);
        const messages = aiMessagesEl();
        if (messages) messages.scrollTop = messages.scrollHeight;
      }
      break;
    }
    case "sheet.ai_done": {
      if (message.request_id !== aiRequestId) break;
      const text = String(message.text || "").trim();
      const diffStaged = Boolean(message.diff_staged);
      const staleScope =
        Boolean(aiRequestScopeKey) &&
        scopeKeyFor(currentDataScope()) !== aiRequestScopeKey;
      finishAssistantBubble(text, true, diffStaged, message.presentation ?? null, staleScope);
      aiHistory.push({ role: "assistant", content: text || "已完成。" });
      aiHistory = aiHistory.slice(-12);
      aiRequestId = "";
      aiRequestScopeKey = "";
      setAiBusy(false);
      if (diffStaged) {
        toast("已生成智能表提案，可在 AI 提案中审阅");
        requestProposals();
      } else {
        toast("AI 已完成");
      }
      break;
    }
    case "sheet.ai_error": {
      if (message.request_id !== aiRequestId) break;
      finishAssistantBubble(message.message || "生成失败。", false);
      aiRequestId = "";
      setAiBusy(false);
      toast(message.message || "智能表 AI 生成失败");
      break;
    }
    case "sheet.save_result": {
      saveBusy = false;
      if (pendingHistory) {
        const { entry, mode } = pendingHistory;
        if (message.ok) {
          if (mode === "push") {
            undoStack.push(entry);
            redoStack = [];
          } else if (mode === "undo") {
            redoStack.push(entry);
          } else {
            undoStack.push(entry);
          }
        } else if (mode === "undo") {
          undoStack.push(entry);
        } else if (mode === "redo") {
          redoStack.push(entry);
        }
        pendingHistory = null;
      }
      updateUndoButtons();
      if (message.ok) {
        toast(pendingSaveMessage || "已保存");
        if (activeDrawer === "fields" || activeDrawer === "views") {
          closeDrawers();
        } else if (activeDrawer === "row") {
          if (
            openDetailRowId &&
            payload?.rows.some((row) => row.row_id === openDetailRowId)
          ) {
            openRowDetail(openDetailRowId);
          } else {
            closeDrawers();
          }
        }
        fieldDraft = null;
        viewDraft = null;
      } else {
        toast(message.message || "保存失败");
      }
      break;
    }
    case "sheet.ai_fill_result": {
      aiFillBusy = "";
      if (activeDrawer === "fields") buildFieldsPanel();
      if (message.ok) {
        toast(message.message || `已生成 ${message.filled} 行 AI 列值`);
        if (message.proposal_id) requestProposals();
      } else {
        toast(message.message || "AI 列生成失败");
      }
      break;
    }
    case "sheet.attachment_picked": {
      if (!message.ok || !message.asset) {
        toast(message.message || "上传附件失败");
        break;
      }
      const row = payload?.rows.find((item) => item.row_id === message.row_id);
      if (!row) break;
      const column = payload?.schema.columns.find(
        (item) => item.column_id === message.column_id
      );
      if (!column) break;
      const previous = attachmentItems(row[message.column_id]);
      const next = [...previous];
      if (!next.some((item) => item.asset_id === message.asset?.asset_id)) {
        next.push(message.asset);
      }
      const redoOps = [
        {
          op: "update_cells",
          cells: [
            {
              row_id: message.row_id,
              column_id: message.column_id,
              value: next,
            },
          ],
        },
      ];
      const undoOps = [
        {
          op: "update_cells",
          cells: [
            {
              row_id: message.row_id,
              column_id: message.column_id,
              value: previous,
            },
          ],
        },
      ];
      saveOps(redoOps, "已添加附件", {
        label: "添加附件",
        undoOps,
        redoOps,
      });
      break;
    }
    case "sheet.attachment_result": {
      toast(message.message || (message.ok ? "附件已打开" : "打开附件失败"));
      break;
    }
    case "sheet.row_task_result": {
      pendingRowTaskIds.delete(message.row_id);
      grid.setPendingTaskRows(pendingRowTaskIds);
      refreshOpenRowTaskHistoryPanel();
      const pendingRowIds = collectPendingRowTaskIds(altViewRootEl);
      clearPendingRowTask(altViewRootEl, message.row_id);
      if (!message.ok && activeRenderMode === "kanban") {
        renderAltView();
        restorePendingRowTasks(altViewRootEl, pendingRowIds, message.row_id);
      }
      toast(
        message.message ||
          (message.ok
            ? message.action === "cancel"
              ? "已停止自主任务"
              : "已启动自主任务"
            : "自主任务操作失败")
      );
      break;
    }
    case "sheet.sync_rows": {
      if (!payload || activeKind !== "record") break;
      if (message.sheet_path && message.sheet_path !== payload.sheet_path) break;
      if (message.revision) {
        payload.revision = message.revision;
      }
      if (Array.isArray(message.rows)) {
        payload.rows = message.rows;
        grid.syncRowsInPlace(message.rows);
        if (activeRenderMode !== "table") {
          renderAltView();
        }
        refreshOpenRowTaskHistoryPanel();
        updateStatus();
      }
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
  hostBridge.onMessage(handleHostMessage);
  hostBridge.install();
  if (hostAvailable) {
    document.getElementById("app")?.classList.add("is-embedded");
  }
  bindToolbar();
  renderModeBar();
  setTheme(window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  postToHost({ type: "sheet.ready" });

  if (hostAvailable) {
    if (!payload && activeKind !== "workbook") {
      showLoading("等待宿主载入智能表…");
    }
    bridgeWaitTimer = window.setTimeout(() => {
      if (!payload && activeKind !== "workbook") {
        showLoading("等待宿主载入智能表…（可用 ?rows=1000 本地预览）");
      }
    }, 4000);
  } else {
    loadPayload(fixtureFromUrl());
  }
}

bootstrap();
