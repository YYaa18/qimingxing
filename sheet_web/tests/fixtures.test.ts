import { describe, expect, it } from "vitest";

import { buildColumns, buildFixture } from "../src/fixtures";
import { columnWidth, formatCellValue, rawCellText } from "../src/format";
import type { SheetColumn } from "../src/types";

describe("buildFixture", () => {
  it("builds the requested row and column counts with stable row ids", () => {
    const payload = buildFixture(1000, 30);
    expect(payload.rows).toHaveLength(1000);
    expect(payload.schema.columns).toHaveLength(30);
    expect(payload.rows[0].row_id).toBe("r000001");
    expect(payload.rows[999].row_id).toBe("r001000");
    expect(new Set(payload.rows.map((row) => row.row_id)).size).toBe(1000);
    expect(payload.revision).toBe("demo00001000");
    expect(payload.views?.some((view) => view.view_id === "active")).toBe(true);
  });

  it("supports small and empty fixtures", () => {
    expect(buildFixture(0, 30).rows).toHaveLength(0);
    expect(buildFixture(12, 1).schema.columns).toHaveLength(1);
    expect(buildFixture(12, 8).schema.columns).toHaveLength(8);
    expect(buildFixture(12, 30).schema.columns.map((column) => column.column_id)).toContain(
      "link"
    );
  });

  it("keeps column ids unique", () => {
    const columns = buildColumns(30);
    expect(new Set(columns.map((column) => column.column_id)).size).toBe(30);
  });

  it("caps oversized requests", () => {
    const payload = buildFixture(200000, 90);
    expect(payload.rows).toHaveLength(100000);
    expect(payload.schema.columns).toHaveLength(60);
  });
});

describe("formatCellValue", () => {
  const base = (type: string): SheetColumn => ({
    column_id: "c",
    name: "C",
    type,
  });

  it("formats currency with tabular group separators", () => {
    expect(formatCellValue("1200.5", base("currency"))).toBe("¥1,200.50");
    expect(formatCellValue("bad", base("currency"))).toBe("bad");
  });

  it("formats checkbox, wikilink and url cells", () => {
    expect(formatCellValue(true, base("checkbox"))).toBe("✓");
    expect(formatCellValue(false, base("checkbox"))).toBe("");
    expect(formatCellValue("[[topics/a.md]]", base("wikilink"))).toBe("topics/a.md");
    expect(formatCellValue("https://example.com/x", base("url"))).toBe("example.com/x");
  });

  it("truncates long text without touching raw text", () => {
    const value = "x".repeat(160);
    expect(formatCellValue(value, base("long_text"))).toHaveLength(121);
    expect(formatCellValue(value, base("long_text")).endsWith("…")).toBe(true);
    expect(rawCellText(value)).toHaveLength(160);
  });

  it("clamps column widths", () => {
    expect(columnWidth({ column_id: "a", name: "A", type: "text", width: 20 })).toBe(72);
    expect(columnWidth({ column_id: "a", name: "A", type: "text", width: 999 })).toBe(420);
    expect(columnWidth({ column_id: "a", name: "A", type: "currency" })).toBe(132);
  });
});
