---
kind: release
status: published
applies_to: v2.4.0
---

# 启明星 v2.4.0 发布说明

> 发布日期：2026-12-09
> 基线：`v2.3.0`（`ab2677a`）→ `v2.4.0`

## 概览

v2.4.0 聚焦**长程任务执行质量、上下文无损压缩与极致 KV-Cache 降本、任务结果展示重构**，并包含自 v2.3.0 以来合入的**事件触发器与连接器目录（Event Trigger Engine）**及**弹性网关与大任务引擎**。实机商业级 L3 长任务评测显示，Judge 平均分由基线 `0.25` 跃升至 `0.79`（校准版 Pass@1 `50.0%`，本地知识工作与工程任务双满分 `1.00`），多步任务 KV-Cache 命中率推高至 **`85.3% ~ 91.6%`**（峰值 `97.5%`），全程 `0` 次非预期缓存骤降告警。

## 主要更新

### 1. 长程任务商业评测标准与 L3 真实任务集

- 新增 [长任务商业评测标准（QMX-LTQ）](../current/long-task-commercial-benchmark-standard.md)，对齐 DeepResearch Bench（RACE+FACT）、GAIA、BrowseComp / BrowseComp-ZH、GDPval 与 Terminal-Bench / OSWorld，定义 0–100 分制、Gate A/B 门禁与 L0–L4 商业成熟度分级。
- 新增 4 道高难度真实长任务套件 `evals/l3_commercial_long_tasks.yaml`，覆盖英文多源深度研究、中文多跳官方定价审计与 Excel 建模、三文件财务对账与 CEO 简报、以及并发状态机缺陷修复与自动化测试。

### 2. 无损引用归档 + API 真实 Token 锚定 + 三层上下文预算

- **无损引用归档替代盲目截断**：`brain/tools/observation_store.py` 为中大型工具输出建立无损 `obs_id` 归档与结构化目录索引卡（保留 URL、Markdown 标题与表格表头行号）；大幅放宽 Worker 内部 `web_search` / `web_fetch` / `shell_exec` / `mcp_*` / `workbook_*` / `macos_*` / `clipboard_read` 原始输出上限，消除 4K–6K 一刀切丢失核心数据的根因。
- **API 真实读数锚定估值（`ContextTokenTracker`）**：`brain/context_compactor.py` 接入上一轮真实 `LLMUsage.prompt_tokens` 作为精确基准，配合在线指数平滑 `calibration_scale` 仅估算新增消息增量；前缀改写自动回落校准启发式，Stage-0 折叠后通过 `estimate_after_fold()` 保留服务端固定开销（工具 Schema / 模板 / 多模态）。
- **三层有效上下文预算（`resolve_worker_context_budget`）**：`brain/context_budget.py` 修复 `models.db` 窗口为 `0` 时误锁 `41.6K` 的问题，自动查 `model_catalog` 真实窗口并区分慢推理模型延迟安全上限（`64K`）与快速大窗口模型防 Context Rot 上限（`160K`），按 **72% 无损软折叠 / 88% 结构化语义压缩 / 96% 应急折叠** 三档触发，前后台（`brain/worker_runner.py` 与 `brain/hub/turns.py`）双入口同步对齐。

### 3. 7 项极致 KV-Cache 前缀缓存引擎

- **全局静态 L0 系统前缀**：`brain/worker_stages/formatting.py` 将 `BG_TASK_SYSTEM_PROMPT` 独立为字节不变的 `messages[0]`（移除分钟级时间戳并下移至任务动态尾部），解锁跨任务前缀缓存复用，并引导模型批量并行发起独立只读工具调用。
- **两级工具 Schema 掩码防线**：`brain/tools/executor.py` 在 `suppressed_tools` 首次触发时保持 `step_schema` 不变并走执行层 `BLOCKED_CONVERGENCE` 拦截（零 Token-0 缓存损失）；若弱模型无视拦截连续违约 2 次，自动从 Schema 物理剔除防空转；Stage-0 折叠增设 4 步冷却。
- **零 Token 内容指纹去重**：`ObservationStore` 对 `>=1200` 字符输出做规范化 SHA-256 去重，重复抓到相同网页/文档时返回极短 `[去重引用: obs_xxx]` 卡片。
- **暖前缀续写返工（Warm-Prefix Rework）**：`ToolLoopResult` 携带 `final_messages`，`brain/worker_stages/verify.py` 直接在执行结束的暖轨迹上以粘性模型续跑返工；轨迹超 `40K` 时自动先执行一次零成本 Stage-0 瘦身防超时。
- **协议层断点与路由亲和**：`brain/providers.py` 中 `AnthropicAdapter` 自动拆分静态/任务双块 System 断点，并将循环中途 `role="system"` 留在尾部转为 `<system-reminder>` 不再炸毁 Token-0 缓存；官方 OpenAI 端点注入稳定 `prompt_cache_key`。
- **前台多轮高低水位批淘汰（Hysteresis Watermark）**：`brain/context_builder.py` 锁定 `recent_messages` 起始锚点严格 Append-Only，撞满高水位后一次性批淘汰至 60% 低水位，消除逐轮滑窗导致的 0% 缓存退化。
- **缓存骤降诊断监控（`CACHE_MISS_SPIKE`）**：未改写历史的普通轮次若缓存命中率从 `>=50%` 骤降至 `<20%`，自动记录告警日志与 Trace Span。

### 4. 多后端联网检索、执行链路加固与 Excel 公式验收修复

- **可配置多后端 `SearchProvider`**：`brain/tools/web_search.py` 与 `brain/config_models.py` 支持 DeepSeek + Tavily（含 `/extract` Markdown 提取）+ `auto` 路由，自动复用已配置 Tavily Key 并修复 DeepSeek 128 字符查询长度 400 错误与 403/404 误禁用问题；`web_fetch` 升级为 `lxml.html` 结构化 Markdown（保留表格/标题/链接）+ SPA 壳检测 + 有界 Playwright 渲染兜底。
- **执行与验收链路加固**：`brain/llm/models.py` 扩展 XML/JSON `<tool_call>` 解析与泄露清洗；放宽慢模型 Planner/Gateway TTFT 与 Semantic Critic 超时（关闭 Critic thinking）；`brain/worker.py` 修复反引号路径校验盲区并强制校验目标必需文件；`brain/worker_verifier.py` 与 `brain/eval_l2_runner.py` 升级为 `data_only=True/False` 双模式 `.xlsx` 校验与公式回显，彻底消除新建公式表被误判为空白列的问题。

### 5. 任务结果展示原生界面重构（SwiftUI）

- 重构 `WorkspaceRootView+TaskAndArtifactDetail.swift` 与 `TaskWorktreeControlView.swift` 为**交付物优先编辑简报（Deliverable-First Editorial Brief）+ 292pt 安静检查器右栏（Quiet Inspector Rail）**，宽屏（`>= 820pt`）双栏分治、窄屏自动切换分段控件标签页，统一去重展示文档/附件/结果引用，移除装饰性序号前缀并补齐 `QMXTypography.documentTitle` 语义字阶（0 新增 UI Catalog 违例）。

### 6. v2.3.0 之后合入的平台能力（#84–#88）

- **事件触发器与连接器目录**：落地 `EventTriggerEngine`、HMAC 校验 `WebhookAdapter`、防抖 `FileWatchAdapter`、`EmailPollAdapter`、macOS 原生事件适配器、`TriggerGuard` 降权上限、异步驻留审批流与原生连接器面板。
- **弹性 LLM 网关与大任务执行引擎**：新增多槽位自动熔断故障转移、自愈续跑、自主任务智能表、外部技能管理与多处 macOS 顶栏/智能表/脉络交互打磨。

## 验证

| 验证维度 | 结果 |
| :--- | :--- |
| Python `pytest` 全量回归 | `1101 passed, 0 failed` |
| macOS Swift `XCTest` 全量回归 | `271 passed, 0 failed` |
| UI Catalog 严格校验 | `23 page contracts, 0 drift` |
| 文档链接与差异检查 | `824` 个 Markdown 文件链接通过，`git diff --check` 通过 |
| 商业级 L3 真实任务评测 | 本地知识工作与工程任务双满分 `1.00`，缓存命中率 `85.3% ~ 91.6%`，`0` 次 `CACHE_MISS_SPIKE` |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 现有本地配置、记忆库、文档、智能表与脉络数据完整保留；`web_search` 新增 Tavily 配置项完全向后兼容，可自动复用已有 `tools.image_search.api_key` 或环境变量 `TAVILY_API_KEY`。
