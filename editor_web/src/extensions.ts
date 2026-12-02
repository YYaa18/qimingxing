import { Node, mergeAttributes, nodeInputRule } from "@tiptap/core";

export interface WikiLinkOptions {
  onOpenWikiLink?: (target: string) => void;
}

export const WikiLink = Node.create<WikiLinkOptions>({
  name: "wikiLink",
  group: "inline",
  inline: true,
  atom: true,
  selectable: true,

  addOptions() {
    return {
      onOpenWikiLink: undefined,
    };
  },

  addAttributes() {
    return {
      target: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-wikilink") || "",
        renderHTML: (attrs) => ({ "data-wikilink": attrs.target }),
      },
      label: {
        default: "",
        parseHTML: (el) =>
          el.getAttribute("data-label") || el.textContent || "",
        renderHTML: (attrs) => ({ "data-label": attrs.label }),
      },
    };
  },

  parseHTML() {
    return [{ tag: "span[data-wikilink]" }];
  },

  renderHTML({ node, HTMLAttributes }) {
    const target = String(node.attrs.target || "");
    const label = String(node.attrs.label || "") || displayLabelForTarget(target);
    return [
      "span",
      mergeAttributes(HTMLAttributes, {
        class: "qmx-wikilink",
        "data-wikilink": target,
        "data-label": label,
        title: `打开知识页：${target}`,
      }),
      label,
    ];
  },

  renderText({ node }) {
    const target = String(node.attrs.target || "");
    const label = String(node.attrs.label || "");
    return label && label !== target ? `[[${target}|${label}]]` : `[[${target}]]`;
  },

  addInputRules() {
    return [
      nodeInputRule({
        find: /\[\[([^\]\n]+)\]\]$/,
        type: this.type,
        getAttributes: (match) => {
          const raw = (match[1] || "").trim();
          const pipeIdx = raw.indexOf("|");
          if (pipeIdx >= 0) {
            return {
              target: raw.slice(0, pipeIdx).trim(),
              label: raw.slice(pipeIdx + 1).trim(),
            };
          }
          return {
            target: raw,
            label: displayLabelForTarget(raw),
          };
        },
      }),
    ];
  },

  addNodeView() {
    return ({ node }) => {
      const target = String(node.attrs.target || "");
      const label =
        String(node.attrs.label || "") || displayLabelForTarget(target);

      const dom = document.createElement("span");
      dom.className = "qmx-wikilink";
      dom.setAttribute("data-wikilink", target);
      dom.setAttribute("data-label", label);
      dom.title = `点击打开 ${target}`;

      const icon = document.createElement("span");
      icon.className = "qmx-wikilink-icon";
      icon.textContent = "↗";
      dom.appendChild(icon);

      const text = document.createElement("span");
      text.textContent = label;
      dom.appendChild(text);

      dom.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        if (target && this.options.onOpenWikiLink) {
          this.options.onOpenWikiLink(target);
        }
      });

      return { dom };
    };
  },
});

export function displayLabelForTarget(target: string): string {
  const clean = target.trim();
  if (!clean) return "";
  const seg = clean.split("/").pop() || clean;
  return seg.replace(/\.md$/i, "");
}

export type CalloutKind = "note" | "tip" | "important" | "warning";

const CALLOUT_META: Record<CalloutKind, { icon: string; label: string }> = {
  note: { icon: "💡", label: "笔记" },
  tip: { icon: "✨", label: "建议" },
  important: { icon: "📌", label: "要点" },
  warning: { icon: "⚠️", label: "注意" },
};

export const Callout = Node.create({
  name: "callout",
  group: "block",
  content: "block+",
  defining: true,

  addAttributes() {
    return {
      kind: {
        default: "note",
        parseHTML: (el) =>
          (el.getAttribute("data-callout-kind") || "note").toLowerCase(),
        renderHTML: (attrs) => ({
          "data-callout-kind": String(attrs.kind || "note").toLowerCase(),
        }),
      },
    };
  },

  parseHTML() {
    return [{ tag: 'div[data-type="callout"]' }];
  },

  renderHTML({ node, HTMLAttributes }) {
    const kind = normalizeCalloutKind(node.attrs.kind);
    const meta = CALLOUT_META[kind];
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-type": "callout",
        "data-callout-kind": kind,
        class: `qmx-callout qmx-callout-${kind}`,
      }),
      ["div", { class: "qmx-callout-icon", contenteditable: "false" }, meta.icon],
      ["div", { class: "qmx-callout-body" }, 0],
    ];
  },
});

export function normalizeCalloutKind(raw: unknown): CalloutKind {
  const v = String(raw || "note").trim().toLowerCase();
  if (v === "tip" || v === "important" || v === "warning") return v;
  return "note";
}
