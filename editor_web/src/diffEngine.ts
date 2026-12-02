import { Extension, type Editor } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";
import type { Node as PMNode } from "@tiptap/pm/model";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import { markdownToHtml } from "./markdownCodec";

export type DiffHunkMode = "replace" | "insert_after" | "append";

export interface IncomingDiffHunk {
  hunk_id: string;
  mode: DiffHunkMode;
  old_text?: string;
  new_text: string;
  reason?: string;
}

export interface IncomingDiffProposal {
  request_id: string;
  proposal_id: string;
  doc_path: string;
  base_revision: string;
  summary: string;
  hunks: IncomingDiffHunk[];
}

export interface StagedDiffHunk {
  hunkId: string;
  mode: DiffHunkMode;
  oldText: string;
  newText: string;
  reason: string;
  from: number;
  to: number;
}

export interface StagedProposalState {
  proposalId: string;
  docPath: string;
  summary: string;
  hunks: StagedDiffHunk[];
}

export interface DiffValidationResult {
  ok: boolean;
  status: string;
  errorCode: string;
  errorMessage: string;
  data: Record<string, unknown>;
  staged?: StagedProposalState;
}

interface TextSegment {
  charStart: number;
  charEnd: number;
  pmStart: number;
  pmEnd: number;
}

export interface DocTextIndex {
  text: string;
  segments: TextSegment[];
}

/**
 * Flatten a ProseMirror document into searchable text with exact character-to-PM
 * position mapping across text nodes and inline `wikiLink` atoms.
 */
export function buildDocTextIndex(doc: PMNode): DocTextIndex {
  const parts: string[] = [];
  const segments: TextSegment[] = [];
  let charCursor = 0;
  let seenFirstBlock = false;
  let needsBlockSep = false;

  doc.descendants((node, pos) => {
    if (node.isTextblock) {
      if (seenFirstBlock) {
        needsBlockSep = true;
      } else {
        seenFirstBlock = true;
      }
      return true;
    }
    if (node.isText && node.text) {
      if (needsBlockSep && charCursor > 0) {
        parts.push("\n");
        charCursor += 1;
        needsBlockSep = false;
      }
      const len = node.text.length;
      segments.push({
        charStart: charCursor,
        charEnd: charCursor + len,
        pmStart: pos,
        pmEnd: pos + len,
      });
      parts.push(node.text);
      charCursor += len;
      return false;
    }
    if (node.type.name === "wikiLink") {
      if (needsBlockSep && charCursor > 0) {
        parts.push("\n");
        charCursor += 1;
        needsBlockSep = false;
      }
      const target = String(node.attrs?.target || "");
      const label = String(node.attrs?.label || "");
      const raw =
        label && label !== target ? `[[${target}|${label}]]` : `[[${target}]]`;
      segments.push({
        charStart: charCursor,
        charEnd: charCursor + raw.length,
        pmStart: pos,
        pmEnd: pos + node.nodeSize,
      });
      parts.push(raw);
      charCursor += raw.length;
      return false;
    }
    return true;
  });

  return { text: parts.join(""), segments };
}

/**
 * Strip common Markdown syntax from an LLM-provided anchor so anchors copied
 * from `wiki_read` (e.g. `# Title\n\n**Bold**`) still match ProseMirror's
 * rendered text deterministically.
 */
export function normalizeMarkdownAnchor(raw: string): string {
  const lines = raw
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .split("\n")
    .map((line) => {
      let s = line;
      s = s.replace(/^\s*#{1,6}\s+/, "");
      s = s.replace(/^\s*>\s*(?:\[![A-Z]+\]\s*)?/, "");
      s = s.replace(/^\s*[-*+]\s+(?:\[[ xX]\]\s+)?/, "");
      s = s.replace(/^\s*\d+\.\s+/, "");
      s = s.replace(/\*\*([^*]+)\*\*/g, "$1");
      s = s.replace(/__([^_]+)__/g, "$1");
      s = s.replace(/~~([^~]+)~~/g, "$1");
      s = s.replace(/`([^`]+)`/g, "$1");
      s = s.replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, "$1");
      return s.trimEnd();
    })
    .filter((line) => line.trim().length > 0);
  return lines.join("\n").trim();
}

function charOffsetToPmPos(
  index: DocTextIndex,
  charOffset: number,
  bias: "start" | "end"
): number | null {
  for (const seg of index.segments) {
    if (
      bias === "start"
        ? charOffset >= seg.charStart && charOffset < seg.charEnd
        : charOffset > seg.charStart && charOffset <= seg.charEnd
    ) {
      // Inline atom (like wikiLink) maps to its whole node boundary
      if (seg.pmEnd - seg.pmStart !== seg.charEnd - seg.charStart) {
        return bias === "start" ? seg.pmStart : seg.pmEnd;
      }
      return seg.pmStart + (charOffset - seg.charStart);
    }
  }
  return null;
}

function findAllOccurrences(haystack: string, needle: string): number[] {
  const hits: number[] = [];
  if (!needle) return hits;
  let pos = 0;
  while (pos <= haystack.length - needle.length) {
    const idx = haystack.indexOf(needle, pos);
    if (idx === -1) break;
    hits.push(idx);
    pos = idx + 1;
  }
  return hits;
}

/**
 * Atomically validate and locate all hunks of a `doc.propose_diff` payload.
 * Never mutates the document.
 */
export function validateAndLocateProposal(
  doc: PMNode,
  currentPath: string,
  currentRevision: string,
  selection: { from: number; to: number },
  proposal: IncomingDiffProposal
): DiffValidationResult {
  if (!currentPath || proposal.doc_path !== currentPath) {
    return {
      ok: false,
      status: "",
      errorCode: "not_open",
      errorMessage: `当前未打开目标文档 ${proposal.doc_path}`,
      data: { current_path: currentPath },
    };
  }

  if (proposal.base_revision && proposal.base_revision !== currentRevision) {
    return {
      ok: false,
      status: "",
      errorCode: "conflict",
      errorMessage: `文档版本已变更（期望 ${proposal.base_revision}，当前 ${currentRevision}）`,
      data: { current_revision: currentRevision },
    };
  }

  if (!Array.isArray(proposal.hunks) || proposal.hunks.length === 0) {
    return {
      ok: false,
      status: "",
      errorCode: "invalid_args",
      errorMessage: "提案缺少 hunks。",
      data: {},
    };
  }

  const index = buildDocTextIndex(doc);
  const stagedHunks: StagedDiffHunk[] = [];

  for (let i = 0; i < proposal.hunks.length; i++) {
    const h = proposal.hunks[i];
    const mode = h.mode || "replace";
    const hunkId = h.hunk_id || `h${i + 1}`;
    const newText = typeof h.new_text === "string" ? h.new_text : "";
    const reason = String(h.reason || "").trim();

    if (mode === "append") {
      const endPos = doc.content.size;
      stagedHunks.push({
        hunkId,
        mode,
        oldText: "",
        newText,
        reason,
        from: endPos,
        to: endPos,
      });
      continue;
    }

    const oldText = String(h.old_text || "");
    if (!oldText.trim()) {
      return {
        ok: false,
        status: "",
        errorCode: "invalid_args",
        errorMessage: `hunk ${hunkId} 缺少 old_text 锚点。`,
        data: { hunk_id: hunkId },
      };
    }

    let needle = oldText;
    let allHits = findAllOccurrences(index.text, needle);
    if (allHits.length === 0) {
      const normalizedNeedle = normalizeMarkdownAnchor(oldText);
      if (normalizedNeedle && normalizedNeedle !== oldText) {
        needle = normalizedNeedle;
        allHits = findAllOccurrences(index.text, needle);
      }
    }
    if (allHits.length === 0) {
      return {
        ok: false,
        status: "",
        errorCode: "anchor_not_found",
        errorMessage: `未在文档中找到锚点文本（hunk ${hunkId}）。`,
        data: { hunk_id: hunkId },
      };
    }

    // Map all candidate hits to PM ranges
    const pmCandidates: Array<{ from: number; to: number }> = [];
    for (const startIdx of allHits) {
      const pmFrom = charOffsetToPmPos(index, startIdx, "start");
      const pmTo = charOffsetToPmPos(index, startIdx + needle.length, "end");
      if (pmFrom !== null && pmTo !== null && pmTo >= pmFrom) {
        pmCandidates.push({ from: pmFrom, to: pmTo });
      }
    }

    let chosen: { from: number; to: number } | null = null;
    if (pmCandidates.length === 1) {
      chosen = pmCandidates[0];
    } else if (pmCandidates.length > 1) {
      // Prefer a unique match inside the active user selection.
      const inSelection = pmCandidates.filter(
        (c) =>
          selection.to > selection.from &&
          c.from >= selection.from &&
          c.to <= selection.to
      );
      if (inSelection.length === 1) {
        chosen = inSelection[0];
      } else {
        return {
          ok: false,
          status: "",
          errorCode: "anchor_ambiguous",
          errorMessage: `锚点文本在文档中出现 ${pmCandidates.length} 次，无法唯一确定位置（hunk ${hunkId}）。`,
          data: { hunk_id: hunkId, matches: pmCandidates.length },
        };
      }
    } else {
      return {
        ok: false,
        status: "",
        errorCode: "anchor_not_found",
        errorMessage: `无法映射锚点位置（hunk ${hunkId}）。`,
        data: { hunk_id: hunkId },
      };
    }

    // Reject overlapping non-append hunks
    for (const prev of stagedHunks) {
      if (prev.mode === "append") continue;
      if (chosen.from < prev.to && chosen.to > prev.from) {
        return {
          ok: false,
          status: "",
          errorCode: "anchor_ambiguous",
          errorMessage: `hunk ${hunkId} 与 ${prev.hunkId} 存在重叠选区。`,
          data: { hunk_id: hunkId },
        };
      }
    }

    stagedHunks.push({
      hunkId,
      mode,
      oldText,
      newText,
      reason,
      from: chosen.from,
      to: chosen.to,
    });
  }

  return {
    ok: true,
    status: "staged",
    errorCode: "",
    errorMessage: "",
    data: {
      proposal_id: proposal.proposal_id,
      doc_path: proposal.doc_path,
      staged_hunks: stagedHunks.length,
    },
    staged: {
      proposalId: proposal.proposal_id,
      docPath: proposal.doc_path,
      summary: proposal.summary || "AI 建议修改",
      hunks: stagedHunks,
    },
  };
}

export const inlineDiffPluginKey = new PluginKey<StagedProposalState | null>(
  "qmxInlineDiff"
);

export interface InlineDiffCallbacks {
  onAcceptHunk: (hunkId: string) => void;
  onRejectHunk: (hunkId: string) => void;
  onStateChange: (state: StagedProposalState | null) => void;
}

export function createInlineDiffExtension(callbacks: InlineDiffCallbacks) {
  return Extension.create({
    name: "qmxInlineDiff",

    addProseMirrorPlugins() {
      return [
        new Plugin<StagedProposalState | null>({
          key: inlineDiffPluginKey,
          state: {
            init: () => null,
            apply(tr, prev) {
              const meta = tr.getMeta(inlineDiffPluginKey) as
                | { type: "set"; proposal: StagedProposalState | null }
                | undefined;
              if (meta && meta.type === "set") {
                queueMicrotask(() => callbacks.onStateChange(meta.proposal));
                return meta.proposal;
              }
              if (!prev || !tr.docChanged) {
                return prev;
              }
              // Keep staged ranges aligned across edits
              const mapped: StagedDiffHunk[] = prev.hunks.map((h) => ({
                ...h,
                from:
                  h.mode === "append"
                    ? tr.doc.content.size
                    : tr.mapping.map(h.from, 1),
                to:
                  h.mode === "append"
                    ? tr.doc.content.size
                    : tr.mapping.map(h.to, -1),
              }));
              return { ...prev, hunks: mapped };
            },
          },
          props: {
            decorations(state) {
              const staged = inlineDiffPluginKey.getState(state);
              if (!staged || staged.hunks.length === 0) {
                return DecorationSet.empty;
              }
              const decos: Decoration[] = [];
              for (const hunk of staged.hunks) {
                if (hunk.mode === "replace" && hunk.to > hunk.from) {
                  decos.push(
                    Decoration.inline(hunk.from, hunk.to, {
                      class: "qmx-diff-del",
                      "data-hunk-id": hunk.hunkId,
                    })
                  );
                }
                const widgetPos =
                  hunk.mode === "append"
                    ? state.doc.content.size
                    : Math.min(state.doc.content.size, hunk.to);
                decos.push(
                  Decoration.widget(
                    widgetPos,
                    () => buildHunkWidget(hunk, callbacks),
                    {
                      side: 1,
                      key: `hunk-${staged.proposalId}-${hunk.hunkId}`,
                    }
                  )
                );
              }
              return DecorationSet.create(state.doc, decos);
            },
          },
        }),
      ];
    },
  });
}

function buildHunkWidget(
  hunk: StagedDiffHunk,
  callbacks: InlineDiffCallbacks
): HTMLElement {
  const wrap = document.createElement("span");
  wrap.className =
    hunk.mode === "append" || hunk.newText.includes("\n")
      ? "qmx-diff-widget qmx-diff-widget-block"
      : "qmx-diff-widget qmx-diff-widget-inline";
  wrap.contentEditable = "false";

  const addSpan = document.createElement("span");
  addSpan.className = "qmx-diff-add";
  addSpan.textContent = hunk.newText || "(删除选中内容)";
  wrap.appendChild(addSpan);

  if (hunk.reason) {
    const reason = document.createElement("span");
    reason.className = "qmx-diff-reason";
    reason.textContent = hunk.reason;
    wrap.appendChild(reason);
  }

  const actions = document.createElement("span");
  actions.className = "qmx-diff-actions";

  const acceptBtn = document.createElement("button");
  acceptBtn.type = "button";
  acceptBtn.className = "qmx-diff-btn qmx-diff-accept";
  acceptBtn.textContent = "接受";
  acceptBtn.addEventListener("mousedown", (e) => e.preventDefault());
  acceptBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    callbacks.onAcceptHunk(hunk.hunkId);
  });

  const rejectBtn = document.createElement("button");
  rejectBtn.type = "button";
  rejectBtn.className = "qmx-diff-btn qmx-diff-reject";
  rejectBtn.textContent = "拒绝";
  rejectBtn.addEventListener("mousedown", (e) => e.preventDefault());
  rejectBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    callbacks.onRejectHunk(hunk.hunkId);
  });

  actions.appendChild(acceptBtn);
  actions.appendChild(rejectBtn);
  wrap.appendChild(actions);

  return wrap;
}

export function setStagedProposal(
  editor: Editor,
  proposal: StagedProposalState | null
): void {
  const tr = editor.state.tr.setMeta(inlineDiffPluginKey, {
    type: "set",
    proposal,
  });
  editor.view.dispatch(tr);
}

export function getStagedProposal(editor: Editor): StagedProposalState | null {
  return inlineDiffPluginKey.getState(editor.state) || null;
}

function htmlForHunkInsertion(hunk: StagedDiffHunk): string {
  if (!hunk.newText) return "";
  const rendered = markdownToHtml(hunk.newText).trim();
  // For single-line inline replace/insert_after, unwrap a single <p>...</p>
  // so inline edits do not split the host paragraph.
  if (hunk.mode !== "append" && !hunk.newText.includes("\n")) {
    const singlePara = rendered.match(/^<p>([\s\S]*?)<\/p>$/);
    if (singlePara && !singlePara[1].includes("<p>")) {
      return singlePara[1];
    }
  }
  return rendered;
}

export function acceptHunkInEditor(editor: Editor, hunkId: string): boolean {
  const current = getStagedProposal(editor);
  if (!current) return false;
  const target = current.hunks.find((h) => h.hunkId === hunkId);
  if (!target) return false;

  const remaining = current.hunks.filter((h) => h.hunkId !== hunkId);
  const nextProposal: StagedProposalState | null =
    remaining.length > 0 ? { ...current, hunks: remaining } : null;

  applySingleHunk(editor, target);
  // After applying the content transaction, update remaining staged hunks
  // (their coordinates were auto-mapped by the plugin state).
  const latest = getStagedProposal(editor);
  const mappedRemaining = latest
    ? latest.hunks.filter((h) => h.hunkId !== hunkId)
    : remaining;
  setStagedProposal(
    editor,
    mappedRemaining.length > 0 ? { ...current, hunks: mappedRemaining } : null
  );
  return true;
}

export function rejectHunkInEditor(editor: Editor, hunkId: string): boolean {
  const current = getStagedProposal(editor);
  if (!current) return false;
  const remaining = current.hunks.filter((h) => h.hunkId !== hunkId);
  setStagedProposal(
    editor,
    remaining.length > 0 ? { ...current, hunks: remaining } : null
  );
  return true;
}

export function acceptAllHunksInEditor(editor: Editor): boolean {
  const current = getStagedProposal(editor);
  if (!current || current.hunks.length === 0) return false;

  // Apply in reverse document order so earlier offsets stay intact.
  const ordered = [...current.hunks].sort((a, b) => b.from - a.from);
  setStagedProposal(editor, null);
  for (const hunk of ordered) {
    applySingleHunk(editor, hunk);
  }
  return true;
}

export function rejectAllHunksInEditor(editor: Editor): void {
  setStagedProposal(editor, null);
}

function applySingleHunk(editor: Editor, hunk: StagedDiffHunk): void {
  const html = htmlForHunkInsertion(hunk);
  if (hunk.mode === "append") {
    const endPos = editor.state.doc.content.size;
    editor.chain().focus().insertContentAt(endPos, html).run();
    return;
  }
  if (hunk.mode === "insert_after") {
    const pos = Math.min(editor.state.doc.content.size, hunk.to);
    editor.chain().focus().insertContentAt(pos, html).run();
    return;
  }
  // mode === "replace"
  const from = Math.max(0, Math.min(editor.state.doc.content.size, hunk.from));
  const to = Math.max(from, Math.min(editor.state.doc.content.size, hunk.to));
  if (!html) {
    editor.chain().focus().deleteRange({ from, to }).run();
  } else {
    editor.chain().focus().insertContentAt({ from, to }, html).run();
  }
}
