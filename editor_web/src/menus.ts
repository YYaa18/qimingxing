import type { Editor } from "@tiptap/core";

export type MediaInsertKind = "image" | "audio" | "video";
export type EmbedInsertKind = "sheet" | "metric";

export interface SlashItem {
  id: string;
  group: "media" | "structure";
  label: string;
  cmd: string;
  shortcut?: string;
  desc: string;
  icon: string;
  keywords: string;
  diagram: string;
  run: (editor: Editor) => void;
}

export const SLASH_ITEMS: SlashItem[] = [
  {
    id: "table",
    group: "structure",
    label: "对比表格",
    cmd: "/table",
    shortcut: "⌘⌥T",
    desc: "插入本地结构化 Markdown 表格，支持键盘 Tab 快速录入。",
    icon: "⊞",
    keywords: "table grid 表格 对比",
    diagram: `<div class="slash-diag-table"><div class="slash-diag-row slash-diag-head"><span></span><span></span><span></span></div><div class="slash-diag-row"><span></span><span></span><span></span></div><div class="slash-diag-row"><span></span><span></span><span></span></div></div>`,
    run: (e) =>
      e
        .chain()
        .focus()
        .insertTable({ rows: 3, cols: 3, withHeaderRow: true })
        .run(),
  },
  {
    id: "callout",
    group: "structure",
    label: "提示框 Callout",
    cmd: "/callout",
    desc: "插入柔和底纹的要点备注块，适用于结论摘要与避坑提示。",
    icon: "注",
    keywords: "callout note tip 提示 标注 要点",
    diagram: `<div class="slash-diag-callout"><span class="slash-diag-dot"></span><div class="slash-diag-lines"><span style="width:90%"></span><span style="width:65%"></span></div></div>`,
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
    id: "task",
    group: "structure",
    label: "待办清单",
    cmd: "/task",
    desc: "插入可勾选的任务列表，支持嵌套子步骤与自动同步状态。",
    icon: "☑",
    keywords: "todo task checkbox 待办 清单",
    diagram: `<div class="slash-diag-tasks"><div><i class="is-done"></i><span style="width:74%"></span></div><div><i></i><span style="width:88%"></span></div><div><i></i><span style="width:56%"></span></div></div>`,
    run: (e) => e.chain().focus().toggleTaskList().run(),
  },
  {
    id: "h1",
    group: "structure",
    label: "一级标题",
    cmd: "/h1",
    shortcut: "#",
    desc: "22pt 大章节标题，自带顶部呼吸留白，建立印刷级文章节奏。",
    icon: "H1",
    keywords: "h1 heading title 标题",
    diagram: `<div class="slash-diag-heading"><span class="is-h1"></span><span class="is-body" style="width:92%"></span><span class="is-body" style="width:68%"></span></div>`,
    run: (e) => e.chain().focus().toggleHeading({ level: 1 }).run(),
  },
  {
    id: "h2",
    group: "structure",
    label: "二级标题",
    cmd: "/h2",
    shortcut: "##",
    desc: "18.5pt 中章节标题，配合微弱下分割线清晰划分文档小节。",
    icon: "H2",
    keywords: "h2 heading subtitle 标题",
    diagram: `<div class="slash-diag-heading"><span class="is-h2"></span><span class="is-body" style="width:86%"></span><span class="is-body" style="width:72%"></span></div>`,
    run: (e) => e.chain().focus().toggleHeading({ level: 2 }).run(),
  },
  {
    id: "h3",
    group: "structure",
    label: "三级标题",
    cmd: "/h3",
    shortcut: "###",
    desc: "16.5pt 紧凑子标题，适合细粒度条目与技术要点分组。",
    icon: "H3",
    keywords: "h3 heading 标题",
    diagram: `<div class="slash-diag-heading"><span class="is-h3"></span><span class="is-body" style="width:82%"></span></div>`,
    run: (e) => e.chain().focus().toggleHeading({ level: 3 }).run(),
  },
  {
    id: "bullet",
    group: "structure",
    label: "无序列表",
    cmd: "/ul",
    shortcut: "-",
    desc: "标准项目符号列表，适合平行要点与多维度枚举。",
    icon: "•",
    keywords: "ul bullet list 列表",
    diagram: `<div class="slash-diag-tasks"><div><i class="is-dot"></i><span style="width:82%"></span></div><div><i class="is-dot"></i><span style="width:68%"></span></div><div><i class="is-dot"></i><span style="width:76%"></span></div></div>`,
    run: (e) => e.chain().focus().toggleBulletList().run(),
  },
  {
    id: "ordered",
    group: "structure",
    label: "有序列表",
    cmd: "/ol",
    shortcut: "1.",
    desc: "自动编号的步骤列表，适合操作流程与里程碑拆解。",
    icon: "1.",
    keywords: "ol ordered number list 编号",
    diagram: `<div class="slash-diag-tasks"><div><b>1</b><span style="width:80%"></span></div><div><b>2</b><span style="width:70%"></span></div><div><b>3</b><span style="width:60%"></span></div></div>`,
    run: (e) => e.chain().focus().toggleOrderedList().run(),
  },
  {
    id: "quote",
    group: "structure",
    label: "引用块",
    cmd: "/quote",
    shortcut: ">",
    desc: "左侧细竖线引文样式，摘录原文、会议原话或参考文献。",
    icon: "❝",
    keywords: "quote blockquote 引用",
    diagram: `<div class="slash-diag-quote"><span style="width:90%"></span><span style="width:70%"></span></div>`,
    run: (e) => e.chain().focus().toggleBlockquote().run(),
  },
  {
    id: "code",
    group: "structure",
    label: "代码块",
    cmd: "/code",
    shortcut: "```",
    desc: "SF Mono 等宽语法高亮代码块，自动保留缩进与语言标识。",
    icon: "</>",
    keywords: "code block pre 代码",
    diagram: `<div class="slash-diag-code"><span style="width:55%"></span><span style="width:84%"></span><span style="width:64%"></span></div>`,
    run: (e) => e.chain().focus().toggleCodeBlock().run(),
  },
  {
    id: "hr",
    group: "structure",
    label: "分割线",
    cmd: "/hr",
    shortcut: "---",
    desc: "极淡暖纸微细分隔线，安静切分上下段落语境。",
    icon: "—",
    keywords: "hr divider line 分割",
    diagram: `<div class="slash-diag-hr"><span style="width:72%"></span><hr/><span style="width:86%"></span></div>`,
    run: (e) => e.chain().focus().setHorizontalRule().run(),
  },
];

export class SlashMenuController {
  private open = false;
  private slashStartPos = -1;
  private activeIdx = 0;
  private currentQuery = "";
  private readonly items: SlashItem[];
  private filtered: SlashItem[];

  constructor(
    private readonly el: HTMLElement,
    private readonly getEditor: () => Editor | null,
    onOpenInlineAI?: () => void,
    onOpenMediaInsert?: (kind: MediaInsertKind) => void,
    onOpenEmbedInsert?: (kind: EmbedInsertKind) => void
  ) {
    const embedItems: SlashItem[] = onOpenEmbedInsert
      ? [
          {
            id: "sheet-embed",
            group: "media",
            label: "实时智能表格",
            cmd: "/sheet",
            desc: "嵌入工作区智能表或自由电子表格视图，支持原地编辑并双向同步。",
            icon: "⊞",
            keywords: "sheet table embed workbook 智能表 表格 嵌入 实时",
            diagram: `<div class="slash-diag-table"><div class="slash-diag-row slash-diag-head"><span></span><span></span><span></span></div><div class="slash-diag-row"><span></span><span></span><span></span></div><div class="slash-diag-row"><span></span><span></span><span></span></div></div>`,
            run: () => onOpenEmbedInsert("sheet"),
          },
          {
            id: "metric-pill",
            group: "media",
            label: "行内动态指标",
            cmd: "/metric",
            desc: "引用表格统计值（计数/求和/均值）或单元格数值，随源表实时更新。",
            icon: "∑",
            keywords: "metric stat sum count cell 指标 统计 引用 芯片",
            diagram: `<div class="slash-diag-callout"><span class="slash-diag-dot"></span><div class="slash-diag-lines"><span style="width:62%"></span><span style="width:44%"></span></div></div>`,
            run: () => onOpenEmbedInsert("metric"),
          },
        ]
      : [];

    const mediaItems: SlashItem[] = onOpenMediaInsert
      ? [
          {
            id: "image",
            group: "media",
            label: "图片",
            cmd: "/image",
            shortcut: "⌘⇧I",
            desc: "插入与正文同宽的图注容器，支持直接 ⌘V 粘贴截图与拖拽。",
            icon: `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="2.5" width="12" height="11" rx="1.5"></rect><circle cx="5.5" cy="6" r="1"></circle><path d="M2.5 11.5l3-3 2.5 2 2.5-2.5 3 3.5"></path></svg>`,
            keywords: "image img pic photo picture 图片 插图 截图",
            diagram: `<div class="slash-diag-img"><div class="slash-diag-img-box"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M4 17l4.5-4.5 3.5 3 3.5-3.5 4.5 5"/></svg></div><div class="slash-diag-img-cap"><span></span><i></i></div></div>`,
            run: () => onOpenMediaInsert("image"),
          },
          {
            id: "video",
            group: "media",
            label: "视频链接",
            cmd: "/video",
            shortcut: "⌘⇧V",
            desc: "插入本地视频播放器或 Bilibili / YouTube 链接卡片。",
            icon: `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="10" rx="1.5"></rect><path d="M6.5 5.8l4 2.2-4 2.2V5.8z"></path></svg>`,
            keywords: "video mp4 mov bilibili youtube embed link 视频 链接",
            diagram: `<div class="slash-diag-video"><div class="slash-diag-thumb"><span>▶</span></div><div class="slash-diag-lines"><i class="is-pill"></i><span style="width:94%"></span><span style="width:70%"></span></div></div>`,
            run: () => onOpenMediaInsert("video"),
          },
          {
            id: "audio",
            group: "media",
            label: "音频与录音",
            cmd: "/audio",
            shortcut: "⌘⇧A",
            desc: "嵌入本地录音或音频外链播放器，支持原生拖动进度条。",
            icon: `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.5a2 2 0 0 1 2 2v3.5a2 2 0 1 1-4 0V4.5a2 2 0 0 1 2-2z"></path><path d="M4.5 8a3.5 3.5 0 0 0 7 0M8 11.5v2.5M6 14h4"></path></svg>`,
            keywords: "audio voice mp3 m4a wav 音频 录音 语音",
            diagram: `<div class="slash-diag-audio"><div class="slash-diag-play">▶</div><div class="slash-diag-bars"><i class="on" style="height:10px"></i><i class="on" style="height:18px"></i><i class="on" style="height:13px"></i><i class="on" style="height:16px"></i><i style="height:9px"></i><i style="height:15px"></i><i style="height:11px"></i><i style="height:17px"></i><i style="height:10px"></i></div></div>`,
            run: () => onOpenMediaInsert("audio"),
          },
        ]
      : [];

    const aiItem: SlashItem[] = onOpenInlineAI
      ? [
          {
            id: "ai",
            group: "structure",
            label: "行内 AI 协作",
            cmd: "/ai",
            shortcut: "⌘J",
            desc: "在光标处唤起完整记忆与工具协同起草，内容原地落入正文。",
            icon: `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4.5h10M3 8h7M3 11.5h5M11.5 9.5l2 2-2 2"></path></svg>`,
            keywords: "ai 协作 ask assist write 续写 润色 改写",
            diagram: `<div class="slash-diag-ai"><div class="slash-diag-ai-draft"><span style="width:95%"></span><span style="width:74%"></span></div><div class="slash-diag-ai-bar"><i class="is-primary"></i><i class="is-sub"></i></div></div>`,
            run: () => onOpenInlineAI(),
          },
        ]
      : [];

    this.items = [...embedItems, ...mediaItems, ...aiItem, ...SLASH_ITEMS];
    this.filtered = this.items;
  }

  isOpen(): boolean {
    return this.open;
  }

  hide(): void {
    this.open = false;
    this.slashStartPos = -1;
    this.currentQuery = "";
    this.el.classList.add("hidden");
  }

  openManual(): void {
    const editor = this.getEditor();
    if (!editor || !editor.isEditable) return;
    this.currentQuery = "";
    this.slashStartPos = -1;
    this.filtered = this.items;
    this.activeIdx = 0;
    this.open = true;
    this.render();
    this.position(editor);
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
    // Support half/full-width `/` and `／` after start-of-line, whitespace, or CJK/punctuation
    // (avoiding URLs like https:// and ASCII file paths like docs/foo), plus macOS Chinese IME
    // `、` key at start-of-line or after whitespace.
    const match =
      textBefore.match(/(?:^|[^A-Za-z0-9_.:\/\\])([/／])([^\s/／]{0,20})$/) ||
      textBefore.match(/(?:^|\s)(、)([^\s、/／]{0,20})$/);
    if (!match) {
      this.hide();
      return;
    }
    const query = (match[2] || "").toLowerCase();
    this.currentQuery = query;
    const slashOffsetInParent = $from.parentOffset - query.length - 1;
    this.slashStartPos = $from.start() + slashOffsetInParent;

    this.filtered = this.items.filter(
      (item) =>
        !query ||
        item.label.toLowerCase().includes(query) ||
        item.cmd.toLowerCase().includes(query) ||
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
      this.render(true);
      return true;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      this.activeIdx =
        (this.activeIdx - 1 + this.filtered.length) % this.filtered.length;
      this.render(true);
      return true;
    }
    if (event.key === "Enter" && !event.isComposing) {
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

  private render(scrollActiveIntoView = false): void {
    const prevList = this.el.querySelector(".slash-list-col") as HTMLElement | null;
    const prevScrollTop = prevList ? prevList.scrollTop : 0;
    this.el.innerHTML = "";

    // Top filter indicator strip (Stitch Screen 11 Plan B)
    const topBar = document.createElement("div");
    topBar.className = "slash-topbar";
    const slashMark = document.createElement("span");
    slashMark.className = "slash-topbar-mark";
    slashMark.textContent = "/";
    const querySpan = document.createElement("span");
    querySpan.className = `slash-topbar-query ${
      this.currentQuery ? "has-query" : ""
    }`;
    querySpan.textContent =
      this.currentQuery || "输入指令筛选，右侧实时预览插入形态…";
    const escHint = document.createElement("span");
    escHint.className = "slash-topbar-esc";
    escHint.textContent = "Esc";
    topBar.appendChild(slashMark);
    topBar.appendChild(querySpan);
    topBar.appendChild(escHint);
    this.el.appendChild(topBar);

    // Dual-pane body: Left 250px list + Right live miniature preview
    const body = document.createElement("div");
    body.className = "slash-dual-body";

    const listCol = document.createElement("div");
    listCol.className = "slash-list-col";

    let lastGroup: string | null = null;
    this.filtered.forEach((item, idx) => {
      if (item.group !== lastGroup) {
        const groupEl = document.createElement("div");
        groupEl.className = `slash-header ${lastGroup ? "has-divider" : ""}`;
        groupEl.textContent =
          item.group === "media" ? "多模态内容块" : "AI 协同与结构";
        listCol.appendChild(groupEl);
        lastGroup = item.group;
      }

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `slash-item ${idx === this.activeIdx ? "is-active" : ""}`;
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("mouseenter", () => {
        if (this.activeIdx !== idx) {
          this.activeIdx = idx;
          this.render(false);
        }
      });
      btn.addEventListener("click", () => this.select(item));

      const left = document.createElement("span");
      left.className = "slash-item-left";
      const icon = document.createElement("span");
      icon.className = "slash-icon";
      if (item.icon.startsWith("<svg")) {
        icon.innerHTML = item.icon;
      } else {
        icon.textContent = item.icon;
      }
      const title = document.createElement("span");
      title.className = "slash-title";
      title.textContent = item.label;
      left.appendChild(icon);
      left.appendChild(title);

      const cmd = document.createElement("span");
      cmd.className = "slash-cmd";
      cmd.textContent = item.cmd;

      btn.appendChild(left);
      btn.appendChild(cmd);
      listCol.appendChild(btn);
    });

    // Right column: Live Miniature Preview Pane
    const active = this.filtered[this.activeIdx] || this.filtered[0];
    const previewCol = document.createElement("div");
    previewCol.className = "slash-preview-col";

    if (active) {
      const top = document.createElement("div");
      top.className = "slash-preview-top";

      const pHead = document.createElement("div");
      pHead.className = "slash-preview-head";
      const pTitle = document.createElement("span");
      pTitle.className = "slash-preview-title";
      pTitle.textContent = `${active.label}预览`;
      pHead.appendChild(pTitle);
      if (active.shortcut) {
        const pKey = document.createElement("span");
        pKey.className = "slash-preview-shortcut";
        pKey.textContent = active.shortcut;
        pHead.appendChild(pKey);
      }

      const diagramWrap = document.createElement("div");
      diagramWrap.className = "slash-preview-diagram";
      diagramWrap.innerHTML = active.diagram;

      const desc = document.createElement("p");
      desc.className = "slash-preview-desc";
      desc.textContent = active.desc;

      top.appendChild(pHead);
      top.appendChild(diagramWrap);
      top.appendChild(desc);

      const foot = document.createElement("div");
      foot.className = "slash-preview-foot";
      const hint = document.createElement("span");
      hint.textContent =
        active.group === "media" ? "方向键切换预览 · Esc 关闭" : "方向键切换预览";
      const enter = document.createElement("span");
      enter.className = "slash-preview-enter";
      enter.textContent = "↵ 插入";
      foot.appendChild(hint);
      foot.appendChild(enter);

      previewCol.appendChild(top);
      previewCol.appendChild(foot);
    }

    body.appendChild(listCol);
    body.appendChild(previewCol);
    this.el.appendChild(body);
    this.el.classList.remove("hidden");
    listCol.scrollTop = prevScrollTop;
    if (scrollActiveIntoView) {
      const activeBtn = listCol.querySelector(".slash-item.is-active") as HTMLElement | null;
      activeBtn?.scrollIntoView({ block: "nearest" });
    }
  }

  private position(editor: Editor): void {
    try {
      const coords = editor.view.coordsAtPos(editor.state.selection.from);
      const menuWidth =
        window.innerWidth >= 560 ? 520 : Math.min(300, window.innerWidth - 24);
      const menuHeight = this.el.offsetHeight || 342;
      const spaceBelow = window.innerHeight - coords.bottom - 16;
      const top =
        spaceBelow >= menuHeight || coords.top < menuHeight + 16
          ? Math.min(window.innerHeight - menuHeight - 12, coords.bottom + 8)
          : coords.top - menuHeight - 8;
      const left = Math.min(
        window.innerWidth - menuWidth - 12,
        Math.max(12, coords.left)
      );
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
