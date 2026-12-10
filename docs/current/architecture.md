---
kind: reference
status: current
applies_to: v2.4.0+
baseline: 4d83eb9
last_verified: 2026-12-10
---

# 当前架构与模块边界

> 当前参考｜适用于 v2.4.0+ 与 `feat/plugin-store@4d83eb9`。实现以代码、测试和生成 Schema 为准。

## 1. 系统形态

启明星是单用户、本地优先的桌面 AI 助手（当前以 macOS 为主发行平台，后端 OS 边界通过 `brain/platform/` 与 `brain/keychain.py` 抽象，面向 Windows 迁移就绪）：

- SwiftUI 原生壳负责窗口、QuickEntry、Workspace、设置（含故障切换与重试配置）、Trace X-Ray / 提案门禁视图与 Host Capabilities。
- Python Brain 提供 FastAPI HTTP / WebSocket、多模型路由与故障切换、工具执行、记忆、Wiki、Sheet、模块化 Worker 与 Trace 演进闭环。
- Live Document 与 Smart Table 是两套离线单文件 Web Surface，由 WKWebView 承载并通过 JS bridge 通信。
- SQLite 保存消息、记忆、用量、任务、Trace 与提案；`models.db`（配合 Keychain / Windows DPAPI）保存服务商、能力、槽位路由与故障切换策略；用户文档/表格以 Markdown 与 `.qtable.json` 保存在工作区。

## 2. 模块边界

| 模块 | 职责 | 事实源 |
| :--- | :--- | :--- |
| `protocol/` | Pydantic 信封、事件与 Payload 模型 | `protocol/models.py`、`protocol.schema.json` |
| `brain/hub/` | 前台 Turn、连接、审批、订阅旁路、WS 广播 | 代码与协议测试 |
| `brain/model_config_store.py`、`brain/llm/` | 服务商与模型目录、槽位路由、`fallback_slots` 与指数退避重试持久化 | `models.db`、`config_io.py`、`streaming.py` |
| `brain/tools/` | 工具注册、风险分类、执行、审批、渐进式工具装卸、Worker mandate、只读 `subagent_explore`、统一大输出 Spill 与 Python 沙箱 PTC | `ToolRegistry`、`ToolExecutor`、`ObservationStore`、`ptc_ipc.py` |
| `brain/plugins/` | 统一插件包、不可变代际、可逆 Fiber、类型化 Hook、Scope、Tier-1 沙箱桥与确定性卡片动作 | `qmx-plugin.yaml`、`current.json`、`PluginHookBus`、`CardActionRegistry` |
| `brain/plugin_store.py`、`brain/app/routes/plugin_store.py` | 官方 DSH 兼容插件商店目录缓存、安全下载、双重 digest 校验与在线 prepare | 官方 `catalog.json`、GitHub Release Asset、现有 `PluginKernel.prepare/commit` |
| `brain/task_runner.py`、`brain/worker_runner.py`、`brain/worker_stages/` | 后台任务编排与阶段流水线：`plan`、`execute`、`verify`、`archive`、`checkpoint`（Step-N 断点续跑） | 任务记录、Ticket 事件、Checkpoint 快照、Trace |
| `brain/platform/`、`brain/keychain.py` | 跨平台 OS 抽象边界：沙箱（`sandbox/`）、本地能力适配（`adapters.py` / `windows_adapter.py`）、目录契约（`paths.py`）、进程分离/终止（`process.py`）、macOS Keychain / Windows DPAPI 凭据存储 | 平台适配与沙箱单测 |
| `brain/telemetry/` | Span、有界异步写入、缓存命中率汇总（`cache_hit_ratio`）、Digest、Distiller、避坑用例脱敏导出与 Dry-Run 回归门禁（`eval_export.py`）、提案生命周期，以及最小插件组件健康注册表 | SQLite `trace_spans`、`ComponentRegistry`、`brain/app/routes/{traces,health}.py` |
| `brain/memory/` | 三层记忆、用量、技能、Trace 存储 | SQLite WAL |
| `brain/wiki/`、`brain/sheet/` | Markdown Wiki 与智能表持久化 | 用户工作区文件 |
| `editor_web/`、`sheet_web/` | 两套 Web Surface | TypeScript 源码与 Vite bundle |
| `shell_macos/` | 原生 UI、WKWebView 桥接、Host Capabilities、Trace X-Ray 与提案回归门禁交互 | Swift 源码 |
| `ui-catalog/` | UI 组件资产与 AI 使用契约 | `catalog.json`、`design-tokens.json` |

## 3. 关键数据流

### 前台对话与模型故障切换

```text
SwiftUI / Senses
  → WebSocket Envelope
  → Hub Turn
  → LLMRouter（models.db 槽位路由 + fallback_slots + 指数退避重试，首 Token 发出后禁重放）
  → ToolExecutor（渐进式工具装卸与审批）
  → output.* 事件
  → SwiftUI 渲染
```

### 后台 Worker（阶段流水线）

```text
task_dispatch / @Worker / 自动升级
  → BackgroundTaskRunner.submit
  → Ticket + 冻结 Mandate + WorkerSpec 快照 + Git Worktree
  → worker_stages.plan（显式规划 / 动态重规划）
  → worker_stages.execute（ToolExecutor + checkpoint Step-N 持久化 + 可选只读 subagent_explore 扇出）
  → worker_stages.verify（确定性验收 / 语义复核 / 有限 rework）
  → worker_stages.archive（受 mandate 约束的自动沉淀） / ready_for_review
  → 用户 merge / revert
```

### Trace 与演进回归门禁

```text
前台、Worker 与 Subagent 执行边界
  → TraceEmitter（内存 Span，含父子 parent_span_id 与缓存统计）
  → 有界队列
  → SQLite 批量写入 / 独立 WS dispatcher
  → REST（summary 含 cache_hit_ratio / POST /api/traces/{id}/export-eval）
  → Distiller & ProposalService（POST .../regression-gate Dry-Run 预检 / apply 门禁阻断）
  → SwiftUI TaskTraceXRayView & WorkerProposalDiffSheet
```

## 4. 权威优先级

1. 当前行为：代码、生成 Schema、测试。
2. 不可违反的工程约束：accepted ADR、`CODING_STANDARDS.md`。
3. 当前参考：`docs/current/`。
4. 设计理由：`docs/design-history/` 与 ADR。
5. 版本事实：`docs/releases/`。
6. 历史过程记录：`docs/archive/`。

代码与 accepted ADR 冲突时，必须显式记录并新建 issue/ADR，不能按文档修改时间静默裁决。
