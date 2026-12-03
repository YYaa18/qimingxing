import { describe, expect, it } from "vitest";

import { buildFixture } from "../src/fixtures";
import {
  computeVisibleRange,
  filterRowsByFilters,
  filterRowsBySearch,
  HEADER_HEIGHT,
  ROW_HEIGHT,
  sortRows,
} from "../src/grid";
import type { SheetColumn, SheetRow } from "../src/types";

const columns: SheetColumn[] = [
  { column_id: "name", name: "名称", type: "text" },
  { column_id: "status", name: "状态", type: "select" },
  { column_id: "amount", name: "金额", type: "currency" },
  { column_id: "done", name: "已完成", type: "checkbox" },
];

const rows: SheetRow[] = [
  { row_id: "r1", name: "甲项目", status: "进行中", amount: "1200.50", done: false },
  { row_id: "r2", name: "乙项目", status: "已完成", amount: "800", done: true },
  { row_id: "r3", name: "丙项目", status: "进行中", amount: "1500", done: false },
];

describe("computeVisibleRange", () => {
  const base = {
    rowHeight: ROW_HEIGHT,
    headerHeight: HEADER_HEIGHT,
    totalRows: 1000,
    overscan: 6,
    viewportHeight: 600,
  };

  it("starts at zero before scrolling", () => {
    expect(computeVisibleRange({ ...base, scrollTop: 0 })).toEqual({
      start: 0,
      end: 22,
    });
  });

  it("moves the window with the scroll position", () => {
    expect(computeVisibleRange({ ...base, scrollTop: HEADER_HEIGHT })).toEqual({
      start: 0,
      end: 23,
    });
    expect(computeVisibleRange({ ...base, scrollTop: 1000 })).toEqual({
      start: 26,
      end: 50,
    });
  });

  it("clamps at the end of the data", () => {
    expect(computeVisibleRange({ ...base, scrollTop: 999999 })).toEqual({
      start: 999,
      end: 1000,
    });
    expect(
      computeVisibleRange({ ...base, totalRows: 0, scrollTop: 0 })
    ).toEqual({ start: 0, end: 0 });
  });
});

describe("row filtering", () => {
  it("searches across all columns", () => {
    expect(filterRowsBySearch(rows, columns, "乙项目").map((row) => row.row_id)).toEqual([
      "r2",
    ]);
    expect(filterRowsBySearch(rows, columns, "进行中").map((row) => row.row_id)).toEqual([
      "r1",
      "r3",
    ]);
    expect(filterRowsBySearch(rows, columns, "")).toHaveLength(3);
  });

  it("applies typed filters and resolves display names", () => {
    expect(
      filterRowsByFilters(rows, columns, [
        { column: "状态", op: "eq", value: "进行中" },
      ]).map((row) => row.row_id)
    ).toEqual(["r1", "r3"]);
    expect(
      filterRowsByFilters(rows, columns, [{ column: "done", op: "eq", value: true }])
    ).toHaveLength(1);
    expect(
      filterRowsByFilters(rows, columns, [
        { column: "amount", op: "gt", value: 1000 },
      ]).map((row) => row.row_id)
    ).toEqual(["r1", "r3"]);
    expect(filterRowsByFilters(rows, columns, undefined)).toHaveLength(3);
  });
});

describe("sortRows", () => {
  it("sorts currency-like strings numerically", () => {
    expect(
      sortRows(rows, columns, "amount", "asc").map((row) => row.row_id)
    ).toEqual(["r2", "r1", "r3"]);
    expect(
      sortRows(rows, columns, "amount", "desc").map((row) => row.row_id)
    ).toEqual(["r3", "r1", "r2"]);
  });

  it("sorts text with a stable collator", () => {
    // Pinyin order: 丙(bing) < 甲(jia) < 乙(yi).
    expect(sortRows(rows, columns, "name", "asc").map((row) => row.row_id)).toEqual([
      "r3",
      "r1",
      "r2",
    ]);
  });

  it("returns the original rows for an unknown column", () => {
    expect(sortRows(rows, columns, "missing", "asc")).toBe(rows);
  });
});

describe("50k read fixture", () => {
  it("filters and sorts the supported read-only scale", () => {
    const payload = buildFixture(50000, 30);
    expect(payload.rows).toHaveLength(50000);
    const filtered = filterRowsByFilters(payload.rows, payload.schema.columns, [
      { column: "status", op: "eq", value: "进行中" },
    ]);
    expect(filtered).toHaveLength(10000);
    const sorted = sortRows(filtered, payload.schema.columns, "amount", "desc");
    expect(sorted).toHaveLength(10000);
    expect(sorted[0].row_id).toMatch(/^r\d{6}$/);
  });
});
