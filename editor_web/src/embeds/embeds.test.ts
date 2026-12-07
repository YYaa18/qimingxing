import { describe, expect, it } from "vitest";
import { docToMarkdown, markdownToHtml } from "../markdownCodec";
import { deriveApiOrigin, fetchSheetIndex, sheetIndexPath } from "./embedClient";
import { parseMetricExpr } from "./metricPillNode";
import {
  parseEmbedAttrString,
  serializeSheetEmbedMarkdown,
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
});
