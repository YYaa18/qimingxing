import { describe, expect, it } from "vitest";

import type { SheetPayload, SheetView } from "../src/types";
import {
  buildDashboardModel,
  buildGalleryModel,
  buildGanttModel,
  buildKanbanModel,
  buildLineageModel,
  normalizeTone,
  resolveColumn,
} from "../src/views";

function payload(): SheetPayload {
  return {
    sheet_path: "sheets/demo.qtable.json",
    title: "项目跟踪",
    revision: "rev123",
    schema: {
      columns: [
        { column_id: "name", name: "项目名称", type: "text" },
        {
          column_id: "status",
          name: "状态",
          type: "select",
          options: ["进行中", "异常", "已完成"],
        },
        { column_id: "amount", name: "金额", type: "currency" },
        { column_id: "progress", name: "进度", type: "number" },
        { column_id: "start_date", name: "开始日期", type: "date" },
        { column_id: "end_date", name: "结束日期", type: "date" },
        { column_id: "owner", name: "负责人", type: "select", options: ["林舟", "陈默"] },
        { column_id: "link", name: "关联文档", type: "wikilink" },
        { column_id: "done", name: "已完成", type: "checkbox" },
      ],
    },
    views: [
      { view_id: "all", name: "全部", type: "table" },
      { view_id: "kanban", name: "看板", type: "kanban", group_by: "status" },
      {
        view_id: "gantt",
        name: "甘特",
        type: "gantt",
        start_column: "start_date",
        end_column: "end_date",
      },
      { view_id: "dashboard", name: "汇总", type: "dashboard" },
      { view_id: "gallery", name: "画廊", type: "gallery" },
    ],
    rows: [
      {
        row_id: "r1",
        name: "项目甲",
        status: "进行中",
        amount: "1000",
        progress: 50,
        start_date: "2026-01-05",
        end_date: "2026-02-10",
        owner: "林舟",
        link: "[[docs/a]]",
        done: false,
      },
      {
        row_id: "r2",
        name: "项目乙",
        status: "异常",
        amount: "2500",
        progress: 20,
        start_date: "2026-02-01",
        end_date: "2026-02-15",
        owner: "陈默",
        link: "[[docs/b]]",
        done: false,
      },
      {
        row_id: "r3",
        name: "项目丙",
        status: "已完成",
        amount: "500",
        progress: 80,
        start_date: "2026-03-01",
        end_date: "2026-03-10",
        owner: "林舟",
        link: "",
        done: true,
      },
      {
        row_id: "r4",
        name: "项目丁",
        status: "进行中",
        amount: "1500",
        progress: 70,
        start_date: "2026-01-20",
        end_date: "2026-04-01",
        owner: "陈默",
        link: "[[docs/d]]",
        done: true,
      },
    ],
  };
}

function view(id: string): SheetView | undefined {
  return payload().views?.find((item) => item.view_id === id);
}

describe("resolveColumn", () => {
  it("resolves ids, names and missing columns", () => {
    const columns = payload().schema.columns;
    expect(resolveColumn(columns, "status")?.name).toBe("状态");
    expect(resolveColumn(columns, "金额")?.column_id).toBe("amount");
    expect(resolveColumn(columns, "missing")).toBeUndefined();
  });

  it("classifies tones for lane labels", () => {
    expect(normalizeTone("异常预警")).toBe("risk");
    expect(normalizeTone("待确认")).toBe("warn");
    expect(normalizeTone("已完成")).toBe("good");
    expect(normalizeTone("进行中")).toBe("active");
    expect(normalizeTone("其他")).toBe("neutral");
  });
});

describe("buildKanbanModel", () => {
  it("creates lanes from select options and totals the measure", () => {
    const data = payload();
    const model = buildKanbanModel(data, data.rows, view("kanban"));
    expect(model.groupColumn.column_id).toBe("status");
    expect(model.titleColumn.column_id).toBe("name");
    expect(model.measureColumn?.column_id).toBe("amount");
    expect(model.lanes.map((lane) => lane.label)).toEqual(["进行中", "异常", "已完成"]);
    expect(model.lanes.map((lane) => lane.count)).toEqual([2, 1, 1]);
    expect(model.lanes[0].total).toBe("¥2,500");
    expect(model.lanes[0].cards.map((card) => card.title)).toEqual(["项目甲", "项目丁"]);
    expect(model.lanes[0].tone).toBe("active");
    expect(model.lanes[1].tone).toBe("risk");
    expect(model.lanes[0].cards[0].fields.map((field) => field.column.column_id)).toEqual([
      "amount",
      "progress",
      "start_date",
      "owner",
    ]);
  });

  it("includes empty configured lanes and caps cards", () => {
    const data = payload();
    data.schema.columns[1].options = ["进行中", "异常", "已完成", "未开始"];
    const model = buildKanbanModel(data, data.rows, view("kanban"));
    const empty = model.lanes.find((lane) => lane.label === "未开始");
    expect(empty?.count).toBe(0);
    expect(empty?.cards).toEqual([]);
  });
});

describe("buildGanttModel", () => {
  it("builds a month range and grouped bars", () => {
    const data = payload();
    const model = buildGanttModel(data, data.rows, view("gantt"));
    expect(model.titleColumn?.column_id).toBe("name");
    expect(model.startColumn?.column_id).toBe("start_date");
    expect(model.endColumn?.column_id).toBe("end_date");
    expect(model.months.map((month) => month.key)).toEqual([
      "2026-01",
      "2026-02",
      "2026-03",
      "2026-04",
    ]);
    expect(model.rangeLabel).toBe("2026-01-01 ~ 2026-04-30");
    expect(model.groups.map((group) => group.label)).toEqual([
      "进行中",
      "异常",
      "已完成",
    ]);
    expect(model.groups[0].rows.map((row) => row.title)).toEqual(["项目甲", "项目丁"]);
    const first = model.groups[0].rows[0];
    expect(first.leftPct).toBeGreaterThan(0);
    expect(first.widthPct).toBeGreaterThan(0);
    expect(first.detail).toContain("37 天");
    expect(model.shownRows).toBe(4);
  });

  it("explains why a table without dates cannot render", () => {
    const data = payload();
    data.schema.columns = data.schema.columns.filter((column) => column.type !== "date");
    const model = buildGanttModel(data, data.rows, view("gantt"));
    expect(model.groups).toEqual([]);
    expect(model.emptyReason).toContain("日期列");
  });
});

describe("buildDashboardModel", () => {
  it("builds KPIs, distribution and top rows", () => {
    const data = payload();
    const model = buildDashboardModel(data, data.rows, view("dashboard"));
    expect(model.kpis[0].label).toBe("记录总数");
    expect(model.kpis[0].value).toBe("4");
    expect(model.kpis.some((kpi) => kpi.label === "金额 合计" && kpi.value === "¥5,500")).toBe(
      true
    );
    expect(model.kpis.some((kpi) => kpi.label === "进度 平均" && kpi.value === "55%")).toBe(
      true
    );
    expect(model.distribution.map((item) => item.count)).toEqual([2, 1, 1]);
    expect(model.distribution[0].value).toBe("¥2,500");
    expect(model.topRows.map((row) => row.title)).toEqual([
      "项目乙",
      "项目丁",
      "项目甲",
      "项目丙",
    ]);
    expect(model.topRows[0].value).toBe("¥2,500");
    expect(model.topRows[0].secondary).toContain("进度 20%");
  });

  it("reports an empty current scope", () => {
    const data = payload();
    const model = buildDashboardModel(data, [], view("dashboard"));
    expect(model.totalRows).toBe(0);
    expect(model.emptyReason).toContain("没有匹配");
  });
});

describe("gallery and lineage", () => {
  it("builds cards with upstream and downstream counts", () => {
    const data = payload();
    const model = buildGalleryModel(data, data.rows, view("gallery"));
    expect(model.cards).toHaveLength(4);
    expect(model.cards[0].title).toBe("项目甲");
    expect(model.cards[0].groupValue).toBe("进行中");
    expect(model.cards[0].tone).toBe("active");
    expect(model.cards[0].fields.map((field) => field.column.column_id)).toEqual([
      "amount",
      "progress",
      "start_date",
      "owner",
    ]);
    expect(model.cards[0].upstreamCount).toBeGreaterThan(0);
    expect(model.cards[0].downstreamCount).toBeGreaterThan(0);
  });

  it("renders a lineage rail with docs, resolved relation names, and views", () => {
    const data = payload();
    data.schema.columns.push({
      column_id: "project",
      name: "所属项目",
      type: "relation",
      relation: { table_path: "projects.qtable.json", display_column: "name" },
    });
    data.rows[0].project = ["row_1", "row_2"];
    data.relation_targets = {
      project: [
        { row_id: "row_1", display: "启明星 2.0" },
        { row_id: "row_2", display: "智能表引擎" },
      ],
    };
    const model = buildLineageModel(data, data.rows[0], view("gallery"));
    expect(model).not.toBeNull();
    expect(model?.title).toBe("项目甲");
    expect(model?.groupLabel).toBe("进行中");
    expect(model?.upstream.some((item) => item.label === "docs/a")).toBe(true);
    expect(
      model?.upstream.some(
        (item) => item.kind === "relation" && item.label === "启明星 2.0、智能表引擎"
      )
    ).toBe(true);
    expect(model?.downstream.some((item) => item.label === "全部")).toBe(true);
    expect(model?.jumps).toBeGreaterThan(0);
  });
});
