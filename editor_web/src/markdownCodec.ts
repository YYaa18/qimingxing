import MarkdownIt from "markdown-it";
import type { JSONContent } from "@tiptap/core";
import {
  displayLabelForTarget,
  isDirectAudioUrl,
  isDirectVideoUrl,
  normalizeCalloutKind,
} from "./extensions";
import {
  parseEmbedAttrString,
  serializeSheetEmbedMarkdown,
} from "./embeds/sheetEmbedNode";
import { normalizeLineEndings } from "./revision";

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: false,
  typographer: false,
});

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * Convert GFM callouts (`> [!NOTE]\n> ...`) into TipTap Callout HTML blocks,
 * task lists (`- [ ]` / `- [x]`) into TipTap TaskList HTML, and `[[wikilink]]`
 * into `<span data-wikilink>` nodes while leaving code blocks untouched.
 */
export function markdownToHtml(markdown: string): string {
  const normalized = normalizeLineEndings(markdown || "").trim();
  if (!normalized) {
    return "<p></p>";
  }

  // Extract fenced code blocks to avoid touching [[wikilink]] or callouts inside code.
  const codePlaceholders: string[] = [];
  const withCodeProtected = normalized.replace(
    /```[\s\S]*?```/g,
    (block) => {
      const idx = codePlaceholders.length;
      codePlaceholders.push(block);
      return `@@QMX_CODE_BLOCK_${idx}@@`;
    }
  );

  // Extract GitHub-style callout blockquotes (> [!NOTE|TIP|IMPORTANT|WARNING]).
  const calloutPlaceholders: string[] = [];
  const withCalloutsProtected = withCodeProtected.replace(
    /^>[ \t]*\[!(NOTE|TIP|IMPORTANT|WARNING)\][ \t]*\n((?:>.*\n?)*)/gim,
    (_full, kindRaw: string, bodyRaw: string) => {
      const kind = normalizeCalloutKind(kindRaw);
      const innerMd = bodyRaw
        .split("\n")
        .map((line) => line.replace(/^>[ \t]?/, ""))
        .join("\n")
        .trim();
      const innerHtml = renderStandardMarkdown(innerMd || "");
      const idx = calloutPlaceholders.length;
      calloutPlaceholders.push(
        `<div data-type="callout" data-callout-kind="${kind}">${innerHtml || "<p></p>"}</div>`
      );
      return `\n\n@@QMX_CALLOUT_${idx}@@\n\n`;
    }
  );

  // Extract live sheet embed directives (`:::sheet-embed{...}:::`).
  const embedPlaceholders: string[] = [];
  const withEmbedsProtected = withCalloutsProtected.replace(
    /^[ \t]*:::sheet-embed\{([^}\n]*)\}:::[ \t]*$/gm,
    (_full, rawAttrs: string) => {
      const attrs = parseEmbedAttrString(rawAttrs);
      const path = (attrs.path || "").trim();
      if (!path) return _full;
      const htmlAttrs = [`data-type="sheet-embed"`, `data-path="${escapeHtml(path)}"`];
      if (attrs.view) htmlAttrs.push(`data-view="${escapeHtml(attrs.view)}"`);
      if (attrs.mode) htmlAttrs.push(`data-mode="${escapeHtml(attrs.mode)}"`);
      if (attrs.sheet) htmlAttrs.push(`data-sheet="${escapeHtml(attrs.sheet)}"`);
      if (attrs.range) htmlAttrs.push(`data-range="${escapeHtml(attrs.range)}"`);
      if (attrs.height) htmlAttrs.push(`data-height="${escapeHtml(attrs.height)}"`);
      const idx = embedPlaceholders.length;
      embedPlaceholders.push(`<div ${htmlAttrs.join(" ")}></div>`);
      return `\n\n@@QMX_SHEET_EMBED_${idx}@@\n\n`;
    }
  );

  // Restore fenced code blocks before markdown-it rendering
  const restored = withEmbedsProtected.replace(
    /@@QMX_CODE_BLOCK_(\d+)@@/g,
    (_m, i) => codePlaceholders[Number(i)] || ""
  );

  let html = renderStandardMarkdown(restored);

  // Restore callout and sheet-embed HTML blocks (markdown-it wraps placeholders in <p>...</p>)
  html = html.replace(
    /<p>@@QMX_CALLOUT_(\d+)@@<\/p>/g,
    (_m, i) => calloutPlaceholders[Number(i)] || ""
  );
  html = html.replace(
    /@@QMX_CALLOUT_(\d+)@@/g,
    (_m, i) => calloutPlaceholders[Number(i)] || ""
  );
  html = html.replace(
    /<p>@@QMX_SHEET_EMBED_(\d+)@@<\/p>/g,
    (_m, i) => embedPlaceholders[Number(i)] || ""
  );
  html = html.replace(
    /@@QMX_SHEET_EMBED_(\d+)@@/g,
    (_m, i) => embedPlaceholders[Number(i)] || ""
  );

  return html;
}

function renderStandardMarkdown(source: string): string {
  let html = md.render(source);

  // Transform GFM task lists inside rendered HTML into TipTap TaskList markup.
  html = transformTaskListsHtml(html);

  // Transform standalone Markdown media/image syntax (`![alt](url)`, `![audio:title](url)`, `![video:title](url)`).
  html = transformMediaHtml(html);

  // Transform [[target]] / [[target|label]] outside <code> and <pre> tags.
  html = transformWikiLinksHtml(html);

  return html;
}

function unescapeHtml(raw: string): string {
  return raw
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, ">")
    .replace(/&lt;/g, "<")
    .replace(/&amp;/g, "&");
}

function transformMediaHtml(html: string): string {
  const segments = html.split(/(<pre[\s\S]*?<\/pre>|<code[\s\S]*?<\/code>)/gi);
  return segments
    .map((seg, idx) => {
      if (idx % 2 === 1) return seg;
      // Convert paragraphs containing a single <img> into block DocImage or MediaEmbed
      return seg.replace(
        /<p>\s*<img\s+([^>]*?)\/?>\s*<\/p>/gi,
        (_full, attrsRaw: string) => {
          const srcMatch = attrsRaw.match(/src="([^"]*)"/i);
          const altMatch = attrsRaw.match(/alt="([^"]*)"/i);
          const src = unescapeHtml(srcMatch ? srcMatch[1] : "").trim();
          const alt = unescapeHtml(altMatch ? altMatch[1] : "").trim();
          if (!src) return _full;

          const lowerAlt = alt.toLowerCase();
          if (lowerAlt.startsWith("audio:") || isDirectAudioUrl(src)) {
            const title = lowerAlt.startsWith("audio:")
              ? alt.slice(6).trim()
              : alt;
            return `<div data-type="media-embed" data-kind="audio" data-src="${escapeHtml(src)}" data-title="${escapeHtml(title)}"></div>`;
          }
          if (lowerAlt.startsWith("video:") || isDirectVideoUrl(src)) {
            const title = lowerAlt.startsWith("video:")
              ? alt.slice(6).trim()
              : alt;
            return `<div data-type="media-embed" data-kind="video" data-src="${escapeHtml(src)}" data-title="${escapeHtml(title)}"></div>`;
          }
          return `<div data-type="doc-image" data-src="${escapeHtml(src)}" data-alt="${escapeHtml(alt)}"></div>`;
        }
      );
    })
    .join("");
}

function transformTaskListsHtml(html: string): string {
  // Match <ul> blocks that contain at least one <li> starting with [ ] or [x]
  return html.replace(/<ul>([\s\S]*?)<\/ul>/g, (full, inner: string) => {
    if (!/<li>\s*(?:<p>)?\[[ xX]\]\s/.test(inner)) {
      return full;
    }
    const items = inner.replace(
      /<li>\s*(<p>)?\[([ xX])\]\s*([\s\S]*?)(<\/p>)?\s*<\/li>/g,
      (_m, _pOpen, mark: string, content: string) => {
        const checked = mark.toLowerCase() === "x" ? "true" : "false";
        const body = content.startsWith("<p>") ? content : `<p>${content}</p>`;
        return `<li data-type="taskItem" data-checked="${checked}">${body}</li>`;
      }
    );
    return `<ul data-type="taskList">${items}</ul>`;
  });
}

function transformWikiLinksHtml(html: string): string {
  // Split around <pre>...</pre> and <code>...</code> so inline/block code stays literal.
  const segments = html.split(/(<pre[\s\S]*?<\/pre>|<code[\s\S]*?<\/code>)/gi);
  return segments
    .map((seg, idx) => {
      if (idx % 2 === 1) return seg;
      return seg.replace(/\[\[([^\]\n]+)\]\]/g, (_m, inner: string) => {
        const raw = unescapeHtml(inner).trim();
        if (!raw) return _m;
        if (raw.toLowerCase().startsWith("metric:")) {
          const expr = raw.slice(7).trim();
          if (!expr) return _m;
          return `<span data-metric-expr="${escapeHtml(expr)}">…</span>`;
        }
        const pipeIdx = raw.indexOf("|");
        const target = pipeIdx >= 0 ? raw.slice(0, pipeIdx).trim() : raw;
        const label =
          pipeIdx >= 0
            ? raw.slice(pipeIdx + 1).trim() || displayLabelForTarget(target)
            : displayLabelForTarget(target);
        return `<span data-wikilink="${escapeHtml(target)}" data-label="${escapeHtml(label)}">${escapeHtml(label)}</span>`;
      });
    })
    .join("");
}

/**
 * Deterministic serializer from TipTap/ProseMirror JSONContent to clean CommonMark + GFM.
 */
export function docToMarkdown(doc: JSONContent): string {
  const blocks = (doc.content || [])
    .map((node) => serializeBlock(node, 0))
    .filter((s) => s !== null) as string[];
  const joined = blocks.join("\n\n").replace(/\n{3,}/g, "\n\n").trim();
  return joined ? `${joined}\n` : "\n";
}

function serializeBlock(node: JSONContent, indent: number): string | null {
  const pad = "  ".repeat(indent);
  switch (node.type) {
    case "heading": {
      const level = Math.max(1, Math.min(6, Number(node.attrs?.level || 1)));
      const text = serializeInline(node.content || []).trim();
      return `${"#".repeat(level)} ${text}`;
    }
    case "paragraph": {
      return serializeInline(node.content || []);
    }
    case "blockquote": {
      const inner = (node.content || [])
        .map((c) => serializeBlock(c, 0))
        .filter((s): s is string => s !== null)
        .join("\n\n");
      return inner
        .split("\n")
        .map((line) => (line ? `> ${line}` : ">"))
        .join("\n");
    }
    case "callout": {
      const kind = normalizeCalloutKind(node.attrs?.kind).toUpperCase();
      const inner = (node.content || [])
        .map((c) => serializeBlock(c, 0))
        .filter((s): s is string => s !== null)
        .join("\n\n");
      const quoted = inner
        .split("\n")
        .map((line) => (line ? `> ${line}` : ">"))
        .join("\n");
      return `> [!${kind}]\n${quoted}`;
    }
    case "bulletList": {
      return (node.content || [])
        .map((item) => serializeListItem(item, `${pad}- `, indent))
        .join("\n");
    }
    case "orderedList": {
      const start = Number(node.attrs?.start || 1);
      return (node.content || [])
        .map((item, idx) =>
          serializeListItem(item, `${pad}${start + idx}. `, indent)
        )
        .join("\n");
    }
    case "taskList": {
      return (node.content || [])
        .map((item) => {
          const mark = item.attrs?.checked ? "x" : " ";
          return serializeListItem(item, `${pad}- [${mark}] `, indent);
        })
        .join("\n");
    }
    case "codeBlock": {
      const lang = String(node.attrs?.language || "").trim();
      const text = (node.content || []).map((c) => c.text || "").join("");
      return `\`\`\`${lang}\n${text}\n\`\`\``;
    }
    case "horizontalRule": {
      return "---";
    }
    case "docImage": {
      const src = String(node.attrs?.src || "").trim();
      const alt = String(node.attrs?.alt || "").trim();
      return src ? `![${alt}](${src})` : null;
    }
    case "mediaEmbed": {
      const kind =
        String(node.attrs?.kind || "video").toLowerCase() === "audio"
          ? "audio"
          : "video";
      const src = String(node.attrs?.src || "").trim();
      const title = String(node.attrs?.title || "").trim();
      if (!src) return null;
      return `![${kind}:${title}](${src})`;
    }
    case "sheetEmbed": {
      const out = serializeSheetEmbedMarkdown(node.attrs || {});
      return out || null;
    }
    case "table": {
      return serializeTable(node);
    }
    default: {
      if (node.content) {
        return (node.content || [])
          .map((c) => serializeBlock(c, indent))
          .filter((s): s is string => s !== null)
          .join("\n\n");
      }
      return null;
    }
  }
}

function serializeListItem(
  item: JSONContent,
  prefix: string,
  indent: number
): string {
  const children = item.content || [];
  if (children.length === 0) return prefix.trimEnd();
  const lines: string[] = [];
  children.forEach((child, idx) => {
    if (
      child.type === "bulletList" ||
      child.type === "orderedList" ||
      child.type === "taskList"
    ) {
      const nested = serializeBlock(child, indent + 1);
      if (nested) lines.push(nested);
    } else {
      const rendered = serializeBlock(child, 0) || "";
      if (idx === 0) {
        lines.push(`${prefix}${rendered}`);
      } else {
        const contPad = " ".repeat(prefix.length);
        lines.push(
          rendered
            .split("\n")
            .map((l) => `${contPad}${l}`)
            .join("\n")
        );
      }
    }
  });
  return lines.join("\n");
}

function serializeTable(table: JSONContent): string {
  const rows = table.content || [];
  if (rows.length === 0) return "";
  const renderedRows: string[][] = rows.map((row) =>
    (row.content || []).map((cell) => {
      const text = (cell.content || [])
        .map((c) => serializeBlock(c, 0) || "")
        .join(" ")
        .replace(/\n+/g, " ")
        .replace(/\|/g, "\\|")
        .trim();
      return text;
    })
  );
  const colCount = Math.max(1, ...renderedRows.map((r) => r.length));
  const normRow = (r: string[]) => {
    const padded = [...r];
    while (padded.length < colCount) padded.push("");
    return `| ${padded.join(" | ")} |`;
  };
  const header = normRow(renderedRows[0]);
  const sep = `| ${Array(colCount).fill("---").join(" | ")} |`;
  const body = renderedRows.slice(1).map(normRow);
  return [header, sep, ...body].join("\n");
}

function serializeInline(nodes: JSONContent[]): string {
  return nodes
    .map((node) => {
      if (node.type === "hardBreak") return "  \n";
      if (node.type === "metricPill") {
        const expr = String(node.attrs?.expr || "").trim();
        return expr ? `[[metric:${expr}]]` : "";
      }
      if (node.type === "wikiLink") {
        const target = String(node.attrs?.target || "").trim();
        const label = String(node.attrs?.label || "").trim();
        const defaultLabel = displayLabelForTarget(target);
        if (!target) return "";
        if (label && label !== target && label !== defaultLabel) {
          return `[[${target}|${label}]]`;
        }
        return `[[${target}]]`;
      }
      if (node.type !== "text") {
        return node.content ? serializeInline(node.content) : "";
      }
      let out = node.text || "";
      const marks = node.marks || [];
      const hasCode = marks.some((m) => m.type === "code");
      if (hasCode) {
        const fence = out.includes("`") ? "``" : "`";
        out = `${fence}${out}${fence}`;
      }
      for (const mark of marks) {
        if (mark.type === "bold") out = `**${out}**`;
        else if (mark.type === "italic") out = `*${out}*`;
        else if (mark.type === "strike") out = `~~${out}~~`;
        else if (mark.type === "link") {
          const href = String(mark.attrs?.href || "").trim();
          if (href) out = `[${out}](${href})`;
        }
      }
      return out;
    })
    .join("");
}
