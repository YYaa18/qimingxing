import { describe, expect, it } from "vitest";
import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import TaskList from "@tiptap/extension-task-list";
import TaskItem from "@tiptap/extension-task-item";
import Table from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableCell from "@tiptap/extension-table-cell";
import TableHeader from "@tiptap/extension-table-header";
import Link from "@tiptap/extension-link";

import { Callout, DocImage, MediaEmbed, WikiLink } from "../src/extensions";
import { docToMarkdown, markdownToHtml } from "../src/markdownCodec";
import { computeBodyRevision, countDocumentStats, deriveDocumentTitle } from "../src/revision";
import { InlineAIController, type InlineAIRequestPayload } from "../src/inlineAI";
import { SlashMenuController } from "../src/menus";
import {
  acceptAllHunksInEditor,
  acceptHunkInEditor,
  createInlineDiffExtension,
  getStagedProposal,
  rejectHunkInEditor,
  setStagedProposal,
  validateAndLocateProposal,
} from "../src/diffEngine";

function createTestEditor(markdown: string): Editor {
  const el = document.createElement("div");
  document.body.appendChild(el);
  return new Editor({
    element: el,
    extensions: [
      StarterKit,
      TaskList,
      TaskItem.configure({ nested: true }),
      Table,
      TableRow,
      TableHeader,
      TableCell,
      Link,
      WikiLink,
      DocImage.configure({ getAssetBaseUrl: () => "http://127.0.0.1:18790/api/wiki/asset" }),
      MediaEmbed.configure({ getAssetBaseUrl: () => "http://127.0.0.1:18790/api/wiki/asset" }),
      Callout,
      createInlineDiffExtension({
        onAcceptHunk: () => {},
        onRejectHunk: () => {},
        onStateChange: () => {},
      }),
    ],
    content: markdownToHtml(markdown),
  });
}

describe("computeBodyRevision parity", () => {
  it("matches SHA-256 over LF-normalized UTF-8 including CJK", async () => {
    const sample = "# 启明星活文档\n\n中文与 Emoji ✨ 测试。\n";
    const digest = await globalThis.crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(sample)
    );
    const expected = Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("")
      .slice(0, 12);
    expect(computeBodyRevision(sample)).toBe(expected);
    expect(computeBodyRevision(sample.replace(/\n/g, "\r\n"))).toBe(expected);
  });
});

describe("Markdown <-> TipTap round-trip", () => {
  it("preserves wikilinks, task lists, callouts, tables, and literal wikilinks in code", () => {
    const source = [
      "# 架构总览",
      "",
      "参考 [[topics/host-bridge.md]] 与 [[topics/surface.md|协同协议]]。",
      "",
      "> [!NOTE]",
      "> 这里是核心提示内容。",
      "",
      "- [x] 完成 Host Bridge",
      "- [ ] 落地 Live Document",
      "",
      "| 模块 | 状态 |",
      "| --- | --- |",
      "| Brain | 已完成 |",
      "",
      "```ts",
      "const literal = '[[not-a-wikilink]]';",
      "```",
    ].join("\n");

    const editor = createTestEditor(source);
    const out = docToMarkdown(editor.getJSON());

    expect(out).toContain("# 架构总览");
    expect(out).toContain("[[topics/host-bridge.md]]");
    expect(out).toContain("[[topics/surface.md|协同协议]]");
    expect(out).toContain("> [!NOTE]\n> 这里是核心提示内容。");
    expect(out).toContain("- [x] 完成 Host Bridge");
    expect(out).toContain("- [ ] 落地 Live Document");
    expect(out).toContain("| 模块 | 状态 |");
    expect(out).toContain("const literal = '[[not-a-wikilink]]';");
    editor.destroy();
  });
});

describe("Inline Diff validation & ProseMirror transactions", () => {
  it("rejects not_open, conflict, anchor_not_found, and anchor_ambiguous cleanly", () => {
    const md = "# 标题\n\n重复句子。重复句子。\n\n唯一段落。\n";
    const editor = createTestEditor(md);
    const rev = computeBodyRevision(docToMarkdown(editor.getJSON()));

    const notOpen = validateAndLocateProposal(
      editor.state.doc,
      "topics/a.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r1",
        proposal_id: "p1",
        doc_path: "topics/other.md",
        base_revision: rev,
        summary: "x",
        hunks: [{ hunk_id: "h1", mode: "append", new_text: "hi" }],
      }
    );
    expect(notOpen.ok).toBe(false);
    expect(notOpen.errorCode).toBe("not_open");

    const conflict = validateAndLocateProposal(
      editor.state.doc,
      "topics/a.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r2",
        proposal_id: "p2",
        doc_path: "topics/a.md",
        base_revision: "deadbeef0000",
        summary: "x",
        hunks: [{ hunk_id: "h1", mode: "append", new_text: "hi" }],
      }
    );
    expect(conflict.ok).toBe(false);
    expect(conflict.errorCode).toBe("conflict");
    expect(conflict.data.current_revision).toBe(rev);

    const missing = validateAndLocateProposal(
      editor.state.doc,
      "topics/a.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r3",
        proposal_id: "p3",
        doc_path: "topics/a.md",
        base_revision: rev,
        summary: "x",
        hunks: [
          {
            hunk_id: "h1",
            mode: "replace",
            old_text: "不存在的文本",
            new_text: "新文本",
          },
        ],
      }
    );
    expect(missing.ok).toBe(false);
    expect(missing.errorCode).toBe("anchor_not_found");

    const ambiguous = validateAndLocateProposal(
      editor.state.doc,
      "topics/a.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r4",
        proposal_id: "p4",
        doc_path: "topics/a.md",
        base_revision: rev,
        summary: "x",
        hunks: [
          {
            hunk_id: "h1",
            mode: "replace",
            old_text: "重复句子。",
            new_text: "唯一改写。",
          },
        ],
      }
    );
    expect(ambiguous.ok).toBe(false);
    expect(ambiguous.errorCode).toBe("anchor_ambiguous");
    editor.destroy();
  });

  it("stages, accepts with Cmd+Z undo support, rejects, and batch-accepts hunks", () => {
    const md = "# 方案\n\n第一段旧内容。\n\n第二段保持原样。\n";
    const editor = createTestEditor(md);
    const rev = computeBodyRevision(docToMarkdown(editor.getJSON()));

    const res = validateAndLocateProposal(
      editor.state.doc,
      "topics/plan.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r5",
        proposal_id: "p5",
        doc_path: "topics/plan.md",
        base_revision: rev,
        summary: "升级第一段并追加结论",
        hunks: [
          {
            hunk_id: "h1",
            mode: "replace",
            old_text: "第一段旧内容。",
            new_text: "第一段**新内容**。",
          },
          {
            hunk_id: "h2",
            mode: "append",
            new_text: "## 结论\n\n全部跑通。",
          },
        ],
      }
    );

    expect(res.ok).toBe(true);
    expect(res.staged?.hunks).toHaveLength(2);
    setStagedProposal(editor, res.staged!);
    expect(getStagedProposal(editor)?.hunks).toHaveLength(2);

    // Reject h2, accept h1
    expect(rejectHunkInEditor(editor, "h2")).toBe(true);
    expect(getStagedProposal(editor)?.hunks).toHaveLength(1);
    expect(acceptHunkInEditor(editor, "h1")).toBe(true);
    expect(getStagedProposal(editor)).toBeNull();

    const afterAccept = docToMarkdown(editor.getJSON());
    expect(afterAccept).toContain("第一段**新内容**。");
    expect(afterAccept).not.toContain("## 结论");

    // Native ProseMirror undo restores the pre-accept text
    editor.commands.undo();
    expect(docToMarkdown(editor.getJSON())).toContain("第一段旧内容。");

    // Batch accept all hunks
    const revAgain = computeBodyRevision(docToMarkdown(editor.getJSON()));
    const res2 = validateAndLocateProposal(
      editor.state.doc,
      "topics/plan.md",
      revAgain,
      { from: 0, to: 0 },
      {
        request_id: "r6",
        proposal_id: "p6",
        doc_path: "topics/plan.md",
        base_revision: revAgain,
        summary: "全部接受测试",
        hunks: [
          {
            hunk_id: "h1",
            mode: "replace",
            old_text: "第一段旧内容。",
            new_text: "已批量替换。",
          },
          {
            hunk_id: "h2",
            mode: "append",
            new_text: "## 总结\n\n批量追加成功。",
          },
        ],
      }
    );
    expect(res2.ok).toBe(true);
    setStagedProposal(editor, res2.staged!);
    expect(acceptAllHunksInEditor(editor)).toBe(true);
    const finalMd = docToMarkdown(editor.getJSON());
    expect(finalMd).toContain("已批量替换。");
    expect(finalMd).toContain("## 总结");
    expect(finalMd).toContain("批量追加成功。");
    editor.destroy();
  });

  it("matches Markdown-formatted multi-line old_text copied from wiki_read", () => {
    const md = "# 这是一个测试的新建文档\n\n测试文本\n";
    const editor = createTestEditor(md);
    const rev = computeBodyRevision(docToMarkdown(editor.getJSON()));

    const res = validateAndLocateProposal(
      editor.state.doc,
      "topics/test.md",
      rev,
      { from: 0, to: 0 },
      {
        request_id: "r_md",
        proposal_id: "p_md",
        doc_path: "topics/test.md",
        base_revision: rev,
        summary: "用草稿骨架替换测试段落",
        hunks: [
          {
            hunk_id: "h1",
            mode: "replace",
            old_text: "# 这是一个测试的新建文档\n\n测试文本",
            new_text: "# 这是一个测试的新建文档\n\n## 1. 文档概述\n\n已成功替换。",
          },
        ],
      }
    );

    expect(res.ok).toBe(true);
    expect(res.staged?.hunks).toHaveLength(1);
    setStagedProposal(editor, res.staged!);
    expect(acceptHunkInEditor(editor, "h1")).toBe(true);

    const out = docToMarkdown(editor.getJSON());
    expect(out).toContain("# 这是一个测试的新建文档");
    expect(out).toContain("## 1. 文档概述");
    expect(out).toContain("已成功替换。");
    expect(out).not.toContain("测试文本");
    editor.destroy();
  });
});

describe("InlineAIController in-document popover", () => {
  it("streams draft, inserts into cursor or replaces selection, and supports undo", () => {
    const editor = createTestEditor("# 路线图\n\n第一段旧表述。\n");
    const shell = document.createElement("div");
    const popover = document.createElement("div");
    popover.className = "hidden";
    shell.appendChild(popover);

    const requests: InlineAIRequestPayload[] = [];
    let appliedCount = 0;

    const controller = new InlineAIController(
      popover,
      shell,
      () => editor,
      (payload) => requests.push(payload),
      () => {},
      () => {
        appliedCount += 1;
      }
    );
    controller.setLinkedCounts(4, 3);

    // Select "第一段旧表述。" inside the second paragraph
    const fullText = editor.state.doc.textBetween(0, editor.state.doc.content.size, "\n");
    const targetStart = fullText.indexOf("第一段旧表述。");
    expect(targetStart).toBeGreaterThan(0);
    // Find exact ProseMirror range for the second paragraph text
    let selFrom = 0;
    let selTo = 0;
    editor.state.doc.descendants((node, pos) => {
      if (node.isText && node.text?.includes("第一段旧表述。")) {
        selFrom = pos;
        selTo = pos + node.text.length;
        return false;
      }
      return true;
    });
    editor.commands.setTextSelection({ from: selFrom, to: selTo });

    controller.open({ preset: "polish", autoRun: true });
    expect(controller.isOpen()).toBe(true);
    expect(popover.textContent).toContain("已关联 4 个主题与 3 个来源");
    expect(requests).toHaveLength(1);
    expect(requests[0].selected_text).toBe("第一段旧表述。");

    const reqId = requests[0].request_id;
    controller.handleChunk(reqId, "第一段");
    controller.handleChunk(reqId, "**精炼新表述**。");
    controller.handleDone(reqId, "第一段**精炼新表述**。");

    const applyBtn = popover.querySelector(".inline-ai-btn-primary") as HTMLButtonElement;
    expect(applyBtn).not.toBeNull();
    expect(applyBtn.textContent).toContain("替换选区");
    applyBtn.click();

    expect(appliedCount).toBe(1);
    expect(controller.isOpen()).toBe(false);
    expect(docToMarkdown(editor.getJSON())).toContain("第一段**精炼新表述**。");
    expect(docToMarkdown(editor.getJSON())).not.toContain("第一段旧表述。");

    editor.commands.undo();
    expect(docToMarkdown(editor.getJSON())).toContain("第一段旧表述。");
    editor.destroy();
  });

  it("replaces untitled shell when AI generates a headed story", () => {
    const editor = createTestEditor("# 未命名文档\n\n");
    const shell = document.createElement("div");
    const popover = document.createElement("div");
    popover.className = "hidden";
    shell.appendChild(popover);

    const requests: InlineAIRequestPayload[] = [];
    const controller = new InlineAIController(
      popover,
      shell,
      () => editor,
      (payload) => requests.push(payload),
      () => {},
      () => {}
    );

    controller.open({ preset: "custom", autoRun: false });
    const input = popover.querySelector(".inline-ai-input") as HTMLInputElement;
    input.value = "写一个雨夜灯塔的故事";
    const sendBtn = popover.querySelector(".inline-ai-send") as HTMLButtonElement;
    sendBtn.click();

    const reqId = requests[0].request_id;
    controller.handleDone(reqId, "# 雨夜的灯塔\n\n海风吹过礁石。");
    const applyBtn = popover.querySelector(".inline-ai-btn-primary") as HTMLButtonElement;
    applyBtn.click();

    const md = docToMarkdown(editor.getJSON());
    expect(md).toContain("# 雨夜的灯塔");
    expect(md).not.toContain("未命名文档");
    expect(deriveDocumentTitle(md, "doc-20261207-120000")).toBe("雨夜的灯塔");
    editor.destroy();
  });
});

describe("Live title derivation and stats", () => {
  it("derives title from heading or first prose line when untitled H1 is deleted", () => {
    expect(deriveDocumentTitle("", "doc-20261207-120000")).toBe("未命名文档");
    expect(deriveDocumentTitle("# 未命名文档\n\n## 雨夜的灯塔\n\n故事正文", "doc-20261207-120000")).toBe("雨夜的灯塔");
    expect(deriveDocumentTitle("从前有一座靠海的古老小镇。", "doc-20261207-120000")).toBe("从前有一座靠海的古老小镇。");
    expect(countDocumentStats("你好世界 hello world")).toEqual({ words: 6, minutes: 1 });
  });
});

describe("Multimedia Markdown round-trip (images, audio, video, links)", () => {
  it("preserves local images, audio players, local videos, and external video links", () => {
    const md = [
      "# 多媒体文档",
      "",
      "![系统架构图](assets/20261202-arch.png)",
      "",
      "![audio:产品复盘录音](assets/20261202-review.m4a)",
      "",
      "![video:本地演示](assets/20261202-demo.mp4)",
      "",
      "![video:B站参考视频](https://www.bilibili.com/video/BV1xx411c7mD)",
      "",
    ].join("\n");

    const editor = createTestEditor(md);
    const out = docToMarkdown(editor.getJSON());
    expect(out).toContain("![系统架构图](assets/20261202-arch.png)");
    expect(out).toContain("![audio:产品复盘录音](assets/20261202-review.m4a)");
    expect(out).toContain("![video:本地演示](assets/20261202-demo.mp4)");
    expect(out).toContain("![video:B站参考视频](https://www.bilibili.com/video/BV1xx411c7mD)");
    editor.destroy();
  });
});

describe("SlashMenuController Plan B dual-pane trigger", () => {
  it("opens on /, full-width ／, CJK-adjacent /, and Chinese IME 、 while ignoring URLs", () => {
    const editor = createTestEditor("");
    const menuEl = document.createElement("div");
    menuEl.className = "slash-menu hidden";
    document.body.appendChild(menuEl);

    let aiOpened = 0;
    const menu = new SlashMenuController(
      menuEl,
      () => editor,
      () => {
        aiOpened += 1;
      },
      () => {}
    );

    // 1. Empty line `/`
    editor.commands.setContent("<p>/</p>");
    editor.commands.setTextSelection(editor.state.doc.content.size - 1);
    menu.updateFromEditor();
    expect(menu.isOpen()).toBe(true);
    expect(menuEl.classList.contains("hidden")).toBe(false);
    expect(menuEl.querySelector(".slash-preview-col")).not.toBeNull();

    // 2. Right after Chinese punctuation without space (`中文。/`)
    editor.commands.setContent("<p>历史记录淹没。/</p>");
    editor.commands.setTextSelection(editor.state.doc.content.size - 1);
    menu.updateFromEditor();
    expect(menu.isOpen()).toBe(true);

    // 3. macOS Chinese IME `/` key outputting `、` on empty line
    editor.commands.setContent("<p>、</p>");
    editor.commands.setTextSelection(editor.state.doc.content.size - 1);
    menu.updateFromEditor();
    expect(menu.isOpen()).toBe(true);

    // 4. Full-width `／ai` filters cleanly and Enter triggers AI
    editor.commands.setContent("<p>／ai</p>");
    editor.commands.setTextSelection(editor.state.doc.content.size - 1);
    menu.updateFromEditor();
    expect(menu.isOpen()).toBe(true);
    menu.handleKeyDown(new KeyboardEvent("keydown", { key: "Enter" }));
    expect(aiOpened).toBe(1);
    expect(menu.isOpen()).toBe(false);

    // 5. URL `https://` must NOT trigger slash menu
    editor.commands.setContent("<p>https://example.com/</p>");
    editor.commands.setTextSelection(editor.state.doc.content.size - 1);
    menu.updateFromEditor();
    expect(menu.isOpen()).toBe(false);

    editor.destroy();
    menuEl.remove();
  });
});
