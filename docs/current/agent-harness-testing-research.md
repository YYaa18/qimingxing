---
kind: reference
status: current
applies_to: v2.2.0 + main
baseline: 5f7306d
last_verified: 2026-12-06
---

# Agent harness / AI 应用能力测试方法研究

## 结论与适用边界

**最有共识的方法不是“让另一个模型看回答打几分”，而是：在可重置、隔离的环境中运行真实任务，对最终状态做可执行断言，再用 trace 解释失败，并用重复运行报告可靠性与成本。** 这一模式同时出现在 OpenAI Agents SDK 的 tracing/沙箱示例、Anthropic Skills 的对照评测，以及 Inspect AI、LangSmith 和下述 agent benchmark 中。[S1][S3][S6][S19][S20]

本文用于选择测试方法与解读结果，不规定 qimingxing 的实施计划。适用基线为 `v2.2.0 + main@5f7306d`，外部资料核对日期为 2026-12-06。

- **事实**：带来源链接，表示来源确实如此声明。
- **共识/推论**：由多个独立来源归纳，不冒充某个正式行业标准。
- **benchmark 特例**：只对该任务集、环境和 scorer 成立，不能直接外推。
- **未核验**：本轮官方页面抓取失败或按协调要求停止检索；不据此作实现承诺。

## 1. OpenAI Agents SDK：tracing 与 evals 是两层

### 1.1 Tracing：记录执行结构，不自动判定成功

Agents SDK 官方 tracing 文档把 agent run、LLM 调用、工具调用、guardrail、handoff 等组织成 trace/span，并支持自定义 span、trace processor、敏感数据控制和 dashboard。其核心用途是查看、调试和优化工作流；**trace 是证据容器，不是 outcome grader**。[S1][S2]

可借鉴的公共接口模式：

1. 每次 run 有稳定 run/trace 标识，输入、输出和工具调用可关联。
2. 评测器消费 trace 或产物，不把“有 span”误当成“任务成功”。
3. 自定义评分与执行链解耦；原始事实保留，评分可重算。
4. 默认导出前处理敏感数据；外部 processor/API key 是明确的数据出口。[S1]

官方 tracing 页本轮未成功抽取正文；上述结构以其公开文档入口和 SDK 源码目录为依据，**具体字段名、默认导出开关和 redaction 细节未逐项核验**。[S1][S2]

### 1.2 Evals：判分应对准产物和状态

当前 Agents SDK 主分支没有独立的 `docs/evals.md`，曾尝试的 `/evals/` 文档路径返回 404。不能把旧版第三方文章中的 API 当作当前 SDK 契约。[S2]

本轮核验到的两个官方沙箱教程 `evals.py` 反而更清楚地体现了工程做法：

- repo code review：检查 findings 数量与目标文件集合、评论关键词、patch 修改/禁止修改的文件和类型签名；违反即 `ValueError`。[S3]
- dataroom metric extraction：用 golden rows 检查行数、source metadata、key/value/unit、重复项和多余项；不是只看最终文字“像不像”。[S4]

**结论**：无论选用哪个 eval 库，首先定义任务产物及 oracle；库只负责加载样例、运行、收集评分和比较。官方沙箱示例使用本地断言，不依赖“LLM 觉得对”。[S3][S4]

OpenAI 另有通用 [openai/evals](https://github.com/openai/evals) 仓库，但它面向更广的 LLM 评测，不等同于 Agents SDK tracing，也不是 agent 环境状态验证器。[S5] **其当前 API、维护状态和 Agents SDK 集成方式本轮未核验。**

## 2. Anthropic：Skills 与 Claude Code 的官方测试建议

### 2.1 Skill 评测：对照、断言、重复、留出集

Anthropic 官方 `skill-creator` 给出了目前最可操作的一手流程：[S6]

| 方法 | 官方做法 | 可借鉴结论 |
| :--- | :--- | :--- |
| 小规模定性测试 | 先取 2–3 个真实请求，保存 prompt、expected output、files | 先理解失败模式，再机械计分 |
| 同轮对照 | skill-enabled 与 without-skill（或 old-skill）对照 | 比较增量，而非孤立绝对分 |
| 新鲜上下文 | 在 fresh sessions 跑测试 | 作者上下文会掩盖指令缺口 |
| 触发与输出分离 | 分别测“该触发时触发”和“触发后做得对” | 路由准确率不是任务成功率 |
| 断言 | 优先客观、可机械检查；记录 `text/passed/evidence` | grader 必须可审计 |
| 评分者 | grader subagent/主 agent，主观任务保留人审 | LLM judge 是补充，不是唯一 oracle |
| 指标 | pass rate、elapsed time、token consumption，含 mean/stddev | 同时看质量、方差和代价 |
| 描述优化 | 正负近邻查询；60/40 train/held-out；每查询重复 3 次 | 留出集防止对训练查询过拟合 |
| 迭代 | 修改后重跑全套；可选盲评 A/B | 保留版本化结果，不覆盖历史 |

这是 **Anthropic 特定工具链的建议**，不是所有 harness 的标准；但其“对照 + 客观断言 + 重复 + 留出集”可迁移。[S6]

### 2.2 Computer use：真桌面适合冒烟，不是可靠批量 oracle

Claude Code computer use 官方文档推荐让 agent 构建/启动应用、点击流程、截图错误、缩小窗口复现布局问题、验证修复；它也明确 computer use 是最慢、最后的 fallback，服务优先 MCP、Shell 优先 Bash、浏览器优先 Claude in Chrome。[S7]

必须保留的边界：

- 当前文档描述的是真实 macOS 桌面，不是自动批量 VM 测试框架。
- `Esc`/`Ctrl+C` 停止动作并恢复隐藏应用；这**不等于把应用数据和文件系统重置到 fixture**。
- 每次会话需应用授权；浏览器/交易平台是 observation-only，终端/IDE 是 click-only。
- 文档本轮未提供 VM 隔离或环境重置规范；不能声称它解决了隔离问题。[S7]

**共识/推论**：computer use 擅长发现真实 UI 集成问题，但批量回归仍应由可控浏览器/模拟器、状态断言或专用 UI 测试承担；截图存在不等于视觉正确。

## 3. Benchmark：测什么、不测什么

> 下表的“不测”是根据论文/README 的任务与 scorer 范围作出的**边界分析**，不是作者都显式声明过的 limitation。

| Benchmark | 测什么与如何判 | 明确不测/不能外推 |
| :--- | :--- | :--- |
| [SWE-bench](https://github.com/SWE-bench/SWE-bench) | 给真实 GitHub issue 与仓库，生成 patch；Docker 中重跑相关测试。Verified 为 500 个工程师确认可解案例；支持 gold、eval、report、regrade。[S8] | 不等于完整软件开发；不直接评价 UX、长期维护、无测试覆盖的行为。仓库 README 未给出污染检查流程。 |
| [Terminal-Bench](https://github.com/laude-institute/terminal-bench) | 沙箱终端中的端到端任务；每任务含英文指令、验证 test script、reference/oracle solution；`tb`/Docker 执行。[S9] | 不是浏览器或原生 GUI 测试；旧仓库处于 beta，当前入口指向 Harbor/Terminal-Bench 2.0。不能把旧任务数当现状。 |
| [WebArena](https://github.com/web-arena-x/webarena) | 自托管真实站点复刻（shopping、Reddit、GitLab、maps 等），812 examples；Playwright 风格环境，`reset(config)`、observation、`step`，保存 trajectory。[S10] | demo sites 仅用于浏览；正确评测需完整环境并在批次后 reset。站点/版本变化会影响可比性。 |
| [OSWorld](https://github.com/xlang-ai/OSWorld) | 真实 Ubuntu 桌面环境中的跨应用任务，用执行/状态配置验证；论文与官方仓库是主入口。[S11] | 不是任意操作系统、所有分辨率或所有真实 App 的覆盖；任务成功不证明通用 computer-use 可靠性。**本轮 README 正文抽取失败，369 任务等细节未重新核验。** |
| [tau-bench](https://github.com/sierra-research/tau-bench) | 用户 simulator 与 agent 多轮对话，agent 使用领域 API 并遵守政策；官方结果展示 Pass^1–Pass^4，并区分 user/agent/environment 错误。[S12] | API/政策沙箱不包含真实网页视觉、支付或物理世界副作用。旧仓库提示任务不再更新，指向 τ³-bench。LLM 错误归因可能不准。 |
| [AgentBench](https://github.com/THUDM/AgentBench) | 多环境 LLM-as-agent 评测，覆盖检索、Web、OS、数据库等能力；论文/仓库是主入口。[S13] | 不证明某一产品 harness 的端到端质量；不同环境与 judge 不能混成一个总分。**本轮 README 正文抽取失败，8 环境等细节未重新核验。** |

### 3.1 Oracle test 与 oracle solution 不是同一件事

Terminal-Bench 同时提供任务 test script 与 reference solution；SWE-bench 支持 `--gold` 验证 gold patch。[S8][S9] 由此可归纳出两种 harness 自检：

1. **oracle test**：让已知正确解通过 grader，证明测试本身可判、环境可运行。
2. **negative control**：空解/错误解应失败，证明 grader 不是恒真。

这是**跨 benchmark 的工程共识/推论**，不是每个仓库都自动提供 negative control。Grader 应随任务版本固定；SWE-bench 的缓存说明还提示，patch 改变时应使用新 run id，避免复用旧结果。[S8]

## 4. 行业方法共识：哪些可复用，哪些只是选择

### 4.1 任务级 outcome-based evaluation 是主轴

多个独立来源把 dataset、task、target/scorer 和执行环境放在中心：Inspect 的 `Task = dataset + solver + scorer`；LangSmith 的 example、experiment、evaluator；benchmark 的 test script。[S9][S10][S19][S20]

**共识**：每个案例至少包含任务输入、初始环境/fixture、成功定义、grader、超时/资源限制和版本信息。最终输出是证据之一，不是唯一对象。

### 4.2 状态断言优于“看起来完成”

优先检查持久状态：数据库行、文件内容/差异、API 资源、购物车/订单、配置、测试结果。Anthropic 的 `evidence` 字段和 OpenAI 沙箱 golden rows 都强调可核验证据。[S3][S4][S6]

- **规则/代码 scorer**：确定、可复跑，适合结构化结果；但可能过窄、错过有效替代解。
- **LLM judge**：适合主观质量、解释和开放式产物；需独立校准、抽检和版本固定。
- **human review**：主观任务最终锚点；成本高，宜抽样并回流为断言。[S6][S19][S20]

### 4.3 Trajectory 与 outcome：诊断层和验收层分开

WebArena 保存 trajectory，Inspect 提供 transcript 查看与 scan；LangSmith 的 run 包含输入、输出和中间步骤。[S10][S19][S20]

**共识/推论**：trajectory 用于定位“为什么失败”，outcome 用于决定“是否成功”。不要把工具调用序列与唯一参考轨迹逐字匹配当作通用成功条件；除非行为约束本身是需求（如禁止危险工具、必须审计）。tau-bench 的 wrong tool/argument 标签说明过程错误有诊断价值，但其自动归因仍可能出错。[S12]

### 4.4 LLM-as-judge：有用，但必须校准

MT-Bench/Chatbot Arena 的一手研究是经典起点：LLM judge 与人类偏好有较高一致性，但存在位置偏差、冗长偏差、自偏好和对某些任务的不稳定；论文也明确 judge 不是人类判断的替代品。[S14]

可操作约束：

1. 固定 judge 模型、prompt、rubric、温度和版本。
2. 用人工标注的校准集测一致性、分桶准确率与已知偏差；盲化方案身份。
3. 同时报告 judge 分数和可执行断言，冲突时抽检。
4. 关键 gate 不交给单一未校准 LLM judge。

这些是从 judge 研究与官方 harness 能力归纳的**共识/建议**；本轮未核验 Inspect/LangSmith 是否提供内置校准统计。[S14][S19][S20]

### 4.5 重复运行：pass@k 与 pass^k 回答不同问题

设单次任务成功概率为 `p`，各次独立：

- `pass@k`：k 次中**至少一次**成功，估计 `1 − (1 − p)^k`；衡量“给足尝试能否解决”。Codex 论文给出了无偏估计量。[S15]
- `pass^k`：连续 k 次**全部**成功，估计 `p^k`；衡量可靠性/一致性。tau-bench 论文使用该指标强调多轮 agent 的可靠性。[S16]

因此 `pass@1` 不是 `pass@k` 的一般说法；只跑一次不能报告重复试验指标。应同时给均值、方差/置信区间、样本数、attempt 定义、超时与重试政策；实际运行非独立时上述公式只是近似。[S6][S15][S16]

### 4.6 成本、延迟与安全是评测的一等公民

Anthropic 明确同时采集 duration、tokens，并分析 time/token tradeoff；Inspect 支持多 provider/本地推理和 Docker/Kubernetes 等 sandbox；LangSmith 支持重复、并发、缓存与线上采样。[S6][S19][S20]

**共识**：报告 task cost、总 token、p50/p95 延迟、timeout、并发数、模型/工具版本与 sandbox 镜像。沙箱隔离保护宿主和凭据；隔离本身不保证任务可重复，仍需 fixture、清理和重置。真实 App 自动化应使用测试账号、专用数据和明确副作用边界。

## 5. 开源 harness 的共性，而非产品清单

| Harness | 一手来源 | 可复用模式 |
| :--- | :--- | :--- |
| Inspect AI | 官方站：Task=dataset+solver+scorer；支持 model/code/custom scorer、eval log、transcript scan、Docker 等 sandbox。[S19] | 把任务、执行器和评分分离；结果日志可复查。 |
| LangSmith / LangGraph eval | 官方 evaluation：examples/reference outputs、experiments、human/code/LLM/pairwise evaluators、run trace、offline/online 闭环。[S20] | 开发期回归与线上采样共用数据模型；失败 trace 回流数据集。 |
| Braintrust | 官方 docs 入口。[S21] | **未核验**：本轮未抓取正文，不把具体能力或术语写成事实。 |
| Promptfoo | 官方 GitHub/文档入口。[S22] | **未核验**：本轮未抓取正文，不把具体断言语法或矩阵功能写成事实。 |

四者产品定位不同，不能把功能简单等同。就本轮已核验来源，共同最小模式是：**声明式数据集 → 执行应用/agent → 收集输出与 trace → 一个或多个 scorer → 跨版本/重复比较 → 人工抽检失败案例**。其中“可重置环境”和“多 scorer”是 agent harness 相对普通 prompt eval 的额外要求。[S3][S4][S19][S20]

## 6. 对 qimingxing L2 的映射（已核实项目事实）

以下为仓库基线 `5f7306d` 的现状，不是外部 benchmark 的结论。

| 现状 | 证据 | 与研究结论的差距 |
| :--- | :--- | :--- |
| L2 入口存在 | `scripts/run_l2_eval.py` | 可承接数据集与重复运行，但需明确 attempt 语义。 |
| 判分偏浅 | `brain/eval_l2_runner.py:621-719`：`file_exists`、`file_contains`、`json_valid`、`tool_used` 等 | 更接近产物存在性/过程标记，缺少最终状态与行为 oracle；代码案例未独立重跑测试。 |
| 基线不是 pass@k | `evals/baselines/l2-p4-baseline-21.json`：21 例 × 3 次，21/21，avg_score .9767 | 这是 `pass@1`/重复均分口径，不能标成 pass@k 或 pass^k。 |
| trace 非因果 span | `brain/eval_l2_runner.py` 的 `_task_trace` 使用 `work.trace_json` | 不是 SQLite causal span；难以独立重放并验收工具/模型因果链。 |
| 缺真实模型 E2E | Git/checkpoint 相关测试 | 不能证明真实模型从输入到副作用的整链能力。 |
| UI CI 很浅 | `.github/workflows/ci.yml:105-120` 只断言 72 张 PNG 数量 | 没有视觉 diff/XCUITest；不能据此声称 UI 行为或视觉回归已覆盖。 |

### 6.1 优先借鉴的测试原则（不是实施计划）

1. **状态 oracle 与 oracle test**：先为案例写最终状态断言，并验证 gold 能过、空/错解会失败；代码任务独立重跑测试，而不是只检查 patch 含字符串。[S3][S4][S8][S9]
2. **隔离 fixture / 重置 / 本地受控浏览器**：每次 attempt 从同一快照开始，结束清理；批量 UI/Web 测试优先 Playwright/模拟器，computer use 保留为真实桌面冒烟。[S7][S9][S10]
3. **repeat N + pass@k/pass^k + 成本延迟**：分别报告至少一次成功和连续可靠成功，附 token、时长、timeout、样本数与方差。[S6][S15][S16]
4. **SQLite Trace 独立验收**：trace 用于因果诊断，outcome scorer 独立判分；校验 run、span、工具输入输出和产物可关联，而非把 `work.trace_json` 当完整事实源。[S1][S19][S20]
5. **Swift → Brain 产品链 smoke**：用真实入口覆盖一条代表性产品链，检查 Brain 产物回到 App 后的可见状态；PNG 数量只作资产完整性检查，不承担 UI 验收。[S7][S10][S20]

**一句话建议**：L2 的下一步不是增加更多“调用过某工具”的浅断言，而是建立“隔离初始状态 → 真实任务 → 状态 oracle → trace 诊断 → 重复/成本报告”的闭环；这是外部一手来源支持度最高的共同方向。

## 7. 来源

编号按正文顺序；均为官方文档、官方仓库或论文一手来源。标注“未核验”的条目仅作入口，不支撑细节结论。

- [S1] OpenAI Agents SDK tracing：<https://openai.github.io/openai-agents-python/tracing/>
- [S2] Agents SDK 仓库与 tracing 源码目录：<https://github.com/openai/openai-agents-python/tree/main/src/agents/tracing>
- [S3] OpenAI 沙箱教程 repo code review evals：<https://github.com/openai/openai-agents-python/blob/main/examples/sandbox/tutorials/repo_code_review/evals.py>
- [S4] OpenAI 沙箱教程 dataroom evals：<https://github.com/openai/openai-agents-python/blob/main/examples/sandbox/tutorials/dataroom_metric_extract/evals.py>
- [S5] OpenAI evals 仓库（API/维护状态未核验）：<https://github.com/openai/evals>
- [S6] Anthropic skill-creator：<https://github.com/anthropics/skills/blob/main/skills/skill-creator/SKILL.md>
- [S7] Claude Code computer use：<https://code.claude.com/docs/en/computer-use>
- [S8] SWE-bench：<https://github.com/SWE-bench/SWE-bench>；论文 <https://arxiv.org/abs/2310.06770>
- [S9] Terminal-Bench：<https://github.com/laude-institute/terminal-bench>
- [S10] WebArena：<https://github.com/web-arena-x/webarena>；论文 <https://arxiv.org/abs/2307.13854>
- [S11] OSWorld：<https://github.com/xlang-ai/OSWorld>；论文 <https://arxiv.org/abs/2404.07972>
- [S12] tau-bench：<https://github.com/sierra-research/tau-bench>
- [S13] AgentBench：<https://github.com/THUDM/AgentBench>；论文 <https://arxiv.org/abs/2308.03688>
- [S14] MT-Bench / Chatbot Arena：<https://arxiv.org/abs/2306.05685>
- [S15] Codex / pass@k 无偏估计：<https://arxiv.org/abs/2107.03374>
- [S16] tau-bench 论文：<https://arxiv.org/abs/2406.12045>
- [S17] Claude Code best practices（正文未成功抽取）：<https://code.claude.com/docs/en/best-practices>
- [S18] Anthropic Agent Skills 规范：<https://github.com/anthropics/skills/blob/main/spec/agent-skills-spec.md>
- [S19] Inspect AI 官方站：<https://inspect.aisi.org.uk/>
- [S20] LangSmith evaluation：<https://docs.langchain.com/langsmith/evaluation>
- [S21] Braintrust 官方文档（未核验）：<https://www.braintrust.dev/docs>
- [S22] Promptfoo 官方仓库（未核验）：<https://github.com/promptfoo/promptfoo>

## 8. 尚不确定之处

- Agents SDK 当前 evals API 与旧文章/旧分支的对应关系；通用 `openai/evals` 与 SDK 的集成方式。
- OSWorld、AgentBench、Claude Code best practices、Braintrust、Promptfoo 本轮正文未成功核验，未引用其细节。
- Terminal-Bench 2.0/Harbor 与 tau 系列后续版本的任务数、 scorer 和可比性；本文只讨论已核实的旧仓库边界。
- 外部 benchmark 分数不能直接转成 qimingxing L2 的验收阈值；需用本项目任务分布、校准集和真实失败案例建立基线。
