---
kind: adr
status: proposed
applies_to: v2.4.0+
baseline: v2.3.0
last_verified: 2026-12-08
---

# ADR-0005：连接器目录与事件驱动引擎（Connector Catalog & Event-Driven Triggers）

> 关联文档：[当前架构](../current/architecture.md)、[安全模型](../../SECURITY.md)、[Host Capability ADR](0001-host-capability-bridge.md)、[Surface ADR](0002-live-doc-workbench-and-surface-protocol.md)

## 1. 背景与问题（Context）

启明星当前（v2.3.0）已具备成熟的本地双核协同工作台（`live_doc` / `live_sheet` / `Veins`）、12/12 macOS Host Capabilities、SQLite WAL 三层记忆、后台 Worker 流水线与 Trace X-Ray 自进化闭环。但面向下一代 Personal Agent 工作机制，现有架构存在两个结构性短板：

1. **外部能力接入门槛过高**：第三方 SaaS 工具目前依赖用户手写 `config.yaml` 中的 `mcp_servers` 并自行维护凭据与安全白名单，缺乏统一的声明式目录、风险标注与一键 OAuth 体验。
2. **主动性局限于时间轮询**：`brain/scheduler.py` 仅支持基于时间表达式（`once` / `daily` / `weekly` / `interval`）的定时触发，无法响应外部状态变化（新文件落入目录、重要邮件抵达、Webhook 回调），导致 Worker 只能在“用户主动唤起”或“到点轮询”时运行。

## 2. 核心决策（Decision）

将**连接器目录（Connector Catalog）**与**事件驱动引擎（Event-Driven Engine）**合并为同一架构闭环，并确立四项顶层设计原则：

1. **连接器自带“认证 + 工具 + 事件”三合一清单**：在现有 `MCPClientManager`、`MCPOAuthCoordinator`、`brain/keychain.py` 与 Host Capabilities 之上新增声明式 `ConnectorManifest`。每启用一个连接器，同时注册其工具风险元数据与可订阅事件源。
2. **事件引擎独立于 `TaskScheduler`**：新增 `brain/triggers/` 子包，与 `brain/scheduler.py` 并列挂载于 `brain/main.py` 的 `lifespan` 中。`TaskScheduler` 继续专注时间调度，不承接事件总线职责。
3. **下游完全复用现有执行与协同底座**：事件分发统一复用 `BackgroundTaskRunner.submit()`、`Hub.broadcast_proactive_notice()` 与 `SheetTaskExecutor.trigger_row()`，自动继承 Ticket、Git Worktree 隔离、Trace X-Ray 与人工优先并发槽位。
4. **默认不可信与只降不升权限模型**：所有外部事件载荷默认按不可信数据处理，通过 `EventMandatePolicy` 强制覆写 `WorkerMandate` 能力上限，并用异步零缓存审批承接真实副作用。

## 3. 模块边界与依赖关系（Module Boundaries）

| 模块路径 | 归属 | 职责边界 | 严禁承担的职责 |
| :--- | :--- | :--- | :--- |
| `brain/connectors/` | 新增 | `ConnectorManifest` 加载与校验、目录注册表、启停生命周期、统一调用 `MCPClientManager` / `MCPOAuthCoordinator` / Keychain | 不直接执行事件轮询，不绕过 `ToolExecutor` 审批 |
| `brain/triggers/` | 新增 | `EventTriggerEngine`、`FileWatchAdapter` / `EmailPollAdapter` / `WebhookAdapter`、`TriggerGuard`（去重/频控/清洗/定界/降权）与 `EventDispatcher` | 不直接操作 LLM 推理循环，不修改 `WorkerSpec` 持久化配置 |
| `brain/app/routes/connectors.py` & `triggers.py` | 新增 | 目录查询、一键启停/OAuth 引导、规则 CRUD、受保护的 `/api/triggers/webhook/{trigger_id}` 入站端点与异步审批操作端点 | 不放宽非 Webhook 路由的 Host/Origin/CORS 门禁 |
| `brain/scheduler.py` | 现有 | 维持纯时间表达式调度（`reminder` / `llm_summary` / `sheet_row_agent` / `Data-RSI`） | 不堆砌文件监听、邮件拉取或 Webhook 逻辑 |
| `brain/task_runner.py` & `brain/worker.py` | 现有扩展 | 接受 `origin="event_trigger"` 与 `EventMandatePolicy` 降权覆写；支持异步长 TTL `waiting_approval` 挂起与显式恢复/失效 | 不允许事件载荷、技能或 `WorkerSpec` 突破降权上限 |
| `brain/memory/` | 现有扩展 | 在 SQLite WAL 新增 `connector_states`、`trigger_rules`、`trigger_events`、`trigger_cursors` 四张表 | 不在 SQLite 存储明文 API Key、OAuth Token 或 Webhook Secret |

## 4. 不可违反的安全红线（Security Invariants）

1. **回环网络边界不破**：Brain 继续仅绑定 `127.0.0.1` / `::1`。Webhook 路由 `/api/triggers/webhook/{trigger_id}` 必须校验每条规则独立存放在 Keychain 中的 HMAC-SHA256 签名（`X-QMX-Signature`）、5 分钟时间戳窗（`X-QMX-Timestamp`）、`Idempotency-Key` 与 `256 KB` 载荷上限。
2. **凭据与隐私路径硬拒绝**：`FileWatchAdapter` 强制继承 `SECURITY.md` 凭据黑名单（`.ssh/`、`.aws/`、`.kube/`、`.docker/config.json`、`config.yaml`、`.env` 等）与 `PrivacyGuard` 规则；凭据绝不写入 SQLite 或日志。
3. **随机 Nonce 定界与确定性清洗**：进入 `goal_prompt` 的邮件与 Webhook 载荷必须先经确定性清洗（剥离隐藏 HTML 节点、HTML 注释、零宽与 BiDi 控制符，按长度硬截断），再以每次任务随机生成的 12 位 hex Nonce 定界符包裹并附带首尾三明治指令重申。
4. **异步审批零缓存与重启不重放**：`origin.startswith("event_trigger")` 的任务，`approval_scope_key()` 恒返回 `None`；异步审批默认等待窗 `24h`，超时自动置为 `cancelled`（`approval_expired`）；用户拒绝后严禁重试同一操作；Brain 重启后所有 `waiting_approval` 任务保持挂起，绝不自动重放；单规则连续 3 次被拒自动熔断。
5. **不饿死人工前台任务**：事件触发的后台任务仅竞争 `BackgroundTaskRunner._semaphore` 后台池，严禁占用独立的 `_human_priority_semaphore` 人工优先槽位。

## 5. 演进里程碑（Rollout）

- **Milestone 1（PR 1–PR 5）**：统一底座 + `local_fs` / `macos_native` / `webhook` 本地事件与异步审批闭环。
- **Milestone 2**：Stitch v3.0 目录与规则管理视图、`email` 增量游标与首个协作 SaaS 连接器、`trigger_manage` 对话工具。
- **Milestone 3**：IM 双向网关（移动端事件回执与异步审批）与社区 Manifest 安全导入。
