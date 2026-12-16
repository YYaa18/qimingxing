# 启明星文档中心

> 最后核对：2026-12-07
> 最新发布版：**v2.3.0**
> 当前代码基线：**v2.3.0**，包含脉络（Veins）知识图谱工作区、活文档与智能表深度升级、交互式 UI Surface 及统一原生控件体系。

本目录同时服务两类读者：

- **当前开发者与 AI**：从 `current/`、`adr/`、`agents/` 进入，判断现在应该怎么做。
- **产品与工程研究者**：从 `design-history/`、`releases/`、`archive/` 进入，理解系统为什么演变成今天这样。

历史文档不删除、不改写事实，只明确标注适用版本与状态。

## 按任务导航

| 任务 | 首选入口 |
| :--- | :--- |
| 了解系统全貌 | [当前架构](current/architecture.md)、根目录 [README](../README.md)、[GLOSSARY](../GLOSSARY.md) |
| 修改协议或宿主桥接 | [Host Capabilities](current/protocol-host-capabilities.md)、[Surface](current/protocol-surface.md)、[Smart Table](current/protocol-sheet.md)、相关 ADR |
| 修改模型或 Provider | [DeepSeek](current/deepseek-api-adaptation.md)、[Gemini](current/gemini-api-adaptation.md)、[公共语音架构](adr/0004-provider-agnostic-voice.md) |
| 修改 Worker、Trace、Evolution | [当前行为摘要](current/workers-and-trace.md)、[完整规格](current/trace-observability-evolution-spec.md)、[Agent 指南](agents/trace-observability.md) |
| 设计或评审能力测试 | [Agent harness 测试方法研究](current/agent-harness-testing-research.md)、[长任务商业标准评测与产出质量体系](current/long-task-commercial-benchmark-standard.md) |
| 修改 UI | [UI Catalog AI Index](../ui-catalog/AI_INDEX.md)、[UI 维护规范](agents/ui-catalog.md) |
| 理解产品设计思想 | [设计演化史](design-history/README.md) |
| 查询版本变化 | [版本时间线](releases/README.md) |
| 查历史验收或旧计划 | [工程档案](archive/README.md) |
| 做 Review | [CODING_STANDARDS](../CODING_STANDARDS.md)、相关 ADR |
| 编写或整理文档 | [文档编写规范](agents/docs-writing.md) |

## 当前权威文档

| 文档 | 类型 | 状态 | 说明 |
| :--- | :--- | :--- | :--- |
| [当前架构](current/architecture.md) | Reference | current | 模块边界、数据流与权威优先级 |
| [统一对话内核规格](current/unified-conversation-kernel-spec.md) | Spec | current | QuickEntry 与 Workspace 双密度投影、`thread_id == session_id` 与 `/api/threads` 契约 |
| [插件系统架构与改造规格](current/plugin-system-spec.md) | Spec | current | 可逆插件宿主、三级沙箱信任分层、Hook 总线、Python PTC 与原生管理面 |
| [插件系统实施计划与验收证据](current/plugin-system-implementation-plan.md) | Plan | current | Phase 0–5 已完成；实施边界、Review 修正项与真实验收门禁 |
| [DSH 兼容插件商店](https://github.com/YYaa18/qmx-plugin-store) | Store | current | 独立 Public 仓库，分发经审核的 DSH 兼容包与不可变 Release Asset |
| [Worker / Trace 当前行为](current/workers-and-trace.md) | Reference | current | Worker v2、Trace、Evolution 的当前契约 |
| [长任务商业标准评测与产出质量体系](current/long-task-commercial-benchmark-standard.md) | Reference | current | 对标 DeepResearch Bench / GAIA / BrowseComp / GDPval 的 QMX-LTQ 评分体系与 L3 评测规范 |
| [脉络（Veins）设计与架构](current/vein_workspace_design_spec.md) | Reference | current | 脉络库、多标签空间画布与全局检索 1-Hop 扩散契约 |
| [Trace & Evolution 规格](current/trace-observability-evolution-spec.md) | Spec | current | 已实施，附性能与真实模型验收证据 |
| [Host Capabilities](current/protocol-host-capabilities.md) | Protocol | current | 宿主能力桥接契约 |
| [Surface](current/protocol-surface.md) | Protocol | current | Live Document / Surface 协同契约 |
| [Smart Table](current/protocol-sheet.md) | Protocol | current | `live_sheet` 当前对接契约 |
| [DeepSeek](current/deepseek-api-adaptation.md) | API | current | DeepSeek 能力适配 |
| [Gemini](current/gemini-api-adaptation.md) | API | current | Gemini Native 能力适配 |
| [Provider-Agnostic Voice](adr/0004-provider-agnostic-voice.md) | ADR | accepted | 公共语音会话分层、Google Live 适配边界与语音体验增强方案 |
| [Connector Catalog & Event Triggers](adr/0005-connector-catalog-and-event-driven-triggers.md) | ADR | proposed | 声明式连接器目录、事件驱动引擎与不可信来源降权审批契约 |
| [Unified Conversation Kernel](adr/0006-unified-conversation-kernel.md) | ADR | accepted | 统一对话内核（`thread_id == session_id`）、双表面投影与 `/api/threads` 契约 |
| [Computer-Use & VM Sandbox](adr/0007-computer-use-and-vm-sandbox.md) | ADR | proposed | 接入 Cua 执行层（MCP / Driver）与可选 Lume VM 沙箱的安全与分层决策 |
| [Plugin Host & Sandboxed Trust Tiers](adr/0008-plugin-host-and-sandboxed-trust-tiers.md) | ADR | accepted | 可逆插件宿主、三级信任分层、不可变代际与单调安全执行契约 |
| [DSH-Compatible Plugin Store](adr/0009-dsh-compatible-plugin-store.md) | ADR | accepted | 独立 Public 商店仓库、官方目录、安全下载与复用本地审批 |
| [Runtime Asset Provisioning](adr/0010-runtime-asset-distribution.md) | ADR | proposed | 可执行运行时由本地安装脚本供给：固定版本、SHA-256、本机重签名与固定路径 |

协议字段以 `protocol/models.py` 与生成的 `protocol.schema.json` 为事实源；文档解释契约，不另造第二份 Schema。

## 规划与设计草案（尚未实施）

> 以下文档处于 `status: draft` 设计冻结阶段，尚未进入生产代码；AI 与开发者不得将其误读为当前已上线行为。

| 文档 | 类型 | 状态 | 说明 |
| :--- | :--- | :--- | :--- |
| [脉络级可观测性与自查框架规范](current/meridian-observability-framework-spec.md) | Spec | draft | `ComponentManifest`、`health_probe()` 与任务级脉络自查草案 |
| [多模态桌面协同总需求（语音 × 屏幕演化画布 × Computer-Use）](current/multimodal-desktop-copilot-spec.md) | Spec | draft | 合并 ADR-0004 公共语音、屏幕演化画布（Screen Co-Canvas）与 ADR-0007 Computer-Use / Lume VM 的完整端到端需求与 M0–M4 路线图 |

## 历史与档案

- [设计演化史](design-history/README.md)：产品论点、交互哲学、视觉与工作区演化。
- [版本时间线](releases/README.md)：发布事实与缺失记录说明。
- [工程档案](archive/README.md)：旧计划、历史验收与指标快照。
- [ADR 索引](adr/README.md)：长期架构决策与状态。
- [资产索引](assets/README.md)：当前 Trace 证据与历史截图。

## 冲突裁决规则

1. 判断当前行为：代码、生成 Schema、测试优先。
2. 判断不可违反的设计约束：accepted ADR 与 `CODING_STANDARDS.md` 优先。
3. 代码与 accepted ADR 冲突：标记冲突并建 issue，由维护者决定修代码还是写新 ADR。
4. 当前文档之间冲突：标为“待核对”，不按文件修改时间自动裁决。
5. 历史文档与当前文档冲突：当前文档胜出，历史文档保留并链接替代文档。
6. ADR 不直接改写，只能由新 ADR 取代；Release notes 不覆写历史事实。

## AI 阅读契约

- 先看文档的 `status`、`applies_to`、`baseline`、`last_verified`。
- 实现任务只读 `current/`、相关 ADR 与 `agents/`。
- 历史文档只在解释设计理由时阅读。
- 发现冲突必须显式报告，不静默覆盖。
- 不把旧测试数、旧版本号、旧截图当作当前事实。

## 旧路径迁移映射

旧根目录文件已按职责迁移；git 历史保留原始路径与内容。

| 旧路径 | 新路径 |
| :--- | :--- |
| `docs/protocol-*.md` | `docs/current/protocol-*.md` |
| `docs/current/deepseek-api-adaptation.md`、`docs/current/gemini-api-adaptation.md` | `docs/current/` |
| `docs/current/trace-observability-evolution-spec.md` | `docs/current/` |
| `docs/design-history/product-design-v1.1.md`、`docs/design-history/interaction-prompt-spec.md`、`docs/design-history/live-line-workspace.md`、`docs/design-history/system-one-llm-wiki-plan.md`、`docs/design-history/ui-interaction-v1.7-spec.md`、`docs/design-history/context-management-redesign.md`、`docs/design-history/journal-wiki-spec.md`、`docs/design-history/native-shell-spec.md`、`docs/design-history/ga1-avatar-noncritical.md` | `docs/design-history/` |
| `docs/release-notes-*.md` | `docs/releases/` |
| `docs/archive/plans/p2-p3-task-capability-evolution-plan.md`、`docs/archive/plans/p3-p4-capability-evolution-plan.md`、`docs/archive/plans/restructuring-plan-v2.md` | `docs/archive/plans/` |
| `docs/ga-1.0-*.md`、`docs/archive/acceptance/v1.0.1-acceptance-report.md`、`docs/archive/acceptance/v1.1-acceptance-report.md` | `docs/archive/acceptance/` |
| `docs/archive/metrics/restructure-metrics.md` | `docs/archive/metrics/` |
