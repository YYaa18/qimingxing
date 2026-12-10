---
kind: spec
status: current
applies_to: v2.4.0 + main
baseline: 133697e
last_verified: 2026-12-10
---

# 统一对话内核规格（Unified Conversation Kernel）

> 当前权威规格｜将 QuickEntry（悬浮条）与 Workspace（主工作区）收口为**同一对话的两个密度投影**，消除双表面割裂、全局清空失忆、历史文本拼接和滚动抢焦点。相关决策见 [ADR-0006](../adr/0006-unified-conversation-kernel.md)。

## 1. 核心定位与身份契约

- **双密度投影**：QuickEntry 是单轮高密度悬浮入口（支持展开本对话前 20 轮历史），Workspace 是完整多轮线程与产物沉淀工作台；两者读写同一套对话状态，不维护双份消息模型。
- **统一身份（`thread_id == session_id`）**：直接复用 SQLite `sessions` + `messages` 表与 `ContextBuilder` 的按 `session_id` L1 快照 / 迟滞水位线锚点，不引入额外映射表。
  - 新对话采用 `th_<12hex>` ID（如 `th_9f3c2a1b4e8d`）。
  - 历史无 `threadId` 的本地记录在端侧兼容分组为 `thread_yyyyMMdd`。
  - 表面局部 AI 抽屉（Live Sheet / Veins）使用 `surface_<kind>_<scope>` 临时线程 ID，绝不覆写主对话 `activeBrainThreadID`，也不混入默认对话列表。

## 2. 协议与后端契约

### 2.1 WebSocket Protocol v1.0 增量字段

事实源见 `protocol/models.py` 与导出的 `protocol.schema.json`：

- `InputTextPayload.thread_id: Optional[str] = None`：显式指定本轮所属线程；缺省或 `"default"` 时回退至最近活跃主线程。
- `InputActionPayload.thread_id: Optional[str] = None`：
  - `action == "thread_new"`：失效旧线程 L1 快照，在 SQLite 中创建/激活新线程（可选 `data.new_thread_id`、`data.title`、`data.archive_previous`），不破坏或隐藏其他线程。
  - `action == "thread_resume"`：激活目标线程并更新活跃时间。
  - `action == "clear_history"`：向后兼容别名；携带 `thread_id` 时仅归档并清空该线程，不波及兄弟线程。
- `OutputTurnStartPayload.thread_id: str = ""` 与 `OutputTurnEndPayload.thread_id: str = ""`：随开始/结束帧回传真实 `session_id`，确保断线重连与多端镜像归属准确。

### 2.2 Loopback REST API（`brain/app/routes/threads.py`）

历史拉取与线程管理走本地回环 REST，避免重型大历史帧阻塞 WS 流式通道：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /api/threads?limit=50&include_archived=false&include_ephemeral=false` | 列出线程摘要（标题、轮次、预览、更新时间、滚动摘要），默认排除 `surface_*`。 |
| `POST /api/threads` | 显式创建或激活线程。 |
| `GET /api/threads/{thread_id}?limit=200` | 返回线程元数据及按 `turn_id` 配对的 `turns[]`（含 `sources`、`media`、`cards`）。 |
| `PATCH /api/threads/{thread_id}` | 重命名 `title` 或切换 `archived` 状态（归档时失效 L1 快照）。 |

### 2.3 双入口与后台任务一致性

- 前台 `brain/hub/turns.py` 在回合开始即解析 `active_session_id = session.session_id`，并在 `ContextBuilder`、`UsageLedger`、Tool 执行上下文、以及 `@Worker` / `task_dispatch` 的 `source_session_id` 中统一透传。
- 后台 `brain/worker_runner.py` 沿用 `record.source_session_id`，保证跨线程派发的任务仍归属原对话。

## 3. 原生壳状态与共享 UI 组件

### 3.1 内核模型（`Core/Conversation/ConversationKernel.swift` + `WorkspaceStore.swift`）

- `ConversationThreadID`：`th_<12hex>` 生成、规范化与 `surface_*` 隔离判定。
- `WorkspaceHandoff(threadID, anchorTurnID, source)`：挂载在 `.qmxOpenWorkspace` 通知上，保持旧版 `String`（taskId）与 `nil` 载荷向后兼容。
- `ConversationTurnPhase`：`queued → thinking → tooling → streaming → completed | cancelled | error`。
- `ComposerDraft`：按 `threadID` 索引的共享草稿（`text`、`attachments`、`contextRefs`、`selectedSkillIDs`），QuickEntry 与 Workspace 实时双向同步。
- `StickyBottomScrollState`：24pt 贴底阈值状态机；用户上滑阅读历史时暂停自动跟随并展示未读提示，回到 24pt 内或点击「回到底部」恢复贴底。

### 3.2 共享对话组件（`Features/Conversation/`）

- `TurnStatusLane`：QuickEntry 与 Workspace 共用的单一状态轨道（活跃态、可折叠思考过程、完成摘要、中断/错误态）。
- `TurnActionBar`：统一的复制、沉淀（Live Doc / Smart Sheet）、赞踩反馈、时间与工作区跳转操作栏。
- `TurnRenderer`：统一封装 `StreamingAnswerContentView`（支持 `settledOnly` 直出已落定历史轮次，消除双套 Markdown 渲染分叉）。

## 4. 关键交互契约（H1–H5）

| 编号 | 场景 | 行为契约 |
| :--- | :--- | :--- |
| **H1** | QuickEntry → Workspace | 点击「工作区 →」发送 `WorkspaceHandoff(threadID, anchorTurnID, source: "quick_entry")`，Workspace 直接打开该线程并定位至对应轮次，不打断进行中的流式输出。 |
| **H2** | Workspace → QuickEntry | 在 Workspace 切换线程后呼出 QuickEntry（`⌥Space`），QuickEntry 立即投影该 `activeBrainThreadID` 的最新轮次与实时流状态。 |
| **H3** | 跨表面草稿同步 | QuickEntry 与 Workspace 对同一 `threadID` 共享 `ComposerDraft`，未发送文本、附件、引用与技能实时同步。 |
| **H4** | 新话题不失忆 | 触发 `⌘N` / 新建对话调用 `thread_new` 生成新线程，原有对话完整保留在 SQLite 与工作区，随时可切回续聊。 |
| **H5** | 浮条内联回顾 | 当前线程超过 1 轮时，QuickEntry 顶部提供可折叠「查看本对话历史（前 N 轮）」（最多 20 轮，使用 `TurnRenderer` 静态渲染 + 复制 + 定位到工作区）。 |
