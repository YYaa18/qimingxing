export type SchedulePickerMode = "daily" | "weekdays" | "weekly" | "interval" | "once";

export interface SchedulePickerState {
  mode: SchedulePickerMode;
  time: string; // HH:mm[:ss]
  seconds?: number;
  days: number[]; // 1=Mon ... 7=Sun
  intervalValue: number;
  intervalUnit: "second" | "minute" | "hour" | "day";
  onceDate: string; // YYYY-MM-DD
}

const WEEKDAY_CN: Record<number, string> = {
  1: "一",
  2: "二",
  3: "三",
  4: "四",
  5: "五",
  6: "六",
  7: "日",
};

const WEEKDAY_TOKEN_TO_NUM: Record<string, number> = {
  一: 1,
  二: 2,
  三: 3,
  四: 4,
  五: 5,
  六: 6,
  日: 7,
  天: 7,
  mon: 1,
  tue: 2,
  wed: 3,
  thu: 4,
  fri: 5,
  sat: 6,
  sun: 7,
};

function pad2(n: number): string {
  return String(Math.max(0, Math.floor(n))).padStart(2, "0");
}

function formatDateYMD(date: Date): string {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

function normalizeTime(raw: string, fallback = "09:00"): string {
  const m = /^(\d{1,2}):(\d{2})(?::(\d{1,2}))?$/.exec(raw.trim());
  if (!m) return fallback;
  const h = Math.min(23, Math.max(0, Number(m[1])));
  const min = Math.min(59, Math.max(0, Number(m[2])));
  const sec = Math.min(59, Math.max(0, Number(m[3] || 0)));
  return m[3] ? `${pad2(h)}:${pad2(min)}:${pad2(sec)}` : `${pad2(h)}:${pad2(min)}`;
}

export function defaultScheduleState(now = new Date()): SchedulePickerState {
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  return {
    mode: "daily",
    time: "09:00",
    seconds: 0,
    days: [1, 3, 5],
    intervalValue: 30,
    intervalUnit: "minute",
    onceDate: formatDateYMD(tomorrow),
  };
}

/**
 * Parse a human-readable or canonical schedule expression into picker state.
 * Matches `brain/sheet/task_schedule_sync.py:parse_human_schedule`.
 */
export function parseScheduleRuleToState(
  raw: string,
  now = new Date(),
): SchedulePickerState {
  const base = defaultScheduleState(now);
  const text = String(raw || "").trim();
  if (!text) return base;

  // 1. Interval: "每 30 分钟" / "每 2 小时" / "30m" / "2h" / "15s" / "1d"
  let m = /^每\s*(\d+)\s*(秒|分钟|分|小时|时|天)$/.exec(text);
  if (m) {
    const val = Math.max(1, Number(m[1]));
    const unit = m[2] === "秒" ? "second" : m[2] === "天" ? "day" : m[2].includes("时") ? "hour" : "minute";
    return { ...base, mode: "interval", intervalValue: val, intervalUnit: unit };
  }
  m = /^(\d+)\s*(s|sec|m|min|h|hr|d|day)$/i.exec(text);
  if (m) {
    const val = Math.max(1, Number(m[1]));
    const token = m[2].toLowerCase();
    const unit = token === "s" || token === "sec" ? "second" : token === "d" || token === "day" ? "day" : token === "h" || token === "hr" ? "hour" : "minute";
    return { ...base, mode: "interval", intervalValue: val, intervalUnit: unit };
  }

  // 2. Daily: "每天 09:00" / "09:00"
  m = /^(?:每天|每日)\s*(\d{1,2}:\d{2}(?::\d{2})?)$/.exec(text);
  if (m) {
    return { ...base, mode: "daily", time: normalizeTime(m[1]) };
  }
  if (/^\d{1,2}:\d{2}(?::\d{2})?$/.test(text)) {
    return { ...base, mode: "daily", time: normalizeTime(text) };
  }

  // 3. Weekdays/weekends: "工作日 09:30" / "每个工作日 09:30" / "weekdays 09:30"
  m = /^(?:每个)?(?:工作日|weekdays|workdays)\s+(\d{1,2}:\d{2}(?::\d{2})?)$/i.exec(text);
  if (m) {
    return { ...base, mode: "weekdays", time: normalizeTime(m[1]) };
  }
  m = /^(?:每周末|周末|weekends)\s+(\d{1,2}:\d{2}(?::\d{2})?)$/i.exec(text);
  if (m) {
    return { ...base, mode: "weekly", days: [6, 7], time: normalizeTime(m[1]) };
  }

  // 4. Weekly CN: "每周一、三、五 18:00" / "星期一 09:30"
  m = /^(?:每)?(?:周|星期)([一二三四五六日天、,，\s]+)\s+(\d{1,2}:\d{2}(?::\d{2})?)$/.exec(text);
  if (m) {
    const days = Array.from(
      new Set(
        Array.from(m[1])
          .map((ch) => WEEKDAY_TOKEN_TO_NUM[ch])
          .filter((n): n is number => typeof n === "number"),
      ),
    ).sort((a, b) => a - b);
    if (days.length > 0) {
      return { ...base, mode: "weekly", days, time: normalizeTime(m[2]) };
    }
  }

  // 4b. Weekly EN: "mon,wed,fri 18:00"
  m = /^([a-z,]+)\s+(\d{1,2}:\d{2}(?::\d{2})?)$/i.exec(text);
  if (m) {
    const days = Array.from(
      new Set(
        m[1]
          .toLowerCase()
          .split(",")
          .map((tok) => WEEKDAY_TOKEN_TO_NUM[tok.trim()])
          .filter((n): n is number => typeof n === "number"),
      ),
    ).sort((a, b) => a - b);
    if (days.length > 0) {
      return { ...base, mode: "weekly", days, time: normalizeTime(m[2]) };
    }
  }

  // 5. Once: "一次性 2026-12-08 10:00" / "2026-12-08T10:00" / "2026-12-08 10:00"
  m = /^(?:一次性\s+)?(\d{4}-\d{2}-\d{2})[T\s](\d{1,2}:\d{2}(?::\d{2})?)$/.exec(text);
  if (m) {
    return {
      ...base,
      mode: "once",
      onceDate: m[1],
      time: normalizeTime(m[2]),
    };
  }

  return base;
}

/**
 * Format picker state into the unified human-readable schedule rule
 * accepted by `brain/sheet/task_schedule_sync.py:parse_human_schedule`.
 */
export function formatScheduleState(state: SchedulePickerState): string {
  const time = normalizeTime(state.time, "09:00");
  switch (state.mode) {
    case "daily":
      return `每天 ${time}`;
    case "weekdays":
      return `工作日 ${time}`;
    case "weekly": {
      const sorted = Array.from(
        new Set(state.days.filter((d) => d >= 1 && d <= 7)),
      ).sort((a, b) => a - b);
      const effective = sorted.length > 0 ? sorted : [1];
      const labels = effective.map((d) => WEEKDAY_CN[d]).join("、");
      return `每周${labels} ${time}`;
    }
    case "interval": {
      const val = Math.max(1, Math.min(999, Math.floor(state.intervalValue || 1)));
      if (state.intervalUnit === "second") return `每 ${val} 秒`;
      if (state.intervalUnit === "day") return `每 ${val} 天`;
      return state.intervalUnit === "hour" ? `每 ${val} 小时` : `每 ${val} 分钟`;
    }
    case "once": {
      const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(state.onceDate)
        ? state.onceDate
        : formatDateYMD(new Date(Date.now() + 86_400_000));
      return `一次性 ${dateStr} ${time}`;
    }
  }
}

/**
 * Compute the next `count` upcoming run timestamps for previewing the schedule.
 */
export function computeUpcomingRuns(
  state: SchedulePickerState,
  count = 3,
  now = new Date(),
): Date[] {
  const results: Date[] = [];
  const [hh, mm, ss = 0] = normalizeTime(state.time, "09:00").split(":").map(Number);

  if (state.mode === "interval") {
    const unitMs =
      state.intervalUnit === "second"
        ? 1_000
        : state.intervalUnit === "day"
          ? 86_400_000
          : state.intervalUnit === "hour"
            ? 3_600_000
            : 60_000;
    const stepMs = Math.max(1, Math.floor(state.intervalValue || 1)) * unitMs;
    for (let i = 1; i <= count; i += 1) {
      results.push(new Date(now.getTime() + stepMs * i));
    }
    return results;
  }

  if (state.mode === "once") {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(state.onceDate);
    if (!m) return [];
    const target = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), hh, mm, ss, 0);
    if (target.getTime() > now.getTime()) {
      results.push(target);
    }
    return results;
  }

  const allowedDays =
    state.mode === "daily"
      ? new Set([1, 2, 3, 4, 5, 6, 7])
      : state.mode === "weekdays"
        ? new Set([1, 2, 3, 4, 5])
        : new Set(
            state.days.length > 0
              ? state.days.filter((d) => d >= 1 && d <= 7)
              : [1],
          );

  const cursor = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh, mm, ss, 0);
  for (let offset = 0; offset < 60 && results.length < count; offset += 1) {
    const candidate = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() + offset, hh, mm, ss, 0);
    if (candidate.getTime() <= now.getTime()) continue;
    const jsDay = candidate.getDay(); // 0=Sun..6=Sat
    const isoDay = jsDay === 0 ? 7 : jsDay;
    if (allowedDays.has(isoDay)) {
      results.push(candidate);
    }
  }
  return results;
}

export function formatRunPreview(date: Date, now = new Date()): string {
  const isoDay = date.getDay() === 0 ? 7 : date.getDay();
  const dayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const targetStart = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const diffDays = Math.round((targetStart - dayStart) / 86_400_000);
  const timePart = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  const wk = `周${WEEKDAY_CN[isoDay]}`;
  if (diffDays === 0) return `今天 ${timePart}（${wk}）`;
  if (diffDays === 1) return `明天 ${timePart}（${wk}）`;
  return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${timePart}（${wk}）`;
}

export interface SchedulePickerHandle {
  close: () => void;
  element: HTMLElement;
}

export interface SchedulePickerOptions {
  anchor: HTMLElement;
  initialValue: string;
  onApply: (rule: string) => void;
  onClose?: () => void;
}

let activePicker: SchedulePickerHandle | null = null;

export function closeSchedulePicker(): void {
  activePicker?.close();
}

const MODE_TABS: Array<{ id: SchedulePickerMode; label: string }> = [
  { id: "daily", label: "每天" },
  { id: "weekdays", label: "工作日" },
  { id: "weekly", label: "每周" },
  { id: "interval", label: "间隔" },
  { id: "once", label: "一次性" },
];

export function openSchedulePickerPopover(
  options: SchedulePickerOptions,
): SchedulePickerHandle {
  closeSchedulePicker();
  const state = parseScheduleRuleToState(options.initialValue);
  const el = document.createElement("div");
  el.className = "schedule-picker-popover";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-label", "可视化定时规则选择器");

  let closed = false;
  const close = (): void => {
    if (closed) return;
    closed = true;
    if (activePicker?.element === el) activePicker = null;
    el.remove();
    document.removeEventListener("pointerdown", onDocPointerDown, true);
    document.removeEventListener("keydown", onDocKeyDown, true);
    options.onClose?.();
  };

  const onDocPointerDown = (event: PointerEvent): void => {
    const target = event.target as Node;
    if (!el.contains(target) && !options.anchor.contains(target)) {
      close();
    }
  };
  const onDocKeyDown = (event: KeyboardEvent): void => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  };

  const render = (): void => {
    const formattedRule = formatScheduleState(state);
    const upcoming = computeUpcomingRuns(state, 3);
    const tabsHtml = MODE_TABS.map(
      (tab) =>
        `<button type="button" class="schedule-mode-tab${
          state.mode === tab.id ? " is-active" : ""
        }" data-sched-mode="${tab.id}">${tab.label}</button>`,
    ).join("");

    let fieldsHtml = "";
    if (state.mode === "interval") {
      fieldsHtml = `
        <div class="schedule-field-row">
          <span class="schedule-field-label">每隔</span>
          <input type="number" class="schedule-input schedule-interval-num" min="1" max="999" value="${state.intervalValue}" data-sched-interval-val />
          <select class="schedule-select" data-sched-interval-unit>
            <option value="second"${state.intervalUnit === "second" ? " selected" : ""}>秒</option>
            <option value="minute"${state.intervalUnit === "minute" ? " selected" : ""}>分钟</option>
            <option value="hour"${state.intervalUnit === "hour" ? " selected" : ""}>小时</option>
            <option value="day"${state.intervalUnit === "day" ? " selected" : ""}>天</option>
          </select>
        </div>`;
    } else {
      const dateRow =
        state.mode === "once"
          ? `<div class="schedule-field-row">
               <span class="schedule-field-label">日期</span>
               <input type="date" class="schedule-input" value="${state.onceDate}" data-sched-date />
             </div>`
          : "";
      const weekRow =
        state.mode === "weekly"
          ? `<div class="schedule-weekdays">
               ${[1, 2, 3, 4, 5, 6, 7]
                 .map(
                   (d) =>
                     `<button type="button" class="schedule-weekday-chip${
                       state.days.includes(d) ? " is-active" : ""
                     }" data-sched-day="${d}">周${WEEKDAY_CN[d]}</button>`,
                 )
                 .join("")}
             </div>`
          : "";
      fieldsHtml = `
        ${dateRow}
        ${weekRow}
        <div class="schedule-field-row">
          <span class="schedule-field-label">时间</span>
          <input type="time" step="1" class="schedule-input" value="${state.time}" data-sched-time />
        </div>`;
    }

    const previewHtml =
      upcoming.length > 0
        ? upcoming
            .map((dt) => `<span class="schedule-preview-pill">${formatRunPreview(dt)}</span>`)
            .join("")
        : `<span class="schedule-preview-empty">所选时间已过，请调整至未来时间</span>`;

    el.innerHTML = `
      <div class="schedule-picker-header">
        <span class="schedule-picker-title">定时规则</span>
        <span class="schedule-picker-rule">${formattedRule}</span>
      </div>
      <div class="schedule-mode-tabs">${tabsHtml}</div>
      <div class="schedule-picker-fields">${fieldsHtml}</div>
      <div class="schedule-preview-block">
        <div class="schedule-preview-label">未来预计执行</div>
        <div class="schedule-preview-list">${previewHtml}</div>
      </div>
      <div class="schedule-picker-actions">
        <button type="button" class="schedule-btn-ghost" data-sched-clear>清空</button>
        <div class="schedule-picker-actions-right">
          <button type="button" class="schedule-btn-secondary" data-sched-cancel>取消</button>
          <button type="button" class="schedule-btn-primary" data-sched-apply${state.mode === "once" && upcoming.length === 0 ? " disabled" : ""}>应用规则</button>
        </div>
      </div>
    `;
  };

  el.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    const modeBtn = target.closest<HTMLElement>("[data-sched-mode]");
    if (modeBtn) {
      state.mode = modeBtn.dataset.schedMode as SchedulePickerMode;
      render();
      return;
    }
    const dayBtn = target.closest<HTMLElement>("[data-sched-day]");
    if (dayBtn) {
      const day = Number(dayBtn.dataset.schedDay);
      if (state.days.includes(day)) {
        if (state.days.length > 1) {
          state.days = state.days.filter((d) => d !== day);
        }
      } else {
        state.days = [...state.days, day].sort((a, b) => a - b);
      }
      render();
      return;
    }
    if (target.closest("[data-sched-clear]")) {
      const cb = options.onApply;
      close();
      cb("");
      return;
    }
    if (target.closest("[data-sched-cancel]")) {
      close();
      return;
    }
    if (target.closest("[data-sched-apply]")) {
      if (state.mode === "once" && computeUpcomingRuns(state, 1).length === 0) return;
      const rule = formatScheduleState(state);
      const cb = options.onApply;
      close();
      cb(rule);
    }
  });

  el.addEventListener("change", (event) => {
    const target = event.target as HTMLElement;
    if (target.matches("[data-sched-time]") && target instanceof HTMLInputElement) {
      state.time = normalizeTime(target.value, state.time);
      render();
    } else if (target.matches("[data-sched-date]") && target instanceof HTMLInputElement) {
      if (target.value) state.onceDate = target.value;
      render();
    } else if (target.matches("[data-sched-interval-val]") && target instanceof HTMLInputElement) {
      const num = Number(target.value);
      if (Number.isFinite(num) && num >= 1) state.intervalValue = Math.min(999, Math.floor(num));
      render();
    } else if (target.matches("[data-sched-interval-unit]") && target instanceof HTMLSelectElement) {
      state.intervalUnit = target.value === "second" || target.value === "day" || target.value === "hour" ? target.value : "minute";
      render();
    }
  });

  render();
  document.body.appendChild(el);

  const rect = options.anchor.getBoundingClientRect();
  const width = 304;
  el.style.width = `${width}px`;
  const height = el.offsetHeight || 280;
  const left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - width - 8));
  let top = rect.bottom + 6;
  if (top + height > window.innerHeight - 8) {
    top = Math.max(8, rect.top - height - 6);
  }
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;

  document.addEventListener("pointerdown", onDocPointerDown, true);
  document.addEventListener("keydown", onDocKeyDown, true);

  const handle: SchedulePickerHandle = { close, element: el };
  activePicker = handle;
  return handle;
}
