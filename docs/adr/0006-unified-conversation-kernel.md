---
kind: adr
status: accepted
applies_to: v2.4.0 + main
baseline: 133697e
last_verified: 2026-12-10
---

# ADR-0006: Unified Conversation Kernel (`thread_id == session_id`)

## Status

Accepted (2026-12-10)

## Context

在 v2.4.0 之前，启明星的 QuickEntry（悬浮条）与 Workspace（主工作区）各自维护独立的对话视图与发送逻辑，导致五个结构性问题：

1. **后端单会话模型**：`SQLiteMemoryStore.get_or_create_active_session()` 假定全局仅有一个活跃会话，QuickEntry 的 `clearHistory()` 直接归档并清空全局上下文，造成「开新话题即失忆」。
2. **伪续聊文本注入**：Workspace 对非当天或非最新线程追问时，端侧手动拼接 `[延续 X 历史对话上下文]...` 纯文本塞进 prompt，污染消息展示且破坏真实滚动摘要与 KV-Cache 复用。
3. **跨表面失联**：QuickEntry 打开工作区仅发送空的 `.qmxOpenWorkspace`，无法定位到当前线程与轮次；两处输入框草稿完全隔离。
4. **阅读体验与渲染分叉**：Workspace 任意流式增量都会强行滚到底部，且与 QuickEntry 分别使用 `MarkdownMessageView` 和 `StreamingAnswerContentView`，状态栏与操作栏也各写一套。
5. **表面抽屉串台**：Live Sheet / Veins 侧边 AI 抽屉与主对话共享全局流，容易篡改主对话上下文。

## Decision

1. **统一线程与会话身份（`thread_id == session_id`）**
   - 直接复用 SQLite `sessions` 与 `messages` 表，为 `sessions` 增加向后兼容的 `title` 列，并允许多个 `status='active'` 线程并存。
   - `ContextBuilder` 的按 `session_id` 缓存 L1 快照与迟滞水位线天然获得按线程隔离，KV-Cache 前缀命中不受跨线程切换污染。
2. **Protocol v1.0 增量扩展 + Loopback REST 历史查询**
   - 在 `InputTextPayload`、`InputActionPayload`、`OutputTurnStartPayload`、`OutputTurnEndPayload` 增加可选 `thread_id` 字段，新增 `thread_new` / `thread_resume` 动作；`clear_history` 保留兼容语义并在携带 `thread_id` 时仅作用于单线程。
   - 历史列表、轮次加载、重命名与归档通过本地回环 REST `/api/threads` 完成，不向 WebSocket 引入大体积历史推送帧。
3. **单活跃回合约束与表面抽屉隔离**
   - 保持每条 WebSocket 连接同时仅有一个活跃流式回合的简洁契约；Live Sheet 与 Veins AI 抽屉使用 `surface_<kind>_<scope>` 临时线程 ID，不覆写主对话 `activeBrainThreadID`。
4. **端侧双投影共享内核与共享 UI 组件**
   - 在 `WorkspaceStore` 上收敛活跃线程、每线程 `ComposerDraft`、以及 `WorkspaceHandoff` 路由。
   - 抽出 `TurnStatusLane`、`TurnActionBar`、`TurnRenderer`（基于 `StreamingAnswerContentView` 的 `settledOnly` 静态直出路径）和 `StickyBottomScrollState`（24pt 贴底阈值）供 QuickEntry 与 Workspace 共用。

## Alternatives Considered

- **新建独立 `threads` 表并做 `thread_id ↔ session_id` 映射**：会与现有 `messages.session_id`、`background_tasks.source_session_id`、`usage_ledger.session_id` 和 `ContextBuilder` 缓存键产生双轨同步负担，被否决。
- **通过 WebSocket 推送完整线程历史（`output.thread_history`）**：大线程 JSON 帧会阻塞 WS 实时心跳与流式 delta，改为本地回环 REST `/api/threads` 更清晰且易缓存。
- **允许单 WS 连接并行跑多个 LLM 流**：显著增加 cancel/TTS/审批仲裁复杂度，当前单人桌面端收益有限，留待未来确有需求再评估。

## Consequences

- **正向**：QuickEntry 与 Workspace 成为同一对话的双密度投影（H1–H5 贯通），彻底移除端侧历史文本拼接，解决 Workspace 流式抢滚动，保持 100% Protocol v1.0 向后兼容。
- **代价**：端侧在启动连接后需通过 `/api/threads` 增量补水最近线程；`QuickEntryRootView` 保留独立轻量输入条以守护 GhostWrite / 语音 / 套索高度契约，仅在状态层共享 `ComposerDraft`。

## References

- [统一对话内核规格](../current/unified-conversation-kernel-spec.md)
- `protocol/models.py` / `protocol.schema.json`
- `brain/app/routes/threads.py`
- `shell_macos/Sources/QimingxingUI/Core/Conversation/ConversationKernel.swift`
