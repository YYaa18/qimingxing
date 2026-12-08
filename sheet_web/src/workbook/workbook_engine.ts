import {
  sharedContextMenu,
  toMarkdownTable,
  type ContextMenuItem,
} from "../core/context_menu";
import type {
  ISheetEngine,
  SheetEnvelope,
  SurfaceContextSnapshot,
  ToolbarDescriptor,
} from "../core/engine";
import { ToolbarDropdownController } from "../core/toolbar";
import type { IncomingBridgeMessage } from "../types";
import {
  parseClipboardHTML,
  parseClipboardTSV,
  serializeRangeToHTML,
  serializeRangeToTSV,
} from "./clipboard";
import { OfflineFormulaEngine, type IFormulaEngine } from "./formula_adapter";
import { WorkbookGridRenderer } from "./grid_renderer";
import {
  parseA1Range,
  rangeToA1,
  WorkbookModel,
  type CellRange,
  type WorkbookPayload,
} from "./model";
import { SheetTabsBar } from "./sheet_tabs";
import { applyWorkbookSkin, WORKBOOK_SKINS, type WorkbookSkinId } from "./skins";

export interface WorkbookHostCallbacks {
  postMessage: (message: Record<string, unknown>) => void;
  showToast: (text: string) => void;
  onDimensionsChanged?: (rows: number, columns: number) => void;
}

export class WorkbookEngine implements ISheetEngine {
  readonly kind = "workbook" as const;

  private container: HTMLElement | null = null;
  private root: HTMLDivElement | null = null;
  private toolbarEl: HTMLElement | null = null;
  private dropdownCtrl: ToolbarDropdownController | null = null;
  private mergeButton: HTMLButtonElement | null = null;
  private highlightChip: HTMLDivElement | null = null;
  private statusEl: HTMLSpanElement | null = null;

  private model: WorkbookModel | null = null;
  private formulaEngine: IFormulaEngine = new OfflineFormulaEngine();
  private renderer: WorkbookGridRenderer | null = null;
  private tabsBar: SheetTabsBar | null = null;
  private readonly host: WorkbookHostCallbacks;

  private dirty = false;
  private saveTimer: number | null = null;
  private highlightLabel = "";
  private activeHighlights: CellRange[] = [];
  private searchQuery = "";

  constructor(host: WorkbookHostCallbacks) {
    this.host = host;
  }

  mount(container: HTMLElement): void {
    this.destroy();
    this.container = container;
    this.root = document.createElement("div");
    this.root.className = "wb-workspace";

    this.toolbarEl = this.buildToolbar();
    this.root.appendChild(this.toolbarEl);
    this.dropdownCtrl = new ToolbarDropdownController(this.toolbarEl);

    const gridWrap = document.createElement("div");
    gridWrap.className = "wb-grid-stage";
    this.root.appendChild(gridWrap);

    this.renderer = new WorkbookGridRenderer(gridWrap, {
      onSelect: () => {
        this.updateMergeButtonLabel();
        this.updateSelectionStats();
        this.syncFormatMenuState();
        this.emitContextChanged();
        this.emitToolbarState();
      },
      onEditCommit: (r, c, rawInput) => {
        if (!this.model) return;
        this.model.setCellInput(r, c, rawInput);
        this.afterMutation();
      },
      onColResize: (col, width) => {
        if (!this.model) return;
        this.model.setColWidth(col, width);
        this.markDirtyAndScheduleSave();
      },
      onFillRange: (src, dst) => {
        if (!this.model) return;
        if (this.model.fillSelection(src, dst)) {
          this.afterMutation();
        }
      },
      onOpenDoc: (docPath, title) => {
        this.host.postMessage({
          type: "sheet.open_doc",
          doc_path: docPath,
          title,
        });
      },
      onOpenAttachment: (assetId, name) => {
        this.host.postMessage({
          type: "sheet.open_attachment",
          asset_id: assetId,
          name,
        });
      },
      onContextMenu: (e, target) => this.openContextMenu(e, target),
    });

    this.tabsBar = new SheetTabsBar(this.root, {
      onSelect: (sheetId) => {
        if (!this.model) return;
        this.model.setActiveSheet(sheetId);
        this.renderAll();
        this.emitContextChanged();
      },
      onAdd: () => {
        if (!this.model) return;
        this.model.addSheet();
        this.afterMutation();
      },
      onRename: (sheetId, newName) => {
        if (!this.model) return;
        if (this.model.renameSheet(sheetId, newName)) {
          this.afterMutation();
        }
      },
      onCancelRename: () => {
        this.renderAll();
      },
      onDelete: (sheetId) => {
        if (!this.model) return;
        const target = this.model.data.sheets.find((s) => s.sheet_id === sheetId);
        const sheetName = target?.name ?? "";
        if (this.model.deleteSheet(sheetId)) {
          this.afterMutation();
          if (sheetName) {
            this.host.showToast(`已删除工作表「${sheetName}」（按 ⌘Z 撤销）`);
          }
        }
      },
    });

    this.root.addEventListener("copy", this.handleCopy);
    this.root.addEventListener("paste", this.handlePaste);
    this.root.addEventListener("keydown", this.handleShortcuts);
    container.appendChild(this.root);
  }

  load(payload: SheetEnvelope): void {
    const wb = payload as unknown as WorkbookPayload;
    this.model = new WorkbookModel(wb);
    this.dirty = false;
    this.activeHighlights = [];
    this.highlightLabel = "";
    this.formulaEngine.rebuild(this.model.data);
    this.renderAll();
    this.emitContextChanged();
  }

  destroy(): void {
    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }
    this.root?.removeEventListener("copy", this.handleCopy);
    this.root?.removeEventListener("paste", this.handlePaste);
    this.root?.removeEventListener("keydown", this.handleShortcuts);
    this.renderer?.destroy();
    this.tabsBar?.destroy();
    this.root?.remove();
    this.renderer = null;
    this.tabsBar = null;
    this.root = null;
    this.toolbarEl = null;
  }

  getContextSnapshot(): SurfaceContextSnapshot | null {
    if (!this.model) return null;
    const sheet = this.model.activeSheet;
    const sel = this.renderer?.getSelection() ?? { r1: 0, c1: 0, r2: 0, c2: 0 };
    const rangeRef = `${sheet.name}!${rangeToA1(sel)}`;
    return {
      sheet_path: this.model.data.sheet_path,
      sheet_title: this.model.data.title,
      sheet_revision: this.model.data.revision,
      active_view: sheet.name,
      dirty: this.dirty,
      sheet_selection: {
        row_ids: [],
        column_ids: [],
        cell_range: rangeRef,
        selected_text: this.renderer?.getDisplayText(sel.r1, sel.c1) ?? "",
      },
    };
  }

  getToolbarDescriptor(): ToolbarDescriptor {
    return {
      leftDropdowns: [],
      contextChips: this.highlightLabel ? [this.highlightLabel] : [],
      rightDropdowns: [],
    };
  }

  handleMessage(message: IncomingBridgeMessage): boolean {
    const raw = message as unknown as Record<string, unknown>;
    const type = String(raw.type ?? "");
    if (type === "sheet.save_result") {
      const ok = Boolean(raw.ok);
      if (ok && this.model && typeof raw.revision === "string" && raw.revision) {
        this.model.data.revision = raw.revision;
        this.dirty = false;
        this.updateStatusText("已保存");
      } else if (!ok) {
        this.updateStatusText("保存失败");
      }
      return true;
    }
    if (type === "workbook.highlight") {
      if (!this.model) return true;
      const sheetRef = String(raw.sheet ?? "").trim();
      if (sheetRef) this.model.setActiveSheet(sheetRef);
      const rawRanges = Array.isArray(raw.ranges) ? raw.ranges : [];
      const parsed: CellRange[] = [];
      for (const item of rawRanges) {
        const res = parseA1Range(String(item ?? ""));
        if (res) {
          if (res.sheet) this.model.setActiveSheet(res.sheet);
          parsed.push(res.range);
        }
      }
      this.activeHighlights = parsed;
      this.highlightLabel = String(raw.label ?? "").trim() || `已高亮 ${parsed.length} 处区域`;
      this.renderAll();
      this.renderer?.setHighlights(parsed);
      return true;
    }
    if (type === "workbook.clear_highlight") {
      this.activeHighlights = [];
      this.highlightLabel = "";
      this.renderAll();
      this.renderer?.setHighlights([]);
      return true;
    }
    if (type === "sheet.toolbar_action") {
      const action = String(raw.action ?? "");
      if (action === "wb_format") {
        this.handleFormatAction(String(raw.format ?? ""));
      } else if (action === "wb_skin") {
        this.handleApplySkin(String(raw.skin ?? "") as WorkbookSkinId);
      } else if (action === "wb_merge") {
        this.toggleMergeSelection();
      } else if (action === "wb_search" || action === "search") {
        this.searchQuery = String(raw.query ?? "");
        this.renderer?.setSearchQuery(this.searchQuery);
      } else if (action === "wb_tool") {
        this.handleToolAction(String(raw.tool ?? ""));
      } else if (action === "wb_clear_highlight") {
        this.activeHighlights = [];
        this.highlightLabel = "";
        this.renderAll();
        this.renderer?.setHighlights([]);
      }
      return true;
    }
    return false;
  }

  private handleToolAction(action: string): void {
    if (action === "undo") {
      this.undo();
      return;
    }
    if (action === "redo") {
      this.redo();
      return;
    }
    if (!this.model) return;
    if (action === "add-sheet") {
      this.model.addSheet();
      this.afterMutation();
      return;
    }
    if (action === "convert-to-record") {
      const sel = this.renderer?.getSelection();
      const hasMultiCell = sel && (sel.r1 !== sel.r2 || sel.c1 !== sel.c2);
      this.host.postMessage({
        type: "sheet.convert_mode",
        direction: "workbook_to_record",
        source_path: this.model.data.sheet_path,
        sheet: this.model.activeSheet.name,
        range: hasMultiCell && sel ? rangeToA1(sel) : "",
      });
    }
  }

  private emitToolbarState(): void {
    if (!this.model) return;
    this.host.postMessage({
      type: "sheet.toolbar_state",
      kind: "workbook",
      can_undo: this.model.canUndo,
      can_redo: this.model.canRedo,
      merge_label: this.mergeButton?.textContent ?? "合并单元格",
      read_only: Boolean(this.model.data.read_only),
      highlight_active: this.activeHighlights.length > 0,
      highlight_label: this.highlightLabel,
    });
  }

  undo(): void {
    if (!this.model?.undo()) return;
    this.afterMutation();
  }

  redo(): void {
    if (!this.model?.redo()) return;
    this.afterMutation();
  }

  private buildToolbar(): HTMLElement {
    const bar = document.createElement("header");
    bar.className = "sheet-toolbar wb-toolbar";

    bar.innerHTML = `
      <div class="toolbar-dropdown" data-dropdown="wb-format">
        <button class="toolbar-button toolbar-dropdown-trigger" type="button" aria-haspopup="menu" aria-expanded="false">
          <span class="dropdown-value">格式</span>
          <span class="dropdown-caret">▾</span>
        </button>
        <div class="toolbar-dropdown-menu wb-format-menu" role="menu">
          <div class="wb-format-section">
            <div class="wb-color-label">文字样式</div>
            <div class="wb-format-quick-row">
              <button class="wb-quick-btn" type="button" role="menuitemcheckbox" aria-label="加粗 (⌘B)" title="加粗 (⌘B)" data-wb-fmt="bold"><strong>B</strong></button>
              <button class="wb-quick-btn" type="button" role="menuitemcheckbox" aria-label="斜体 (⌘I)" title="斜体 (⌘I)" data-wb-fmt="italic"><em>I</em></button>
              <button class="wb-quick-btn" type="button" role="menuitemcheckbox" aria-label="下划线 (⌘U)" title="下划线 (⌘U)" data-wb-fmt="underline"><span style="text-decoration:underline">U</span></button>
              <button class="wb-quick-btn" type="button" role="menuitemcheckbox" aria-label="删除线" title="删除线" data-wb-fmt="strike"><span style="text-decoration:line-through">S</span></button>
              <button class="wb-quick-btn wb-quick-btn-wide" type="button" role="menuitemcheckbox" aria-label="自动换行" title="自动换行" data-wb-fmt="wrap">换行</button>
            </div>
          </div>
          <div class="wb-format-section">
            <div class="wb-color-label">对齐方式</div>
            <div class="wb-format-quick-row">
              <button class="wb-quick-btn wb-quick-btn-flex" type="button" role="menuitemradio" data-wb-fmt="align-left">左对齐</button>
              <button class="wb-quick-btn wb-quick-btn-flex" type="button" role="menuitemradio" data-wb-fmt="align-center">居中</button>
              <button class="wb-quick-btn wb-quick-btn-flex" type="button" role="menuitemradio" data-wb-fmt="align-right">右对齐</button>
            </div>
          </div>
          <div class="toolbar-menu-divider"></div>
          <div class="wb-color-section">
            <div class="wb-color-label">填充底色</div>
            <div class="wb-color-swatches">
              <button class="wb-color-swatch is-clear" type="button" title="无底色" data-wb-fmt="bg-clear"></button>
              <button class="wb-color-swatch" type="button" title="浅灰表头" style="background:#eef0f3" data-wb-fmt="bg-soft"></button>
              <button class="wb-color-swatch" type="button" title="浅蓝强调" style="background:rgba(47,79,127,0.14)" data-wb-fmt="bg-blue"></button>
              <button class="wb-color-swatch" type="button" title="浅绿正向" style="background:rgba(22,163,74,0.14)" data-wb-fmt="bg-green"></button>
              <button class="wb-color-swatch" type="button" title="浅琥珀提示" style="background:rgba(217,119,6,0.14)" data-wb-fmt="bg-amber"></button>
              <button class="wb-color-swatch" type="button" title="浅红告警" style="background:rgba(220,38,38,0.13)" data-wb-fmt="bg-red"></button>
            </div>
          </div>
          <div class="wb-color-section">
            <div class="wb-color-label">文字颜色</div>
            <div class="wb-color-swatches">
              <button class="wb-text-swatch is-clear" type="button" title="默认文字色" data-wb-fmt="fg-clear">A</button>
              <button class="wb-text-swatch" type="button" title="强调蓝" style="color:var(--accent)" data-wb-fmt="fg-accent">A</button>
              <button class="wb-text-swatch" type="button" title="正向绿" style="color:var(--diff-add-text)" data-wb-fmt="fg-green">A</button>
              <button class="wb-text-swatch" type="button" title="提示琥珀" style="color:var(--tone-warn-text)" data-wb-fmt="fg-amber">A</button>
              <button class="wb-text-swatch" type="button" title="告警红" style="color:var(--diff-remove-text)" data-wb-fmt="fg-red">A</button>
              <button class="wb-text-swatch" type="button" title="弱化灰" style="color:var(--fg-subtle)" data-wb-fmt="fg-muted">A</button>
            </div>
          </div>
          <div class="toolbar-menu-divider"></div>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="border-all"><span class="menu-item-check"></span><span class="menu-item-label">全边框</span></button>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="border-bottom"><span class="menu-item-check"></span><span class="menu-item-label">底边框</span></button>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="border-double"><span class="menu-item-check"></span><span class="menu-item-label">财务双底线</span></button>
          <button class="toolbar-menu-item" type="button" data-wb-fmt="border-clear"><span class="menu-item-check"></span><span class="menu-item-label">清除边框</span></button>
          <div class="toolbar-menu-divider"></div>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="num-currency"><span class="menu-item-check"></span><span class="menu-item-label">货币格式 (¥#,##0)</span></button>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="num-comma"><span class="menu-item-check"></span><span class="menu-item-label">千分位 (#,##0.00)</span></button>
          <button class="toolbar-menu-item" type="button" role="menuitemradio" data-wb-fmt="num-percent"><span class="menu-item-check"></span><span class="menu-item-label">百分比 (0.0%)</span></button>
          <div class="toolbar-menu-divider"></div>
          <button class="toolbar-menu-item" type="button" role="menuitemcheckbox" data-wb-fmt="freeze-top"><span class="menu-item-check"></span><span class="menu-item-label">冻结首行</span></button>
          <button class="toolbar-menu-item" type="button" data-wb-fmt="clear-fmt"><span class="menu-item-check"></span><span class="menu-item-label">清除格式</span></button>
        </div>
      </div>

      <div class="toolbar-dropdown" data-dropdown="wb-skin">
        <button class="toolbar-button toolbar-dropdown-trigger" type="button" aria-haspopup="menu" aria-expanded="false" title="一键套用专业报表皮肤">
          <span class="dropdown-value">美颜</span>
          <span class="dropdown-caret">▾</span>
        </button>
        <div class="toolbar-dropdown-menu wb-skin-menu" role="menu">
          ${WORKBOOK_SKINS.map(
            (skin) =>
              `<button class="toolbar-menu-item wb-skin-item" type="button" data-wb-skin="${skin.id}">
                <span class="wb-skin-title">${skin.label}</span>
                <span class="wb-skin-desc">${skin.desc}</span>
              </button>`,
          ).join("")}
        </div>
      </div>

      <button id="wb-merge-btn" class="toolbar-button" type="button" title="合并或取消合并选中单元格">合并单元格</button>
      <div id="wb-highlight-chip" class="wb-highlight-chip hidden"></div>

      <div class="toolbar-spacer"></div>

      <input id="wb-search-input" class="search-input" type="search" placeholder="搜索单元格…" autocomplete="off" />

      <div class="toolbar-dropdown" data-dropdown="wb-tools">
        <button class="toolbar-button toolbar-dropdown-trigger" type="button" aria-haspopup="menu" aria-expanded="false">
          <span class="dropdown-value">工具</span>
          <span class="dropdown-caret">▾</span>
        </button>
        <div class="toolbar-dropdown-menu is-align-right" role="menu">
          <button class="toolbar-menu-item" type="button" data-wb-tool="undo"><span class="menu-item-label">撤销</span><span class="menu-item-shortcut">⌘Z</span></button>
          <button class="toolbar-menu-item" type="button" data-wb-tool="redo"><span class="menu-item-label">重做</span><span class="menu-item-shortcut">⇧⌘Z</span></button>
          <div class="toolbar-menu-divider"></div>
          <button class="toolbar-menu-item" type="button" data-wb-tool="add-sheet"><span class="menu-item-label">+ 新建工作表</span></button>
          <div class="toolbar-menu-divider"></div>
          <button class="toolbar-menu-item" type="button" data-wb-tool="convert-to-record"><span class="menu-item-label">提取为结构化智能表…</span></button>
        </div>
      </div>
      <span id="wb-status-text" class="wb-status-text"></span>
    `;

    this.mergeButton = bar.querySelector("#wb-merge-btn");
    this.highlightChip = bar.querySelector("#wb-highlight-chip");
    this.statusEl = bar.querySelector("#wb-status-text");

    this.mergeButton?.addEventListener("click", () => this.toggleMergeSelection());
    bar
      .querySelector('[data-dropdown="wb-format"] .toolbar-dropdown-trigger')
      ?.addEventListener("click", () => this.syncFormatMenuState());

    const searchInput = bar.querySelector<HTMLInputElement>("#wb-search-input");
    searchInput?.addEventListener("input", () => {
      this.searchQuery = searchInput.value;
      this.renderer?.setSearchQuery(this.searchQuery);
    });

    bar.addEventListener("click", (e) => {
      const target = (e.target as HTMLElement).closest<HTMLElement>("[data-wb-fmt],[data-wb-tool],[data-wb-skin]");
      if (!target) return;
      this.dropdownCtrl?.closeAll();
      const fmtAction = target.dataset.wbFmt;
      if (fmtAction) this.handleFormatAction(fmtAction);
      const skinId = target.dataset.wbSkin as WorkbookSkinId | undefined;
      if (skinId) this.handleApplySkin(skinId);
      const toolAction = target.dataset.wbTool;
      if (toolAction === "undo") this.undo();
      else if (toolAction === "redo") this.redo();
      else if (toolAction === "add-sheet" && this.model) {
        this.model.addSheet();
        this.afterMutation();
      } else if (toolAction === "convert-to-record" && this.model) {
        const sel = this.renderer?.getSelection();
        const hasMultiCell = sel && (sel.r1 !== sel.r2 || sel.c1 !== sel.c2);
        this.host.postMessage({
          type: "sheet.convert_mode",
          direction: "workbook_to_record",
          source_path: this.model.data.sheet_path,
          sheet: this.model.activeSheet.name,
          range: hasMultiCell && sel ? rangeToA1(sel) : "",
        });
      }
    });

    return bar;
  }

  private toggleMergeSelection(): void {
    if (!this.model || !this.renderer || this.model.data.read_only) return;
    const sel = this.renderer.getSelection();
    const hasMerge = this.model.getMergeIndex().hasAnyMergeIn(sel);
    const changed = hasMerge ? this.model.unmergeRange(sel) : this.model.mergeRange(sel);
    if (changed) this.afterMutation();
    else this.host.showToast("请先框选多个单元格再合并");
  }

  private handleFormatAction(action: string): void {
    if (!this.model || !this.renderer || this.model.data.read_only) return;
    const sel = this.renderer.getSelection();
    const anchorCell = this.model.activeSheet.cells[`${sel.r1}:${sel.c1}`];
    const curStyle = anchorCell?.s ? this.model.data.styles[anchorCell.s] : undefined;
    switch (action) {
      case "bold":
        this.model.applyStylePatch(sel, { bold: !curStyle?.bold });
        break;
      case "italic":
        this.model.applyStylePatch(sel, { italic: !curStyle?.italic });
        break;
      case "underline":
        this.model.applyStylePatch(sel, { underline: !curStyle?.underline });
        break;
      case "strike":
        this.model.applyStylePatch(sel, { strike: !curStyle?.strike });
        break;
      case "wrap":
        this.model.applyStylePatch(sel, { wrap: !curStyle?.wrap });
        break;
      case "align-left":
        this.model.applyStylePatch(sel, { align: "left" });
        break;
      case "align-center":
        this.model.applyStylePatch(sel, { align: "center" });
        break;
      case "align-right":
        this.model.applyStylePatch(sel, { align: "right" });
        break;
      case "bg-soft":
        this.model.applyStylePatch(sel, { bg: "var(--surface)" });
        break;
      case "bg-blue":
        this.model.applyStylePatch(sel, { bg: "var(--accent-soft)" });
        break;
      case "bg-green":
        this.model.applyStylePatch(sel, { bg: "var(--diff-add-bg)" });
        break;
      case "bg-amber":
        this.model.applyStylePatch(sel, { bg: "var(--tone-warn-bg)" });
        break;
      case "bg-red":
        this.model.applyStylePatch(sel, { bg: "var(--diff-remove-bg)" });
        break;
      case "bg-clear":
        this.model.applyStylePatch(sel, { bg: undefined });
        break;
      case "fg-accent":
        this.model.applyStylePatch(sel, { color: "var(--accent)" });
        break;
      case "fg-green":
        this.model.applyStylePatch(sel, { color: "var(--diff-add-text)" });
        break;
      case "fg-amber":
        this.model.applyStylePatch(sel, { color: "var(--tone-warn-text)" });
        break;
      case "fg-red":
        this.model.applyStylePatch(sel, { color: "var(--diff-remove-text)" });
        break;
      case "fg-muted":
        this.model.applyStylePatch(sel, { color: "var(--fg-subtle)" });
        break;
      case "fg-clear":
        this.model.applyStylePatch(sel, { color: undefined });
        break;
      case "border-all":
        this.model.applyStylePatch(sel, { border: "all" });
        break;
      case "border-bottom":
        this.model.applyStylePatch(sel, { border: "bottom" });
        break;
      case "border-double":
        this.model.applyStylePatch(sel, { border: "double-bottom" });
        break;
      case "border-clear":
        this.model.applyStylePatch(sel, { border: undefined });
        break;
      case "num-currency":
        this.model.applyFormat(sel, "¥#,##0");
        break;
      case "num-comma":
        this.model.applyFormat(sel, "#,##0.00");
        break;
      case "num-percent":
        this.model.applyFormat(sel, "0.0%");
        break;
      case "freeze-top": {
        const nextRows = this.model.activeSheet.frozen.rows > 0 ? 0 : 1;
        this.model.setFrozen(nextRows, this.model.activeSheet.frozen.cols);
        break;
      }
      case "freeze-clear":
        this.model.setFrozen(0, 0);
        break;
      case "clear-fmt":
        this.model.clearFormatting(sel);
        break;
      default:
        return;
    }
    this.afterMutation();
  }

  private handleApplySkin(skinId: WorkbookSkinId): void {
    if (!this.model || !this.renderer || this.model.data.read_only) return;
    const ok = applyWorkbookSkin(this.model, skinId, this.renderer.getSelection());
    if (!ok) {
      this.host.showToast("当前工作表还没有可美颜的数据区域");
      return;
    }
    const label = WORKBOOK_SKINS.find((s) => s.id === skinId)?.label ?? "样式";
    this.afterMutation();
    this.host.showToast(skinId === "clear" ? "已恢复默认样式" : `已套用「${label}」（可按 ⌘Z 撤销）`);
  }

  private copySelectionAsMarkdown(): void {
    if (!this.renderer) return;
    const sel = this.renderer.getSelection();
    const rows: string[][] = [];
    for (let r = sel.r1; r <= sel.r2; r += 1) {
      const line: string[] = [];
      for (let c = sel.c1; c <= sel.c2; c += 1) {
        line.push(this.renderer.getDisplayText(r, c));
      }
      rows.push(line);
    }
    const md = toMarkdownTable(rows);
    if (!md) return;
    navigator.clipboard?.writeText(md).then(
      () => this.host.showToast("已复制为 Markdown 表格"),
      () => this.host.showToast("复制失败，请检查剪贴板权限"),
    );
  }

  private openContextMenu(
    e: MouseEvent,
    target: { kind: "cell" | "row" | "col"; r: number; c: number },
  ): void {
    if (!this.model || !this.renderer) return;
    const readOnly = Boolean(this.model.data.read_only);
    const sel = this.renderer.getSelection();
    const hasMerge = this.model.getMergeIndex().hasAnyMergeIn(sel);
    const items: ContextMenuItem[] = [];

    if (target.kind === "row" || target.kind === "cell") {
      const r = target.kind === "row" ? target.r : sel.r1;
      items.push(
        {
          type: "item",
          label: "在上方插入行",
          disabled: readOnly,
          onSelect: () => {
            this.model?.insertRow(r);
            this.afterMutation();
          },
        },
        {
          type: "item",
          label: "在下方插入行",
          disabled: readOnly,
          onSelect: () => {
            this.model?.insertRow(r + 1);
            this.afterMutation();
          },
        },
        {
          type: "item",
          label: "删除当前行",
          danger: true,
          disabled: readOnly,
          onSelect: () => {
            this.model?.deleteRow(r);
            this.afterMutation();
          },
        },
      );
    }

    if (target.kind === "col" || target.kind === "cell") {
      if (items.length > 0) items.push({ type: "divider" });
      const c = target.kind === "col" ? target.c : sel.c1;
      items.push(
        {
          type: "item",
          label: "在左侧插入列",
          disabled: readOnly,
          onSelect: () => {
            this.model?.insertCol(c);
            this.afterMutation();
          },
        },
        {
          type: "item",
          label: "在右侧插入列",
          disabled: readOnly,
          onSelect: () => {
            this.model?.insertCol(c + 1);
            this.afterMutation();
          },
        },
        {
          type: "item",
          label: "删除当前列",
          danger: true,
          disabled: readOnly,
          onSelect: () => {
            this.model?.deleteCol(c);
            this.afterMutation();
          },
        },
      );
    }

    if (target.kind === "cell" || target.kind === "row") {
      const freezeRow = (target.kind === "row" ? target.r : sel.r1) + 1;
      items.push(
        { type: "divider" },
        {
          type: "item",
          label: hasMerge ? "拆分单元格" : "合并单元格",
          disabled: readOnly,
          onSelect: () => this.toggleMergeSelection(),
        },
        {
          type: "item",
          label: `冻结至第 ${freezeRow} 行`,
          disabled: readOnly,
          onSelect: () => {
            if (!this.model) return;
            this.model.setFrozen(freezeRow, this.model.activeSheet.frozen.cols);
            this.afterMutation();
          },
        },
      );
    }

    items.push(
      { type: "divider" },
      {
        type: "item",
        label: "复制为 Markdown",
        onSelect: () => this.copySelectionAsMarkdown(),
      },
      {
        type: "item",
        label: "清除选中格式",
        disabled: readOnly,
        onSelect: () => this.handleFormatAction("clear-fmt"),
      },
    );

    sharedContextMenu.show(e.clientX, e.clientY, items);
  }

  private afterMutation(): void {
    if (!this.model) return;
    this.formulaEngine.rebuild(this.model.data);
    this.renderAll();
    this.markDirtyAndScheduleSave();
    this.emitContextChanged();
  }

  private renderAll(): void {
    if (!this.model || !this.renderer || !this.tabsBar) return;
    const sheet = this.model.activeSheet;
    const readOnly = Boolean(this.model.data.read_only);
    this.renderer.render(
      sheet,
      this.model.data.styles,
      this.model.getMergeIndex(sheet.sheet_id),
      this.formulaEngine,
      readOnly,
    );
    this.tabsBar.render(this.model.data.sheets, sheet.sheet_id, readOnly);
    this.host.onDimensionsChanged?.(sheet.row_count, sheet.col_count);
    this.updateMergeButtonLabel();
    this.emitToolbarState();
    this.syncFormatMenuState();
    this.renderHighlightChip();
  }

  private syncFormatMenuState(): void {
    if (!this.toolbarEl || !this.model || !this.renderer) return;
    const sel = this.renderer.getSelection();
    const sheet = this.model.activeSheet;
    const cell = sheet.cells[`${sel.r1}:${sel.c1}`];
    const style = cell?.s ? this.model.data.styles[cell.s] : undefined;
    const fmt = cell?.fmt ?? "";
    const frozenTop = sheet.frozen.rows > 0;

    const checkedMap: Record<string, boolean> = {
      bold: Boolean(style?.bold),
      italic: Boolean(style?.italic),
      underline: Boolean(style?.underline),
      strike: Boolean(style?.strike),
      wrap: Boolean(style?.wrap),
      "align-left": style?.align === "left",
      "align-center": style?.align === "center",
      "align-right": style?.align === "right",
      "border-all": style?.border === "all",
      "border-bottom": style?.border === "bottom",
      "border-double": style?.border === "double-bottom",
      "num-currency": fmt === "¥#,##0",
      "num-comma": fmt === "#,##0.00",
      "num-percent": fmt === "0.0%",
      "freeze-top": frozenTop,
    };

    this.toolbarEl
      .querySelectorAll<HTMLButtonElement>(".toolbar-menu-item[data-wb-fmt], .wb-quick-btn[data-wb-fmt]")
      .forEach((btn) => {
        const key = btn.dataset.wbFmt ?? "";
        const active = Boolean(checkedMap[key]);
        btn.classList.toggle("is-active", active);
        if (btn.hasAttribute("role")) {
          btn.setAttribute("aria-checked", String(active));
        }
        const checkEl = btn.querySelector(".menu-item-check");
        if (checkEl) checkEl.textContent = active ? "✓" : "";
      });

    const bgKeyMap: Record<string, string> = {
      "var(--surface)": "bg-soft",
      "var(--accent-soft)": "bg-blue",
      "var(--diff-add-bg)": "bg-green",
      "var(--tone-warn-bg)": "bg-amber",
      "var(--diff-remove-bg)": "bg-red",
    };
    const activeBg = style?.bg ? bgKeyMap[style.bg] ?? "" : "bg-clear";
    this.toolbarEl
      .querySelectorAll<HTMLButtonElement>(".wb-color-swatch[data-wb-fmt]")
      .forEach((btn) => {
        btn.classList.toggle("is-selected", btn.dataset.wbFmt === activeBg);
      });

    const fgKeyMap: Record<string, string> = {
      "var(--accent)": "fg-accent",
      "var(--diff-add-text)": "fg-green",
      "var(--tone-warn-text)": "fg-amber",
      "var(--diff-remove-text)": "fg-red",
      "var(--fg-subtle)": "fg-muted",
    };
    const activeFg = style?.color ? fgKeyMap[style.color] ?? "" : "fg-clear";
    this.toolbarEl
      .querySelectorAll<HTMLButtonElement>(".wb-text-swatch[data-wb-fmt]")
      .forEach((btn) => {
        btn.classList.toggle("is-selected", btn.dataset.wbFmt === activeFg);
      });
  }

  private updateMergeButtonLabel(): void {
    if (!this.mergeButton || !this.model || !this.renderer) return;
    const sel = this.renderer.getSelection();
    const hasMerge = this.model.getMergeIndex().hasAnyMergeIn(sel);
    this.mergeButton.textContent = hasMerge ? "拆分单元格" : "合并单元格";
  }

  private updateSelectionStats(): void {
    if (!this.tabsBar || !this.model || !this.renderer) return;
    const sel = this.renderer.getSelection();
    const cellCount = (sel.r2 - sel.r1 + 1) * (sel.c2 - sel.c1 + 1);
    if (cellCount <= 1) {
      this.tabsBar.setSelectionStats("");
      return;
    }
    let nonEmpty = 0;
    const nums: number[] = [];
    const sheet = this.model.activeSheet;
    for (let r = sel.r1; r <= sel.r2; r += 1) {
      for (let c = sel.c1; c <= sel.c2; c += 1) {
        const cell = sheet.cells[`${r}:${c}`];
        if (!cell) continue;
        const raw = cell.f ? this.formulaEngine.evaluateCell(sheet.sheet_id, r, c) : cell.v;
        if (raw === undefined || raw === null || raw === "") continue;
        nonEmpty += 1;
        if (typeof raw === "number" && Number.isFinite(raw)) {
          nums.push(raw);
        }
      }
    }
    if (nums.length > 0) {
      const sum = nums.reduce((a, b) => a + b, 0);
      const avg = sum / nums.length;
      const fmt = (n: number) =>
        Number.isInteger(n)
          ? n.toLocaleString("zh-CN")
          : n.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
      this.tabsBar.setSelectionStats(`计数 ${nonEmpty} · 求和 ${fmt(sum)} · 均值 ${fmt(avg)}`);
    } else if (nonEmpty > 0) {
      this.tabsBar.setSelectionStats(`计数 ${nonEmpty}`);
    } else {
      this.tabsBar.setSelectionStats("");
    }
  }

  private renderHighlightChip(): void {
    if (!this.highlightChip) return;
    if (this.activeHighlights.length === 0) {
      this.highlightChip.classList.add("hidden");
      this.highlightChip.innerHTML = "";
      return;
    }
    this.highlightChip.classList.remove("hidden");
    this.highlightChip.innerHTML = "";
    const text = document.createElement("span");
    text.textContent = this.highlightLabel;
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "wb-chip-clear";
    clear.textContent = "清除 ×";
    clear.addEventListener("click", () => {
      this.activeHighlights = [];
      this.highlightLabel = "";
      this.renderer?.setHighlights([]);
      this.renderHighlightChip();
    });
    this.highlightChip.append(text, clear);
  }

  private markDirtyAndScheduleSave(): void {
    this.dirty = true;
    this.updateStatusText("保存中…");
    if (this.saveTimer !== null) window.clearTimeout(this.saveTimer);
    this.saveTimer = window.setTimeout(() => {
      this.saveTimer = null;
      if (!this.model) return;
      this.host.postMessage({
        type: "sheet.save",
        sheet_path: this.model.data.sheet_path,
        base_revision: this.model.data.revision,
        table: this.model.data,
      });
    }, 450);
  }

  private emitContextChanged(): void {
    const snap = this.getContextSnapshot();
    if (!snap) return;
    this.host.postMessage({
      type: "sheet.context_changed",
      ...snap,
    });
  }

  private updateStatusText(text: string): void {
    if (this.statusEl) this.statusEl.textContent = text;
  }

  private isEditableEventTarget(target: EventTarget | null): boolean {
    if (!(target instanceof HTMLElement)) return false;
    return Boolean(target.closest("input, textarea, select, [contenteditable='true']"));
  }

  private handleCopy = (e: ClipboardEvent): void => {
    if (this.isEditableEventTarget(e.target)) return;
    if (!this.model || !this.renderer) return;
    const sel = this.renderer.getSelection();
    const getDisplay = (r: number, c: number) => this.renderer?.getDisplayText(r, c) ?? "";
    const tsv = serializeRangeToTSV(this.model.activeSheet, sel, getDisplay);
    const html = serializeRangeToHTML(this.model.activeSheet, sel, getDisplay);
    e.clipboardData?.setData("text/plain", tsv);
    e.clipboardData?.setData("text/html", html);
    e.preventDefault();
  };

  private handlePaste = (e: ClipboardEvent): void => {
    if (this.isEditableEventTarget(e.target)) return;
    if (!this.model || !this.renderer || this.model.data.read_only) return;
    const html = e.clipboardData?.getData("text/html") ?? "";
    const text = e.clipboardData?.getData("text/plain") ?? "";
    const block = parseClipboardHTML(html) ?? (text ? parseClipboardTSV(text) : null);
    if (!block || block.cells.length === 0) return;
    e.preventDefault();
    const sel = this.renderer.getSelection();
    this.model.pasteBlock({ r: sel.r1, c: sel.c1 }, block.cells, block.merges);
    this.afterMutation();
  };

  private handleShortcuts = (e: KeyboardEvent): void => {
    if (e.isComposing || e.keyCode === 229) return;
    if (this.isEditableEventTarget(e.target)) return;
    if (!this.model || this.model.data.read_only) return;
    const mod = e.metaKey || e.ctrlKey;
    if (!mod) return;
    if (e.key.toLowerCase() === "z" && !e.shiftKey) {
      e.preventDefault();
      this.undo();
    } else if ((e.key.toLowerCase() === "z" && e.shiftKey) || e.key.toLowerCase() === "y") {
      e.preventDefault();
      this.redo();
    } else if (e.key.toLowerCase() === "b") {
      e.preventDefault();
      this.handleFormatAction("bold");
    } else if (e.key.toLowerCase() === "i") {
      e.preventDefault();
      this.handleFormatAction("italic");
    } else if (e.key.toLowerCase() === "u") {
      e.preventDefault();
      this.handleFormatAction("underline");
    }
  };
}
