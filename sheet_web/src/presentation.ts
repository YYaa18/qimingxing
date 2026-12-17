import type { SheetPresentationBlock, SheetPresentationPayload } from "./types";

export interface PresentationCallbacks {
  onFocusRows: (rowIds: string[], label?: string) => void;
  onFollowUpPrompt: (prompt: string) => void;
  onCopyMarkdown: (markdown: string) => void;
  onToast?: (message: string) => void;
}

const CHART_PALETTE = [
  "var(--qmx-cat-1, #2f6feb)",
  "var(--qmx-cat-2, #0d9488)",
  "var(--qmx-cat-3, #d97706)",
  "var(--qmx-cat-4, #7c3aed)",
  "var(--qmx-cat-5, #db2777)",
  "var(--qmx-cat-6, #475569)",
];

const REVISION_NOISE_RE = /(?:[·•|\s-]*\brevision\s+[0-9a-f]{6,}\b)/gi;

function cleanScopeLabel(raw?: string): string {
  return String(raw || "")
    .replace(REVISION_NOISE_RE, "")
    .replace(/^[\s·•|-]+|[\s·•|-]+$/g, "");
}

function stableColorForLabel(label: string, fallbackIndex: number): string {
  let hash = 0;
  for (let i = 0; i < label.length; i += 1) {
    hash = (hash * 31 + label.charCodeAt(i)) | 0;
  }
  const idx = Math.abs(hash || fallbackIndex) % CHART_PALETTE.length;
  return CHART_PALETTE[idx];
}

function draftStorageKey(
  payload: SheetPresentationPayload,
  block: SheetPresentationBlock,
  index: number
): string {
  const versionKey = payload.request_id || payload.revision || "v0";
  const blockKey = block.title || String(index);
  return `${versionKey}::${blockKey}`;
}

function normalizeBarItems(block: SheetPresentationBlock): NonNullable<SheetPresentationBlock["items"]> {
  const raw = block as unknown as Record<string, unknown>;
  // F1.1: Support { categories: ["A", "B"], series: [{ name: "行数", values: [300, 300] }] }
  if (Array.isArray(raw.categories) && Array.isArray(raw.series) && raw.series.length > 0) {
    const categories = raw.categories.map((c) => String(c ?? "未填写"));
    const seriesList = raw.series.filter(
      (s): s is Record<string, unknown> => Boolean(s && typeof s === "object")
    );
    const out: NonNullable<SheetPresentationBlock["items"]> = [];
    const multiSeries = seriesList.length > 1;
    for (const s of seriesList) {
      const sName = String(s.name ?? s.label ?? "").trim();
      const vals = (Array.isArray(s.values) ? s.values : Array.isArray(s.data) ? s.data : []) as unknown[];
      const rowIdGroups = Array.isArray(s.row_ids) ? (s.row_ids as unknown[]) : [];
      categories.forEach((cat, idx) => {
        const val = vals[idx] ?? null;
        const rids = Array.isArray(rowIdGroups[idx]) ? (rowIdGroups[idx] as string[]) : undefined;
        out.push({
          label: multiSeries && sName ? `${cat} · ${sName}` : cat,
          value: val as string | number | null,
          display_value: val as string | number | null,
          percent: null,
          row_ids: rids,
        });
      });
    }
    if (out.length > 0) return out;
  }

  const list = (raw.items ?? raw.data ?? raw.bars ?? raw.series) as unknown;
  if (!Array.isArray(list)) return [];
  return list
    .filter((it): it is Record<string, unknown> => Boolean(it && typeof it === "object"))
    .map((it) => {
      const value = it.value ?? it.amount ?? it.y ?? it.count ?? it.score ?? it.total ?? null;
      return {
        label: String(it.label ?? it.name ?? it.category ?? it.x ?? "未填写"),
        value: value as string | number | null,
        display_value: (it.display_value ?? it.formatted ?? it.display ?? value) as string | number | null,
        percent: (it.percent ?? it.share ?? null) as string | null,
        row_ids: Array.isArray(it.row_ids)
          ? (it.row_ids as string[])
          : Array.isArray(it.source_rows)
            ? (it.source_rows as string[])
            : undefined,
      };
    });
}

function normalizeTable(
  block: SheetPresentationBlock
): { headers: string[]; rows: unknown[][]; rowIds: Array<string | null> } {
  const raw = block as unknown as Record<string, unknown>;
  const rawCols = (raw.headers ?? raw.columns) as unknown;
  const headers: string[] = [];
  const colKeys: string[] = [];
  if (Array.isArray(rawCols)) {
    for (const c of rawCols) {
      if (c && typeof c === "object") {
        const obj = c as Record<string, unknown>;
        const label = String(obj.label ?? obj.name ?? obj.title ?? obj.key ?? "").trim();
        const key = String(obj.key ?? obj.field ?? label).trim();
        if (label || key) {
          headers.push(label || key);
          colKeys.push(key || label);
        }
      } else {
        const s = String(c ?? "").trim();
        if (s) {
          headers.push(s);
          colKeys.push(s);
        }
      }
    }
  }
  const rawRows = (Array.isArray(raw.rows) ? raw.rows : Array.isArray(raw.data) ? raw.data : []) as unknown[];
  const blockRowIds = Array.isArray(raw.row_ids) ? (raw.row_ids as unknown[]) : [];
  if (headers.length === 0 && rawRows.length > 0 && rawRows[0] && typeof rawRows[0] === "object" && !Array.isArray(rawRows[0])) {
    const first = rawRows[0] as Record<string, unknown>;
    const sampleObj = first.cells && typeof first.cells === "object" && !Array.isArray(first.cells)
      ? (first.cells as Record<string, unknown>)
      : first;
    for (const k of Object.keys(sampleObj)) {
      if (k === "row_id" || k === "cells") continue;
      headers.push(k);
      colKeys.push(k);
    }
  }
  const rows: unknown[][] = [];
  const rowIds: Array<string | null> = [];
  rawRows.forEach((r, idx) => {
    const fallbackRid = typeof blockRowIds[idx] === "string" ? String(blockRowIds[idx]) : null;
    if (Array.isArray(r)) {
      rows.push(r);
      rowIds.push(fallbackRid);
    } else if (r && typeof r === "object") {
      const obj = r as Record<string, unknown>;
      const rid = typeof obj.row_id === "string" && obj.row_id.trim() ? obj.row_id.trim() : fallbackRid;
      rowIds.push(rid);
      // F1.1: Unwrap { row_id: "r1", cells: [...] } or { row_id: "r1", cells: {...} }
      if (Array.isArray(obj.cells)) {
        rows.push(obj.cells);
      } else if (obj.cells && typeof obj.cells === "object") {
        const cellMap = obj.cells as Record<string, unknown>;
        const keys = colKeys.length > 0 ? colKeys : Object.keys(cellMap);
        rows.push(keys.map((k, cIdx) => cellMap[k] ?? cellMap[headers[cIdx]] ?? "—"));
      } else {
        const keys = colKeys.length > 0 ? colKeys : Object.keys(obj).filter((k) => k !== "row_id");
        rows.push(keys.map((k, cIdx) => obj[k] ?? obj[headers[cIdx]] ?? "—"));
      }
    }
  });
  return { headers, rows, rowIds };
}

function formatMetricDisplay(rawVal: unknown, unit?: unknown): string {
  if (rawVal === null || rawVal === undefined || rawVal === "") return "—";
  const u = String(unit ?? "").trim();
  if (typeof rawVal === "number" && Number.isFinite(rawVal)) {
    const formatted = rawVal.toLocaleString("zh-CN");
    if (u === "CNY" || u === "¥" || u === "元") return `¥${formatted}`;
    if (u) return `${formatted} ${u}`;
    return formatted;
  }
  const text = String(rawVal);
  if (u && !text.includes(u) && u !== "CNY") return `${text} ${u}`;
  return text;
}

function normalizeMetricItems(block: SheetPresentationBlock): NonNullable<SheetPresentationBlock["items"]> {
  const raw = block as unknown as Record<string, unknown>;
  const list = (raw.items ?? raw.metrics ?? raw.cards) as unknown;
  if (!Array.isArray(list)) return [];
  return list
    .filter((it): it is Record<string, unknown> => Boolean(it && typeof it === "object"))
    .map((it) => ({
      label: String(it.label ?? it.title ?? it.name ?? "指标"),
      value: it.display_value != null
        ? String(it.display_value)
        : formatMetricDisplay(it.value ?? it.number, it.unit),
      sublabel: String(it.sublabel ?? it.hint ?? it.subtitle ?? it.detail ?? it.note ?? ""),
    }));
}

function normalizeListItems(block: SheetPresentationBlock): NonNullable<SheetPresentationBlock["items"]> {
  const raw = block as unknown as Record<string, unknown>;
  const list = (raw.items ?? raw.entries ?? raw.events) as unknown;
  if (!Array.isArray(list)) return [];
  return list
    .map((it) => {
      if (typeof it === "string") return { text: it };
      if (!it || typeof it !== "object") return null;
      const obj = it as Record<string, unknown>;
      return {
        label: String(obj.label ?? obj.title ?? obj.text ?? ""),
        text: String(obj.text ?? obj.detail ?? obj.label ?? ""),
        date: String(obj.date ?? obj.period ?? obj.time ?? ""),
        badge: String(obj.badge ?? obj.status ?? ""),
      };
    })
    .filter((it): it is NonNullable<typeof it> => Boolean(it));
}

export function isValidPresentation(value: unknown): value is SheetPresentationPayload {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return Array.isArray(candidate.blocks) && candidate.blocks.length > 0;
}

/**
 * Convert a structured presentation (including any version-scoped user-edited drafts)
 * to self-contained Markdown preserving scope, units, numbers, and source row IDs.
 */
export function presentationToMarkdown(
  payload: SheetPresentationPayload,
  fallbackText: string,
  editedDrafts: Record<string, string> = {}
): string {
  const lines: string[] = [];
  const scope = cleanScopeLabel(payload.scope_label);
  if (scope) {
    lines.push(`> 口径：${scope}`);
    lines.push("");
  }
  if (fallbackText.trim()) {
    lines.push(fallbackText.trim());
    lines.push("");
  }

  payload.blocks.forEach((block, index) => {
    switch (block.kind) {
      case "sentence": {
        const text = String(block.text || "").trim();
        if (text && !fallbackText.includes(text)) lines.push(text, "");
        break;
      }
      case "callout": {
        const title = block.title ? `**${block.title}** ` : "";
        const text = String(block.text || "").trim();
        if (title || text) lines.push(`> ${title}${text}`, "");
        break;
      }
      case "metric_strip": {
        const items = normalizeMetricItems(block);
        if (items.length > 0) {
          lines.push("| 指标 | 数值 | 说明 |", "| --- | ---: | --- |");
          for (const item of items) {
            lines.push(
              `| ${item.label || "—"} | ${item.value || "—"} | ${item.sublabel || ""} |`
            );
          }
          lines.push("");
        }
        break;
      }
      case "bar_chart": {
        const items = normalizeBarItems(block);
        if (block.title) lines.push(`### ${block.title}`);
        if (items.length > 0) {
          lines.push("| 项 | 数值 | 占比 |", "| --- | ---: | ---: |");
          for (const item of items) {
            lines.push(
              `| ${item.label || "—"} | ${item.display_value ?? item.value ?? "—"} | ${item.percent || "—"} |`
            );
          }
          lines.push("");
        }
        break;
      }
      case "table": {
        const { headers, rows } = normalizeTable(block);
        if (block.title) lines.push(`### ${block.title}`);
        if (headers.length > 0) {
          lines.push(`| ${headers.join(" | ")} |`);
          lines.push(`| ${headers.map(() => "---").join(" | ")} |`);
          for (const row of rows) {
            lines.push(`| ${row.map((cell) => String(cell ?? "—")).join(" | ")} |`);
          }
          lines.push("");
        }
        break;
      }
      case "list":
      case "timeline": {
        const items = normalizeListItems(block);
        if (block.title) lines.push(`### ${block.title}`);
        for (const item of items) {
          const prefix = item.date ? `[${item.date}] ` : "";
          const badge = item.badge ? `（${item.badge}）` : "";
          lines.push(`- ${prefix}${item.label || item.text || ""}${badge}`);
        }
        if (items.length > 0) lines.push("");
        break;
      }
      case "draft": {
        const key = draftStorageKey(payload, block, index);
        const rawDraft = (block as unknown as Record<string, unknown>);
        const draftText = (editedDrafts[key] ?? editedDrafts[String(index)] ?? block.text ?? String(rawDraft.content ?? rawDraft.body ?? "")).trim();
        if (block.title) lines.push(`### ${block.title}`);
        if (draftText) lines.push(draftText, "");
        break;
      }
      case "source": {
        const rawSource = block as unknown as Record<string, unknown>;
        const rowIds = block.fact?.row_ids ?? block.row_ids ?? (Array.isArray(rawSource.rows) ? (rawSource.rows as string[]) : []);
        if (rowIds.length > 0) {
          lines.push(`- 来源行（${rowIds.length} 条）：\`${rowIds.slice(0, 10).join("`, `")}\``);
        }
        break;
      }
      default:
        break;
    }
  });

  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

function autoResizeTextarea(textarea: HTMLTextAreaElement): void {
  textarea.style.height = "auto";
  const nextHeight = Math.max(96, Math.min(260, textarea.scrollHeight + 4));
  textarea.style.height = `${nextHeight}px`;
}

function renderBlock(
  payload: SheetPresentationPayload,
  block: SheetPresentationBlock,
  index: number,
  editedDrafts: Record<string, string>,
  callbacks: PresentationCallbacks
): HTMLElement | null {
  switch (block.kind) {
    case "sentence": {
      const text = String(block.text || "").trim();
      if (!text) return null;
      const p = document.createElement("p");
      p.className = "ai-pres-sentence";
      p.textContent = text;
      return p;
    }
    case "callout": {
      const box = document.createElement("div");
      box.className = "ai-pres-callout";
      if (block.title) {
        const heading = document.createElement("div");
        heading.className = "ai-pres-block-title";
        heading.textContent = block.title;
        box.appendChild(heading);
      }
      const body = document.createElement("div");
      body.className = "ai-pres-callout-body";
      body.textContent = String(block.text || "");
      box.appendChild(body);
      return box;
    }
    case "metric_strip": {
      const items = normalizeMetricItems(block);
      if (items.length === 0) return null;
      const strip = document.createElement("div");
      strip.className = items.length === 4 ? "ai-pres-metrics is-four" : "ai-pres-metrics";
      for (const item of items) {
        const card = document.createElement("div");
        card.className = "ai-pres-metric";
        const label = document.createElement("div");
        label.className = "ai-pres-metric-label";
        label.textContent = item.label || "指标";
        const val = document.createElement("div");
        val.className = "ai-pres-metric-value";
        val.textContent = String(item.value || "—");
        card.appendChild(label);
        card.appendChild(val);
        if (item.sublabel) {
          const sub = document.createElement("div");
          sub.className = "ai-pres-metric-sub";
          sub.textContent = item.sublabel;
          card.appendChild(sub);
        }
        strip.appendChild(card);
      }
      return strip;
    }
    case "bar_chart": {
      const items = normalizeBarItems(block);
      if (items.length === 0) return null;
      const wrap = document.createElement("div");
      wrap.className = "ai-pres-bars";
      if (block.title) {
        const heading = document.createElement("div");
        heading.className = "ai-pres-block-title";
        heading.textContent = block.title;
        wrap.appendChild(heading);
      }
      const maxVal = Math.max(
        ...items.map((item) => Math.abs(Number(item.value) || 0)),
        0
      );
      items.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "ai-pres-bar-row";
        const head = document.createElement("div");
        head.className = "ai-pres-bar-head";
        const nameEl = document.createElement("span");
        nameEl.className = "ai-pres-bar-label";
        nameEl.textContent = item.label || "未填写";
        const valEl = document.createElement("span");
        valEl.className = "ai-pres-bar-value";
        const pctPart = item.percent ? ` · ${item.percent}` : "";
        valEl.textContent = `${item.display_value ?? item.value ?? "—"}${pctPart}`;
        head.appendChild(nameEl);
        head.appendChild(valEl);

        const track = document.createElement("div");
        track.className = "ai-pres-bar-track";
        const fill = document.createElement("div");
        fill.className = "ai-pres-bar-fill";
        const pctWidth =
          maxVal > 0 ? Math.max(2, Math.min(100, (Math.abs(Number(item.value) || 0) / maxVal) * 100)) : 0;
        fill.style.width = `${pctWidth}%`;
        fill.style.backgroundColor = stableColorForLabel(item.label || String(idx), idx);
        track.appendChild(fill);

        row.appendChild(head);
        row.appendChild(track);
        if (Array.isArray(item.row_ids) && item.row_ids.length > 0) {
          row.classList.add("is-clickable");
          row.tabIndex = 0;
          row.setAttribute("role", "button");
          row.title = `定位「${item.label}」对应的 ${item.row_ids.length} 条原行`;
          const trigger = () => callbacks.onFocusRows(item.row_ids!, item.label);
          row.addEventListener("click", trigger);
          row.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              trigger();
            }
          });
        }
        wrap.appendChild(row);
      });
      return wrap;
    }
    case "table": {
      const { headers, rows, rowIds } = normalizeTable(block);
      if (headers.length === 0) return null;
      const wrap = document.createElement("div");
      wrap.className = "ai-pres-table-wrap";
      if (block.title) {
        const heading = document.createElement("div");
        heading.className = "ai-pres-block-title";
        heading.textContent = block.title;
        wrap.appendChild(heading);
      }
      const table = document.createElement("table");
      table.className = "ai-pres-table";
      const thead = document.createElement("thead");
      const trH = document.createElement("tr");
      for (const h of headers) {
        const th = document.createElement("th");
        th.textContent = String(h);
        trH.appendChild(th);
      }
      thead.appendChild(trH);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      rows.forEach((r, rIdx) => {
        const tr = document.createElement("tr");
        const rid = rowIds[rIdx];
        if (rid) {
          tr.classList.add("is-clickable");
          tr.tabIndex = 0;
          tr.title = `定位原行 ${rid}`;
          const trigger = () => callbacks.onFocusRows([rid], String(r[0] ?? rid));
          tr.addEventListener("click", trigger);
          tr.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              trigger();
            }
          });
        }
        for (const cell of r) {
          const td = document.createElement("td");
          const cellText = String(cell ?? "—");
          td.textContent = cellText;
          if (/^[¥￥$€£+-]?[\d,]+(?:\.\d+)?(?:%|元)?$/.test(cellText.trim())) {
            td.classList.add("is-numeric");
          }
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      return wrap;
    }
    case "list":
    case "timeline": {
      const items = normalizeListItems(block);
      if (items.length === 0) return null;
      const wrap = document.createElement("div");
      wrap.className = block.kind === "timeline" ? "ai-pres-timeline" : "ai-pres-list";
      if (block.title) {
        const heading = document.createElement("div");
        heading.className = "ai-pres-block-title";
        heading.textContent = block.title;
        wrap.appendChild(heading);
      }
      const ul = document.createElement("ul");
      for (const item of items) {
        const li = document.createElement("li");
        if (item.date) {
          const dateEl = document.createElement("span");
          dateEl.className = "ai-pres-date";
          dateEl.textContent = item.date;
          li.appendChild(dateEl);
        }
        const textEl = document.createElement("span");
        textEl.textContent = item.label || item.text || "";
        li.appendChild(textEl);
        if (item.badge) {
          const badge = document.createElement("span");
          badge.className = "ai-pres-badge";
          badge.textContent = item.badge;
          li.appendChild(badge);
        }
        ul.appendChild(li);
      }
      wrap.appendChild(ul);
      return wrap;
    }
    case "draft": {
      const wrap = document.createElement("div");
      wrap.className = "ai-pres-draft";
      const header = document.createElement("div");
      header.className = "ai-pres-draft-head";
      const title = document.createElement("span");
      title.className = "ai-pres-block-title";
      title.textContent = block.title || "可编辑草稿（未外发）";
      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "ai-pres-chip";
      copyBtn.textContent = "复制草稿";
      header.appendChild(title);
      header.appendChild(copyBtn);

      const rawDraft = block as unknown as Record<string, unknown>;
      const key = draftStorageKey(payload, block, index);
      const textarea = document.createElement("textarea");
      textarea.className = "ai-pres-draft-input";
      textarea.rows = 4;
      textarea.value = editedDrafts[key] ?? String(block.text ?? rawDraft.content ?? rawDraft.body ?? "");
      textarea.addEventListener("input", () => {
        editedDrafts[key] = textarea.value;
        autoResizeTextarea(textarea);
      });
      copyBtn.addEventListener("click", () => {
        callbacks.onCopyMarkdown(textarea.value);
      });

      wrap.appendChild(header);
      wrap.appendChild(textarea);
      window.requestAnimationFrame(() => autoResizeTextarea(textarea));
      return wrap;
    }
    case "source": {
      const rawSource = block as unknown as Record<string, unknown>;
      const rowIds = block.fact?.row_ids ?? block.row_ids ?? (Array.isArray(rawSource.rows) ? (rawSource.rows as string[]) : []);
      if (rowIds.length === 0) return null;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ai-pres-source-chip";
      const label = block.label || block.fact?.label || "原行依据";
      btn.textContent = `查看原行 · ${label}（${rowIds.length} 条）`;
      btn.addEventListener("click", () => callbacks.onFocusRows(rowIds, label));
      return btn;
    }
    case "actions": {
      const items = Array.isArray(block.items) ? block.items : [];
      if (items.length === 0) return null;
      const bar = document.createElement("div");
      bar.className = "ai-pres-actions";
      for (const item of items) {
        if (!item.label || !item.prompt) continue;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ai-pres-chip";
        btn.textContent = item.label;
        btn.addEventListener("click", () => callbacks.onFollowUpPrompt(item.prompt!));
        bar.appendChild(btn);
      }
      return bar;
    }
    default:
      return null;
  }
}

export function createPresentationView(
  payload: SheetPresentationPayload,
  fallbackText: string,
  callbacks: PresentationCallbacks,
  previousSnapshot?: { payload: SheetPresentationPayload; text: string } | null
): HTMLElement {
  const container = document.createElement("div");
  container.className = "ai-presentation";
  const editedDrafts: Record<string, string> = {};
  let textOnlyMode = false;
  let activePayload = payload;
  let activeFallbackText = fallbackText;
  let prior = previousSnapshot ?? null;

  const renderInner = () => {
    container.innerHTML = "";
    const scope = cleanScopeLabel(activePayload.scope_label);
    if (scope) {
      const scopeBar = document.createElement("div");
      scopeBar.className = "ai-pres-scope";
      scopeBar.textContent = `口径：${scope}`;
      container.appendChild(scopeBar);
    }

    if (textOnlyMode) {
      const pre = document.createElement("div");
      pre.className = "ai-pres-text-only";
      pre.textContent = presentationToMarkdown(activePayload, activeFallbackText, editedDrafts);
      container.appendChild(pre);
    } else {
      activePayload.blocks.forEach((block, index) => {
        const el = renderBlock(activePayload, block, index, editedDrafts, callbacks);
        if (el) container.appendChild(el);
      });
    }

    // E4.5 User controls: text-only toggle, alternate view, revert, copy export
    const controls = document.createElement("div");
    controls.className = "ai-pres-controls";

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "ai-pres-chip";
    toggleBtn.textContent = textOnlyMode ? "恢复结构化视图" : "只要文字";
    toggleBtn.addEventListener("click", () => {
      textOnlyMode = !textOnlyMode;
      renderInner();
    });
    controls.appendChild(toggleBtn);

    const altBtn = document.createElement("button");
    altBtn.type = "button";
    altBtn.className = "ai-pres-chip";
    altBtn.textContent = "换一种看法";
    altBtn.addEventListener("click", () => {
      callbacks.onFollowUpPrompt("基于当前同一份数据范围，换一种更直观的呈现方式重新整理。");
    });
    controls.appendChild(altBtn);

    if (prior) {
      const revertBtn = document.createElement("button");
      revertBtn.type = "button";
      revertBtn.className = "ai-pres-chip";
      revertBtn.textContent = "恢复刚才版本";
      revertBtn.addEventListener("click", () => {
        if (!prior) return;
        const currentBackup = { payload: activePayload, text: activeFallbackText };
        activePayload = prior.payload;
        activeFallbackText = prior.text;
        prior = currentBackup;
        textOnlyMode = false;
        renderInner();
      });
      controls.appendChild(revertBtn);
    }

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "ai-pres-chip";
    copyBtn.textContent = "复制成果";
    copyBtn.addEventListener("click", () => {
      const md = presentationToMarkdown(activePayload, activeFallbackText, editedDrafts);
      callbacks.onCopyMarkdown(md);
    });
    controls.appendChild(copyBtn);

    container.appendChild(controls);
  };

  renderInner();
  return container;
}
