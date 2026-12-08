import { Node, mergeAttributes } from "@tiptap/core";
import {
  fetchEmbedData,
  saveEmbedCell,
  type RecordEmbedData,
  type SheetEmbedData,
  type WorkbookEmbedData,
} from "./embedClient";

export interface SheetEmbedOptions {
  getAssetBaseUrl: () => string;
  onOpenSheet?: (path: string, viewOrSheet?: string) => void;
}

export function parseEmbedAttrString(raw: string): Record<string, string> {
  const attrs: Record<string, string> = {};
  const re = /([a-zA-Z0-9_-]+)\s*=\s*"([^"]*)"/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(raw)) !== null) {
    attrs[match[1]] = match[2];
  }
  return attrs;
}

export function serializeSheetEmbedMarkdown(attrs: Record<string, unknown>): string {
  const parts: string[] = [];
  const path = String(attrs.path || "").trim();
  if (!path) return "";
  parts.push(`path="${path}"`);
  if (attrs.view) parts.push(`view="${String(attrs.view)}"`);
  if (attrs.mode) parts.push(`mode="${String(attrs.mode)}"`);
  if (attrs.sheet) parts.push(`sheet="${String(attrs.sheet)}"`);
  if (attrs.range) parts.push(`range="${String(attrs.range)}"`);
  const height = Number(attrs.height || 320);
  if (Number.isFinite(height) && height > 0) parts.push(`height="${Math.round(height)}"`);
  return `:::sheet-embed{${parts.join(" ")}}:::`;
}

export const SHEET_EMBED_UPDATED_EVENT = "qmx:sheet-embed-updated";

export function notifySheetEmbedUpdated(path: string): void {
  const clean = path.trim();
  if (!clean || typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent(SHEET_EMBED_UPDATED_EVENT, { detail: { path: clean } }),
  );
}

export const SheetEmbedNode = Node.create<SheetEmbedOptions>({
  name: "sheetEmbed",
  group: "block",
  atom: true,
  draggable: true,
  selectable: true,

  addOptions() {
    return {
      getAssetBaseUrl: () => "",
      onOpenSheet: undefined,
    };
  },

  addAttributes() {
    return {
      path: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-path") || "",
        renderHTML: (attrs) => ({ "data-path": attrs.path }),
      },
      view: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-view") || "",
        renderHTML: (attrs) => (attrs.view ? { "data-view": attrs.view } : {}),
      },
      mode: {
        default: "table",
        parseHTML: (el) => el.getAttribute("data-mode") || "table",
        renderHTML: (attrs) => (attrs.mode ? { "data-mode": attrs.mode } : {}),
      },
      sheet: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-sheet") || "",
        renderHTML: (attrs) => (attrs.sheet ? { "data-sheet": attrs.sheet } : {}),
      },
      range: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-range") || "",
        renderHTML: (attrs) => (attrs.range ? { "data-range": attrs.range } : {}),
      },
      height: {
        default: 320,
        parseHTML: (el) => Number(el.getAttribute("data-height") || 320) || 320,
        renderHTML: (attrs) => ({ "data-height": String(attrs.height || 320) }),
      },
    };
  },

  parseHTML() {
    return [{ tag: 'div[data-type="sheet-embed"]' }];
  },

  renderHTML({ HTMLAttributes }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-type": "sheet-embed",
        class: "qmx-sheet-embed",
      }),
    ];
  },

  addNodeView() {
    return ({ node, editor, getPos }) => {
      const card = document.createElement("div");
      card.className = "qmx-sheet-embed";
      card.setAttribute("data-type", "sheet-embed");
      card.setAttribute("contenteditable", "false");

      const header = document.createElement("div");
      header.className = "qmx-embed-header";

      const titleWrap = document.createElement("div");
      titleWrap.className = "qmx-embed-title-wrap";
      const icon = document.createElement("span");
      icon.className = "qmx-embed-icon";
      icon.textContent = "⊞";
      const titleEl = document.createElement("span");
      titleEl.className = "qmx-embed-title";
      titleEl.textContent = String(node.attrs.path || "实时表格");
      titleWrap.append(icon, titleEl);

      const controls = document.createElement("div");
      controls.className = "qmx-embed-controls";

      const switcher = document.createElement("select");
      switcher.className = "qmx-embed-switcher";
      switcher.setAttribute("aria-label", "切换表格视图或工作表");
      switcher.style.display = "none";

      const refreshBtn = document.createElement("button");
      refreshBtn.type = "button";
      refreshBtn.className = "qmx-embed-btn";
      refreshBtn.textContent = "↻";
      refreshBtn.title = "刷新实时数据";
      refreshBtn.setAttribute("aria-label", "刷新实时数据");

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "qmx-embed-btn is-accent";
      openBtn.textContent = "在表格中打开 ↗";

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "qmx-embed-btn";
      removeBtn.textContent = "×";
      removeBtn.title = "移除嵌入块";
      removeBtn.setAttribute("aria-label", "移除嵌入块");

      controls.append(switcher, refreshBtn, openBtn, removeBtn);
      header.append(titleWrap, controls);

      const noticeEl = document.createElement("div");
      noticeEl.className = "qmx-embed-notice hidden";
      noticeEl.setAttribute("role", "status");

      const body = document.createElement("div");
      body.className = "qmx-embed-body";
      body.style.maxHeight = `${Number(node.attrs.height || 320)}px`;
      body.innerHTML = `<div class="qmx-embed-state">正在加载实时表格…</div>`;

      card.append(header, noticeEl, body);

      let currentNode = node;
      let currentAttrs = { ...node.attrs };
      let currentRevision = "";
      let loadSeq = 0;
      let noticeTimer: number | null = null;

      const showNotice = (message: string, isError: boolean) => {
        if (noticeTimer !== null) {
          window.clearTimeout(noticeTimer);
          noticeTimer = null;
        }
        noticeEl.textContent = message;
        noticeEl.className = `qmx-embed-notice${isError ? " is-error" : ""}`;
        if (!isError) {
          noticeTimer = window.setTimeout(() => {
            noticeEl.className = "qmx-embed-notice hidden";
            noticeEl.textContent = "";
          }, 2600);
        }
      };

      const clearNotice = () => {
        if (noticeTimer !== null) {
          window.clearTimeout(noticeTimer);
          noticeTimer = null;
        }
        noticeEl.className = "qmx-embed-notice hidden";
        noticeEl.textContent = "";
      };

      const updateNodeAttr = (patch: Record<string, unknown>) => {
        currentAttrs = { ...currentAttrs, ...patch };
        if (typeof getPos === "function") {
          const pos = getPos();
          if (typeof pos === "number") {
            editor.view.dispatch(
              editor.state.tr.setNodeMarkup(pos, undefined, currentAttrs),
            );
          }
        }
      };

      const load = async () => {
        const seq = ++loadSeq;
        const path = String(currentAttrs.path || "").trim();
        if (!path) {
          body.innerHTML = `<div class="qmx-embed-state">未指定表格路径</div>`;
          return;
        }
        refreshBtn.disabled = true;
        refreshBtn.classList.add("is-loading");
        try {
          const data = await fetchEmbedData(this.options.getAssetBaseUrl(), {
            path,
            view: String(currentAttrs.view || ""),
            sheet: String(currentAttrs.sheet || ""),
            range: String(currentAttrs.range || ""),
          });
          if (seq !== loadSeq) return;
          currentRevision = data.revision;
          clearNotice();
          renderLoaded(data);
        } catch (err) {
          if (seq !== loadSeq) return;
          body.innerHTML = `<div class="qmx-embed-state is-error">${escapeHtml(
            err instanceof Error ? err.message : "加载失败",
          )}</div>`;
        } finally {
          if (seq === loadSeq) {
            refreshBtn.disabled = false;
            refreshBtn.classList.remove("is-loading");
          }
        }
      };

      const renderLoaded = (data: SheetEmbedData) => {
        titleEl.textContent = data.title || data.path;
        switcher.innerHTML = "";
        if (data.kind === "record" && data.views.length > 0) {
          switcher.style.display = "";
          for (const v of data.views) {
            const opt = document.createElement("option");
            opt.value = v.view_id;
            opt.textContent = v.name || v.view_id;
            opt.selected = v.view_id === data.view_id;
            switcher.appendChild(opt);
          }
          renderRecordTable(data);
        } else if (data.kind === "workbook") {
          if (data.sheets.length > 1) {
            switcher.style.display = "";
            for (const s of data.sheets) {
              const opt = document.createElement("option");
              opt.value = s.name;
              opt.textContent = s.name;
              opt.selected = s.sheet_id === data.sheet_id;
              switcher.appendChild(opt);
            }
          } else {
            switcher.style.display = "none";
          }
          renderWorkbookTable(data);
        }
      };

      const renderRecordTable = (data: RecordEmbedData) => {
        const table = document.createElement("table");
        table.className = "qmx-embed-table";
        const thead = document.createElement("thead");
        const headTr = document.createElement("tr");
        for (const col of data.columns) {
          const th = document.createElement("th");
          th.textContent = col.name || col.column_id;
          headTr.appendChild(th);
        }
        thead.appendChild(headTr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        for (const row of data.rows) {
          const tr = document.createElement("tr");
          const rowId = String(row.row_id || "");
          for (const col of data.columns) {
            const td = document.createElement("td");
            const val = row[col.column_id];
            td.textContent = val === null || val === undefined ? "" : String(val);
            td.title = "双击原地编辑并同步回源表";
            td.addEventListener("dblclick", (event) => {
              event.stopPropagation();
              beginInlineEdit(td, td.textContent || "", async (nextVal) => {
                try {
                  const res = await saveEmbedCell(this.options.getAssetBaseUrl(), {
                    path: data.path,
                    base_revision: currentRevision,
                    row_id: rowId,
                    column_id: col.column_id,
                    value: nextVal,
                  });
                  if (res.ok) {
                    if (res.revision) currentRevision = res.revision;
                    clearNotice();
                    notifySheetEmbedUpdated(data.path);
                    return { ok: true };
                  }
                  const errMsg = res.detail || "保存失败，已恢复原值";
                  showNotice(errMsg, true);
                  return { ok: false, error: errMsg };
                } catch (err) {
                  const errMsg =
                    err instanceof Error ? err.message : "保存失败，已恢复原值";
                  showNotice(errMsg, true);
                  return { ok: false, error: errMsg };
                }
              });
            });
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        body.innerHTML = "";
        body.appendChild(table);
        if (data.truncated) {
          const foot = document.createElement("div");
          foot.className = "qmx-embed-foot";
          foot.textContent = `已展示前 ${data.rows.length} / ${data.total_rows} 行`;
          body.appendChild(foot);
        }
      };

      const renderWorkbookTable = (data: WorkbookEmbedData) => {
        const table = document.createElement("table");
        table.className = "qmx-embed-table is-workbook";
        const tbody = document.createElement("tbody");
        const colSet = new Set<string>();
        for (const r of data.rows) {
          for (const colLetter of Object.keys(r.cells)) colSet.add(colLetter);
        }
        const cols = Array.from(colSet).sort((a, b) => a.length - b.length || a.localeCompare(b));
        const covered = new Set<string>();
        const mergeMap = new Map<string, { rs: number; cs: number }>();
        for (const m of data.merges) {
          mergeMap.set(`${m.r1}:${m.c1}`, { rs: m.r2 - m.r1 + 1, cs: m.c2 - m.c1 + 1 });
          for (let r = m.r1; r <= m.r2; r += 1) {
            for (let c = m.c1; c <= m.c2; c += 1) {
              if (r !== m.r1 || c !== m.c1) covered.add(`${r}:${c}`);
            }
          }
        }

        for (const rowObj of data.rows) {
          const tr = document.createElement("tr");
          const rIdx = rowObj.row - 1;
          for (let ci = 0; ci < cols.length; ci += 1) {
            const colLetter = cols[ci];
            const cIdx = lettersToIdx(colLetter);
            if (covered.has(`${rIdx}:${cIdx}`)) continue;
            const td = document.createElement("td");
            const span = mergeMap.get(`${rIdx}:${cIdx}`);
            if (span) {
              if (span.rs > 1) td.rowSpan = span.rs;
              if (span.cs > 1) td.colSpan = span.cs;
            }
            const cell = rowObj.cells[colLetter];
            td.textContent = cell?.v !== undefined ? String(cell.v) : cell?.f || "";
            td.title = "双击原地编辑并同步回源表";
            const ref = `${colLetter}${rowObj.row}`;
            td.addEventListener("dblclick", (event) => {
              event.stopPropagation();
              const displayBefore = td.textContent || "";
              const initialInput = cell?.f || displayBefore;
              beginInlineEdit(
                td,
                initialInput,
                async (nextVal) => {
                  try {
                    const res = await saveEmbedCell(this.options.getAssetBaseUrl(), {
                      path: data.path,
                      base_revision: currentRevision,
                      sheet: data.sheet_name,
                      cell_ref: ref,
                      value: nextVal,
                    });
                    if (res.ok) {
                      if (res.revision) currentRevision = res.revision;
                      clearNotice();
                      notifySheetEmbedUpdated(data.path);
                      await load();
                      return { ok: true };
                    }
                    const errMsg = res.detail || "保存失败，已恢复原值";
                    showNotice(errMsg, true);
                    return { ok: false, error: errMsg };
                  } catch (err) {
                    const errMsg =
                      err instanceof Error ? err.message : "保存失败，已恢复原值";
                    showNotice(errMsg, true);
                    return { ok: false, error: errMsg };
                  }
                },
                displayBefore,
              );
            });
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        body.innerHTML = "";
        body.appendChild(table);
      };

      switcher.addEventListener("change", () => {
        const val = switcher.value;
        if (String(currentAttrs.path || "").endsWith(".qsheet.json")) {
          updateNodeAttr({ sheet: val });
        } else {
          updateNodeAttr({ view: val });
        }
        void load();
      });

      refreshBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        void load();
      });

      openBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        const path = String(currentAttrs.path || "").trim();
        if (path && this.options.onOpenSheet) {
          this.options.onOpenSheet(path, String(currentAttrs.view || currentAttrs.sheet || ""));
        }
      });

      removeBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (typeof getPos === "function") {
          const pos = getPos();
          if (typeof pos === "number") {
            editor.chain().focus().deleteRange({ from: pos, to: pos + currentNode.nodeSize }).run();
          }
        }
      });

      void load();
      return {
        dom: card,
        stopEvent: (event: Event) => {
          const target = event.target;
          return target instanceof Node && card.contains(target);
        },
        ignoreMutation: () => true,
        update: (updatedNode) => {
          if (updatedNode.type.name !== currentNode.type.name) return false;
          const prev = currentAttrs;
          const next = updatedNode.attrs;
          currentNode = updatedNode;
          currentAttrs = { ...next };
          body.style.maxHeight = `${Number(next.height || 320)}px`;
          const queryChanged =
            String(prev.path || "") !== String(next.path || "") ||
            String(prev.view || "") !== String(next.view || "") ||
            String(prev.sheet || "") !== String(next.sheet || "") ||
            String(prev.range || "") !== String(next.range || "");
          if (queryChanged) {
            void load();
          }
          return true;
        },
        destroy: () => {
          loadSeq += 1;
          if (noticeTimer !== null) {
            window.clearTimeout(noticeTimer);
            noticeTimer = null;
          }
        },
      };
    };
  },
});

export function beginInlineEdit(
  td: HTMLTableCellElement,
  initial: string,
  onCommit: (next: string) => Promise<{ ok: boolean; error?: string }>,
  fallbackDisplay?: string,
): void {
  if (td.querySelector("input")) return;
  const restoreText = fallbackDisplay ?? initial;
  const input = document.createElement("input");
  input.type = "text";
  input.className = "qmx-embed-cell-input";
  input.value = initial;
  td.textContent = "";
  td.appendChild(input);
  input.focus();
  input.select();

  let done = false;
  const finish = async (save: boolean) => {
    if (done) return;
    done = true;
    const next = input.value;
    if (!save || next === initial) {
      td.textContent = restoreText;
      return;
    }
    td.textContent = next;
    td.classList.add("is-saving");
    try {
      const result = await onCommit(next);
      if (!result.ok) {
        td.textContent = restoreText;
      }
    } finally {
      td.classList.remove("is-saving");
    }
  };
  input.addEventListener("blur", () => void finish(true));
  input.addEventListener("dblclick", (e) => e.stopPropagation());
  const stopKeyboardPropagation = (event: KeyboardEvent) => {
    event.stopPropagation();
    event.stopImmediatePropagation();
  };
  input.addEventListener(
    "keydown",
    (e) => {
      stopKeyboardPropagation(e);
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        void finish(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        void finish(false);
      }
    },
    true,
  );
  input.addEventListener("keypress", stopKeyboardPropagation, true);
  input.addEventListener("keyup", stopKeyboardPropagation, true);
}

function lettersToIdx(letters: string): number {
  let n = 0;
  for (let i = 0; i < letters.length; i += 1) {
    n = n * 26 + (letters.charCodeAt(i) - 64);
  }
  return n - 1;
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
