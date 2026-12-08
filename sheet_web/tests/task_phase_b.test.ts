// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import {
  canRunTaskStatus,
  canUserTransitionTaskStatus,
  clearPendingRowTask,
  collectPendingRowTaskIds,
  findInvalidTaskStatusOps,
  formatTaskHistoryStatus,
  renderTaskActionButton,
  renderTaskHistorySection,
  resolveTaskStatusColumnId,
  restorePendingRowTasks,
} from "../src/tasks/task_controls";
import type { SheetPayload } from "../src/types";
import {
  closeSchedulePicker,
  computeUpcomingRuns,
  formatScheduleState,
  openSchedulePickerPopover,
  parseScheduleRuleToState,
} from "../src/tasks/schedule_picker";

describe("autonomous task controlled status transitions", () => {
  const payload: SheetPayload = {
    sheet_path: "tasks.qtable.json",
    title: "任务",
    revision: "rev",
    theme: "light",
    metadata: { preset: "autonomous_tasks" },
    schema: {
      columns: [
        { column_id: "title", name: "任务名称", type: "text" },
        { column_id: "status", name: "状态", type: "select", options: ["待办", "排队中", "执行中", "待审阅", "已完成", "失败"] },
        { column_id: "prompt", name: "执行指令", type: "long_text" },
      ],
    },
    views: [{ view_id: "all", name: "全部", type: "table" }],
    rows: [
      { row_id: "row_1", title: "运行中", status: "执行中", prompt: "x" },
      { row_id: "row_2", title: "待审阅", status: "待审阅", prompt: "x" },
      { row_id: "row_3", title: "已完成", status: "已完成", prompt: "x" },
      { row_id: "row_4", title: "失败", status: "失败", prompt: "x" },
    ],
  };

  it("enforces the user transition matrix", () => {
    expect(canUserTransitionTaskStatus("执行中", "待办")).toBe(false);
    expect(canUserTransitionTaskStatus("待办", "执行中")).toBe(false);
    expect(canUserTransitionTaskStatus("待审阅", "已完成")).toBe(true);
    expect(canUserTransitionTaskStatus("待审阅", "待办")).toBe(true);
    expect(canUserTransitionTaskStatus("失败", "待办")).toBe(true);
    expect(canUserTransitionTaskStatus("已完成", "待办")).toBe(false);
    expect(canRunTaskStatus("待办")).toBe(true);
    expect(canRunTaskStatus("失败")).toBe(true);
    expect(canRunTaskStatus("待审阅")).toBe(true);
    expect(canRunTaskStatus("已完成")).toBe(false);
  });

  it("blocks illegal status ops before they reach the host", () => {
    expect(findInvalidTaskStatusOps(payload, [
      { op: "update_cells", cells: [{ row_id: "row_1", column_id: "status", value: "待办" }] },
    ])).toContain("请先停止");
    expect(findInvalidTaskStatusOps(payload, [
      { op: "update_cells", cells: [{ row_id: "row_2", column_id: "status", value: "执行中" }] },
    ])).toContain("运行按钮");
    expect(findInvalidTaskStatusOps(payload, [
      { op: "update_cells", cells: [{ row_id: "row_2", column_id: "status", value: "已完成" }] },
    ])).toBeNull();
    expect(findInvalidTaskStatusOps(payload, [
      { op: "update_cells", cells: [{ row_id: "row_4", column_id: "status", value: "待办" }] },
    ])).toBeNull();
    expect(findInvalidTaskStatusOps(payload, [
      { op: "insert_rows", rows: [{ row_id: "row_5", status: "执行中", prompt: "x" }] },
    ])).toContain("新建自主任务");
  });

  it("renders accessible SVG controls, localized history statuses, and draft run button", () => {
    expect(formatTaskHistoryStatus("completed")).toBe("已完成");
    expect(formatTaskHistoryStatus("failed")).toBe("失败");
    expect(resolveTaskStatusColumnId([{ column_id: "state_col", name: "状态", type: "select" }])).toBe("state_col");

    const draftBtn = renderTaskActionButton({ row_id: "row_draft" }, "");
    expect(draftBtn).toContain('data-task-run="row_draft"');
    expect(draftBtn).toContain('aria-label=');
    expect(draftBtn).toContain("<svg");

    const pendingBtn = renderTaskActionButton({ row_id: "row_1" }, "待办", true);
    expect(pendingBtn).toContain("disabled");
    expect(pendingBtn).toContain("is-pending");

    const historyHtml = renderTaskHistorySection(
      {
        row_id: "row_1",
        state_col: "执行中",
        _task_meta: {
          history: [
            {
              bg_task_id: "task_123456",
              trigger: "schedule",
              started_at: 100,
              finished_at: 145,
              status: "completed",
              output_doc: "topics/report.md",
              summary: "已输出简报",
            },
          ],
        },
      },
      "state_col",
    );
    expect(historyHtml).toContain("已完成");
    expect(historyHtml).not.toContain(">completed<");
    expect(historyHtml).not.toContain("📄");
    expect(historyHtml).not.toContain("#task_123456");
    expect(historyHtml).toContain('data-task-cancel="row_1"');
  });
});

describe("schedule_picker parsing, formatting & upcoming runs", () => {
  const fixedNow = new Date(2026, 11, 7, 8, 0, 0, 0); // Monday 2026-12-07 08:00

  it("round-trips all 5 human-readable schedule rule formats", () => {
    const cases: Array<[string, string]> = [
      ["每天 09:00", "每天 09:00"],
      ["工作日 09:30", "工作日 09:30"],
      ["每周一、三、五 18:00", "每周一、三、五 18:00"],
      ["每 30 分钟", "每 30 分钟"],
      ["每 2 小时", "每 2 小时"],
      ["一次性 2026-12-08 10:00", "一次性 2026-12-08 10:00"],
      ["每个工作日 09:30:15", "工作日 09:30:15"],
      ["星期一 09:30", "每周一 09:30"],
      ["每 15 秒", "每 15 秒"],
      ["每 1 天", "每 1 天"],
    ];
    for (const [input, expected] of cases) {
      const state = parseScheduleRuleToState(input, fixedNow);
      expect(formatScheduleState(state)).toBe(expected);
    }
  });

  it("parses canonical backend expressions into human-readable rules", () => {
    expect(formatScheduleState(parseScheduleRuleToState("weekdays 09:30", fixedNow))).toBe(
      "工作日 09:30",
    );
    expect(formatScheduleState(parseScheduleRuleToState("mon,wed,fri 18:00", fixedNow))).toBe(
      "每周一、三、五 18:00",
    );
    expect(formatScheduleState(parseScheduleRuleToState("30m", fixedNow))).toBe("每 30 分钟");
    expect(formatScheduleState(parseScheduleRuleToState("15s", fixedNow))).toBe("每 15 秒");
    expect(formatScheduleState(parseScheduleRuleToState("workdays 09:30:15", fixedNow))).toBe(
      "工作日 09:30:15",
    );
    expect(formatScheduleState(parseScheduleRuleToState("2026-12-08T10:00", fixedNow))).toBe(
      "一次性 2026-12-08 10:00",
    );
  });

  it("computes next upcoming runs for weekdays, weekly, interval, and once", () => {
    const weekdayRuns = computeUpcomingRuns(
      parseScheduleRuleToState("工作日 09:30", fixedNow),
      3,
      fixedNow,
    );
    expect(weekdayRuns).toHaveLength(3);
    expect(weekdayRuns.map((d) => `${d.getDate()} ${d.getHours()}:${d.getMinutes()}`)).toEqual([
      "7 9:30",
      "8 9:30",
      "9 9:30",
    ]);

    const weeklyRuns = computeUpcomingRuns(
      parseScheduleRuleToState("每周一、三、五 18:00", fixedNow),
      3,
      fixedNow,
    );
    expect(weeklyRuns.map((d) => d.getDate())).toEqual([7, 9, 11]);

    const intervalRuns = computeUpcomingRuns(
      parseScheduleRuleToState("每 30 分钟", fixedNow),
      2,
      fixedNow,
    );
    expect(intervalRuns.map((d) => `${d.getHours()}:${d.getMinutes()}`)).toEqual([
      "8:30",
      "9:0",
    ]);

    const pastOnce = computeUpcomingRuns(
      parseScheduleRuleToState("一次性 2026-12-06 10:00", fixedNow),
      3,
      fixedNow,
    );
    expect(pastOnce).toHaveLength(0);
  });

  it("keeps pending rollback state scoped to the resolved row", () => {
    const root = document.createElement("div");
    root.innerHTML = `
      <article class="kanban-card is-pending-run" data-task-run="row_1"></article>
      <article class="kanban-card is-pending-run" data-task-run="row_2"></article>`;
    const pending = collectPendingRowTaskIds(root);
    expect([...pending].sort()).toEqual(["row_1", "row_2"]);

    clearPendingRowTask(root, "row_1");
    expect(root.querySelector('[data-task-run="row_1"]')?.classList.contains("is-pending-run")).toBe(false);
    expect(root.querySelector('[data-task-run="row_2"]')?.classList.contains("is-pending-run")).toBe(true);

    root.innerHTML = `
      <article class="kanban-card" data-task-run="row_1"></article>
      <article class="kanban-card" data-task-run="row_2"></article>`;
    restorePendingRowTasks(root, pending, "row_1");
    expect(root.querySelector('[data-task-run="row_1"]')?.classList.contains("is-pending-run")).toBe(false);
    expect(root.querySelector('[data-task-run="row_2"]')?.classList.contains("is-pending-run")).toBe(true);
  });

  it("disables applying a past one-shot rule", () => {
    const anchor = document.createElement("button");
    document.body.appendChild(anchor);
    const onApply = vi.fn();
    const handle = openSchedulePickerPopover({
      anchor,
      initialValue: "一次性 2026-12-06 10:00",
      onApply,
    });
    const apply = handle.element.querySelector<HTMLButtonElement>("[data-sched-apply]");
    expect(apply?.disabled).toBe(true);
    apply?.click();
    expect(onApply).not.toHaveBeenCalled();
    closeSchedulePicker();
    anchor.remove();
  });

  it("renders popover, switches modes, previews runs, and emits selected rule on apply", () => {
    const anchor = document.createElement("button");
    document.body.appendChild(anchor);
    const onApply = vi.fn();

    const handle = openSchedulePickerPopover({
      anchor,
      initialValue: "每天 09:00",
      onApply,
    });

    expect(document.querySelector(".schedule-picker-popover")).not.toBeNull();
    expect(handle.element.querySelectorAll(".schedule-preview-pill").length).toBe(3);

    // Switch to weekdays
    handle.element.querySelector<HTMLButtonElement>('[data-sched-mode="weekdays"]')?.click();
    expect(handle.element.querySelector(".schedule-picker-rule")?.textContent).toBe("工作日 09:00");

    // Apply
    handle.element.querySelector<HTMLButtonElement>("[data-sched-apply]")?.click();
    expect(onApply).toHaveBeenCalledWith("工作日 09:00");
    expect(document.querySelector(".schedule-picker-popover")).toBeNull();

    closeSchedulePicker();
    anchor.remove();
  });
});
