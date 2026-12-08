import { describe, expect, it, vi } from "vitest";
import { docToMarkdown, markdownToHtml } from "../markdownCodec";
import {
  deriveApiOrigin,
  fetchSheetIndex,
  fetchSheetIndexStrict,
  sheetIndexPath,
} from "./embedClient";
import { parseMetricExpr } from "./metricPillNode";
import {
  beginInlineEdit,
  notifySheetEmbedUpdated,
  parseEmbedAttrString,
  serializeSheetEmbedMarkdown,
  SHEET_EMBED_UPDATED_EVENT,
} from "./sheetEmbedNode";

describe("sheet embed & inline metric codec", () => {
  it("parses and serializes sheet-embed directives", () => {
    const raw =
      'path="tickets.qtable.json" view="view_2" mode="table" height="360"';
    const attrs = parseEmbedAttrString(raw);
    expect(attrs).toEqual({
      path: "tickets.qtable.json",
      view: "view_2",
      mode: "table",
      height: "360",
    });

    const md = serializeSheetEmbedMarkdown(attrs);
    expect(md).toBe(
      ':::sheet-embed{path="tickets.qtable.json" view="view_2" mode="table" height="360"}:::'
    );

    const html = markdownToHtml(`# 周报\n\n${md}\n`);
    expect(html).toContain('data-type="sheet-embed"');
    expect(html).toContain('data-path="tickets.qtable.json"');
    expect(html).toContain('data-view="view_2"');
    expect(html).toContain('data-height="360"');
  });

  it("parses workbook sheet-embed and ignores directives inside fenced code blocks", () => {
    const md = [
      "```markdown",
      ':::sheet-embed{path="ignored.qsheet.json" sheet="总预算"}:::',
      "[[metric:ignored.qtable.json#agg=count]]",
      "```",
      "",
      ':::sheet-embed{path="budget.qsheet.json" sheet="总预算" range="A1:G20"}:::',
    ].join("\n");

    const html = markdownToHtml(md);
    expect(html).toContain('data-path="budget.qsheet.json"');
    expect(html).toContain('data-sheet="总预算"');
    expect(html).toContain('data-range="A1:G20"');
    expect(html).not.toContain('data-path="ignored.qsheet.json"');
    expect(html).not.toContain('data-metric-expr="ignored.qtable.json#agg=count"');
  });

  it("parses inline metric pills without colliding with wikilinks", () => {
    const html = markdownToHtml(
      "本周剩余 [[metric:tickets.qtable.json#view=view_2&agg=count]] 个任务，详见 [[topics/roadmap|路线图]]。"
    );
    expect(html).toContain(
      'data-metric-expr="tickets.qtable.json#view=view_2&amp;agg=count"'
    );
    expect(html).toContain('data-wikilink="topics/roadmap"');
    expect(html).toContain('data-label="路线图"');
  });

  it("serializes sheetEmbed and metricPill TipTap JSON back to Markdown", () => {
    const markdown = docToMarkdown({
      type: "doc",
      content: [
        {
          type: "paragraph",
          content: [
            { type: "text", text: "预算总额：" },
            {
              type: "metricPill",
              attrs: { expr: "budget.qsheet.json#sheet=总预算&cell=E18" },
            },
          ],
        },
        {
          type: "sheetEmbed",
          attrs: {
            path: "budget.qsheet.json",
            sheet: "总预算",
            range: "A1:E18",
            height: 320,
          },
        },
      ],
    });

    expect(markdown).toContain(
      "预算总额：[[metric:budget.qsheet.json#sheet=总预算&cell=E18]]"
    );
    expect(markdown).toContain(
      ':::sheet-embed{path="budget.qsheet.json" sheet="总预算" range="A1:E18" height="320"}:::'
    );
  });

  it("uses the native bridge for sheet index requests when available", async () => {
    const original = window.QMXEditor;
    window.QMXEditor = {
      receive: () => {},
      requestAPI: async (request) => {
        expect(request.url).toBe("http://127.0.0.1:18790/api/sheet/index?limit=100");
        return {
          ok: true,
          status: 200,
          data: {
            items: [
              {
                path: "tickets.qtable.json",
                title: "Tickets",
                revision: "rev1",
              },
            ],
          },
        };
      },
    };
    try {
      const items = await fetchSheetIndex("http://127.0.0.1:18790/api/wiki/asset");
      expect(items).toHaveLength(1);
      expect(sheetIndexPath(items[0])).toBe("tickets.qtable.json");
    } finally {
      window.QMXEditor = original;
    }
  });

  it("parses metric expressions and derives API origin", () => {
    expect(
      parseMetricExpr("tickets.qtable.json#view=v1&agg=sum&col=amount")
    ).toEqual({
      path: "tickets.qtable.json",
      view: "v1",
      agg: "sum",
      col: "amount",
    });

    expect(parseMetricExpr("budget.qsheet.json#sheet=总预算&cell=E18")).toEqual({
      path: "budget.qsheet.json",
      sheet: "总预算",
      cell: "E18",
    });

    expect(deriveApiOrigin("http://127.0.0.1:18790/api/wiki/asset")).toBe(
      "http://127.0.0.1:18790"
    );
  });

  it("prevents nested double-click edits, respects IME Enter, and rolls back failed saves", async () => {
    const table = document.createElement("table");
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.textContent = "原始值";
    tr.appendChild(td);
    table.appendChild(tr);
    document.body.appendChild(table);

    const onCommit = vi.fn(async () => ({ ok: false, error: "版本冲突" }));
    beginInlineEdit(td, "原始值", onCommit);
    const input = td.querySelector<HTMLInputElement>("input")!;
    expect(input).not.toBeNull();

    // Calling beginInlineEdit again while an input exists must be a no-op
    input.value = "修改中";
    beginInlineEdit(td, "", onCommit);
    expect(td.querySelectorAll("input")).toHaveLength(1);
    expect(td.querySelector<HTMLInputElement>("input")?.value).toBe("修改中");

    // IME composing Enter must not commit
    const imeEnter = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(imeEnter, "isComposing", { value: true });
    input.dispatchEvent(imeEnter);
    expect(onCommit).not.toHaveBeenCalled();
    expect(td.querySelector("input")).not.toBeNull();

    // Real Enter submits, fails, and restores original text
    input.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })
    );
    await vi.waitFor(() => {
      expect(onCommit).toHaveBeenCalledWith("修改中");
      expect(td.textContent).toBe("原始值");
    });

    table.remove();
  });

  it("throws on failed strict index fetch and broadcasts embed update events", async () => {
    const original = window.QMXEditor;
    window.QMXEditor = {
      receive: () => {},
      requestAPI: async () => ({ ok: false, status: 503, data: {} }),
    };
    try {
      await expect(
        fetchSheetIndexStrict("http://127.0.0.1:18790/api/wiki/asset")
      ).rejects.toThrow("503");
    } finally {
      window.QMXEditor = original;
    }

    const received: string[] = [];
    const listener = (ev: Event) => {
      const path = (ev as CustomEvent<{ path?: string }>).detail?.path;
      if (path) received.push(path);
    };
    window.addEventListener(SHEET_EMBED_UPDATED_EVENT, listener);
    notifySheetEmbedUpdated("sheets/budget.qsheet.json");
    window.removeEventListener(SHEET_EMBED_UPDATED_EVENT, listener);
    expect(received).toEqual(["sheets/budget.qsheet.json"]);
  });
});
