import "./styles.css";
import "./embeds/styles.css";

import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import Placeholder from "@tiptap/extension-placeholder";
import TaskList from "@tiptap/extension-task-list";
import TaskItem from "@tiptap/extension-task-item";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import Link from "@tiptap/extension-link";
import CodeBlockLowlight from "@tiptap/extension-code-block-lowlight";
import { common, createLowlight } from "lowlight";

import { Callout, DocImage, MediaEmbed, WikiLink } from "./extensions";
import { SheetEmbedNode } from "./embeds/sheetEmbedNode";
import { MetricPillNode } from "./embeds/metricPillNode";
import { fetchSheetIndexStrict, sheetIndexPath, type SheetIndexItem } from "./embeds/embedClient";
import { docToMarkdown, markdownToHtml } from "./markdownCodec";
import {
  acceptAllHunksInEditor,
  acceptHunkInEditor,
  createInlineDiffExtension,
  rejectAllHunksInEditor,
  rejectHunkInEditor,
  setStagedProposal,
  validateAndLocateProposal,
  type IncomingDiffProposal,
  type StagedProposalState,
} from "./diffEngine";
import {
  BubbleMenuController,
  SlashMenuController,
  type EmbedInsertKind,
  type MediaInsertKind,
} from "./menus";
import { InlineAIController, type InlineAIPreset } from "./inlineAI";
import {
  computeBodyRevision,
  countDocumentStats,
  deriveDocumentTitle,
  normalizeLineEndings,
} from "./revision";

declare global {
  interface Window {
    webkit?: {
      messageHandlers?: {
        qmxEditor?: {
          postMessage: (message: unknown) => void;
        };
      };
    };
    QMXEditor?: {
      receive: (message: IncomingBridgeMessage) => void;
      requestAPI?: (request: {
        url: string;
        method?: string;
        body?: string;
      }) => Promise<{ ok: boolean; status: number; data: unknown }>;
    };
  }
}

type IncomingBridgeMessage =
  | {
      type: "editor.load";
      doc_path: string;
      title?: string;
      markdown: string;
      revision?: string;
      theme?: "light" | "dark";
      read_only?: boolean;
      linked_topics_count?: number;
      linked_sources_count?: number;
      asset_base_url?: string;
    }
  | ({ type: "editor.stage_diff" } & IncomingDiffProposal)
  | { type: "editor.clear_diff"; proposal_id?: string }
  | { type: "editor.focus_heading"; heading: string }
  | { type: "editor.set_theme"; theme: "light" | "dark" }
  | { type: "editor.set_source_mode"; enabled: boolean }
  | { type: "editor.set_title"; title: string }
  | { type: "editor.flush_save" }
  | { type: "editor.mark_saved"; revision: string }
  | {
      type: "editor.insert_media";
      media_type: MediaInsertKind;
      src: string;
      title?: string;
    }
  | { type: "editor.open_media_popover"; kind: MediaInsertKind }
  | { type: "editor.open_inline_ai"; preset?: InlineAIPreset; auto_run?: boolean }
  | {
      type: "editor.inline_ai_meta";
      request_id: string;
      facts_count?: number;
      memories_count?: number;
      wiki_count?: number;
      tools_enabled?: boolean;
    }
  | {
      type: "editor.inline_ai_status";
      request_id: string;
      status: string;
      tool?: string;
      label?: string;
    }
  | { type: "editor.inline_ai_chunk"; request_id: string; text: string }
  | {
      type: "editor.inline_ai_done";
      request_id: string;
      text: string;
      diff_staged?: boolean;
    }
  | { type: "editor.inline_ai_error"; request_id: string; message: string }
  | {
      type: "editor.api_response";
      request_id: string;
      ok: boolean;
      status: number;
      data?: unknown;
      error?: string;
    };

const lowlight = createLowlight(common);

function postToHost(message: Record<string, unknown>): void {
  try {
    window.webkit?.messageHandlers?.qmxEditor?.postMessage(message);
  } catch {
    // Running standalone in browser or tests
  }
}

class LiveDocApp {
  private editor: Editor | null = null;
  private docPath = "";
  private docTitle = "";
  private savedRevision = "";
  private currentRevision = "";
  private assetBaseUrl = "http://127.0.0.1:18790/api/wiki/asset";
  private sourceMode = false;
  private suppressUpdates = false;
  private contextTimer: number | null = null;
  private saveTimer: number | null = null;
  private readonly apiRequests = new Map<
    string,
    {
      resolve: (value: { ok: boolean; status: number; data: unknown }) => void;
      reject: (reason?: unknown) => void;
      timeout: number;
    }
  >();

  private readonly diffBannerEl = document.getElementById("diff-banner")!;
  private readonly editorShellEl = document.getElementById("editor-shell")!;
  private readonly editorColumnEl = document.getElementById("editor-column")!;
  private readonly editorMountEl = document.getElementById("editor-mount")!;
  private readonly revisionMarginEl = document.getElementById("revision-margin")!;
  private readonly inlineAIPopoverEl = document.getElementById("inline-ai-popover")!;
  private readonly mediaPopoverEl = document.getElementById("media-insert-popover")!;
  private readonly sourceEditorEl = document.getElementById(
    "source-editor"
  ) as HTMLTextAreaElement;
  private readonly bubbleMenuEl = document.getElementById("bubble-menu")!;
  private readonly slashMenuEl = document.getElementById("slash-menu")!;
  private readonly outlinePopoverEl = document.getElementById("doc-outline-popover")!;
  private readonly metaPillEl = document.getElementById("doc-meta-pill")!;
  private outlineOpen = false;
  private mediaPopoverToken = 0;
  private mediaPopoverOutsideHandler: ((event: PointerEvent) => void) | null = null;

  private readonly slashMenu: SlashMenuController;
  private readonly bubbleMenu: BubbleMenuController;
  private readonly inlineAI: InlineAIController;

  constructor() {
    this.inlineAI = new InlineAIController(
      this.inlineAIPopoverEl,
      this.editorColumnEl,
      () => this.editor,
      (payload) => {
        postToHost({
          type: "editor.inline_ai_request",
          request_id: payload.request_id,
          doc_path: this.docPath,
          doc_title: this.docTitle,
          markdown: this.getCurrentMarkdown(),
          selected_text: payload.selected_text,
          instruction: payload.instruction,
          preset: payload.preset,
          history: payload.history,
        });
      },
      (requestId) => {
        postToHost({
          type: "editor.inline_ai_cancel",
          request_id: requestId,
        });
      },
      () => {
        this.refreshRevisionAndScheduleSave(true);
        this.scheduleContextPush(50);
      }
    );
    this.slashMenu = new SlashMenuController(
      this.slashMenuEl,
      () => this.editor,
      () => this.inlineAI.open(),
      (kind) => this.openMediaPopover(kind),
      (kind) => void this.openEmbedPopover(kind)
    );
    this.bubbleMenu = new BubbleMenuController(
      this.bubbleMenuEl,
      () => this.editor,
      (preset) => this.inlineAI.open({ preset, autoRun: true })
    );

    this.mountEditor();
    this.bindSourceEditor();
    this.bindGlobalShortcuts();

    window.QMXEditor = {
      receive: (msg) => this.handleHostMessage(msg),
      requestAPI: (request) => this.requestAPI(request),
    };
    postToHost({ type: "editor.ready" });
  }

  private requestAPI(request: {
    url: string;
    method?: string;
    body?: string;
  }): Promise<{ ok: boolean; status: number; data: unknown }> {
    const requestId = `api_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    return new Promise((resolve, reject) => {
      const timeout = window.setTimeout(() => {
        this.apiRequests.delete(requestId);
        reject(new Error("本地表格请求超时"));
      }, 15000);
      this.apiRequests.set(requestId, { resolve, reject, timeout });
      postToHost({
        type: "editor.api_request",
        request_id: requestId,
        url: request.url,
        method: request.method || "GET",
        body: request.body || "",
      });
    });
  }

  private mountEditor(): void {
    const inlineDiff = createInlineDiffExtension({
      onAcceptHunk: (hunkId) => {
        if (!this.editor) return;
        if (acceptHunkInEditor(this.editor, hunkId)) {
          this.refreshRevisionAndScheduleSave(true);
        }
      },
      onRejectHunk: (hunkId) => {
        if (!this.editor) return;
        rejectHunkInEditor(this.editor, hunkId);
      },
      onStateChange: (staged) => {
        this.renderDiffBanner(staged);
      },
    });

    this.editor = new Editor({
      element: this.editorMountEl,
      extensions: [
        StarterKit.configure({
          codeBlock: false,
        }),
        CodeBlockLowlight.configure({ lowlight }),
        Placeholder.configure({
          includeChildren: false,
          placeholder: ({ node, pos }) => {
            if (node.type.name === "heading" && pos === 0) {
              return "未命名文档";
            }
            return "输入正文，键入 / 插入块元素，或 ⌘J 唤起 AI 协作…";
          },
        }),
        TaskList,
        TaskItem.configure({ nested: true }),
        Table.configure({ resizable: false }),
        TableRow,
        TableHeader,
        TableCell,
        Link.configure({ openOnClick: false }),
        WikiLink.configure({
          onOpenWikiLink: (target) => {
            postToHost({ type: "editor.open_wikilink", target });
          },
        }),
        DocImage.configure({
          getAssetBaseUrl: () => this.assetBaseUrl,
        }),
        MediaEmbed.configure({
          getAssetBaseUrl: () => this.assetBaseUrl,
          onOpenExternalUrl: (url) => {
            postToHost({ type: "editor.open_external_url", url });
          },
        }),
        Callout,
        SheetEmbedNode.configure({
          getAssetBaseUrl: () => this.assetBaseUrl,
          onOpenSheet: (sheetPath, viewId) => {
            postToHost({
              type: "editor.open_sheet",
              sheet_path: sheetPath,
              view_id: viewId || "",
            });
          },
        }),
        MetricPillNode.configure({
          getAssetBaseUrl: () => this.assetBaseUrl,
          onOpenSheet: (sheetPath, viewId) => {
            postToHost({
              type: "editor.open_sheet",
              sheet_path: sheetPath,
              view_id: viewId || "",
            });
          },
        }),
        inlineDiff,
      ],
      content: "<p></p>",
      editorProps: {
        handleKeyDown: (_view, event) => {
          const target = event.target as HTMLElement | null;
          if (target?.closest?.(".qmx-embed-cell-input")) {
            return true;
          }
          if (this.slashMenu.handleKeyDown(event)) {
            return true;
          }
          return false;
        },
        handlePaste: (_view, event) => {
          const files = event.clipboardData?.files;
          if (files && files.length > 0) {
            const mediaFile = Array.from(files).find((f) =>
              this.isUploadableMediaFile(f)
            );
            if (mediaFile) {
              event.preventDefault();
              this.uploadBrowserFile(mediaFile);
              return true;
            }
          }
          return false;
        },
        handleDrop: (_view, event) => {
          const files = event.dataTransfer?.files;
          if (files && files.length > 0) {
            const mediaFiles = Array.from(files).filter((f) =>
              this.isUploadableMediaFile(f)
            );
            if (mediaFiles.length > 0) {
              event.preventDefault();
              for (const f of mediaFiles) {
                this.uploadBrowserFile(f);
              }
              return true;
            }
          }
          return false;
        },
      },
      onUpdate: () => {
        if (this.suppressUpdates) return;
        this.slashMenu.updateFromEditor();
        this.refreshRevisionAndScheduleSave(false);
        this.updateMetaAndOutline();
        this.scheduleContextPush(180);
      },
      onSelectionUpdate: () => {
        if (this.suppressUpdates) return;
        this.slashMenu.updateFromEditor();
        this.bubbleMenu.updateFromEditor();
        this.scheduleContextPush();
      },
      onBlur: () => {
        window.setTimeout(() => {
          if (!this.bubbleMenuEl.contains(document.activeElement)) {
            this.bubbleMenu.hide();
          }
        }, 120);
      },
    });

    // WebKit / macOS Chinese IME compositionend fallback so `/` / `、` / `／`
    // reliably opens the Slash Menu immediately after IME commit.
    this.editor.view.dom.addEventListener("compositionend", () => {
      window.setTimeout(() => {
        if (!this.suppressUpdates) {
          this.slashMenu.updateFromEditor();
        }
      }, 0);
    });
  }

  private bindSourceEditor(): void {
    this.sourceEditorEl.addEventListener("input", () => {
      if (!this.sourceMode) return;
      const md = normalizeLineEndings(this.sourceEditorEl.value);
      this.currentRevision = computeBodyRevision(md);
      this.docTitle = deriveDocumentTitle(md, this.docPathStem());
      this.scheduleSave(800);
      this.scheduleContextPush(180);
    });

    // Flush unsaved edits before WebView hides or unloads
    window.addEventListener("pagehide", () => this.flushPendingSave());
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") {
        this.flushPendingSave();
      }
    });
    document.addEventListener("mousedown", (event) => {
      if (
        this.outlineOpen &&
        !this.outlinePopoverEl.contains(event.target as Node) &&
        !this.metaPillEl.contains(event.target as Node)
      ) {
        this.outlineOpen = false;
        this.outlinePopoverEl.classList.add("hidden");
      }
    });
  }

  private bindGlobalShortcuts(): void {
    window.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        this.emitSaveRequested();
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key === "/") {
        event.preventDefault();
        if (this.sourceMode) {
          this.setSourceMode(false);
        }
        this.bubbleMenu.hide();
        this.inlineAI.close();
        this.slashMenu.openManual();
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "j") {
        event.preventDefault();
        if (this.sourceMode) {
          this.setSourceMode(false);
        }
        this.bubbleMenu.hide();
        this.slashMenu.hide();
        this.inlineAI.open();
        return;
      }
      if (event.key === "Escape") {
        if (!this.mediaPopoverEl.classList.contains("hidden")) {
          event.preventDefault();
          this.hideMediaPopover(true);
          return;
        }
        if (this.inlineAI.isOpen()) {
          event.preventDefault();
          this.inlineAI.close();
        }
      }
    });
  }

  private handleHostMessage(msg: IncomingBridgeMessage): void {
    if (!msg || typeof msg !== "object") return;
    switch (msg.type) {
      case "editor.api_response": {
        const pending = this.apiRequests.get(msg.request_id);
        if (!pending) return;
        this.apiRequests.delete(msg.request_id);
        window.clearTimeout(pending.timeout);
        if (msg.ok) {
          pending.resolve({ ok: true, status: msg.status, data: msg.data });
        } else {
          pending.reject(new Error(msg.error || `本地表格请求失败 (${msg.status})`));
        }
        return;
      }

      case "editor.set_theme":
        this.applyTheme(msg.theme);
        return;

      case "editor.load":
        this.loadDocument(msg);
        return;

      case "editor.set_source_mode":
        this.setSourceMode(Boolean(msg.enabled));
        return;

      case "editor.set_title":
        this.applyExplicitTitle(msg.title || "");
        return;

      case "editor.flush_save":
        this.flushPendingSave();
        return;

      case "editor.stage_diff":
        this.stageDiff(msg);
        return;

      case "editor.clear_diff":
        if (this.editor) {
          rejectAllHunksInEditor(this.editor);
        }
        return;

      case "editor.focus_heading":
        this.focusHeading(msg.heading || "");
        return;

      case "editor.mark_saved":
        if (msg.revision) {
          this.savedRevision = msg.revision;
          this.scheduleContextPush(50);
        }
        return;

      case "editor.insert_media":
        this.insertMediaBlock(msg.media_type, msg.src, msg.title || "");
        return;

      case "editor.open_media_popover":
        if (this.sourceMode) {
          this.setSourceMode(false);
        }
        this.openMediaPopover(msg.kind || "image");
        return;

      case "editor.open_inline_ai":
        if (this.sourceMode) {
          this.setSourceMode(false);
        }
        this.bubbleMenu.hide();
        this.slashMenu.hide();
        this.inlineAI.open({
          preset: msg.preset,
          autoRun: Boolean(msg.auto_run && msg.preset),
        });
        return;

      case "editor.inline_ai_meta":
        this.inlineAI.handleMeta(msg.request_id, {
          factsCount: Number(msg.facts_count || 0),
          memoriesCount: Number(msg.memories_count || 0),
          wikiCount: Number(msg.wiki_count || 0),
          toolsEnabled: Boolean(msg.tools_enabled),
        });
        return;

      case "editor.inline_ai_status":
        this.inlineAI.handleStatus(
          msg.request_id,
          msg.status || "running",
          msg.tool || "",
          msg.label || ""
        );
        return;

      case "editor.inline_ai_chunk":
        this.inlineAI.handleChunk(msg.request_id, msg.text || "");
        return;

      case "editor.inline_ai_done":
        this.inlineAI.handleDone(msg.request_id, msg.text || "", Boolean(msg.diff_staged));
        return;

      case "editor.inline_ai_error":
        this.inlineAI.handleError(msg.request_id, msg.message || "");
        return;
    }
  }

  private applyTheme(theme?: "light" | "dark"): void {
    if (theme === "dark" || theme === "light") {
      document.documentElement.setAttribute("data-theme", theme);
    }
  }

  private docPathStem(): string {
    const file = (this.docPath || "").split("/").pop() || "";
    return file.replace(/\.md$/i, "");
  }

  private flushPendingSave(): void {
    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }
    this.emitSaveRequested();
  }

  private applyExplicitTitle(rawTitle: string): void {
    const clean = rawTitle.trim();
    if (!clean) return;
    this.docTitle = clean;
    if (this.sourceMode) {
      const md = normalizeLineEndings(this.sourceEditorEl.value);
      if (/^#\s+.*$/m.test(md)) {
        this.sourceEditorEl.value = md.replace(/^#\s+.*$/m, `# ${clean}`);
      } else {
        this.sourceEditorEl.value = `# ${clean}\n\n${md.trimStart()}`;
      }
      this.refreshRevisionAndScheduleSave(true);
      this.scheduleContextPush(40);
      return;
    }
    if (!this.editor) return;
    const first = this.editor.state.doc.firstChild;
    if (first && first.type.name === "heading" && Number(first.attrs?.level || 1) === 1) {
      const tr = this.editor.state.tr.replaceWith(
        1,
        first.nodeSize - 1,
        this.editor.state.schema.text(clean)
      );
      this.editor.view.dispatch(tr);
    } else {
      this.editor
        .chain()
        .insertContentAt(0, {
          type: "heading",
          attrs: { level: 1 },
          content: [{ type: "text", text: clean }],
        })
        .run();
    }
    this.refreshRevisionAndScheduleSave(true);
    this.updateMetaAndOutline();
    this.scheduleContextPush(40);
  }

  private loadDocument(msg: Extract<IncomingBridgeMessage, { type: "editor.load" }>): void {
    // Never drop pending edits on the previous document when switching tabs rapidly
    if (this.docPath && this.docPath !== (msg.doc_path || "")) {
      this.flushPendingSave();
    }
    if (msg.theme) this.applyTheme(msg.theme);
    if (msg.asset_base_url) this.assetBaseUrl = msg.asset_base_url;
    this.docPath = msg.doc_path || "";
    const rawMd = normalizeLineEndings(msg.markdown || "");
    const isBlankDoc = rawMd.trim().length === 0;
    this.docTitle =
      (msg.title || "").trim() || deriveDocumentTitle(rawMd, this.docPathStem());

    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }

    if (this.editor) {
      this.suppressUpdates = true;
      try {
        setStagedProposal(this.editor, null);
        this.editor.setEditable(!msg.read_only);
        if (isBlankDoc) {
          this.editor.commands.setContent("<h1></h1><p></p>", false);
        } else {
          this.editor.commands.setContent(markdownToHtml(rawMd), false);
        }
      } finally {
        this.suppressUpdates = false;
      }
      if (isBlankDoc && !msg.read_only) {
        window.setTimeout(() => {
          this.editor?.commands.focus("start");
        }, 30);
      }
    }

    this.sourceEditorEl.value = rawMd;
    this.savedRevision = msg.revision || computeBodyRevision(rawMd);
    this.currentRevision = this.savedRevision;
    this.inlineAI.setLinkedCounts(
      Number(msg.linked_topics_count || 0),
      Number(msg.linked_sources_count || 0)
    );
    this.inlineAI.close();
    this.hideMediaPopover();
    this.slashMenu.hide();
    this.bubbleMenu.hide();
    this.outlineOpen = false;
    this.outlinePopoverEl.classList.add("hidden");
    this.updateMetaAndOutline();
    this.scheduleContextPush(50);
  }

  private isUploadableMediaFile(file: File): boolean {
    if (
      file.type.startsWith("image/") ||
      file.type.startsWith("audio/") ||
      file.type.startsWith("video/")
    ) {
      return true;
    }
    return /\.(png|jpe?g|gif|webp|svg|heic|mp3|m4a|wav|ogg|aac|flac|mp4|mov|webm|m4v)$/i.test(
      file.name || ""
    );
  }

  private uploadBrowserFile(file: File): void {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      if (!result) return;
      const extFromMime =
        file.type === "image/png"
          ? ".png"
          : file.type === "image/jpeg"
            ? ".jpg"
            : file.type === "image/webp"
              ? ".webp"
              : file.type === "image/gif"
                ? ".gif"
                : "";
      const filename =
        file.name && /\.[a-z0-9]+$/i.test(file.name)
          ? file.name
          : `pasted-${Date.now()}${extFromMime || ".png"}`;
      postToHost({
        type: "editor.upload_asset",
        filename,
        data_base64: result,
      });
    };
    reader.readAsDataURL(file);
  }

  private insertMediaBlock(
    mediaType: MediaInsertKind,
    src: string,
    title: string
  ): void {
    if (!this.editor || !src.trim()) return;
    if (this.sourceMode) {
      this.setSourceMode(false);
    }
    this.hideMediaPopover();

    const cleanSrc = src.trim();
    const cleanTitle = title.trim();
    if (mediaType === "image") {
      this.editor
        .chain()
        .focus()
        .insertContent([
          {
            type: "docImage",
            attrs: { src: cleanSrc, alt: cleanTitle },
          },
          { type: "paragraph" },
        ])
        .run();
    } else {
      this.editor
        .chain()
        .focus()
        .insertContent([
          {
            type: "mediaEmbed",
            attrs: { kind: mediaType, src: cleanSrc, title: cleanTitle },
          },
          { type: "paragraph" },
        ])
        .run();
    }
    this.refreshRevisionAndScheduleSave(true);
    this.scheduleContextPush(80);
  }

  private hideMediaPopover(restoreEditorFocus = false): void {
    this.mediaPopoverToken += 1;
    if (this.mediaPopoverOutsideHandler) {
      window.removeEventListener("pointerdown", this.mediaPopoverOutsideHandler, true);
      this.mediaPopoverOutsideHandler = null;
    }
    this.mediaPopoverEl.classList.add("hidden");
    this.mediaPopoverEl.innerHTML = "";
    if (restoreEditorFocus) {
      this.editor?.commands.focus();
    }
  }

  private bindMediaPopoverOutsideClose(): void {
    if (this.mediaPopoverOutsideHandler) {
      window.removeEventListener("pointerdown", this.mediaPopoverOutsideHandler, true);
    }
    this.mediaPopoverOutsideHandler = (event: PointerEvent) => {
      if (this.mediaPopoverEl.classList.contains("hidden")) return;
      if (event.target instanceof Node && this.mediaPopoverEl.contains(event.target)) return;
      this.hideMediaPopover(false);
    };
    window.addEventListener("pointerdown", this.mediaPopoverOutsideHandler, true);
  }

  private positionMediaPopover(): void {
    try {
      const shellRect = this.editorColumnEl.getBoundingClientRect();
      const coords = this.editor!.view.coordsAtPos(this.editor!.state.selection.from);
      const rawTop = Math.max(12, coords.bottom - shellRect.top + 10);
      const popHeight = this.mediaPopoverEl.offsetHeight || 200;
      const maxTop = Math.max(12, shellRect.height - popHeight - 16);
      this.mediaPopoverEl.style.top = `${Math.min(rawTop, maxTop)}px`;
    } catch {
      this.mediaPopoverEl.style.top = "64px";
    }
  }

  private openMediaPopover(kind: MediaInsertKind): void {
    if (!this.editor || !this.editor.isEditable) return;
    this.inlineAI.close();
    this.slashMenu.hide();
    this.bubbleMenu.hide();

    const kindLabel =
      kind === "image" ? "插入图片" : kind === "audio" ? "插入音频" : "插入视频或链接";
    const urlPlaceholder =
      kind === "image"
        ? "粘贴图片链接 (https://…)"
        : kind === "audio"
          ? "粘贴音频链接 (.mp3 / .m4a / https://…)"
          : "粘贴视频链接 (B站 / YouTube / .mp4)";

    this.mediaPopoverEl.innerHTML = "";

    const header = document.createElement("div");
    header.className = "inline-ai-header";

    const titleSpan = document.createElement("span");
    titleSpan.className = "inline-ai-anchor-text";
    titleSpan.textContent = kindLabel;

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "inline-ai-esc";
    closeBtn.textContent = "Esc";
    closeBtn.addEventListener("click", () => {
      this.hideMediaPopover();
      this.editor?.commands.focus();
    });

    header.appendChild(titleSpan);
    header.appendChild(closeBtn);
    this.mediaPopoverEl.appendChild(header);

    const body = document.createElement("div");
    body.className = "media-popover-body";

    const pickRow = document.createElement("div");
    pickRow.className = "media-popover-pick-row";

    const pickBtn = document.createElement("button");
    pickBtn.type = "button";
    pickBtn.className = "inline-ai-btn inline-ai-btn-primary";
    pickBtn.textContent =
      kind === "image"
        ? "选择本地图片…"
        : kind === "audio"
          ? "选择本地音频…"
          : "选择本地视频…";
    pickBtn.addEventListener("click", () => {
      this.hideMediaPopover();
      postToHost({ type: "editor.pick_media", kind });
    });

    const hint = document.createElement("span");
    hint.className = "media-popover-hint";
    hint.textContent =
      kind === "image"
        ? "也可直接 ⌘V 粘贴截图或拖拽图片到正文"
        : "支持本地上传（存至 assets/）或粘贴下方外链";

    pickRow.appendChild(pickBtn);
    pickRow.appendChild(hint);
    body.appendChild(pickRow);

    const urlInput = document.createElement("input");
    urlInput.type = "text";
    urlInput.className = "media-popover-input";
    urlInput.placeholder = urlPlaceholder;

    const titleInput = document.createElement("input");
    titleInput.type = "text";
    titleInput.className = "media-popover-input";
    titleInput.placeholder = "标题或说明（可选）";

    const submitUrl = () => {
      const url = urlInput.value.trim();
      if (!url) return;
      this.insertMediaBlock(kind, url, titleInput.value.trim());
    };

    urlInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        submitUrl();
      } else if (e.key === "Escape") {
        e.preventDefault();
        this.hideMediaPopover();
        this.editor?.commands.focus();
      }
    });
    titleInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        submitUrl();
      } else if (e.key === "Escape") {
        e.preventDefault();
        this.hideMediaPopover();
        this.editor?.commands.focus();
      }
    });

    const footer = document.createElement("div");
    footer.className = "media-popover-actions";
    const insertBtn = document.createElement("button");
    insertBtn.type = "button";
    insertBtn.className = "inline-ai-btn inline-ai-btn-secondary";
    insertBtn.textContent = "插入链接";
    insertBtn.addEventListener("click", submitUrl);
    footer.appendChild(insertBtn);

    body.appendChild(urlInput);
    body.appendChild(titleInput);
    body.appendChild(footer);
    this.mediaPopoverEl.appendChild(body);
    this.mediaPopoverEl.classList.remove("hidden");

    try {
      const shellRect = this.editorColumnEl.getBoundingClientRect();
      const coords = this.editor.view.coordsAtPos(this.editor.state.selection.from);
      this.mediaPopoverEl.style.top = `${Math.max(12, coords.bottom - shellRect.top + 10)}px`;
    } catch {
      this.mediaPopoverEl.style.top = "64px";
    }
    window.setTimeout(() => urlInput.focus(), 20);
  }

  private async openEmbedPopover(kind: EmbedInsertKind): Promise<void> {
    if (!this.editor || !this.editor.isEditable) return;
    this.inlineAI.close();
    this.slashMenu.hide();
    this.bubbleMenu.hide();
    this.hideMediaPopover(false);
    const token = ++this.mediaPopoverToken;

    const header = document.createElement("div");
    header.className = "inline-ai-header";
    const titleSpan = document.createElement("span");
    titleSpan.className = "inline-ai-anchor-text";
    titleSpan.textContent = kind === "sheet" ? "嵌入实时智能表格" : "插入行内动态指标";
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "inline-ai-esc";
    closeBtn.textContent = "Esc";
    closeBtn.addEventListener("click", () => {
      this.hideMediaPopover(true);
    });
    header.append(titleSpan, closeBtn);
    this.mediaPopoverEl.appendChild(header);

    const body = document.createElement("div");
    body.className = "media-popover-body";
    const select = document.createElement("select");
    select.className = "media-popover-input";
    select.disabled = true;
    select.innerHTML = `<option value="">正在加载工作区表格…</option>`;
    body.appendChild(select);

    const errorRow = document.createElement("div");
    errorRow.className = "media-popover-error hidden";
    body.appendChild(errorRow);

    const extraInput = document.createElement("input");
    extraInput.type = "text";
    extraInput.className = "media-popover-input";
    extraInput.placeholder =
      kind === "sheet"
        ? "可选：视图 ID 或自由表范围（如 A1:G20）"
        : "聚合表达式（如 agg=count 或 agg=sum&col=amount）";
    if (kind === "metric") {
      extraInput.value = "agg=count";
    }
    body.appendChild(extraInput);

    const footer = document.createElement("div");
    footer.className = "media-popover-actions";
    const insertBtn = document.createElement("button");
    insertBtn.type = "button";
    insertBtn.className = "inline-ai-btn inline-ai-btn-primary";
    insertBtn.textContent = kind === "sheet" ? "插入实时表格" : "插入指标芯片";
    insertBtn.disabled = true;
    footer.appendChild(insertBtn);
    body.appendChild(footer);

    this.mediaPopoverEl.appendChild(body);
    this.mediaPopoverEl.classList.remove("hidden");
    this.positionMediaPopover();
    this.bindMediaPopoverOutsideClose();

    const syncExtraFieldForSelection = () => {
      const path = select.value.trim();
      const isWorkbook = path.endsWith(".qsheet.json");
      insertBtn.disabled = !path;
      if (kind === "sheet") {
        extraInput.placeholder = isWorkbook
          ? "可选：自由表范围（如 A1:G20）"
          : "可选：筛选视图 ID（留空展示默认视图）";
      } else {
        extraInput.placeholder = isWorkbook
          ? "自由表单元格（如 cell=C6 或 sheet=预算总览&cell=C6）"
          : "聚合表达式（如 agg=count 或 agg=sum&col=amount）";
        const cur = extraInput.value.trim();
        if (isWorkbook && (cur === "" || cur === "agg=count")) {
          extraInput.value = "cell=A1";
        } else if (!isWorkbook && (cur === "" || cur === "cell=A1")) {
          extraInput.value = "agg=count";
        }
      }
    };

    const commit = () => {
      const path = select.value.trim();
      if (!path || !this.editor || insertBtn.disabled) return;
      const extra = extraInput.value.trim();
      this.hideMediaPopover(false);
      if (kind === "sheet") {
        const attrs: Record<string, unknown> = { path, height: 320 };
        if (path.endsWith(".qsheet.json")) {
          if (extra) attrs.range = extra;
        } else {
          attrs.mode = "table";
          if (extra) attrs.view = extra;
        }
        this.editor
          .chain()
          .focus()
          .insertContent([{ type: "sheetEmbed", attrs }, { type: "paragraph" }])
          .run();
      } else {
        const fallback = path.endsWith(".qsheet.json") ? "cell=A1" : "agg=count";
        const expr = extra ? `${path}#${extra}` : `${path}#${fallback}`;
        this.editor
          .chain()
          .focus()
          .insertContent({ type: "metricPill", attrs: { expr } })
          .run();
      }
      this.refreshRevisionAndScheduleSave(true);
      this.scheduleContextPush(80);
    };

    select.addEventListener("change", syncExtraFieldForSelection);
    insertBtn.addEventListener("click", commit);

    body.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        commit();
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        this.hideMediaPopover(true);
      }
    });

    const loadIndex = async () => {
      select.disabled = true;
      insertBtn.disabled = true;
      errorRow.classList.add("hidden");
      errorRow.innerHTML = "";
      select.innerHTML = `<option value="">正在加载工作区表格…</option>`;

      let items: SheetIndexItem[] = [];
      let loadError = "";
      try {
        items = await fetchSheetIndexStrict(this.assetBaseUrl);
      } catch (err) {
        loadError = err instanceof Error ? err.message : "加载工作区表格失败";
      }
      if (token !== this.mediaPopoverToken || this.mediaPopoverEl.classList.contains("hidden")) {
        return;
      }

      select.innerHTML = "";
      if (loadError) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "无法获取工作区表格";
        select.appendChild(opt);
        select.disabled = true;
        insertBtn.disabled = true;
        errorRow.classList.remove("hidden");
        const msgSpan = document.createElement("span");
        msgSpan.textContent = loadError;
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "inline-ai-btn";
        retryBtn.textContent = "重试";
        retryBtn.addEventListener("click", () => {
          void loadIndex();
        });
        errorRow.append(msgSpan, retryBtn);
        this.positionMediaPopover();
        return;
      }

      if (items.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "工作区暂无可嵌入表格";
        select.appendChild(opt);
        select.disabled = true;
        insertBtn.disabled = true;
        return;
      }

      for (const item of items) {
        const opt = document.createElement("option");
        opt.value = sheetIndexPath(item);
        const badge = item.kind === "workbook" ? "[自由表]" : "[智能表]";
        opt.textContent = `${badge} ${item.title || item.sheet_path}`;
        select.appendChild(opt);
      }
      select.disabled = false;
      syncExtraFieldForSelection();
      this.positionMediaPopover();
      window.setTimeout(() => {
        if (token === this.mediaPopoverToken && !this.mediaPopoverEl.classList.contains("hidden")) {
          select.focus();
        }
      }, 20);
    };

    await loadIndex();
  }

  private setSourceMode(enabled: boolean): void {
    if (this.sourceMode === enabled) return;
    this.sourceMode = enabled;
    if (enabled) {
      const md = this.getCurrentMarkdown();
      this.sourceEditorEl.value = md;
      this.editorMountEl.classList.add("hidden");
      this.sourceEditorEl.classList.remove("hidden");
      this.inlineAI.close();
      this.hideMediaPopover(false);
      this.bubbleMenu.hide();
      this.slashMenu.hide();
      this.sourceEditorEl.focus();
    } else {
      const md = normalizeLineEndings(this.sourceEditorEl.value);
      if (this.editor) {
        this.suppressUpdates = true;
        try {
          this.editor.commands.setContent(markdownToHtml(md), false);
        } finally {
          this.suppressUpdates = false;
        }
      }
      this.sourceEditorEl.classList.add("hidden");
      this.editorMountEl.classList.remove("hidden");
      this.currentRevision = computeBodyRevision(this.getCurrentMarkdown());
      this.scheduleContextPush(100);
    }
  }

  private getCurrentMarkdown(): string {
    if (this.sourceMode) {
      const raw = normalizeLineEndings(this.sourceEditorEl.value).trim();
      return raw ? `${raw}\n` : "\n";
    }
    if (!this.editor) return "\n";
    return docToMarkdown(this.editor.getJSON());
  }

  private refreshRevisionAndScheduleSave(immediateSave: boolean): void {
    const md = this.getCurrentMarkdown();
    this.currentRevision = computeBodyRevision(md);
    this.docTitle = deriveDocumentTitle(md, this.docPathStem());
    if (immediateSave) {
      this.emitSaveRequested();
    } else {
      this.scheduleSave(800);
    }
  }

  private scheduleSave(delayMs: number): void {
    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
    }
    this.saveTimer = window.setTimeout(() => {
      this.saveTimer = null;
      this.emitSaveRequested();
    }, delayMs);
  }

  private emitSaveRequested(): void {
    if (!this.docPath) return;
    const markdown = this.getCurrentMarkdown();
    this.currentRevision = computeBodyRevision(markdown);
    if (this.currentRevision === this.savedRevision) return;
    postToHost({
      type: "editor.save_requested",
      doc_path: this.docPath,
      markdown,
      revision: this.currentRevision,
    });
  }

  private stageDiff(proposal: IncomingDiffProposal): void {
    if (!this.editor) {
      postToHost({
        type: "editor.diff_result",
        request_id: proposal.request_id,
        ok: false,
        status: "",
        data: {},
        error_code: "execution_failed",
        error_message: "编辑器尚未初始化。",
      });
      return;
    }
    if (this.sourceMode) {
      this.setSourceMode(false);
    }

    const { from, to } = this.editor.state.selection;
    const result = validateAndLocateProposal(
      this.editor.state.doc,
      this.docPath,
      this.currentRevision,
      { from, to },
      proposal
    );

    if (result.ok && result.staged) {
      setStagedProposal(this.editor, result.staged);
      // Scroll first staged hunk into view
      const firstHunk = result.staged.hunks[0];
      if (firstHunk) {
        try {
          const domPos = this.editor.view.domAtPos(
            Math.min(this.editor.state.doc.content.size, firstHunk.from)
          );
          const node = domPos.node as HTMLElement;
          (node.nodeType === 1 ? node : node.parentElement)?.scrollIntoView({
            behavior: "smooth",
            block: "center",
          });
        } catch {
          // Ignore scroll errors
        }
      }
    }

    postToHost({
      type: "editor.diff_result",
      request_id: proposal.request_id,
      ok: result.ok,
      status: result.status,
      data: result.data,
      error_code: result.errorCode,
      error_message: result.errorMessage,
    });
  }

  private renderDiffBanner(staged: StagedProposalState | null): void {
    if (!staged || staged.hunks.length === 0) {
      this.diffBannerEl.classList.add("hidden");
      this.diffBannerEl.innerHTML = "";
      this.revisionMarginEl.classList.add("hidden");
      this.revisionMarginEl.innerHTML = "";
      this.editorShellEl.classList.remove("has-revision-margin");
      return;
    }

    // 1. Narrow-viewport sticky summary fallback (CSS hides on >=900px where right margin is shown)
    this.diffBannerEl.innerHTML = "";
    const info = document.createElement("div");
    info.className = "diff-banner-info";
    const badge = document.createElement("span");
    badge.className = "diff-banner-badge";
    badge.textContent = `修订建议 · ${staged.hunks.length} 处`;
    const summary = document.createElement("span");
    summary.className = "diff-banner-summary";
    summary.textContent = staged.summary;
    info.appendChild(badge);
    info.appendChild(summary);

    const actions = document.createElement("div");
    actions.className = "diff-banner-actions";

    const acceptAll = document.createElement("button");
    acceptAll.type = "button";
    acceptAll.className = "qmx-diff-btn qmx-diff-accept";
    acceptAll.textContent = "全部接受";
    acceptAll.addEventListener("click", () => {
      if (!this.editor) return;
      if (acceptAllHunksInEditor(this.editor)) {
        this.refreshRevisionAndScheduleSave(true);
      }
    });

    const rejectAll = document.createElement("button");
    rejectAll.type = "button";
    rejectAll.className = "qmx-diff-btn qmx-diff-reject";
    rejectAll.textContent = "全部忽略";
    rejectAll.addEventListener("click", () => {
      if (!this.editor) return;
      rejectAllHunksInEditor(this.editor);
    });

    actions.appendChild(acceptAll);
    actions.appendChild(rejectAll);
    this.diffBannerEl.appendChild(info);
    this.diffBannerEl.appendChild(actions);
    this.diffBannerEl.classList.remove("hidden");

    // 2. Stitch v2.1 Right-Margin Horizontally Aligned Revision Sidebar (01-live-doc-workbench)
    this.revisionMarginEl.innerHTML = "";
    this.editorShellEl.classList.add("has-revision-margin");
    this.revisionMarginEl.classList.remove("hidden");

    const nowLabel = new Date().toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });

    staged.hunks.forEach((hunk, idx) => {
      const card = document.createElement("div");
      card.className = "revision-card";

      const metaRow = document.createElement("div");
      metaRow.className = "revision-card-meta";

      const title = document.createElement("span");
      title.className = "revision-card-title";
      title.textContent = `修订建议 · ${idx + 1}/${staged.hunks.length}`;

      const time = document.createElement("span");
      time.className = "revision-card-time";
      time.textContent = nowLabel;

      metaRow.appendChild(title);
      metaRow.appendChild(time);
      card.appendChild(metaRow);

      const desc = document.createElement("p");
      desc.className = "revision-card-desc";
      desc.textContent =
        hunk.reason ||
        staged.summary ||
        "建议更新该处表述以保持上下文清晰与克制。";
      card.appendChild(desc);

      const btnRow = document.createElement("div");
      btnRow.className = "revision-card-actions";

      const acceptBtn = document.createElement("button");
      acceptBtn.type = "button";
      acceptBtn.className = "inline-ai-btn inline-ai-btn-primary";
      acceptBtn.textContent = "接受";
      acceptBtn.addEventListener("click", () => {
        if (!this.editor) return;
        if (acceptHunkInEditor(this.editor, hunk.hunkId)) {
          this.refreshRevisionAndScheduleSave(true);
        }
      });

      const rejectBtn = document.createElement("button");
      rejectBtn.type = "button";
      rejectBtn.className = "inline-ai-btn inline-ai-btn-secondary";
      rejectBtn.textContent = "忽略";
      rejectBtn.addEventListener("click", () => {
        if (!this.editor) return;
        rejectHunkInEditor(this.editor, hunk.hunkId);
      });

      btnRow.appendChild(acceptBtn);
      btnRow.appendChild(rejectBtn);
      card.appendChild(btnRow);

      this.revisionMarginEl.appendChild(card);
    });

    if (staged.hunks.length > 1) {
      const bulkRow = document.createElement("div");
      bulkRow.className = "revision-bulk-actions";

      const bulkAccept = document.createElement("button");
      bulkAccept.type = "button";
      bulkAccept.className = "inline-ai-btn inline-ai-btn-ghost";
      bulkAccept.textContent = "全部接受";
      bulkAccept.addEventListener("click", () => {
        if (!this.editor) return;
        if (acceptAllHunksInEditor(this.editor)) {
          this.refreshRevisionAndScheduleSave(true);
        }
      });

      const bulkReject = document.createElement("button");
      bulkReject.type = "button";
      bulkReject.className = "inline-ai-btn inline-ai-btn-ghost";
      bulkReject.textContent = "全部忽略";
      bulkReject.addEventListener("click", () => {
        if (!this.editor) return;
        rejectAllHunksInEditor(this.editor);
      });

      bulkRow.appendChild(bulkAccept);
      bulkRow.appendChild(bulkReject);
      this.revisionMarginEl.appendChild(bulkRow);
    }
  }

  private focusHeading(heading: string): void {
    const target = heading.trim().toLowerCase();
    if (!target || !this.editor) return;
    let foundPos = -1;
    this.editor.state.doc.descendants((node, pos) => {
      if (foundPos !== -1) return false;
      if (node.type.name === "heading") {
        const text = node.textContent.trim().toLowerCase();
        if (text === target || text.includes(target)) {
          foundPos = pos;
          return false;
        }
      }
      return true;
    });
    if (foundPos >= 0) {
      this.editor.commands.setTextSelection(foundPos + 1);
      try {
        const domPos = this.editor.view.domAtPos(foundPos + 1);
        const el =
          domPos.node.nodeType === 1
            ? (domPos.node as HTMLElement)
            : domPos.node.parentElement;
        el?.scrollIntoView({ behavior: "smooth", block: "start" });
      } catch {
        // Ignore
      }
    }
  }

  private scheduleContextPush(delayMs = 280): void {
    if (this.contextTimer !== null) {
      window.clearTimeout(this.contextTimer);
    }
    this.contextTimer = window.setTimeout(() => {
      this.contextTimer = null;
      this.emitContextChanged();
    }, delayMs);
  }

  private updateMetaAndOutline(): void {
    if (!this.editor) return;
    const doc = this.editor.state.doc;
    const plain = doc.textBetween(0, doc.content.size, "\n");
    const stats = countDocumentStats(plain);
    const headings: Array<{ level: number; text: string; pos: number }> = [];
    doc.descendants((node, pos) => {
      if (node.type.name === "heading") {
        const text = node.textContent.trim();
        if (text) {
          headings.push({
            level: Number(node.attrs?.level || 1),
            text,
            pos,
          });
        }
      }
      return true;
    });

    if (stats.words === 0 && headings.length === 0) {
      this.metaPillEl.classList.add("hidden");
      this.outlineOpen = false;
      this.outlinePopoverEl.classList.add("hidden");
      return;
    }

    this.metaPillEl.innerHTML = "";
    const countSpan = document.createElement("span");
    countSpan.className = "doc-meta-stat";
    countSpan.textContent =
      stats.minutes > 0 ? `${stats.words} 字 · 约 ${stats.minutes} 分钟` : `${stats.words} 字`;
    this.metaPillEl.appendChild(countSpan);

    if (headings.length >= 2) {
      const sep = document.createElement("span");
      sep.className = "doc-meta-sep";
      this.metaPillEl.appendChild(sep);

      const outlineBtn = document.createElement("button");
      outlineBtn.type = "button";
      outlineBtn.className = `doc-outline-toggle ${this.outlineOpen ? "is-open" : ""}`;
      outlineBtn.textContent = `大纲 (${headings.length})`;
      outlineBtn.addEventListener("click", () => {
        this.outlineOpen = !this.outlineOpen;
        this.renderOutlinePopover(headings);
      });
      this.metaPillEl.appendChild(outlineBtn);
    } else if (this.outlineOpen) {
      this.outlineOpen = false;
      this.outlinePopoverEl.classList.add("hidden");
    }

    this.metaPillEl.classList.remove("hidden");
    if (this.outlineOpen) {
      this.renderOutlinePopover(headings);
    }
  }

  private renderOutlinePopover(
    headings: Array<{ level: number; text: string; pos: number }>
  ): void {
    if (!this.outlineOpen || headings.length === 0) {
      this.outlinePopoverEl.classList.add("hidden");
      return;
    }
    this.outlinePopoverEl.innerHTML = "";

    const header = document.createElement("div");
    header.className = "doc-outline-header";
    header.textContent = "文档大纲";
    this.outlinePopoverEl.appendChild(header);

    const list = document.createElement("div");
    list.className = "doc-outline-list";
    for (const h of headings) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `doc-outline-item level-${Math.min(3, Math.max(1, h.level))}`;
      btn.textContent = h.text;
      btn.addEventListener("click", () => {
        this.focusHeading(h.text);
        this.outlineOpen = false;
        this.outlinePopoverEl.classList.add("hidden");
      });
      list.appendChild(btn);
    }
    this.outlinePopoverEl.appendChild(list);
    this.outlinePopoverEl.classList.remove("hidden");
  }

  private emitContextChanged(): void {
    if (!this.docPath || !this.editor) return;
    const { from, to } = this.editor.state.selection;
    const doc = this.editor.state.doc;
    const md = this.getCurrentMarkdown();
    this.docTitle = deriveDocumentTitle(md, this.docPathStem());
    const selectedText =
      to > from ? doc.textBetween(from, to, "\n").trim().slice(0, 2000) : "";

    // Compute heading breadcrumb up to cursor
    const headingStack: Array<{ level: number; text: string }> = [];
    doc.descendants((node, pos) => {
      if (pos > from) return false;
      if (node.type.name === "heading") {
        const level = Number(node.attrs?.level || 1);
        const text = node.textContent.trim();
        if (text) {
          while (
            headingStack.length > 0 &&
            headingStack[headingStack.length - 1].level >= level
          ) {
            headingStack.pop();
          }
          headingStack.push({ level, text });
        }
      }
      return true;
    });

    // Bounded surrounding excerpt around cursor
    const fullText = doc.textBetween(0, doc.content.size, "\n");
    const cursorRatio =
      doc.content.size > 0 ? Math.min(1, Math.max(0, from / doc.content.size)) : 0;
    const center = Math.floor(fullText.length * cursorRatio);
    const start = Math.max(0, center - 500);
    const end = Math.min(fullText.length, center + 700);
    const excerpt = fullText.slice(start, end).trim();

    postToHost({
      type: "editor.context_changed",
      doc_path: this.docPath,
      doc_title: this.docTitle,
      doc_revision: this.currentRevision,
      dirty: this.currentRevision !== this.savedRevision,
      heading_path: headingStack.map((h) => h.text),
      selection: {
        from,
        to,
        selected_text: selectedText,
      },
      surrounding_excerpt: excerpt,
    });
  }
}

const initialTheme = new URLSearchParams(window.location.search).get("theme");
if (initialTheme === "dark" || initialTheme === "light") {
  document.documentElement.setAttribute("data-theme", initialTheme);
}

new LiveDocApp();
