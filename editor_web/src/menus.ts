import type { Editor } from "@tiptap/core";

export interface SlashItem {
  id: string;
  label: string;
  desc: string;
  icon: string;
  keywords: string;
  run: (editor: Editor) => void;
}

export const SLASH_ITEMS: SlashItem[] = [
  {
    id: "h1",
    label: "一级标题",
    desc: "大章节标题",
    icon: "H1",
    keywords: "h1 heading title 标题",
    run: (e) => e.chain().focus().toggleHeading({ level: 1 }).run(),
  },
  {
    id: "h2",
    label: "二级标题",
    desc: "中章节标题",
    icon: "H2",
    keywords: "h2 heading subtitle 标题",
    run: (e) => e.chain().focus().toggleHeading({ level: 2 }).run(),
  },
  {
    id: "h3",
    label: "三级标题",
    desc: "小节标题",
    icon: "H3",
    keywords: "h3 heading 标题",
    run: (e) => e.chain().focus().toggleHeading({ level: 3 }).run(),
  },
  {
    id: "bullet",
    label: "无序列表",
    desc: "项目符号列表",
    icon: "•",
    keywords: "ul bullet list 列表",
    run: (e) => e.chain().focus().toggleBulletList().run(),
  },
  {
    id: "ordered",
    label: "有序列表",
    desc: "编号步骤列表",
    icon: "1.",
    keywords: "ol ordered number list 编号",
    run: (e) => e.chain().focus().toggleOrderedList().run(),
  },
  {
    id: "task",
    label: "待办清单",
    desc: "可勾选任务项",
    icon: "☑",
    keywords: "todo task checkbox 待办 清单",
    run: (e) => e.chain().focus().toggleTaskList().run(),
  },
  {
    id: "callout",
    label: "提示框 Callout",
    desc: "高亮要点与备注",
    icon: "💡",
    keywords: "callout note tip 提示 标注",
    run: (e) =>
      e
        .chain()
        .focus()
        .insertContent({
          type: "callout",
          attrs: { kind: "note" },
          content: [{ type: "paragraph" }],
        })
        .run(),
  },
  {
    id: "quote",
    label: "引用块",
    desc: "摘录或引用原文",
    icon: "❝",
    keywords: "quote blockquote 引用",
    run: (e) => e.chain().focus().toggleBlockquote().run(),
  },
  {
    id: "code",
    label: "代码块",
    desc: "带语法高亮的代码块",
    icon: "</>",
    keywords: "code block pre 代码",
    run: (e) => e.chain().focus().toggleCodeBlock().run(),
  },
  {
    id: "table",
    label: "表格",
    desc: "插入 3×3 表格",
    icon: "⊞",
    keywords: "table grid 表格",
    run: (e) =>
      e
        .chain()
        .focus()
        .insertTable({ rows: 3, cols: 3, withHeaderRow: true })
        .run(),
  },
  {
    id: "hr",
    label: "分割线",
    desc: "水平分隔线",
    icon: "—",
    keywords: "hr divider line 分割",
    run: (e) => e.chain().focus().setHorizontalRule().run(),
  },
];

export type MediaInsertKind = "image" | "audio" | "video";

export class SlashMenuController {
  private open = false;
  private slashStartPos = -1;
  private activeIdx = 0;
  private readonly items: SlashItem[];
  private filtered: SlashItem[];

  constructor(
    private readonly el: HTMLElement,
    private readonly getEditor: () => Editor | null,
    onOpenInlineAI?: () => void,
    onOpenMediaInsert?: (kind: MediaInsertKind) => void
  ) {
    const aiItem: SlashItem[] = onOpenInlineAI
      ? [
          {
            id: "ai",
            label: "AI 协作",
            desc: "在光标处展开行内协同对话（⌘J）",
            icon: "✦",
            keywords: "ai 协作 ask assist write 续写 润色 改写",
            run: () => onOpenInlineAI(),
          },
        ]
      : [];
    const mediaItems: SlashItem[] = onOpenMediaInsert
      ? [
          {
            id: "image",
            label: "图片",
            desc: "上传本地图片或粘贴图片链接",
            icon: "图",
            keywords: "image img pic photo picture 图片 插图 截图",
            run: () => onOpenMediaInsert("image"),
          },
          {
            id: "audio",
            label: "音频",
            desc: "插入本地录音或音频链接",
            icon: "音",
            keywords: "audio voice mp3 m4a wav 音频 录音 语音",
            run: () => onOpenMediaInsert("audio"),
          },
          {
            id: "video",
            label: "视频 / 链接",
            desc: "插入本地视频或 B站 / YouTube 链接",
            icon: "视",
            keywords: "video mp4 mov bilibili youtube embed link 视频 链接",
            run: () => onOpenMediaInsert("video"),
          },
        ]
      : [];
    this.items = [...aiItem, ...mediaItems, ...SLASH_ITEMS];
    this.filtered = this.items;
  }

  isOpen(): boolean {
    return this.open;
  }

  hide(): void {
    this.open = false;
    this.slashStartPos = -1;
    this.el.classList.add("hidden");
  }

  updateFromEditor(): void {
    const editor = this.getEditor();
    if (!editor || !editor.isEditable) {
      this.hide();
      return;
    }
    const { from, to } = editor.state.selection;
    if (from !== to) {
      this.hide();
      return;
    }
    const $from = editor.state.selection.$from;
    if ($from.parent.type.name === "codeBlock") {
      this.hide();
      return;
    }
    const textBefore = $from.parent.textBetween(
      0,
      $from.parentOffset,
      undefined,
      "\ufffc"
    );
    const match = textBefore.match(/(?:^|\s)\/([^\s/]{0,20})$/);
    if (!match) {
      this.hide();
      return;
    }
    const query = (match[1] || "").toLowerCase();
    const slashOffsetInParent = $from.parentOffset - query.length - 1;
    this.slashStartPos = $from.start() + slashOffsetInParent;

    this.filtered = this.items.filter(
      (item) =>
        !query ||
        item.label.toLowerCase().includes(query) ||
        item.keywords.toLowerCase().includes(query) ||
        item.id.includes(query)
    );
    if (this.filtered.length === 0) {
      this.hide();
      return;
    }
    this.activeIdx = Math.min(this.activeIdx, this.filtered.length - 1);
    this.open = true;
    this.render();
    this.position(editor);
  }

  handleKeyDown(event: KeyboardEvent): boolean {
    if (!this.open) return false;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      this.activeIdx = (this.activeIdx + 1) % this.filtered.length;
      this.render();
      return true;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      this.activeIdx =
        (this.activeIdx - 1 + this.filtered.length) % this.filtered.length;
      this.render();
      return true;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      this.select(this.filtered[this.activeIdx]);
      return true;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      this.hide();
      return true;
    }
    return false;
  }

  private select(item: SlashItem | undefined): void {
    const editor = this.getEditor();
    if (!editor || !item) return;
    const to = editor.state.selection.from;
    if (this.slashStartPos >= 0 && to >= this.slashStartPos) {
      editor
        .chain()
        .focus()
        .deleteRange({ from: this.slashStartPos, to })
        .run();
    }
    this.hide();
    item.run(editor);
  }

  private render(): void {
    this.el.innerHTML = "";
    const header = document.createElement("div");
    header.className = "slash-header";
    header.textContent = "基础块";
    this.el.appendChild(header);

    this.filtered.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `slash-item ${idx === this.activeIdx ? "is-active" : ""}`;
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("mouseenter", () => {
        this.activeIdx = idx;
        this.render();
      });
      btn.addEventListener("click", () => this.select(item));

      const icon = document.createElement("span");
      icon.className = "slash-icon";
      icon.textContent = item.icon;

      const meta = document.createElement("span");
      meta.className = "slash-meta";
      const title = document.createElement("span");
      title.className = "slash-title";
      title.textContent = item.label;
      const desc = document.createElement("span");
      desc.className = "slash-desc";
      desc.textContent = item.desc;
      meta.appendChild(title);
      meta.appendChild(desc);

      btn.appendChild(icon);
      btn.appendChild(meta);
      this.el.appendChild(btn);
    });
    this.el.classList.remove("hidden");
  }

  private position(editor: Editor): void {
    try {
      const coords = editor.view.coordsAtPos(editor.state.selection.from);
      const top = Math.min(window.innerHeight - 280, coords.bottom + 8);
      const left = Math.min(window.innerWidth - 260, Math.max(12, coords.left));
      this.el.style.top = `${Math.max(12, top)}px`;
      this.el.style.left = `${left}px`;
    } catch {
      // Ignore layout errors in headless jsdom
    }
  }
}

export type AskAIPreset = "polish" | "condense" | "rewrite";

export class BubbleMenuController {
  constructor(
    private readonly el: HTMLElement,
    private readonly getEditor: () => Editor | null,
    private readonly onAskAI: (preset: AskAIPreset, selectedText: string) => void
  ) {}

  hide(): void {
    this.el.classList.add("hidden");
  }

  updateFromEditor(): void {
    const editor = this.getEditor();
    if (!editor || !editor.isEditable) {
      this.hide();
      return;
    }
    const { from, to, empty } = editor.state.selection;
    if (empty || to <= from) {
      this.hide();
      return;
    }
    const selectedText = editor.state.doc.textBetween(from, to, "\n").trim();
    if (!selectedText) {
      this.hide();
      return;
    }

    this.render(editor, selectedText);
    this.position(editor, from, to);
  }

  private render(editor: Editor, selectedText: string): void {
    this.el.innerHTML = "";

    const fmtGroup = document.createElement("div");
    fmtGroup.className = "bubble-group";

    const formats: Array<{
      label: string;
      title: string;
      active: boolean;
      run: () => void;
    }> = [
      {
        label: "B",
        title: "加粗",
        active: editor.isActive("bold"),
        run: () => editor.chain().focus().toggleBold().run(),
      },
      {
        label: "I",
        title: "斜体",
        active: editor.isActive("italic"),
        run: () => editor.chain().focus().toggleItalic().run(),
      },
      {
        label: "S",
        title: "删除线",
        active: editor.isActive("strike"),
        run: () => editor.chain().focus().toggleStrike().run(),
      },
      {
        label: "</>",
        title: "行内代码",
        active: editor.isActive("code"),
        run: () => editor.chain().focus().toggleCode().run(),
      },
    ];

    for (const f of formats) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `bubble-btn ${f.active ? "is-active" : ""}`;
      btn.textContent = f.label;
      btn.title = f.title;
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => {
        f.run();
        this.updateFromEditor();
      });
      fmtGroup.appendChild(btn);
    }

    const divider = document.createElement("span");
    divider.className = "bubble-divider";

    const aiGroup = document.createElement("div");
    aiGroup.className = "bubble-group bubble-ai-group";

    const aiActions: Array<{ preset: AskAIPreset; label: string }> = [
      { preset: "polish", label: "润色" },
      { preset: "condense", label: "精简" },
      { preset: "rewrite", label: "改写" },
    ];

    for (const a of aiActions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bubble-ai-btn";
      btn.textContent = a.label;
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => {
        this.hide();
        this.onAskAI(a.preset, selectedText);
      });
      aiGroup.appendChild(btn);
    }

    this.el.appendChild(aiGroup);
    this.el.appendChild(divider);
    this.el.appendChild(fmtGroup);
    this.el.classList.remove("hidden");
  }

  private position(editor: Editor, from: number, to: number): void {
    try {
      const start = editor.view.coordsAtPos(from);
      const end = editor.view.coordsAtPos(to);
      const midX = (start.left + end.left) / 2;
      const top = Math.max(10, Math.min(start.top, end.top) - 44);
      const width = this.el.offsetWidth || 280;
      const left = Math.max(
        10,
        Math.min(window.innerWidth - width - 10, midX - width / 2)
      );
      this.el.style.top = `${top}px`;
      this.el.style.left = `${left}px`;
    } catch {
      // Ignore layout errors in headless jsdom
    }
  }
}
