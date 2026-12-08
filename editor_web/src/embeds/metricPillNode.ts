import { Node, mergeAttributes, nodeInputRule } from "@tiptap/core";
import { fetchMetricData } from "./embedClient";
import { SHEET_EMBED_UPDATED_EVENT } from "./sheetEmbedNode";

export interface MetricPillOptions {
  getAssetBaseUrl: () => string;
  onOpenSheet?: (path: string, viewOrSheet?: string) => void;
}

export interface ParsedMetricExpr {
  path: string;
  view?: string;
  agg?: string;
  col?: string;
  sheet?: string;
  cell?: string;
}

export function parseMetricExpr(raw: string): ParsedMetricExpr | null {
  const clean = raw.trim();
  if (!clean) return null;
  const hashIdx = clean.indexOf("#");
  const path = (hashIdx >= 0 ? clean.slice(0, hashIdx) : clean).trim();
  if (!path) return null;
  const out: ParsedMetricExpr = { path };
  if (hashIdx >= 0) {
    const qs = new URLSearchParams(clean.slice(hashIdx + 1));
    if (qs.get("view")) out.view = qs.get("view") || undefined;
    if (qs.get("agg")) out.agg = qs.get("agg") || undefined;
    if (qs.get("col") || qs.get("column")) {
      out.col = qs.get("col") || qs.get("column") || undefined;
    }
    if (qs.get("sheet")) out.sheet = qs.get("sheet") || undefined;
    if (qs.get("cell")) out.cell = qs.get("cell") || undefined;
  }
  return out;
}

export const MetricPillNode = Node.create<MetricPillOptions>({
  name: "metricPill",
  group: "inline",
  inline: true,
  atom: true,
  selectable: true,

  addOptions() {
    return {
      getAssetBaseUrl: () => "",
      onOpenSheet: undefined,
    };
  },

  addAttributes() {
    return {
      expr: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-metric-expr") || "",
        renderHTML: (attrs) => ({ "data-metric-expr": attrs.expr }),
      },
    };
  },

  parseHTML() {
    return [{ tag: "span[data-metric-expr]" }];
  },

  renderHTML({ HTMLAttributes }) {
    return [
      "span",
      mergeAttributes(HTMLAttributes, {
        class: "qmx-metric-pill",
      }),
      "…",
    ];
  },

  renderText({ node }) {
    const expr = String(node.attrs.expr || "").trim();
    return expr ? `[[metric:${expr}]]` : "";
  },

  addInputRules() {
    return [
      nodeInputRule({
        find: /\[\[metric:([^\]\n]+)\]\]$/,
        type: this.type,
        getAttributes: (match) => ({ expr: (match[1] || "").trim() }),
      }),
    ];
  },

  addNodeView() {
    return ({ node }) => {
      const expr = String(node.attrs.expr || "").trim();
      const parsed = parseMetricExpr(expr);

      const pill = document.createElement("span");
      pill.className = "qmx-metric-pill";
      pill.setAttribute("data-metric-expr", expr);
      pill.setAttribute("contenteditable", "false");
      pill.setAttribute("role", "button");
      pill.setAttribute("tabindex", "0");
      pill.setAttribute("aria-label", `动态指标 ${expr}`);
      pill.title = parsed ? `来源：${parsed.path}` : "动态指标";

      const icon = document.createElement("span");
      icon.className = "qmx-metric-icon";
      icon.textContent = "⊞";

      const valueEl = document.createElement("span");
      valueEl.className = "qmx-metric-value";
      valueEl.textContent = "…";

      pill.append(icon, valueEl);

      let loadSeq = 0;
      let isError = false;

      const loadMetric = () => {
        if (!parsed) {
          isError = true;
          valueEl.textContent = "—";
          pill.classList.add("is-error");
          pill.title = "无效的指标表达式";
          return;
        }
        const seq = ++loadSeq;
        isError = false;
        pill.classList.remove("is-error");
        valueEl.textContent = "…";
        void fetchMetricData(this.options.getAssetBaseUrl(), parsed)
          .then((res) => {
            if (seq !== loadSeq) return;
            isError = false;
            pill.classList.remove("is-error");
            valueEl.textContent = res.display;
            pill.title = `${res.label}（点击跳转源表）`;
          })
          .catch(() => {
            if (seq !== loadSeq) return;
            isError = true;
            valueEl.textContent = "—";
            pill.classList.add("is-error");
            pill.title = `指标加载失败：${expr}（点击重试）`;
          });
      };

      loadMetric();

      const handleEmbedUpdated = (event: Event) => {
        if (!parsed) return;
        const detail = (event as CustomEvent<{ path?: string }>).detail;
        if (detail?.path && detail.path === parsed.path) {
          loadMetric();
        }
      };
      window.addEventListener(SHEET_EMBED_UPDATED_EVENT, handleEmbedUpdated);

      const activatePill = (event: MouseEvent | KeyboardEvent) => {
        event.preventDefault();
        event.stopPropagation();
        if (isError && parsed) {
          loadMetric();
          return;
        }
        if (parsed && this.options.onOpenSheet) {
          this.options.onOpenSheet(parsed.path, parsed.view || parsed.sheet || "");
        }
      };
      pill.addEventListener("click", activatePill);
      pill.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          activatePill(event);
        }
      });

      return {
        dom: pill,
        stopEvent: (event: Event) => {
          const target = event.target;
          return target instanceof Node && pill.contains(target);
        },
        destroy: () => {
          loadSeq += 1;
          window.removeEventListener(SHEET_EMBED_UPDATED_EVENT, handleEmbedUpdated);
        },
      };
    };
  },
});
