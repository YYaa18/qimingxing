---
kind: reference
status: current
applies_to: v2.4.0 + main
baseline: bd200e9
last_verified: 2026-12-16
---

# 模型自主性约束审计与控制开关（E1）

> 当前已实现｜用于 E1–E4 改造基线审计与 A/B 回切。约束按“是否属于安全/正确性护栏”分类，保留执行层护栏，松绑过度替模型做决定的规则。

## 1. 五个模型入口与约束总表

| 现行约束 | 入口 | 触发条件 | 实际注入 / 执行位置 | 当前行为 | 处置策略 | 反例 / 误伤场景 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 长度、表格规模与载体硬性规定（通常 1–3 句、≥2 维×3 行等） | 主对话 | 每次 Router 回合 | `brain/prompts.py`（`DEFAULT_SYSTEM_PROMPT`） | 在系统提示中写死句数与排版偏好 | **E3.1 降级为可覆盖默认偏好**；保留协议与证据诚实规则 | 用户要求「只回复一个数字」或「用两行表对比两个报价」 |
| 每轮正文前置情绪标签 `[mood:...]` | 主对话 | 每次 Router 回合 | `brain/prompts.py` + 客户端/渲染层解析 | 提示词要求每轮输出情绪标记 | **E3.1 保持旧客户端兼容**，选区改写/结构化输出严禁泄漏标签 | 选区改写或摘要把 `[mood:calm]` 写进正文 |
| 限时/来源数/任务类型派单规则 | 主对话 | 每次 Router 回合 | `brain/prompts.py`、`brain/tools/orchestration_tools.py`（`SpawnWorkerTool.description`） | 按静态时间与来源数要求强制派单 | **E3.1 / E3.2 改为按能力、预算与用户意愿判断**；Worker 独有写操作仍走授权通道 | 用户明确要求「不要转后台」或只需 3 次轻量只读查询 |
| 静态 Bucket 截断 Router 工具集 | 主对话 | `select_router_bucket` 返回非 `full` | `brain/worker.py`（`build_router_registry`）、`brain/hub/turns.py` | 首批外已授权工具完全不可见，无法按需展开 | **E2.2 已实现**：首批保持精简 schema，其余已授权工具注册为 `deferred=True`，通过 `deferred_catalog_prompt` + `tool_expand` 按需展开 | 从普通对话转向表格+知识库跨面分析 |
| 共享 `ToolExpandTool` 持根注册表引用 | 主对话 / 内联 / Worker | 任意调用 `tool_expand` | `brain/tools/__init__.py`、`brain/tools/registry.py`（`ToolRegistry.register`） | 展开修改根注册表，本轮局部副本仍不可见且跨会话污染 | **E2.1 已修复**：`ToolRegistry.register` 自动将 `ToolExpandTool` 重绑到当前局部副本；`turns.py` 使用每回合局部 `turn_tool_registry` | 并发两个会话，一边展开 `sheet_query` 污染另一只读会话 |
| 智能表单一关键词裁剪工具至 3 个 | 表内助手 | 提示含「只看」「排序」「筛选」等词 | `brain/wiki/inline_assist.py`（`_sheet_tool_scope`） | 裁剪掉 `wiki_search` / `wiki_read` 等跨面只读工具 | **E2.3 已修复**：`autonomous` 模式下不再按单一关键词裁剪跨面工具；`legacy` 模式保留用于 A/B | 「只看华东，结合上月周报分析增长放缓」读不到周报 |
| 固定 2 轮工具调用后强制转交后台 | 主对话 | 默认对话第 3 轮非委派工具调用 | `brain/hub/turns.py`（前台循环）、`brain/tools/executor.py` | 达到固定轮数强制升级为后台 Worker | **E3.3 替换为预算感知交接**；保留超时、取消、死循环与费用上限 | 第 3 次轻量只读查询被强行转后台打断 |
| 视图操作建议与持久化边界 | 表内助手 | 临时筛选 vs 保存视图 vs 改写数据 | `brain/tools/sheet/view_tools.py`、`brain/wiki/inline_assist.py` | 提示词与工具描述混杂触发词和语义 | **E3.2 保留语义与写入边界**，移除「出现某词必调」规则 | 「解释排序」误触发视图排序；「不要保存」误写视图 |
| 授权、隐私、路径、网络、任务限制、验收与副作用保护 | 全部入口 | 每次工具执行、权限审批与恢复 | `brain/tools/base.py`、`brain/worker_stages/mandate.py`、`brain/plugins/scope.py`、`brain/worker_runner.py` | 执行层硬性校验 | **永久保留（不可由模型绕过）**；E2.4 进一步对齐前后台口径 | 停用插件、越界目录或未核验任务被宣布成功 |

## 2. 独立 A/B 控制开关（E1.3）

所有开关集中在 `brain/autonomy_flags.py`，支持按维度独立回切，不影响原数据也不重放副作用：

| 环境变量 | 控制范围 | 可选值 | 当前默认 |
| :--- | :--- | :--- | :--- |
| `QMX_E_TOOL_DISCOVERY` | E2 局部 `tool_expand`、按需延迟目录、解除表内单关键词裁剪 | `autonomous` / `legacy` | `autonomous` |
| `QMX_E_PROMPT_MODE` | E3.1 精简主提示与模式偏好、E3.2 能力导向工具说明 | `autonomous` / `legacy` | `autonomous` |
| `QMX_E_HANDOFF_MODE` | E3.3 预算感知前后台交接、E3.4 富上下文交接 | `autonomous` / `legacy` | `autonomous` |
| `QMX_E_SHEET_PRESENTATION` | E4 智能表显式范围、全量可信聚合与自主视觉表达 | `autonomous` / `legacy` | `autonomous` |

> 注：已有 `QMX_WORKER_HARNESS`（`control` / `lean`）控制 Worker 工具集裁剪，与上述提示词及发现开关解耦，对照实验时须单独记录。

## 3. 测试态脱敏输入捕获（E1.2）

- 仅当环境变量 `QMX_CAPTURE_MODEL_INPUT=1` 时生效；生产环境默认关闭，主链零额外落盘且不做逐 Token 埋点（遵循 [Trace 可观测指南](../agents/trace-observability.md)）。
- 捕获点覆盖五个入口：`main_turn`、`selection_rewrite`、`doc_inline`、`sheet_inline`、`background_worker`。
- 快照仅保留角色序列、字符数、脱敏预览、提示版本、可见工具名、延迟工具名、实际预算与交接原因，自动擦除常见密钥/Token 模式，不保存原始私人正文。
