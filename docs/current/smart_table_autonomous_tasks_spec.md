---
kind: reference
status: current
applies_to: v2.3.0 + main
baseline: 02e4837
last_verified: 2026-12-08
---

# 智能表格驱动的「定时调度 + AI 自主任务」实施方案

> 当前已实现 Phase A / Phase B 核心能力；状态机由后端持久化边界统一校验。
>
> 更新日期：2026-12-08
> 依赖底座：Smart Table V2（`.qtable.json` + 活文档双向互嵌）、`brain/scheduler.py`、`task_runner` 后台自主任务引擎

---

## 1. 背景与核心定位

传统任务管理工具（Todo / 看板）只负责“记录状态”，执行仍完全依赖人工；而纯对话式 AI Agent 虽然能自主执行，却缺乏**全局任务视图、排期、批量状态追踪与可复用沉淀**。

启明星已经具备三大现成底座：
1. **结构化智能表格（`.qtable.json`）**：自带主表格、看板泳道、甘特时间线、汇总仪表盘与活文档芯片侧滑预览。
2. **SQLite 定时调度器（`brain/scheduler.py`）**：已实现持久化轮询、防漏跑风暴合并与主动通知推送。
3. **后台自主任务引擎（`task_runner`）**：已实现非阻塞异步多步工具执行、进度回传、审批卡与产物报告交付。

本方案将三者打通，把智能表格升级为 **「活的 AI 任务指挥中心（Autonomous Task Sheet）」**：
- **表格即状态机与控制台**：每一行都是一项可配置、可定时、可自主执行的任务。
- **调度器即节拍器**：表内勾选启用定时，自动同步到 SQLite 调度表，到点自动派发。
- **后台引擎即执行大脑**：执行过程实时回写行状态，交付物自动生成活文档并挂回当前行。

---

## 2. 「AI 自主任务表」模板与数据契约

为保持 100% 兼容现有 `.qtable.json` 存储、AI 协同、嵌入块与血缘体系，**不发明新文件格式**，通过表级元数据 `metadata.preset = "autonomous_tasks"` 标识任务总控表，并提供一键创建模板。

### 2.1 标准字段定义

| `column_id` | 显示名称 | 字段类型 | 说明 |
| :--- | :--- | :--- | :--- |
| `title` | 任务名称 | `text` | 任务标题，同时作为默认产出活文档标题前缀 |
| `exec_mode` | 执行方式 | `select` | `人工` / `AI 自主` / `定时自主` |
| `status` | 状态 | `select` | `待办` / `排队中` / `执行中` / `待审阅` / `已完成` / `失败` |
| `prompt` | 执行指令 | `long_text` | AI 自主执行的目标、约束与步骤（支持 `[[文档]]` 和表格路径引用） |
| `schedule_expr` | 定时规则 | `text` | 人类可读或标准调度表达（见 2.3 节） |
| `schedule_enabled` | 启用定时 | `checkbox` | 一键开关该行定时调度；关闭时自动暂停对应 SQLite 调度记录 |
| `approval_policy` | 交付策略 | `select` | `审阅后完成`（默认，完成后置 `待审阅`）/ `自主完成`（完成后直接置 `已完成`） |
| `output_doc` | 产出文档 | `wikilink` | 执行完成后自动生成并回填的活文档芯片，单击侧滑预览 |
| `last_run_at` | 上次执行 | `date` | 最近一次运行时间戳（`YYYY-MM-DD HH:mm`） |
| `last_summary` | 执行摘要 | `text` | 最近一次运行的核心结论或失败原因 |
| `depends_on` | 前置任务 | `relation` | 可选（Phase C）：指向同表其他行，前置完成后自动唤醒本行 |

> 系统内部元数据（不污染用户视图列）存放在行对象保留字段 `row._task_meta` 中：
> ```json
> {
>   "schedule_task_id": "sched_row_a1b2c3",
>   "active_bg_task_id": "bg_9f8e7d6c",
>   "run_count": 4,
>   "last_status": "completed",
>   "history": [
>     {
>       "bg_task_id": "bg_9f8e7d6c",
>       "trigger": "schedule",
>       "started_at": 1765110000,
>       "finished_at": 1765110042,
>       "status": "completed",
>       "output_doc": "docs/每日竞品动态-2026-12-07.md",
>       "summary": "汇总 3 条核心更新并写入活文档"
>     }
>   ]
> }
> ```
> `history` 保留最近 10 次记录，避免单行 JSON 膨胀。

### 2.2 任务状态机与防重入规则

```text
待办 ──(▶ 运行 / 拖入「排队中」或「执行中」 / 定时到点)──▶ 排队中 ──▶ 执行中
                                                                    │
                 ┌──────────────────(执行成功)──────────────────────┤
                 ▼                                                  ▼ (执行异常 / 超时)
      待审阅 / 已完成                                              失败 ──(重试)──▶ 排队中
```

当前状态迁移由 `brain/sheet/task_state.py` 定义，并在 `SheetStore.apply_ops()` / `save_table()` 统一校验；前端拦截只用于改善体验，HTTP、AI 提案、脚本、嵌入式单元格和撤销/重做不能绕过。

| 当前状态 | 允许的用户操作 | 说明 |
|---|---|---|
| 待办 | 运行 | 走 `sheet.run_row_task`，不允许普通编辑直接写成运行中 |
| 排队中 / 执行中 | 停止 | 显式 cancel 成功后由系统回写待办；禁止直接拖回或其他状态编辑 |
| 待审阅 | 标记已完成 / 驳回待办 / 重新运行 | 重新运行走 run API |
| 失败 | 重置待办 / 重试 | 重试走 run API |
| 已完成 | 无 | 终态，不回退；需要重跑时新建任务行 |
| 新建行 | 仅待办 | 禁止直接创建到运行中、待审阅、已完成等泳道 |

- **运行中所有权保护**：普通写入不能修改或清空 `_task_meta.active_bg_task_id`；只有 executor 的受信任生命周期写盘可修改。
- **并发防重入锁**：当 `row._task_meta.active_bg_task_id` 对应后台任务仍处于 `queued / running / waiting_approval` 等活跃状态时，拒绝重复触发；已完成来源状态也拒绝直接运行。
- **版本冲突保护**：后台任务完成回写表格时，重新读取最新 `revision` 并仅局部更新状态/产出/摘要字段，绝不覆盖用户在执行期间对其他列的编辑。
- **定时资格**：已完成任务不再维护 active 调度；运行中任务保留现有防重入保护。

### 2.3 定时表达式扩展（兼容现有 `brain/scheduler.py`）

扩展 `ScheduleKind` 为 `once | daily | weekly | interval`，同时支持自然中文简写解析为规范格式：

| 类型 | 标准表达式示例 | 中文简写支持 |
| :--- | :--- | :--- |
| `once` | `2026-12-08T10:00` / `+30m` | `一次性 2026-12-08 10:00` |
| `daily` | `09:00` | `每天 09:00` |
| `weekly` | `mon,wed,fri 09:30` / `weekdays 09:00` | `工作日 09:00`、`每周五 17:30` |
| `interval` | `30m` / `2h` | `每 2 小时`、`每 30 分钟` |

---

## 3. 两大核心闭环设计

### 3.1 闭环 A：表格行 ↔ 后台自主执行引擎（`task_runner`）

1. **触发入口**：
   - 表格行内「▶ 运行」按钮（通过原生 `qmxSheet` 桥接发 `sheet.run_row_task`，避免 `file://` CORS 问题）
   - 看板泳道将卡片拖入「执行中」列自动询问/触发
   - 定时调度器到点触发
   - AI 工具 `sheet_run_row_task` 触发
2. **上下文装配**：
   - 自动拼接任务标题、本行 `prompt`、当前行其他字段值（供参数化复用）、本行引用的 `[[活文档]]` 内容摘要，以及明确要求“将最终交付结果整理为结构化 Markdown 报告”。
   - 按 `approval_policy` 与全局权限模式控制工具风险：高危外部操作（发邮件、删文件、不可逆命令）仍严格触发原生审批卡。
3. **执行与自动回写**：
   - 提交后立即将行状态写为 `排队中` → 开始后写为 `执行中`，并广播刷新当前打开的表格视图。
   - 任务终态回调（`completed` / `failed` / `cancelled`）：
     - 若产出正文非空，自动在 `docs/` 下生成（或按配置追加）活文档，并写入 `output_doc = "[[docs/xxx.md|标题]]"`；
     - 更新 `last_run_at`、`last_summary` 与 `row._task_meta.history`；
     - 成功时按 `approval_policy` 将 `status` 置为 `待审阅` 或 `已完成`；失败时置为 `失败`；
     - 发送 `OutputProactiveNoticePayload` 原生 macOS 通知，点击直达对应表格行或产出文档。

### 3.2 闭环 B：表格行 ↔ SQLite 定时调度器（`brain/scheduler.py`）

1. **新增调度任务类型**：`TaskType` 新增 `"sheet_row_agent"`，`payload_json` 携带：
   ```json
   {
     "sheet_path": "ai-tasks.qtable.json",
     "row_id": "r3",
     "trigger": "schedule"
   }
   ```
2. **保存时幂等同步（`sync_sheet_schedules`）**：
   - 每次通过 `PUT /api/sheet` 或提案应用保存任务表时，自动扫描所有行：
     - `schedule_enabled == true` 且 `schedule_expr` 有效 → upsert SQLite 调度记录（以 `sheet_path + row_id` 唯一键绑定），状态设为 `active`，并更新 `next_run_at`；
     - `schedule_enabled == false`、清空表达式或该行被删除 → 将对应 SQLite 调度记录置为 `cancelled`。
   - 删除整张任务表时，自动取消该表名下所有活跃调度记录，防止幽灵任务。
3. **到点派发与防风暴**：
   - `TaskScheduler._execute_task` 识别 `task_type == "sheet_row_agent"` 后，调用 `SheetTaskExecutor.trigger_row(...)`，不阻塞轮询主循环；
   - 沿用现有漏跑合并机制：电脑休眠唤醒后多个过期周期只合并触发一次，不会瞬间轰炸多个后台任务。

---

## 4. 进阶玩法与桌面联动

1. **前置依赖任务链（DAG 唤醒，Phase C）**：
   - 若行 B 的 `depends_on` 指向行 A，当行 A 变为 `已完成` 时，自动检查行 B 是否所有前置均已完成且 `exec_mode != "人工"`，满足则自动触发行 B（内置环路检测与最大链深度限制 `<= 8`）。
2. **行详情执行轨迹面板（Phase B）**：
   - 在 `sheet_web` 行详情抽屉底部增加「自主执行记录」区块：展示最近 10 次触发来源（手动 / 定时 / 依赖）、耗时、产出文档芯片（点击直接侧滑预览）与「立即重试」按钮。
3. **可视化定时选择器（Phase B）**：
   - 点击 `schedule_expr` 单元格弹出轻量定制浮层（一次性 / 每天 / 每周多选星期 / 固定间隔 + 时间选择），无需手敲表达式，底层仍存储可读文本。
4. **活文档与仪表盘联动**：
   - 可在周报活文档中通过已有 Phase 2 语法嵌入 `:::sheet-embed{path="ai-tasks.qtable.json" view="v_review"}:::` 与 `[[metric:ai-tasks.qtable.json#view=v_done&agg=count]]`，周报自动汇总本周 AI 自主完成的任务数与待审阅清单。

---

## 5. 防巨石模块化架构设计

严格遵守单文件 `< 400` 行上限，新能力全部独立建模块，仅在现有入口做极薄接线：

```text
brain/
├── scheduler.py                     # 仅扩展 weekly 解析 + 委托 sheet_row_agent 回调（<40 行增量）
├── memory/models.py                 # TaskType 增加 "sheet_row_agent"，ScheduleKind 增加 "weekly"
├── sheet/
│   ├── task_template.py             # AI 任务总控表模板工厂 & 列语义识别器
│   ├── task_schedule_sync.py        # 表行 ↔ SQLite 调度表幂等同步器 & 中文定时解析器
│   └── task_executor.py             # 行级自主执行编排、防重入锁、终态落盘活文档与安全回写
├── app/routes/
│   └── task_sheet_helpers.py        # /api/sheet/task/create_template, /run, /cancel, /history 路由辅助
└── tools/sheet/
    └── task_sheet_tools.py          # sheet_create_task_board, sheet_run_row_task, sheet_sync_schedules

sheet_web/src/
└── tasks/
    ├── task_controls.ts             # 行内「▶ 运行 / 停止」徽章、状态动画与执行历史区块
    └── schedule_picker.ts           # 轻量定时规则可视化选择器（Phase B）

shell_macos/Sources/QimingxingUI/
└── Core/Transport/
    └── BrainClient+TaskSheet.swift  # 创建任务表模板、触发/取消行级自主任务 REST 扩展
```

---

## 6. 分阶段实施路线与验收清单

### Phase A — MVP 闭环（核心调度 + 自主执行跑通）
- **后端**：
  - 扩展 `ScheduleKind`（补 `weekly`）与 `TaskType`（补 `sheet_row_agent`）。
  - 实现 `task_template.py`、`task_schedule_sync.py`、`task_executor.py` 与 `task_sheet_helpers.py`（`POST /api/sheet/task/template`、`POST /api/sheet/task/run`、`POST /api/sheet/task/cancel`）。
  - 在 `sheet_save` / `sheet_delete` 钩子接入自动调度同步；在 `TaskScheduler` 挂载 `on_sheet_row_trigger` 委托。
  - 注册 AI 工具 `sheet_create_task_board` 与 `sheet_run_row_task`。
- **前端与桌面端**：
  - 表格库「新建」下拉增加 **「新建 AI 自主任务表」**。
  - 任务表行首/状态列提供 **「▶ 运行」**（运行中显示脉冲状态与「■ 停止」），全部经由原生 `qmxSheet` 桥接调用。
- **验收标准**：
  - 一键建出任务表 → 填一行指令点「▶ 运行」→ 行状态变为 `执行中` → 后台完成自动生成活文档并回写 `产出文档` 芯片与 `待审阅` 状态 → 点击芯片可侧滑预览。
  - 填 `每 1 分钟` 并勾选 `启用定时` → 到点自动触发执行并回写；取消勾选或删行后不再触发。

### Phase B — 交互打磨与可视化体验
- 看板模式将卡片拖入「执行中」泳道自动触发自主执行。
- 落地 `schedule_picker.ts` 定时规则可视化浮层（告别手写表达式）。
- 行详情抽屉展示最近 10 次执行历史、耗时、产出文档链接与一键重试。
- 顺手合入 P0 视觉质感升级（表头类型图标、彩色状态/多选胶囊、自由表暗色模式 Token 修复）。

### Phase C — 进阶协同（依赖任务链 + 异常告警）
- 落地基于 `depends_on` (`relation`) 的 DAG 前置依赖自动唤醒与防环检测。
- 任务失败时支持自动重试策略（如最多重试 1 次）与仪表盘失败告警视图。
