---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---

# 启明星全链路可观测与模型自进化设计方案（QMX Trace & Evolution Spec）

- **状态**：已实施并通过验收（功能、性能门禁与真实模型 E2E）
- **日期**：2026-12-05；最后核对 2026-12-06
- **代码基线**：`f61a51d`
- **验收证据**：[准入微基准](../assets/trace-performance-baseline.json)、[确定性性能门禁](../assets/trace-deterministic-performance.json)、[真实模型 E2E](../assets/trace-real-model-e2e.json)
- **适用范围**：Python Brain（`brain/telemetry/`、`brain/tickets/`、`brain/tools/`、`brain/memory/`、`brain/workers/`、`brain/app/routes/`）与 macOS 原生壳（`shell_macos/Sources/QimingxingUI/Features/Workspace/`、`Features/Workers/`）

---

## 1. 背景与设计目标

启明星的任务通常经由前台 Router 接收，再通过直接响应、订阅旁路、`@Worker` 直派、工具调用或 2 步自动升级派发给后台专职 Worker 执行，期间涉及多轮模型推理、并行/串行工具调用、权限审批、实时纠偏（Steer）、Verifier 校验与 Git Worktree 合并。

本方案构建一套**双消费方**的全链路可观测与自进化底座：

1. **面向用户与前端（透明可视化）**：提供低侵入、可实时推流、可回放的因果追踪 API，让每一次派发、耗时、Token 成本、绕路与踩坑过程完全透明。
2. **面向模型与进化引擎（可观测、可自愈、可进化）**：把原始执行轨迹压缩为严格控预算、结构化的“踩坑摘要”，让模型在返工、排障与后续同类任务中直接看见并避开历史坑点，并基于真实 7 天数据提出可量化验证、可回滚的 Worker 配置优化提案。

### 不可妥协的工程原则

- **零阻塞主链路**：任何 Trace 落盘、索引写入或异步提炼失败都必须被 `try/except` 隔离，只打调试/告警日志，绝不抛出异常中断任务执行。
- **强制脱敏与截断**：所有 `summary`、`input_preview`、`output_preview` 在落盘和上送前必须经过 `config.redact_secrets()`，且单字段预览不超过 400 字符。
- **生产与试跑严格隔离**：Dry-Run 沙盒试跑同样产生 Trace 供调试透视，但通过 `run_mode="dry_run"` 与正式任务（`run_mode="prod"`）彻底隔离，绝不污染 7 天健康统计、避坑记忆与优化提案。
- **进化必须人工拍板且可量化回滚**：系统自动生成的 `worker.yaml` 优化提案必须经用户点击**确认应用**后才写入 Git，并记录 `applied_at` 与 `applied_git_commit`，支持改动前后 7 天效果对照与一键回滚。
- **性能不回归是硬验收条件**：Trace 主链只允许内存 Span 创建与有界入队；禁止同步落盘、无界队列、逐 Token 埋点和阻塞式 UI 推送。任何 Trace 故障都不得影响任务成功率与关键路径延迟。

### 1.1 性能预算与热路径约束

| 指标 | 硬性预算 |
| :--- | :--- |
| 单工具 Span 额外耗时 | p95 < 1ms |
| 单轮模型边界额外耗时 | p95 < 2ms |
| 典型长任务总延迟增加 | < 1% |
| 短任务总延迟增加 | p95 < 20ms |
| Token 流式输出 | 不产生逐 Token Trace |
| Trace 内存占用 | 有界队列，默认最多 10,000 条或 8MB |
| UI 断开或慢客户端 | 不得降低 Worker 执行性能 |
| SQLite / events.jsonl / WebSocket | 全部脱离任务主链异步执行 |

**强制热路径规则：**

1. 主链仅执行 `new_span()`、字段填充、脱敏截断和有界 `put_nowait()`；禁止 `await` 磁盘或网络。
2. SQLite 采用批量写入（建议每 100ms 或最多 100 条刷新一次），`events.jsonl` 使用缓冲追加，禁止每个事件同步 `fsync`。
3. WebSocket 使用独立有界 dispatcher；慢客户端可以断开或丢弃非关键预览，不能阻塞任务。
4. 不对 Token delta 建 Span；只在模型轮次开始/结束、工具开始/结束和关键状态切换时埋点。
5. 队列满时按“长预览 → 非关键辅助 Span → 关键生命周期 Span”顺序降级；关键 Span 不得因 UI 推送失败而丢失。
6. `trace_inspect` 仅允许返工、排障或失败恢复场景调用，普通顺利任务不得进入查询路径。
7. Trace 写入失败只累加 `trace_dropped` / `trace_error` 计数并记录调试日志，绝不改变任务结果。

### 1.2 异步架构与背压

```text
任务主链
  └─ 创建 Span（内存，同步，微秒级）
       └─ 有界 Queue（满时降级）
            ├─ Batch Writer → SQLite trace_spans
            ├─ Buffered Writer → events.jsonl
            └─ WS Dispatcher → 当前订阅客户端
```

- 队列必须同时限制条数与字节数，并按 `run_mode`、`trace_id` 保持写入顺序。
- 后台 writer 批量提交，避免每个 Span 一次事务；单一慢消费者不得阻塞其他消费者。
- 进程退出时允许有界 flush（建议最多 2 秒），超时未落盘部分记录丢弃计数，不无限等待。
- Trace 关闭时主链开销应接近零；不得创建后台任务或队列。

### 1.3 性能验收方法

1. **微基准**：10,000 个 Span 的创建、脱敏、序列化和入队，记录 p50/p95/p99。
2. **确定性对比**：Mock Router + 20 次工具调用，分别开启/关闭 Trace，对比总耗时、RSS、队列峰值和丢弃数量。
3. **真实模型对比**：复用真实 Worker E2E，各运行 3 次取中位数；真实模型方差较大，仅作为宏观补充，不作为唯一门禁。
4. **故障注入**：模拟 SQLite 写失败、events.jsonl 写失败、WS 慢客户端和队列打满，任务结果与关键路径延迟不得恶化。
5. **门禁**：任一硬预算不达标即阻断合入；性能报告与测试代码一同进入仓库。

首版准入微基准见 [`docs/assets/trace-performance-baseline.json`](../assets/trace-performance-baseline.json)：10,000 Span 入队 p95 约 0.032ms、p99 约 0.083ms，NullEmitter p95 约 0.0002ms。确定性 20 工具基准见 [`docs/assets/trace-deterministic-performance.json`](../assets/trace-deterministic-performance.json)：中位延迟差 -0.117%，零丢弃。真实模型 E2E 见 [`docs/assets/trace-real-model-e2e.json`](../assets/trace-real-model-e2e.json)：6 次功能验收全部通过，但真实模型方差较大，`<1%` 门禁以确定性基准为准。

---

## 2. 统一因果模型（`brain/telemetry/models.py`）

### 2.1 `trace_id` 串联规则

- 前台每一轮对话（`turn_id`）生成一个全局唯一的 `trace_id = f"trc_{turn_id}"`。
- 若该轮对话通过 `task_dispatch`、`@Worker` 直派或 `escalate_after_steps` 自动升级创建了后台 Ticket，子 Ticket 继承同一个 `trace_id`。
- 由此，前台意图路由、后台 Worker 执行、Verifier 校验、Git 交付全部挂载在同一棵因果树下。

### 2.2 `TraceSpan` 字段定义

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `span_id` | `str` | 唯一节点 ID（`spn_<12位hex>`） |
| `parent_span_id` | `Optional[str]` | 父节点 ID；并行只读工具的 `parent_span_id` 统一指向同一轮 `model_turn` 的 `span_id`，形成扇出树 |
| `trace_id` | `str` | 全链路因果 ID |
| `ticket_id` | `str` | 关联的后台 Ticket ID（纯前台短对话为空字符串） |
| `turn_id` | `str` | 前台对话轮次 ID |
| `origin_turn_id` | `str` | 触发本轮执行的前台 turn_id；后台执行保留此值，现有运行时 `turn_id=task_id` 语义不变 |
| `session_id` | `str` | 会话 ID |
| `branch` | `str` | 树分支名（默认 `"main"`，`fork_from` 返工时切换新分支名） |
| `run_mode` | `Literal["prod", "dry_run"]` | 区分正式执行与沙盒试跑 |
| `phase` | `Literal["router", "dispatch", "execute", "verify", "deliver"]` | 任务生命周期阶段 |
| `component` | `str` | 组件标识，如 `router`、`executor`、`tool:shell`、`verifier`、`git_engine`、`watchdog` |
| `worker_slug` | `str` | 执行 Worker 标识（前台路由为空或 `"router"`） |
| `outcome` | `Literal["ok", "error", "blocked", "denied", "wasted", "retried"]` | 执行结果分类 |
| `pitfall_code` | `Optional[PitfallCode]` | 踩坑枚举标签，正常执行为 `None` |
| `started_at` | `float` | Unix 时间戳（秒） |
| `duration_ms` | `int` | 节点耗时（毫秒） |
| `prompt_tokens` | `int` | 输入 Token 数 |
| `cached_tokens` | `int` | 缓存命中 Token 数 |
| `completion_tokens` | `int` | 输出 Token 数 |
| `estimated_cost_cny` | `float` | 估算费用（人民币） |
| `summary` | `str` | 人类与模型可读的一句话摘要（≤ 160 字，已脱敏） |
| `input_preview` | `str` | 关键入参预览（≤ 400 字，已脱敏） |
| `output_preview` | `str` | 关键输出或报错预览（≤ 400 字，已脱敏） |
| `artifact_ref` | `str` | 关联文件路径或 `git_commit` |
| `injected_skill_ids` | `List[str]` | 本次执行注入的避坑技能 ID 列表（用于后续疗效追踪） |
| `resolved` | `bool` | 该踩坑是否已在同一 Trace 内被修复/自愈 |
| `recovery_span_id` | `str` | 修复该踩坑的 Span ID；未自愈为空字符串 |
| `is_abandoned` | `bool` | 该节点是否属于被 `fork_from` 放弃的分支 |

### 2.3 对 `TicketEvent` 的向后兼容扩展

在 `brain/tickets/models.py` 的 `TicketEvent` 中增加可选字段（均带默认值，确保历史 `events.jsonl` 反序列化 100% 兼容）：

- `trace_id: str = ""`
- `span_id: str = ""`
- `origin_turn_id: str = ""`
- `phase: Optional[str] = None`
- `outcome: Optional[str] = None`
- `pitfall_code: Optional[str] = None`
- `metrics: Dict[str, Any] = Field(default_factory=dict)`（存放 `duration_ms`、Token、费用等）

---

## 3. 9 类固定踩坑标签（`pitfall_code`）与确定性判定规则

所有踩坑标签在运行现场通过确定性规则自动打标，**零额外 LLM 调用成本**：

| `pitfall_code` | 自动触发条件（对应现有代码信号） |
| :--- | :--- |
| `TOOL_SCHEMA_ERROR` | 工具未注册、参数 JSON 解析失败、或模型吐出未解析的 DSML（`parse_dsml_tool_calls` / `UNPARSED_DSML_TOOL_CALL`） |
| `PATH_MANDATE_VIOLATION` | 被 `validate_tool_allowed` 或 `check_argument_narrowing` 拦截（路径越界或参数超出收窄约束） |
| `SAFETY_BLOCKED` | 命中 `tool.classify_risk(args) == "blocked"` 系统安全红线 |
| `APPROVAL_DENIED` | `request_approval` 被用户拒绝或审批超时 |
| `LOOP_REPEAT` | 同一工具连续报错 2 次触发 `circuit_breaker`，或同参数重复空转 |
| `VERIFIER_REJECT` | 确定性 Verifier 或模型 Verifier 打回交付物并要求返工 |
| `DETOUR_WASTE` | 触发 `TicketStore.fork_from()` 放弃旧分支、触顶 `max_steps`，或因实时 `Steer` 跳过同轮后续工具 |
| `CONTEXT_OVERFLOW` | `ToolExecutor._fold_old_tool_outputs()` 或 `_truncate_tool_outputs_to_fit()` 强制折叠/截断上下文 |
| `GIT_CONFLICT` | `GitEngine` 在 merge / apply / revert 过程中发生冲突或失败 |

> 注：实现时将 `CONTEXT_OVERFLOW` 与 `GIT_CONFLICT` 作为独立枚举值保留，共 9 个精确编码，避免后续统计混淆两类根因。

---

## 4. 双层存储、SQLite Schema 与保留策略

### 4.1 双层落盘策略

- **SQLite 是完整 Trace 事实源**：所有 `TraceSpan`（含脱敏预览）异步批量写入 `trace_spans`，API、统计、Digest、Distiller 与 UI 均从 SQLite 读取。
- **`events.jsonl` 仅保留 Ticket 生命周期与审计事件**：Ticket 创建、状态变化、Steer/Follow-up、Verifier 结论、fork、merge/revert 等继续追加；它不承担高频 Span 落盘，避免同步磁盘 I/O 进入任务主链。
- 纯前台短对话与后台任务使用同一 SQLite Span 模型；后台任务通过 `ticket_id/trace_id` 关联，纯前台 `ticket_id` 为空字符串。
- Trace 默认保留 30 天，不进入备份 snapshot；`worker_proposals` 长期保留。

### 4.2 SQLite 新增表结构（`brain/memory/schema.py`）

```sql
CREATE TABLE IF NOT EXISTS trace_spans (
    span_id TEXT PRIMARY KEY,
    parent_span_id TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    origin_turn_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT 'main',
    run_mode TEXT NOT NULL DEFAULT 'prod',
    phase TEXT NOT NULL,
    component TEXT NOT NULL,
    worker_slug TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'ok',
    pitfall_code TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    summary TEXT NOT NULL DEFAULT '',
    artifact_ref TEXT NOT NULL DEFAULT '',
    injected_skill_ids_json TEXT NOT NULL DEFAULT '[]',
    resolved INTEGER NOT NULL DEFAULT 0,
    recovery_span_id TEXT NOT NULL DEFAULT '',
    is_abandoned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trace_spans_trace_time
    ON trace_spans(trace_id, created_at ASC);

CREATE INDEX IF NOT EXISTS idx_trace_spans_worker_pitfall_time
    ON trace_spans(run_mode, worker_slug, pitfall_code, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_trace_spans_ticket
    ON trace_spans(ticket_id, created_at ASC);

CREATE TABLE IF NOT EXISTS worker_proposals (
    proposal_id TEXT PRIMARY KEY,
    worker_slug TEXT NOT NULL,
    pitfall_code TEXT NOT NULL,
    title TEXT NOT NULL,
    rationale TEXT NOT NULL,
    patch_json TEXT NOT NULL DEFAULT '{}',
    evidence_trace_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending', -- pending | applied | dismissed | reverted
    before_metrics_json TEXT NOT NULL DEFAULT '{}',
    after_metrics_json TEXT NOT NULL DEFAULT '{}',
    applied_git_commit TEXT NOT NULL DEFAULT '',
    base_git_commit TEXT NOT NULL DEFAULT '',
    reverted_git_commit TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    applied_at REAL NULL,
    reverted_at REAL NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_worker_proposals_slug_status
    ON worker_proposals(worker_slug, status, created_at DESC);
```

### 4.3 数据保留策略

- `trace_spans` 默认保留 **30 天**，由 `SQLiteMemoryStore` 在启动及每日定时维护中自动清理 `created_at < now - 30 * 86400` 的过期记录。
- `worker_proposals` 长期保留（体量极小），用于追溯历史进化记录与前后对照。

---

## 5. 核心埋点矩阵（第 1 步）

通过给 `ToolExecutionContext` 增加可选字段 `trace_emitter: Optional[TraceEmitter] = None`，无侵入挂接以下 5 处边界：

| 文件 | 记录阶段 (`phase`) | 记录内容 |
| :--- | :--- | :--- |
| `brain/hub/turns.py` | `router` | 前台对话开始、意图路由结果、`mode="owner"` 订阅旁路命中、`@Worker` 直派命中、升级移交决策 |
| `brain/tools/executor.py` | `execute` | 每轮 `model_turn`（耗时 + `LLMUsage`）、每个工具调用（正常/报错/越权/红线/拒审/熔断/并行扇出/Steer 跳过/上下文折叠） |
| `brain/task_runner.py` | `dispatch` / `deliver` | Ticket 创建（绑定 `trace_id`）、Worktree 分配、最终交付状态与产物路径 |
| `brain/worker_runner.py` & `brain/worker_verifier.py` | `verify` | 确定性 Verifier 与模型 Verifier 校验结论、打回原因、`rework_count`、`fork_from` 分支切换 |
| `brain/git_engine.py` | `execute` / `deliver` | checkpoint commit、merge、conflict（打 `GIT_CONFLICT`）、revert |

---

## 6. 对外 API 与实时推送契约（第 2 步，`brain/app/routes/traces.py`）

全部路由仅绑定本地 loopback，保持与 `/api/workers` 一致的安全边界。

### 6.1 WebSocket 实时事件

沿用现有 `make_envelope("brain", "trace.span_event", payload, turn_id=...)`：
- 在关键阶段切换与工具调用完成时推送精简 `TraceSpan`（不含长预览，仅含 `span_id`、`parent_span_id`、`trace_id`、`ticket_id`、`phase`、`component`、`outcome`、`pitfall_code`、`duration_ms`、`summary`）。

### 6.2 REST 接口

| 方法与路径 | 用途 |
| :--- | :--- |
| `GET /api/traces/{trace_id}?include_abandoned=true` | 返回整棵因果树（主链 + 可选已放弃分支）及汇总指标 |
| `GET /api/traces/by-task/{task_id}` | 按任务/Ticket ID 直接反查对应 `trace_id` 与完整因果树 |
| `GET /api/traces/{trace_id}/pitfalls` | 仅返回踩坑节点、触发次数与根因摘要 |
| `GET /api/traces/analytics?window=7d&worker_slug=...` | 仅统计 `run_mode="prod"`：成功率、平均步数、平均耗时/Token、Top 踩坑分布、按工具失败率 |
| `GET /api/workers/{slug}/proposals` | 列出该 Worker 的待处理/已应用优化提案（含前后 7 天对照指标） |
| `POST /api/workers/{slug}/proposals/{proposal_id}/apply` | 用户确认应用提案：修改 `workers/<slug>/worker.yaml`，Git 提交并记录 `applied_git_commit` 与 `before_metrics_json` |
| `POST /api/workers/{slug}/proposals/{proposal_id}/dismiss` | 忽略该提案 |
| `POST /api/workers/{slug}/proposals/{proposal_id}/revert` | 按 `applied_git_commit` 一键回滚 `worker.yaml` |

**分页与响应约束：**

- `GET /api/traces/{trace_id}` 支持 `limit=50..200` 与 `cursor`；cursor 使用 `(created_at, span_id)` 稳定排序。
- 响应包含 `spans`、`summary`、`abandoned_branches`、`next_cursor`；每个 Span 显式返回 `resolved/recovery_span_id/is_abandoned`。
- `trace.span_event` 精简事件补充 `started_at/branch/worker_slug`，避免前端实时排序和分支展示缺字段。
- Worker 列表统计直接包含 `top_pitfalls`，UI 不得对每个 Worker 单独请求 analytics。
- 提案响应包含 `before_yaml/after_yaml/unified_diff`，前端无需自行合成 Diff。

---

## 7. 模型自观测与自动进化闭环

### 7.1 控预算摘要器（`brain/telemetry/digest.py`）

纯函数 `build_model_trace_digest(spans, *, budget_tokens=1500, focus="pitfalls") -> str`：
- **概览头**：任务结果、总步数、总耗时、总 Token 与缓存命中率。
- **踩坑归类**：按 `pitfall_code` 聚合（工具名、关键入参、报错/拦截原因、浪费步数）。
- **分支对照**：当存在 `fork_from` 或 Verifier 返工时，并排输出“被放弃分支失败点”与“最终分支通过方式”。
- **硬预算控制**：使用现有 `estimate_tokens()` 逐段裁剪，绝不超预算。

### 7.2 两个模型自观测入口

1. **主动查（只读工具 `trace_inspect`）**：
   - 开放给 Router 与排障类 Worker，支持查询单次任务踩坑摘要或指定 Worker 近 7 天 Top 踩坑统计。
   - **防递归与安全护栏**：严格只读、全走脱敏摘要（≤ 1500 tokens）；单次任务内最多调用 **2 次**；`trace_inspect` 自身 Span **不参与** `PitfallDistiller` 提炼。
2. **被动喂（接入 `brain/worker_watchdog.py` 与 Verifier 返工）**：
   - Worker 触发返工或被 Watchdog 纠偏唤醒时，自动注入一段 **≤ 800 tokens 的前情避坑简报**，明确指出刚踩过的坑，避免重复撞墙。

### 7.3 异步避坑提炼器（`brain/telemetry/distiller.py`）

- **触发时机**：仅在 `run_mode="prod"` 任务彻底交付后，通过 `asyncio.create_task` 在后台异步执行，绝不拖慢用户收到结果；按 `ticket_id` 幂等去重（同一任务只提炼一次）。
- **高价值筛选**：仅对**“先踩坑、最终改对并成功交付”**的任务调用一次现有路由中的廉价小模型槽位；普通无坑任务零调用。
- **防幻觉与去重**：
  - 小模型只读 `build_model_trace_digest()` 输出，强制返回严格 JSON（`trigger_pattern`、`pitfall_code`、`wrong_action`、`correct_action`、`confidence`）；解析失败或置信度不足直接降级/丢弃。
  - 按 `(worker_slug / tool_name, pitfall_code)` 查询现有 `memory_skills` 表，命中同类则合并写入 `anti_patterns_json`（上限 5 条）并累加计数，不无限膨胀。
- **疗效追踪与衰变**：每次任务注入避坑技能时在 `TraceSpan.injected_skill_ids` 记录技能 ID；后续统计若注入后同类坑持续下降则提升 `success_count`，若连续注入仍频繁复发则降权淘汰。

### 7.4 Worker 优化提案与前后对照

- 定期/任务后检查 `trace_spans`（仅 `prod`）：当某 Worker 近 7 天同类 `pitfall_code` 达到阈值（如越权 ≥ 3 次或单工具参数报错率 > 30%），生成结构化 `worker_proposals`（建议补充 `instructions`、`mandate` 路径或调整 `thinking_effort`）。
- 必须由用户点击**确认应用**才改写 `workers/<slug>/worker.yaml` 并提交 Git。
- 应用满观察窗口（或实时对比）后，计算**改动前 7 天 vs 改动后 7 天**的同类坑发生率、平均步数与单次成本；若指标劣化则在界面高亮提醒，支持一键 `git revert`。

---

## 8. macOS 可视化设计（第 3 步）

保持轻量克制，不新增独立顶层页面，融入现有两个高频界面：

1. **任务详情页“执行透视镜”（`shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+TaskAndArtifactDetail.swift`）**：
   - 默认折叠为一行状态胶囊（示例：`12 步 · 18.4s · 2 次踩坑已自愈`）；当任务**失败或存在未自愈踩坑**时自动展开。
   - 展开后按阶段（路由 / 执行 / 校验 / 交付）展示时间线，红/黄高亮踩坑节点，支持切换“仅看踩坑”与“展开已放弃分支”。
2. **专职代理中心“7 天健康体检”（`shell_macos/Sources/QimingxingUI/Features/Workers/WorkersCenterView.swift`）**：
   - 在现有 7 天统计卡片补充“高频踩坑 Top 3”标签。
   - 若存在 `pending` 优化提案，在工作台顶部展示轻量提示条，支持查看 `worker.yaml` 改动 Diff，点击“确认应用”或“忽略”；已应用提案支持查看前后 7 天对比与一键回滚。

---

## 9. 分步实施路线与验收清单

### 第 1 步：底座、索引与摘要器（零 UI 改动、零提示词改动）
- 新增：`brain/telemetry/__init__.py`、`models.py`、`emitter.py`、`digest.py`、`tests/test_telemetry_step1.py`
- 修改：`brain/tickets/models.py`、`brain/memory/schema.py`、`brain/memory/sqlite_store.py`、`brain/tools/base.py`、`brain/hub/turns.py`、`brain/tools/executor.py`、`brain/task_runner.py`、`brain/worker_runner.py`、`brain/worker_verifier.py`、`brain/git_engine.py`
- 验收：因果串联、9 类坑确定性打标、并行扇出树、脱敏截断、容错不中断主链、30 天清理、Dry-Run 隔离、`digest` 预算控制、既有 619+ Python 回归全绿；同时通过第 1.3 节全部性能门禁。

### 第 2 步：API、自观测与进化闭环
- 新增：`brain/app/routes/traces.py`、`brain/telemetry/distiller.py`、`brain/telemetry/proposals.py`、`brain/tools/trace_tools.py`、`tests/test_telemetry_step2.py`
- 修改：`brain/main.py`、`brain/hub/core.py`、`brain/worker_watchdog.py`、`brain/worker_runner.py`
- 验收：REST 与 WS 推送、`trace_inspect` 限次防递归、Watchdog/Verifier 简报注入、异步小模型提炼与 `memory_skills` 去重合并、提案确认应用与 Git 回滚闭环；`trace_inspect` 单次查询 p95 < 50ms，Distiller/提案生成不得进入交付关键路径。

### 第 3 步：macOS 原生可视化
- 新增：`shell_macos/Sources/QimingxingUI/Features/Workers/TraceModels.swift`、`BrainClient+Traces.swift`、`TaskTraceXRayView.swift`、`shell_macos/Tests/QimingxingTests/TraceModelsTests.swift`
- 修改：`WorkspaceRootView+TaskAndArtifactDetail.swift`、`WorkersCenterView.swift`、`WorkersStore.swift`
- 验收：`swift build && swift test` 全绿，任务详情折叠/自动展开交互与提案确认/回滚交互验证通过；Trace 列表分页与虚拟化不得造成主线程长任务，UI 轮询/推送不得进入 Worker 执行链。
