import type { Editor } from "@tiptap/core";
import { markdownToHtml } from "./markdownCodec";

export type InlineAIPreset =
  | "polish"
  | "condense"
  | "rewrite"
  | "summarize"
  | "continue"
  | "tone"
  | "table"
  | "cite"
  | "custom";

export interface InlineAIRequestPayload {
  request_id: string;
  instruction: string;
  preset: InlineAIPreset;
  selected_text: string;
  history: Array<{ role: "user" | "assistant"; content: string }>;
}

const PRESET_DEFAULT_LABELS: Record<InlineAIPreset, string> = {
  polish: "润色选中内容",
  condense: "精简选中内容",
  rewrite: "改写选中内容",
  summarize: "总结核心要点",
  continue: "顺着上下文续写下文",
  tone: "调整为更克制专业的书面语气",
  table: "整理为结构化对比表格",
  cite: "结合已关联的主题与来源库补充引用",
  custom: "",
};

const QUICK_SLASH_CHIPS: Array<{ preset: InlineAIPreset; label: string }> = [
  { preset: "continue", label: "/续写下文" },
  { preset: "tone", label: "/语气更克制" },
  { preset: "table", label: "/转为对比表" },
  { preset: "cite", label: "/引用来源库" },
];

const MORNING_STAR_SVG = `<svg class="inline-ai-star" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 1.5L9.4 6.6L14.5 8L9.4 9.4L8 14.5L6.6 9.4L1.5 8L6.6 6.6L8 1.5Z"></path></svg>`;
const SEND_ARROW_SVG = `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 12.5V3.5M4.5 7L8 3.5 11.5 7"></path></svg>`;

export class InlineAIController {
  private openState = false;
  private anchorFrom = 0;
  private anchorTo = 0;
  private selectedText = "";
  private status: "idle" | "streaming" | "ready" | "error" = "idle";
  private draftText = "";
  private errorMessage = "";
  private toolStatusLabel = "";
  private diffStaged = false;
  private fullContextReady = false;
  private toolsEnabled = false;
  private recalledWikiCount = 0;
  private activeRequestId: string | null = null;
  private lastInstruction = "";
  private lastPreset: InlineAIPreset = "custom";
  private history: Array<{ role: "user" | "assistant"; content: string }> = [];
  private linkedTopicsCount = 0;
  private linkedSourcesCount = 0;
  private seq = 0;

  private inputEl: HTMLInputElement | null = null;
  private previewTextEl: HTMLElement | null = null;
  private toolStatusEl: HTMLElement | null = null;
  private elapsedEl: HTMLElement | null = null;
  private startedAt = 0;
  private elapsedTimer: number | null = null;

  constructor(
    private readonly el: HTMLElement,
    private readonly shellEl: HTMLElement,
    private readonly getEditor: () => Editor | null,
    private readonly onRequest: (payload: InlineAIRequestPayload) => void,
    private readonly onCancel: (requestId: string) => void,
    private readonly onApplied: () => void
  ) {}

  isOpen(): boolean {
    return this.openState;
  }

  setLinkedCounts(topics: number, sources: number): void {
    this.linkedTopicsCount = Math.max(0, topics);
    this.linkedSourcesCount = Math.max(0, sources);
    if (this.openState) {
      this.render();
    }
  }

  open(options?: { preset?: InlineAIPreset; autoRun?: boolean }): void {
    const editor = this.getEditor();
    if (!editor || !editor.isEditable) return;

    const { from, to } = editor.state.selection;
    this.anchorFrom = from;
    this.anchorTo = to;
    this.selectedText =
      to > from ? editor.state.doc.textBetween(from, to, "\n").trim().slice(0, 4000) : "";

    this.cancelActiveIfNeeded();
    this.status = "idle";
    this.draftText = "";
    this.errorMessage = "";
    this.toolStatusLabel = "";
    this.diffStaged = false;
    this.fullContextReady = false;
    this.toolsEnabled = false;
    this.recalledWikiCount = 0;
    this.lastInstruction = "";
    this.lastPreset = options?.preset ?? "custom";
    this.history = [];
    this.openState = true;

    this.render();
    this.positionNearAnchor(editor);

    if (options?.autoRun && options.preset) {
      this.submit(PRESET_DEFAULT_LABELS[options.preset], options.preset);
    } else {
      window.setTimeout(() => this.inputEl?.focus(), 20);
    }
  }

  close(): void {
    if (!this.openState) return;
    this.cancelActiveIfNeeded();
    this.stopElapsedTimer();
    this.openState = false;
    this.status = "idle";
    this.draftText = "";
    this.errorMessage = "";
    this.toolStatusLabel = "";
    this.diffStaged = false;
    this.history = [];
    this.el.classList.add("hidden");
    this.el.innerHTML = "";
    this.getEditor()?.commands.focus();
  }

  private startElapsedTimer(): void {
    this.stopElapsedTimer();
    this.startedAt = Date.now();
    this.elapsedTimer = window.setInterval(() => {
      if (this.elapsedEl && this.startedAt > 0) {
        const secs = ((Date.now() - this.startedAt) / 1000).toFixed(1);
        this.elapsedEl.textContent = `${secs}s`;
      }
    }, 200);
  }

  private stopElapsedTimer(): void {
    if (this.elapsedTimer !== null) {
      window.clearInterval(this.elapsedTimer);
      this.elapsedTimer = null;
    }
  }

  handleMeta(
    requestId: string,
    info: { factsCount: number; memoriesCount: number; wikiCount: number; toolsEnabled: boolean }
  ): void {
    if (!this.openState || this.activeRequestId !== requestId) return;
    this.fullContextReady = true;
    this.toolsEnabled = info.toolsEnabled;
    this.recalledWikiCount = Math.max(0, info.wikiCount);
    this.render();
  }

  handleStatus(requestId: string, status: string, _tool: string, label: string): void {
    if (!this.openState || this.activeRequestId !== requestId) return;
    if (status === "running" && label) {
      this.toolStatusLabel = label;
    } else if (status === "completed") {
      this.toolStatusLabel = "";
    } else if (status === "error" && label) {
      this.toolStatusLabel = label;
    }
    if (this.toolStatusEl && this.toolStatusLabel) {
      this.toolStatusEl.textContent = this.toolStatusLabel;
      this.toolStatusEl.parentElement?.classList.remove("hidden");
    } else {
      this.render();
    }
  }

  handleChunk(requestId: string, delta: string): void {
    if (!this.openState || this.activeRequestId !== requestId) return;
    if (!delta) return;
    const wasWaiting = this.draftText.length === 0;
    this.draftText += delta;
    if (!wasWaiting && this.previewTextEl) {
      this.previewTextEl.textContent = this.draftText;
    } else {
      this.render();
    }
  }

  handleDone(requestId: string, fullText: string, diffStaged = false): void {
    if (!this.openState || this.activeRequestId !== requestId) return;
    this.activeRequestId = null;
    this.stopElapsedTimer();
    this.toolStatusLabel = "";
    this.diffStaged = diffStaged;
    const finalDraft = (fullText || this.draftText).trim();
    this.draftText = finalDraft;
    if (!finalDraft && !diffStaged) {
      this.status = "error";
      this.errorMessage = "未收到有效内容，请换个指令重试。";
    } else {
      this.status = "ready";
      if (this.lastInstruction) {
        this.history.push({ role: "user", content: this.lastInstruction });
        this.history.push({
          role: "assistant",
          content: finalDraft || "已在文档右侧修订边栏生成修改建议。",
        });
        if (this.history.length > 6) {
          this.history = this.history.slice(-6);
        }
      }
    }
    this.render();
    window.setTimeout(() => this.inputEl?.focus(), 20);
  }

  handleError(requestId: string, message: string): void {
    if (!this.openState || this.activeRequestId !== requestId) return;
    this.activeRequestId = null;
    this.stopElapsedTimer();
    this.status = "error";
    this.errorMessage = message || "行内协作请求失败，请稍后重试。";
    this.render();
  }

  private cancelActiveIfNeeded(): void {
    if (this.activeRequestId) {
      const id = this.activeRequestId;
      this.activeRequestId = null;
      this.onCancel(id);
    }
  }

  private submit(instruction: string, preset: InlineAIPreset = "custom"): void {
    const clean = instruction.trim();
    if (!clean && preset === "custom") return;

    this.cancelActiveIfNeeded();
    this.seq += 1;
    const reqId = `inline_${Date.now().toString(36)}_${this.seq}`;
    this.activeRequestId = reqId;
    this.lastInstruction = clean || PRESET_DEFAULT_LABELS[preset];
    this.lastPreset = preset;
    this.status = "streaming";
    this.draftText = "";
    this.errorMessage = "";
    this.toolStatusLabel = "";
    this.diffStaged = false;
    this.startElapsedTimer();
    this.render();

    this.onRequest({
      request_id: reqId,
      instruction: this.lastInstruction,
      preset,
      selected_text: this.selectedText,
      history: [...this.history],
    });
  }

  private applyDraft(): void {
    const editor = this.getEditor();
    const text = this.draftText.trim();
    if (!editor || !text) return;

    const html = markdownToHtml(text);
    const maxPos = editor.state.doc.content.size;
    const from = Math.max(0, Math.min(maxPos, this.anchorFrom));
    const to = Math.max(from, Math.min(maxPos, this.anchorTo));

    editor
      .chain()
      .focus()
      .insertContentAt({ from, to }, html, { updateSelection: true })
      .run();

    this.close();
    this.onApplied();
  }

  private buildHeaderLabel(): string {
    const parts: string[] = [];
    if (this.selectedText.length > 0) {
      parts.push(`基于当前选区（${this.selectedText.length} 字）`);
    } else {
      parts.push("基于当前文档");
    }
    const linkParts: string[] = [];
    if (this.linkedTopicsCount > 0) {
      linkParts.push(`${this.linkedTopicsCount} 个主题`);
    }
    if (this.linkedSourcesCount > 0) {
      linkParts.push(`${this.linkedSourcesCount} 个来源`);
    }
    if (linkParts.length > 0) {
      parts.push(`已关联 ${linkParts.join("与 ")}`);
    } else if (this.recalledWikiCount > 0) {
      parts.push(`已召回 ${this.recalledWikiCount} 篇知识页`);
    }
    if (this.fullContextReady) {
      parts.push(this.toolsEnabled ? "完整记忆与工具已就绪" : "完整记忆已接入");
    } else {
      parts.push("完整记忆与工具可用");
    }
    return parts.join(" · ");
  }

  private render(): void {
    this.el.innerHTML = "";
    this.previewTextEl = null;
    this.toolStatusEl = null;
    this.elapsedEl = null;

    // 1. Context Anchor Header
    const header = document.createElement("div");
    header.className = "inline-ai-header";

    const anchorInfo = document.createElement("div");
    anchorInfo.className = "inline-ai-anchor";
    anchorInfo.innerHTML = MORNING_STAR_SVG;
    const label = document.createElement("span");
    label.className = "inline-ai-anchor-text";
    label.textContent = this.buildHeaderLabel();
    anchorInfo.appendChild(label);

    const escBtn = document.createElement("button");
    escBtn.type = "button";
    escBtn.className = "inline-ai-esc";
    escBtn.textContent = "Esc";
    escBtn.title = "关闭行内协作";
    escBtn.addEventListener("click", () => this.close());

    header.appendChild(anchorInfo);
    header.appendChild(escBtn);
    this.el.appendChild(header);

    // 2. Stitch Screen 10 4-Stage In-Canvas Drafting Block (Waiting / Drafting / Review)
    if (this.status !== "idle") {
      const preview = document.createElement("div");
      preview.className = "inline-ai-preview";

      if (this.status === "error") {
        const err = document.createElement("p");
        err.className = "inline-ai-error";
        err.textContent = this.errorMessage;
        preview.appendChild(err);
      } else {
        const stageBox = document.createElement("div");
        stageBox.className = "inline-ai-stage-box";

        const elapsedSecs =
          this.startedAt > 0
            ? `${((Date.now() - this.startedAt) / 1000).toFixed(1)}s`
            : "0.0s";

        if (this.status === "streaming" && !this.draftText) {
          // Stage 01: Waiting for first token — breathing dot + warm paper shimmer lines
          const metaRow = document.createElement("div");
          metaRow.className = "inline-ai-stage-meta";
          const left = document.createElement("div");
          left.className = "inline-ai-stage-status";
          const dot = document.createElement("span");
          dot.className = "qmx-dot-breathe";
          const txt = document.createElement("span");
          txt.textContent =
            this.toolStatusLabel || "正在理解上下文、记忆与关联知识…";
          this.toolStatusEl = txt;
          left.appendChild(dot);
          left.appendChild(txt);

          const timer = document.createElement("span");
          timer.className = "inline-ai-elapsed";
          timer.textContent = elapsedSecs;
          this.elapsedEl = timer;

          metaRow.appendChild(left);
          metaRow.appendChild(timer);
          stageBox.appendChild(metaRow);

          const shimmerWrap = document.createElement("div");
          shimmerWrap.className = "inline-ai-shimmer-wrap";
          const line1 = document.createElement("div");
          line1.className = "qmx-shimmer-line";
          line1.style.width = "92%";
          const line2 = document.createElement("div");
          line2.className = "qmx-shimmer-line";
          line2.style.width = "66%";
          shimmerWrap.appendChild(line1);
          shimmerWrap.appendChild(line2);
          stageBox.appendChild(shimmerWrap);
        } else {
          // Stage 02 (In-Canvas Drafting) & Stage 03 (Ready for Review)
          if (this.diffStaged) {
            const stagedNote = document.createElement("div");
            stagedNote.className = "inline-ai-diff-note";
            stagedNote.textContent =
              "已在纸面与右侧修订边栏生成修改建议，可直接审阅接受或忽略。";
            stageBox.appendChild(stagedNote);
          }

          const body = document.createElement("div");
          body.className = `inline-ai-draft ${
            this.status === "streaming" ? "is-streaming" : ""
          }`;
          body.textContent = this.draftText;
          this.previewTextEl = body;
          stageBox.appendChild(body);

          if (this.status === "streaming") {
            const metaRow = document.createElement("div");
            metaRow.className = "inline-ai-stage-meta";
            const left = document.createElement("div");
            left.className = "inline-ai-stage-status";
            const dot = document.createElement("span");
            dot.className = "qmx-dot-breathe";
            const txt = document.createElement("span");
            txt.textContent = this.toolStatusLabel || "正在原地起草正文…";
            this.toolStatusEl = txt;
            left.appendChild(dot);
            left.appendChild(txt);

            const timer = document.createElement("span");
            timer.className = "inline-ai-elapsed";
            timer.textContent = elapsedSecs;
            this.elapsedEl = timer;

            metaRow.appendChild(left);
            metaRow.appendChild(timer);
            stageBox.appendChild(metaRow);
          }
        }

        preview.appendChild(stageBox);
      }

      const actions = document.createElement("div");
      actions.className = "inline-ai-actions";

      if (this.status === "streaming") {
        const stopBtn = document.createElement("button");
        stopBtn.type = "button";
        stopBtn.className = "inline-ai-btn inline-ai-btn-secondary";
        stopBtn.textContent = "停止";
        stopBtn.addEventListener("click", () => {
          this.cancelActiveIfNeeded();
          this.stopElapsedTimer();
          this.status = this.draftText.trim() ? "ready" : "idle";
          this.render();
        });
        actions.appendChild(stopBtn);

        const discardBtn = document.createElement("button");
        discardBtn.type = "button";
        discardBtn.className = "inline-ai-btn inline-ai-btn-ghost";
        discardBtn.textContent = "丢弃";
        discardBtn.addEventListener("click", () => this.close());
        actions.appendChild(discardBtn);
      } else {
        if (this.diffStaged) {
          const doneBtn = document.createElement("button");
          doneBtn.type = "button";
          doneBtn.className = "inline-ai-btn inline-ai-btn-primary";
          doneBtn.textContent = "完成审阅";
          doneBtn.addEventListener("click", () => this.close());
          actions.appendChild(doneBtn);
        } else if (this.status === "ready" && this.draftText.trim()) {
          const applyBtn = document.createElement("button");
          applyBtn.type = "button";
          applyBtn.className = "inline-ai-btn inline-ai-btn-primary";
          applyBtn.textContent =
            this.anchorTo > this.anchorFrom ? "替换选区 ↵" : "保留 ↵";
          applyBtn.addEventListener("click", () => this.applyDraft());
          actions.appendChild(applyBtn);
        }

        if (this.lastInstruction) {
          const retryBtn = document.createElement("button");
          retryBtn.type = "button";
          retryBtn.className = "inline-ai-btn inline-ai-btn-secondary";
          retryBtn.textContent = "重写";
          retryBtn.addEventListener("click", () => {
            if (this.history.length >= 2) {
              this.history = this.history.slice(0, -2);
            }
            this.submit(this.lastInstruction, this.lastPreset);
          });
          actions.appendChild(retryBtn);
        }

        const discardBtn = document.createElement("button");
        discardBtn.type = "button";
        discardBtn.className = "inline-ai-btn inline-ai-btn-ghost";
        discardBtn.textContent = "丢弃";
        discardBtn.addEventListener("click", () => this.close());
        actions.appendChild(discardBtn);
      }

      preview.appendChild(actions);
      this.el.appendChild(preview);
    }

    // 3. Follow-up Prompt Input & Slash Quick Actions
    const composer = document.createElement("div");
    composer.className = "inline-ai-composer";

    const inputRow = document.createElement("div");
    inputRow.className = "inline-ai-input-row";

    const input = document.createElement("input");
    input.type = "text";
    input.className = "inline-ai-input";
    input.placeholder =
      this.status === "ready"
        ? "继续追问，或输入 / 切换生成指令…"
        : "告诉启明星你想写什么，或点击下方快捷指令…";
    input.setAttribute("aria-label", "行内 AI 协同指令");
    input.disabled = this.status === "streaming";
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        this.close();
        return;
      }
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) {
          if (this.status === "ready" && !this.diffStaged && this.draftText.trim()) {
            this.applyDraft();
          }
          return;
        }
        input.value = "";
        this.submit(value, "custom");
      }
    });
    this.inputEl = input;

    const sendBtn = document.createElement("button");
    sendBtn.type = "button";
    sendBtn.className = "inline-ai-send";
    sendBtn.setAttribute("aria-label", "发送");
    sendBtn.disabled = this.status === "streaming";
    sendBtn.innerHTML = SEND_ARROW_SVG;
    sendBtn.addEventListener("click", () => {
      const value = input.value.trim();
      if (!value) return;
      input.value = "";
      this.submit(value, "custom");
    });

    inputRow.appendChild(input);
    inputRow.appendChild(sendBtn);
    composer.appendChild(inputRow);

    const chips = document.createElement("div");
    chips.className = "inline-ai-chips";
    for (const chip of QUICK_SLASH_CHIPS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "inline-ai-chip";
      btn.textContent = chip.label;
      btn.disabled = this.status === "streaming";
      btn.addEventListener("click", () => {
        this.submit(PRESET_DEFAULT_LABELS[chip.preset], chip.preset);
      });
      chips.appendChild(btn);
    }
    composer.appendChild(chips);
    this.el.appendChild(composer);

    this.el.classList.remove("hidden");
  }

  private positionNearAnchor(editor: Editor): void {
    try {
      const shellRect = this.shellEl.getBoundingClientRect();
      const targetPos = Math.max(
        0,
        Math.min(editor.state.doc.content.size, this.anchorTo || this.anchorFrom)
      );
      const coords = editor.view.coordsAtPos(targetPos);
      const relativeTop = Math.max(12, coords.bottom - shellRect.top + 10);
      this.el.style.top = `${relativeTop}px`;
      this.el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch {
      this.el.style.top = "64px";
    }
  }
}
