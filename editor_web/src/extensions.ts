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
  note: { icon: "注", label: "笔记" },
  tip: { icon: "→", label: "建议" },
  important: { icon: "!", label: "要点" },
  warning: { icon: "△", label: "注意" },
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

export type MediaKind = "audio" | "video";

export function isDirectAudioUrl(url: string): boolean {
  return /\.(mp3|m4a|wav|ogg|aac|flac)(?:[?#].*)?$/i.test(url.trim());
}

export function isDirectVideoUrl(url: string): boolean {
  return /\.(mp4|mov|webm|m4v)(?:[?#].*)?$/i.test(url.trim());
}

export function resolveMediaDisplayUrl(src: string, assetBaseUrl: string): string {
  const clean = src.trim();
  if (!clean) return "";
  if (
    clean.startsWith("http://") ||
    clean.startsWith("https://") ||
    clean.startsWith("data:")
  ) {
    return clean;
  }
  const base = assetBaseUrl.replace(/\/+$/, "");
  if (!base) return clean;
  if (clean.startsWith("assets/")) {
    // Markdown round-trips store asset names percent-encoded (markdown-it
    // normalises link destinations), while files on disk keep the raw UTF-8
    // name. Decode before encoding so an already-encoded src is not escaped a
    // second time — double encoding made every reopened document show a
    // broken image (404 on %25E5…).
    return `${base}/${encodeURI(decodeAssetPath(clean.slice("assets/".length)))}`;
  }
  if (clean.startsWith("/api/wiki/asset/")) {
    const origin = base.replace(/\/api\/wiki\/asset$/, "");
    return `${origin}${clean}`;
  }
  return clean;
}

function decodeAssetPath(path: string): string {
  if (!/%[0-9a-fA-F]{2}/.test(path)) return path;
  try {
    return decodeURIComponent(path);
  } catch {
    return path;
  }
}

function detectVideoPlatform(url: string): string {
  const lower = url.toLowerCase();
  if (lower.includes("bilibili.com") || lower.includes("b23.tv")) return "Bilibili";
  if (lower.includes("youtube.com") || lower.includes("youtu.be")) return "YouTube";
  if (lower.includes("vimeo.com")) return "Vimeo";
  return "视频链接";
}

function displayMediaTitle(title: string, src: string, fallback: string): string {
  const clean = title.trim();
  if (clean) return clean;
  const seg = src.split("?")[0].split("/").pop() || "";
  if (seg) {
    try {
      return decodeURIComponent(seg);
    } catch {
      return seg;
    }
  }
  return fallback;
}

export interface DocMediaOptions {
  getAssetBaseUrl: () => string;
  onOpenExternalUrl?: (url: string) => void;
}

export const DocImage = Node.create<DocMediaOptions>({
  name: "docImage",
  group: "block",
  atom: true,
  draggable: true,
  selectable: true,

  addOptions() {
    return {
      getAssetBaseUrl: () => "",
      onOpenExternalUrl: undefined,
    };
  },

  addAttributes() {
    return {
      src: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-src") || el.getAttribute("src") || "",
        renderHTML: (attrs) => ({ "data-src": attrs.src }),
      },
      alt: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-alt") || el.getAttribute("alt") || "",
        renderHTML: (attrs) => ({ "data-alt": attrs.alt }),
      },
    };
  },

  parseHTML() {
    return [{ tag: 'div[data-type="doc-image"]' }, { tag: "img[src]" }];
  },

  renderHTML({ node, HTMLAttributes }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-type": "doc-image",
        "data-src": String(node.attrs.src || ""),
        "data-alt": String(node.attrs.alt || ""),
        class: "qmx-media-figure",
      }),
    ];
  },

  addNodeView() {
    return ({ node, editor, getPos }) => {
      const src = String(node.attrs.src || "");
      const alt = String(node.attrs.alt || "");
      const resolvedSrc = resolveMediaDisplayUrl(src, this.options.getAssetBaseUrl());

      const figure = document.createElement("figure");
      figure.className = "qmx-media-figure";
      figure.setAttribute("data-type", "doc-image");
      figure.setAttribute("contenteditable", "false");

      const frame = document.createElement("div");
      frame.className = "qmx-image-frame";

      const img = document.createElement("img");
      img.className = "qmx-doc-image";
      img.src = resolvedSrc;
      img.alt = alt || "文档图片";
      img.loading = "lazy";
      frame.appendChild(img);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "qmx-media-remove";
      delBtn.title = "移除图片";
      delBtn.textContent = "×";
      delBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (typeof getPos === "function") {
          const pos = getPos();
          if (typeof pos === "number") {
            editor.chain().focus().deleteRange({ from: pos, to: pos + node.nodeSize }).run();
          }
        }
      });
      frame.appendChild(delBtn);
      figure.appendChild(frame);

      if (alt.trim()) {
        const caption = document.createElement("figcaption");
        caption.className = "qmx-image-caption";
        caption.textContent = alt.trim();
        figure.appendChild(caption);
      }

      return { dom: figure };
    };
  },
});

export const MediaEmbed = Node.create<DocMediaOptions>({
  name: "mediaEmbed",
  group: "block",
  atom: true,
  draggable: true,
  selectable: true,

  addOptions() {
    return {
      getAssetBaseUrl: () => "",
      onOpenExternalUrl: undefined,
    };
  },

  addAttributes() {
    return {
      kind: {
        default: "video",
        parseHTML: (el) =>
          (el.getAttribute("data-kind") || "video").toLowerCase() === "audio"
            ? "audio"
            : "video",
        renderHTML: (attrs) => ({ "data-kind": attrs.kind }),
      },
      src: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-src") || "",
        renderHTML: (attrs) => ({ "data-src": attrs.src }),
      },
      title: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-title") || "",
        renderHTML: (attrs) => ({ "data-title": attrs.title }),
      },
    };
  },

  parseHTML() {
    return [{ tag: 'div[data-type="media-embed"]' }];
  },

  renderHTML({ node, HTMLAttributes }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-type": "media-embed",
        "data-kind": String(node.attrs.kind || "video"),
        "data-src": String(node.attrs.src || ""),
        "data-title": String(node.attrs.title || ""),
        class: "qmx-media-card",
      }),
    ];
  },

  addNodeView() {
    return ({ node, editor, getPos }) => {
      const kind: MediaKind =
        String(node.attrs.kind || "video").toLowerCase() === "audio" ? "audio" : "video";
      const src = String(node.attrs.src || "");
      const title = displayMediaTitle(
        String(node.attrs.title || ""),
        src,
        kind === "audio" ? "音频文件" : "视频内容"
      );
      const resolvedSrc = resolveMediaDisplayUrl(src, this.options.getAssetBaseUrl());
      const isLocal = src.startsWith("assets/") || src.startsWith("/api/wiki/asset/");

      const card = document.createElement("div");
      card.className = `qmx-media-card qmx-media-${kind}`;
      card.setAttribute("data-type", "media-embed");
      card.setAttribute("contenteditable", "false");

      const header = document.createElement("div");
      header.className = "qmx-media-header";

      const meta = document.createElement("div");
      meta.className = "qmx-media-meta";

      const badge = document.createElement("span");
      badge.className = "qmx-media-badge";
      badge.textContent =
        kind === "audio"
          ? isLocal
            ? "本地音频"
            : "音频链接"
          : isLocal || isDirectVideoUrl(src)
            ? isLocal
              ? "本地视频"
              : "直链视频"
            : detectVideoPlatform(src);

      const titleEl = document.createElement("span");
      titleEl.className = "qmx-media-title";
      titleEl.textContent = title;

      meta.appendChild(badge);
      meta.appendChild(titleEl);

      const actions = document.createElement("div");
      actions.className = "qmx-media-header-actions";

      if (!isLocal && (src.startsWith("http://") || src.startsWith("https://"))) {
        const openLink = document.createElement("a");
        openLink.className = "qmx-media-open-link";
        openLink.href = src;
        openLink.textContent = "在浏览器打开 ↗";
        openLink.addEventListener("click", (e) => {
          if (this.options.onOpenExternalUrl) {
            e.preventDefault();
            this.options.onOpenExternalUrl(src);
          }
        });
        actions.appendChild(openLink);
      }

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "qmx-media-inline-remove";
      delBtn.title = "移除媒体";
      delBtn.textContent = "×";
      delBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (typeof getPos === "function") {
          const pos = getPos();
          if (typeof pos === "number") {
            editor.chain().focus().deleteRange({ from: pos, to: pos + node.nodeSize }).run();
          }
        }
      });
      actions.appendChild(delBtn);

      header.appendChild(meta);
      header.appendChild(actions);
      card.appendChild(header);

      if (kind === "audio") {
        const audio = document.createElement("audio");
        audio.className = "qmx-audio-player";
        audio.controls = true;
        audio.preload = "metadata";
        audio.src = resolvedSrc;
        card.appendChild(audio);
      } else if (isLocal || isDirectVideoUrl(src)) {
        const video = document.createElement("video");
        video.className = "qmx-video-player";
        video.controls = true;
        video.playsInline = true;
        video.preload = "metadata";
        video.src = resolvedSrc;
        card.appendChild(video);
      } else {
        const linkRow = document.createElement("div");
        linkRow.className = "qmx-video-link-body";
        const urlEl = document.createElement("span");
        urlEl.className = "qmx-video-link-url";
        urlEl.textContent = src;
        linkRow.appendChild(urlEl);
        card.appendChild(linkRow);
      }

      return { dom: card };
    };
  },
});
