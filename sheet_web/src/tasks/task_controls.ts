import type { SheetColumn, SheetPayload, SheetRow } from "../types";

export interface TaskRunHistoryItem {
  bg_task_id?: string;
  trigger?: string;
  started_at?: number;
  finished_at?: number;
  status?: string;
  output_doc?: string;
  summary?: string;
}

export function isAutonomousTaskSheet(
  payloadOrCols: SheetPayload | SheetColumn[] | null | undefined,
  metadata?: Record<string, unknown>,
): boolean {
  if (!payloadOrCols) return false;
  const meta =
    metadata ??
    (!Array.isArray(payloadOrCols)
      ? (payloadOrCols as SheetPayload & { metadata?: Record<string, unknown> }).metadata
      : undefined);
  if (meta && String(meta.preset || "").trim() === "autonomous_tasks") {
    return true;
  }
  const cols = Array.isArray(payloadOrCols)
    ? payloadOrCols
    : payloadOrCols.schema?.columns ?? [];
  const hasPrompt = cols.some(
    (c) => c.column_id === "prompt" || c.name === "执行指令",
  );
  const hasStatus = cols.some(
    (c) => c.column_id === "status" || c.name === "状态",
  );
  return hasPrompt && hasStatus;
}

export function isRowRunningStatus(statusVal: unknown): boolean {
  const s = String(statusVal ?? "").trim();
  return s === "排队中" || s === "执行中";
}

export const TASK_STATUS_OPTIONS = ["待办", "排队中", "执行中", "待审阅", "已完成", "失败"] as const;

const USER_TASK_STATUS_TRANSITIONS: Record<string, readonly string[]> = {
  待办: [],
  排队中: [],
  执行中: [],
  待审阅: ["已完成", "待办"],
  已完成: [],
  失败: ["待办"],
};

export function canRunTaskStatus(statusVal: unknown): boolean {
  const status = String(statusVal ?? "待办").trim() || "待办";
  return status === "待办" || status === "失败" || status === "待审阅";
}

export function canUserTransitionTaskStatus(currentVal: unknown, targetVal: unknown): boolean {
  const current = String(currentVal ?? "待办").trim() || "待办";
  const target = String(targetVal ?? "待办").trim() || "待办";
  return (USER_TASK_STATUS_TRANSITIONS[current] ?? []).includes(target);
}

export function taskStatusTransitionError(currentVal: unknown, targetVal: unknown): string {
  const current = String(currentVal ?? "待办").trim() || "待办";
  const target = String(targetVal ?? "待办").trim() || "待办";
  if (isRowRunningStatus(current)) return "任务正在执行，请先停止再调整状态。";
  if (isRowRunningStatus(target)) return "请使用运行按钮或拖入「排队中 / 执行中」泳道启动任务。";
  if (current === "已完成") return "已完成任务为终态，不能回退；请新建任务行重新运行。";
  return `自主任务状态不能从「${current}」改为「${target}」。`;
}

export function findInvalidTaskStatusOps(
  payload: SheetPayload,
  ops: Array<Record<string, unknown>>,
): string | null {
  if (!isAutonomousTaskSheet(payload)) return null;
  const statusColumn = payload.schema.columns.find(
    (column) => column.column_id === "status" || column.name === "状态",
  );
  if (!statusColumn) return null;
  const rows = new Map(payload.rows.map((row) => [row.row_id, row] as const));
  const statusId = statusColumn.column_id;

  for (const op of ops) {
    if (op.op === "update_cells" && Array.isArray(op.cells)) {
      for (const cell of op.cells) {
        if (!cell || typeof cell !== "object") continue;
        const item = cell as Record<string, unknown>;
        if (item.column_id !== statusId) continue;
        const row = rows.get(String(item.row_id ?? ""));
        if (!row) continue;
        const current = row[statusId];
        const target = item.value;
        if (String(current ?? "待办") === String(target ?? "待办")) continue;
        if (!canUserTransitionTaskStatus(current, target)) {
          return taskStatusTransitionError(current, target);
        }
      }
    }
    if (op.op === "insert_rows" && Array.isArray(op.rows)) {
      for (const row of op.rows) {
        if (!row || typeof row !== "object") continue;
        const status = String((row as Record<string, unknown>)[statusId] ?? "待办").trim() || "待办";
        if (status !== "待办") return "新建自主任务必须先进入「待办」状态。";
      }
    }
  }
  return null;
}

export function collectPendingRowTaskIds(root: ParentNode): Set<string> {
  return new Set(
    Array.from(root.querySelectorAll<HTMLElement>(".kanban-card.is-pending-run"))
      .map((node) => node.dataset.taskRun || node.dataset.taskCancel || "")
      .filter(Boolean),
  );
}

export function clearPendingRowTask(root: ParentNode, rowId: string): void {
  root.querySelectorAll<HTMLElement>(".kanban-card.is-pending-run").forEach((node) => {
    const pendingRowId = node.dataset.taskRun || node.dataset.taskCancel || "";
    if (pendingRowId === rowId) node.classList.remove("is-pending-run");
  });
}

export function restorePendingRowTasks(root: ParentNode, rowIds: Set<string>, exceptRowId: string): void {
  root.querySelectorAll<HTMLElement>(".kanban-card").forEach((node) => {
    const rowId = node.dataset.taskRun || node.dataset.taskCancel || "";
    if (rowId && rowId !== exceptRowId && rowIds.has(rowId)) {
      node.classList.add("is-pending-run");
    }
  });
}

const ICON_PLAY_SVG = `<svg class="task-btn-icon" viewBox="0 0 12 12" width="11" height="11" aria-hidden="true"><path d="M3 2.25L9.75 6 3 9.75V2.25Z" fill="currentColor"/></svg>`;
const ICON_STOP_SVG = `<svg class="task-btn-icon" viewBox="0 0 12 12" width="10" height="10" aria-hidden="true"><rect x="2.5" y="2.5" width="7" height="7" rx="1.2" fill="currentColor"/></svg>`;
const ICON_DOC_SVG = `<svg class="task-doc-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M4.5 2.5h4.75L12.5 5.75V13.5h-8V2.5Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9 2.5V6h3.5M6 8.5h4M6 11h2.8" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>`;

const HISTORY_STATUS_LABELS: Record<string, string> = {
  completed: "已完成",
  failed: "失败",
  running: "执行中",
  queued: "排队中",
  cancelled: "已取消",
  canceled: "已取消",
  pending_review: "待审阅",
};

export function resolveTaskStatusColumnId(columns?: SheetColumn[] | null): string {
  if (!Array.isArray(columns)) return "status";
  const found = columns.find((col) => col.column_id === "status" || col.name === "状态");
  return found?.column_id || "status";
}

export function formatTaskHistoryStatus(status?: string): string {
  const clean = String(status ?? "").trim();
  if (!clean) return "未知";
  return HISTORY_STATUS_LABELS[clean.toLowerCase()] ?? clean;
}

export function renderTaskActionButton(
  row: SheetRow,
  statusVal: unknown,
  isPending = false,
): string {
  const running = isRowRunningStatus(statusVal);
  const rowId = String(row.row_id ?? "").replace(/"/g, "&quot;");
  const disabledAttr = isPending ? " disabled" : "";
  const pendingClass = isPending ? " is-pending" : "";
  if (running) {
    return `<button type="button" class="task-row-btn is-running${pendingClass}" data-task-cancel="${rowId}" aria-label="停止该自主任务" title="点击停止该自主任务"${disabledAttr}>${ICON_STOP_SVG}</button>`;
  }
  const runnable = canRunTaskStatus(statusVal);
  if (!runnable) {
    return `<button type="button" class="task-row-btn is-done" disabled aria-label="已完成任务不可重复运行" title="已完成任务为终态，请新建任务行运行">${ICON_PLAY_SVG}</button>`;
  }
  return `<button type="button" class="task-row-btn${pendingClass}" data-task-run="${rowId}" aria-label="立即运行此 AI 自主任务" title="立即运行此 AI 自主任务"${disabledAttr}>${ICON_PLAY_SVG}</button>`;
}

export function renderTaskHistorySection(
  row: SheetRow,
  statusColumnId = "status",
  isPending = false,
): string {
  const rawMeta = (row as Record<string, unknown>)._task_meta;
  const meta =
    rawMeta && typeof rawMeta === "object"
      ? (rawMeta as Record<string, unknown>)
      : null;
  const history = Array.isArray(meta?.history)
    ? (meta?.history as TaskRunHistoryItem[])
    : [];
  const rowId = String(row.row_id ?? "").replace(/"/g, "&quot;");
  const statusVal = row[statusColumnId] ?? row.status;
  const running = isRowRunningStatus(statusVal);
  const runnable = canRunTaskStatus(statusVal);
  const triggerLabel = (t?: string) =>
    t === "schedule" ? "定时触发" : t === "tool" ? "AI 触发" : "手动运行";
  const fmtDuration = (s?: number, f?: number) => {
    if (!s || !f || f < s) return "";
    const sec = Math.max(1, Math.round(f - s));
    return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m${sec % 60}s`;
  };
  const escape = (v: string) =>
    v.replace(/[&<>"']/g, (ch) =>
      ch === "&"
        ? "&amp;"
        : ch === "<"
          ? "&lt;"
          : ch === ">"
            ? "&gt;"
            : ch === '"'
              ? "&quot;"
              : "&#39;",
    );

  const itemsHtml =
    history.length > 0
      ? history
          .slice(0, 10)
          .map((item) => {
            const st = String(item.status ?? "");
            const lower = st.toLowerCase();
            const tone =
              lower === "completed" || st === "已完成"
                ? "good"
                : lower === "failed" || st === "失败"
                  ? "risk"
                  : lower === "running" || lower === "queued"
                    ? "active"
                    : "neutral";
            const dur = fmtDuration(item.started_at, item.finished_at);
            const taskId = String(item.bg_task_id ?? "").trim();
            const metaTitle = taskId ? `任务编号：${taskId}` : "";
            const docPath = String(item.output_doc ?? "").trim();
            const docBtn = docPath
              ? `<div class="task-history-actions"><button type="button" class="cell-doc-chip task-history-doc" data-doc-target="${escape(docPath)}">${ICON_DOC_SVG}<span>查看产出文档</span></button></div>`
              : "";
            return `<div class="task-history-item">
              <div class="task-history-top">
                <span class="cell-pill pill-${tone}"><span class="pill-dot"></span>${escape(formatTaskHistoryStatus(st))}</span>
                <span class="task-history-meta"${metaTitle ? ` title="${escape(metaTitle)}"` : ""}>${escape(triggerLabel(item.trigger))}${dur ? ` · ${dur}` : ""}</span>
              </div>
              ${item.summary ? `<div class="task-history-summary">${escape(item.summary)}</div>` : ""}
              ${docBtn}
            </div>`;
          })
          .join("")
      : `<div class="task-history-empty">尚未运行过此任务。点击上方「立即运行」即可派发给后台 AI 执行。</div>`;

  const disabledAttr = isPending || (!running && !runnable) ? " disabled" : "";
  const btnText = isPending
    ? running
      ? "正在停止…"
      : "正在派发…"
    : running
      ? `${ICON_STOP_SVG}<span>停止执行</span>`
      : runnable
        ? `${ICON_PLAY_SVG}<span>立即运行</span>`
        : "已完成";

  return `<div class="task-history-panel">
    <div class="task-history-header">
      <span class="task-history-title">自主执行轨迹</span>
      <button type="button" class="task-detail-run-btn${running ? " is-running" : ""}${isPending ? " is-pending" : ""}" ${
        running ? `data-task-cancel="${rowId}"` : `data-task-run="${rowId}"`
      }${disabledAttr}>${btnText}</button>
    </div>
    <div class="task-history-list">${itemsHtml}</div>
  </div>`;
}
