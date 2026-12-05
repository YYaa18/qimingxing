# 设计演化史

> 本目录保存启明星的产品思想、交互模型与设计演化。内容用于理解“为什么这样设计”，不代表当前实现。

## 演化主线

### 1. 原生交互模型（v1.0–v1.1）

从对话页转向多入口、单舞台的原生 macOS 交互：QuickEntry 负责即时意图，Workspace 承载结果，选中文本即用，Safari 等场景明确只读。代表文档：[v1.1 产品设计](product-design-v1.1.md)。

### 2. 结果表面与富媒体（v1.2–v1.4）

回答从纯文本扩展为可操作卡片、表格、图表、Mermaid、媒体与工作区产物；Live Line 与 Workspace 形成连续结果舞台。代表文档：[Live Line + Workspace](live-line-workspace.md)、[全量交互细节](interaction-prompt-spec.md)。

### 3. System One 与本地 Wiki（v1.5–v1.7）

决策路由、编译型 LLM Wiki、技能与任务能力开始融合，形成“模型可观测、经验可沉淀”的早期思路。代表文档：[System One × Wiki](system-one-llm-wiki-plan.md)、[UI v1.7 增量](ui-interaction-v1.7-spec.md)、[上下文改造](context-management-redesign.md)。

### 4. 双 Surface 协同（v1.9–v2.0）

Live Document 与 AI Smart Table 成为两个核心工作表面，强调非破坏式审阅、本地优先、离线 WebView 与跨工作区上下文。代表文档：[早期 Wiki 设想](journal-wiki-spec.md)、[原生壳早期规格](native-shell-spec.md)、[ADR-0002](../adr/0002-live-doc-workbench-and-surface-protocol.md)、[ADR-0003](../adr/0003-live-sheet-workbench-and-quickentry-context.md)。

### 5. 当前视觉与工程体系（v2.1–main）

Quiet Native 视觉体系、UI Catalog、Worker v2、Trace 与人工确认的 Evolution 闭环。当前实现以 [current/](../current)、[ui-catalog](../../ui-catalog) 与源码为准。

## 一手文献索引

| 文档 | 时代 | 保留价值 |
| :--- | :--- | :--- |
| [v1.1 产品设计](product-design-v1.1.md) | v1.1 | 原生交互模型与选中即用闭环 |
| [Live Line + Workspace](live-line-workspace.md) | v1.2 前 | 结果舞台与面板尺寸思想 |
| [全量交互细节](interaction-prompt-spec.md) | v1.7 前 | 交互状态、审批、设置与工作区细节 |
| [System One × Wiki](system-one-llm-wiki-plan.md) | v1.5–v1.7 | 决策层、Wiki 编译与经验沉淀 |
| [UI v1.7 增量](ui-interaction-v1.7-spec.md) | v1.7 | 知识、后台、技能与任务轨迹设计 |
| [上下文改造](context-management-redesign.md) | v1.5 | 动态预算与模型能力存储 |
| [早期 Wiki 规格](journal-wiki-spec.md) | v1.5 前 | 被后续双 Surface 取代的替代方案 |
| [原生壳早期规格](native-shell-spec.md) | v1.1 前 | 双平台与壳层边界的最早设想 |
| [GA 1.0 头像补充](ga1-avatar-noncritical.md) | GA 1.0 | 头像非关键化与主成果面板决策 |

## 阅读建议

- 想知道当前行为：先读 `docs/current/`，再按需回到这里找设计理由。
- 不要把历史文档中的测试数、包体、尺寸、色值或“当前版本”表述当作现状。
- 历史方案被取代不是失败：它记录了当时约束下的取舍，帮助避免重复走回头路。
