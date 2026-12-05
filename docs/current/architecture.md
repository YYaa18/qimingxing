---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---

# 当前架构与模块边界

> 当前参考｜适用于 v2.1.0 与 main@f61a51d。实现以代码、测试和生成 Schema 为准。

## 1. 系统形态

启明星是单用户、本地优先的 macOS AI 桌面助手：

- SwiftUI 原生壳负责窗口、QuickEntry、Workspace、设置与 Host Capabilities。
- Python Brain 提供 FastAPI HTTP / WebSocket、模型路由、工具执行、记忆、Wiki、Sheet、Worker 与 Trace。
- Live Document 与 Smart Table 是两套离线单文件 Web Surface，由 WKWebView 承载并通过 JS bridge 通信。
- SQLite 保存消息、记忆、用量、任务、Trace 与提案；用户文档/表格以 Markdown 与 `.qtable.json` 保存在工作区。

## 2. 模块边界

| 模块 | 职责 | 事实源 |
| :--- | :--- | :--- |
| `protocol/` | Pydantic 信封、事件与 Payload 模型 | `protocol/models.py`、`protocol.schema.json` |
| `brain/hub/` | 前台 Turn、连接、审批、订阅旁路、WS 广播 | 代码与协议测试 |
| `brain/tools/` | 工具注册、风险分类、执行、审批、Worker mandate | `ToolRegistry`、`ToolExecutor` |
| `brain/task_runner.py`、`brain/worker_runner.py` | 后台任务、Ticket、Worktree、Verifier、交付 | 任务记录、Ticket 事件、Trace |
| `brain/telemetry/` | Span、有界异步写入、Digest、Distiller、提案 | SQLite `trace_spans` |
| `brain/memory/` | 三层记忆、用量、技能、Trace 存储 | SQLite WAL |
| `brain/wiki/`、`brain/sheet/` | Markdown Wiki 与智能表持久化 | 用户工作区文件 |
| `editor_web/`、`sheet_web/` | 两套 Web Surface | TypeScript 源码与 Vite bundle |
| `shell_macos/` | 原生 UI、WKWebView 桥接、Host Capabilities | Swift 源码 |
| `ui-catalog/` | UI 组件资产与 AI 使用契约 | `catalog.json`、`design-tokens.json` |

## 3. 关键数据流

### 前台对话

```text
SwiftUI / Senses
  → WebSocket Envelope
  → Hub Turn
  → Router / ToolExecutor
  → 模型与工具
  → output.* 事件
  → SwiftUI 渲染
```

### 后台 Worker

```text
task_dispatch / @Worker / 自动升级
  → BackgroundTaskRunner.submit
  → Ticket + 冻结 Mandate + WorkerSpec 快照
  → Git Worktree
  → ToolExecutor
  → Verifier / 可选 rework
  → ready_for_review
  → 用户 merge / revert
```

### Trace

```text
前台与 Worker 执行边界
  → TraceEmitter（内存 Span）
  → 有界队列
  → SQLite 批量写入 / 独立 WS dispatcher
  → REST / UI / Digest / Distiller
```

## 4. 权威优先级

1. 当前行为：代码、生成 Schema、测试。
2. 不可违反的工程约束：accepted ADR、`CODING_STANDARDS.md`。
3. 当前参考：`docs/current/`。
4. 设计理由：`docs/design-history/` 与 ADR。
5. 版本事实：`docs/releases/`。
6. 历史过程记录：`docs/archive/`。

代码与 accepted ADR 冲突时，必须显式记录并新建 issue/ADR，不能按文档修改时间静默裁决。
