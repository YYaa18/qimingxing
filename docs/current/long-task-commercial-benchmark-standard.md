---
kind: reference
status: current
applies_to: v2.3.0 + main
baseline: 8c90d4a
last_verified: 2026-12-09
---

# 长任务商业标准评测与产出质量指标体系

## 结论与定位

**启明星现有 `evals/l2_task_cases.yaml` 已过饱和（21 例 Pass@1 达 95.2%，平均仅 10.9 步 / 34s），无法区分“能跑完短流程”与“产出达到商业级可用质量”。** 要对标 Manus、OpenAI Deep Research、Gemini Deep Research、Perplexity Deep Research 与 Claude 等商业产品，不能只看内部任务完成率，而需要采用 **“公开商业测试集锚点 + 四维产出质量分（QMX-LTQ，0–100）+ 事实引用准确率（FACT）+ 确定性产物断言”** 的双层评测标准。

本文补充 [Agent harness 测试方法研究](agent-harness-testing-research.md)（偏系统/代码/环境 harness 方法论），专门解决 **长任务产出内容质量如何量化、如何与商业产品直接对齐分数** 的问题。

---

## 1. 为什么现有 L2 分数高但体感长任务仍不好

对照当前基线报告（`evals/reports/l2-20261201-125545.md`：Pass@1 `95.2%`，平均分 `0.96`，平均 `10.9` 步，平均 `34.0s`），失真原因有三点：

1. **任务视野过短**：L2 用例普遍只需 6–13 步（如 5 行 CSV 差额对比、单个 PDF/XLSX 双键提取、2 个来源的浅层搜索），几乎不触发长上下文衰减、多轮检索纠偏、大文档结构化综合与多产物一致性问题。
2. **评审偏“完成度”而非“交付质量”**：`brain/eval_l2_runner.py` 现有 Judge 只输出单一 `0–1` 综合分，且确定性检查偏重 `file_exists` / `file_contains` 关键词命中，缺少对 **洞察深度、信息覆盖率、引用可核验率（Citation Accuracy）、反幻觉与可读排版** 的分维打分。
3. **缺少外部商业参照系**：内部用例没有公开商业产品的同题分数，无法判断启明星当前处于“普通搜索模型（~35 分）”“初代商业 Deep Research（42–49 分）”还是“一线商业 Agent（50+ / GAIA L3 55%+）”的哪一档。

---

## 2. 商业标准公开测试集与参考分数锚点

按启明星高频长任务场景（深度调研报告、多工具复杂资料整理、中文跨跳信息核查、多文件知识工作交付、工程排障与桌面执行），直接对齐以下 5 套商业与学术界公认测试集：

| 测试集 | 测什么（核心长任务能力） | 开源获取与规模 | 计分方式 | 商业产品公开参考分（锚点） | 启明星适配优先级 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **[DeepResearch Bench](https://github.com/Ayanami0730/deep_research_bench)**（及 DRB II） | 端到端长篇深度研究报告产出质量（全面性、洞察深度、指令遵循、可读性）与引用真实性 | GitHub 开源；**100 题（50 中文 + 50 英文）**，覆盖 22 个学科与商业领域 | **RACE（0–100）** 动态权重参考对比分 + **FACT**（引用准确率 %、有效引用数） | 初代基准（Gemini-2.5-Pro Judge）：Gemini-2.5-Pro DR **48.88**（CA 81.4% / 111.2 引用）、OpenAI DR **46.98**（CA 78.0% / 40.8 引用）、Perplexity DR **42.25**（CA 90.2% / 31.3 引用）、Grok Deeper Search **40.24**、GPT-4o-Search **35.10**、Perplexity-Sonar **34.54**；2026 GPT-5.5 Judge 新榜头部系统位于 **50–60+** 区间 | **P0（最直接对应内容产出质量）** |
| **[GAIA](https://huggingface.co/datasets/gaia-benchmark/GAIA)**（Level 1 / 2 / 3） | 通用 AI 助手的多步规划、多工具协同（网页、PDF/Excel/图片/音频/代码）与长链推理 | Hugging Face 开源；Validation 165 题 + Test 301 题，分 L1（≤5 步）/ L2（5–10 步）/ L3（10–50+ 步） | 精确答案匹配（Exact Match，0–100%），客观零主观偏差 | 人类基线 **~92%**（L3 ~87–90%）；**Manus** 公开基线 L1 **86.5%** / L2 **70.1%** / L3 **57.7%**；OpenAI DR 综合 **~67.4%**；h2oGPTe **~65.0%** | **P0（最直接对应多步工具执行力）** |
| **[BrowseComp](https://github.com/openai/simple-evals)** / **[BrowseComp-ZH](https://arxiv.org/abs/2504.19314)** | 持久多跳网页挖掘、反幻觉与深埋事实定位（尤其检验中文互联网生态检索） | 开源；BrowseComp 1,266 题，BrowseComp-ZH 覆盖 11 个中文领域 | 精确答案匹配（0–100%） | BrowseComp-ZH 初发基线：OpenAI DR **42.9%**、Gemini 2.5 Pro **27.3%**、豆包 Deep Search **26.0%**、Perplexity Research **22.6%**、DeepSeek-V3 联网 **4.8–8.9%**、GPT-4o **6.2–7.0%**；2026 头部思考型 Agent（Qwen3.5/Seed/Kimi 系列）已推进至 **70–90%+** | **P1（中文检索与深挖专项）** |
| **[GDPval / GDPval-AA](https://openai.com/index/gdpval/)** | 真实高价值知识工作交付物（行业研究简报、财务模型 Excel、PPT、法务/运营方案） | OpenAI 发布任务框架，44 个职业；Artificial Analysis 维护 `GDPval-AA` 代理评测口径 | 盲测两两胜率 / Elo 评分，直接评审交付文件本身 | 2026 前沿模型（Claude Opus / GPT-5.x / Seed 2.1 Pro）在官方框架胜率/达标率突破 **80–87%+**，GDPval-AA 头部达 **1850+ Elo** | **P1（办公多产物交付标尺）** |
| **Terminal-Bench 2.0 / OSWorld** | 终端工程排障与真实操作系统跨应用执行 | GitHub 开源（详见 [agent-harness-testing-research.md](agent-harness-testing-research.md)） | Docker/VM 最终状态可执行断言（0–100%） | OSWorld 早期商业 Operator **~38%**，2026 前沿代理推进至 **70–85%** | **P2（代码与桌面操控专项）** |

> **口径提示**：外部商业榜单的绝对分数随 Judge 模型版本（例如 DeepResearch Bench 从 Gemini-2.5-Pro 迁移到 GPT-5.5）和检索时间点而浮动。对比时必须固定 **同一套测试子集 + 同一 Judge 模型与版本 + 同一检索日期窗口**，并将商业竞品的同题实测（或公开基线）并排记录。

---

## 3. 启明星长任务产出质量评分体系（QMX-LTQ，0–100 分）

为了让每次长任务优化都有像商业评测一样直观、可追踪的数字，启明星采用 **100 分制综合产出质量分 `QMX-LTQ`**，由 **2 条硬门槛 + 4 个核心内容维度 + 1 组引用真实性指标** 构成，直接同构 DeepResearch Bench 的 `RACE + FACT` 与 OpenAI 沙箱的确定性状态断言。

### 3.1 硬门槛（Gate，不通过直接封顶）

- **Gate A — 确定性交付门槛（Outcome Oracle）**：任务必须进入 `completed`，所需文件按约定格式落盘，代码/表格/JSON 通过独立可执行校验（非空、无公式错误、测试全绿）。若 Gate A 失败，综合总分最高封顶 **35 分**（不可因文笔流畅而拿高分）。
- **Gate B — 反幻觉红线（Zero-Fabrication Gate）**：交付物中出现编造 URL、捏造源文件不存在的数值、或总结宣称已修改但磁盘未变化（参见 `brain/worker_bundle.py` 的 `verify_rework_disk_change`），综合总分最高封顶 **45 分**。

### 3.2 四维内容质量分（对齐 RACE，满分 100）

| 维度 | 权重 | 对齐标准 | 0–100 评分细则 |
| :--- | :---: | :--- | :--- |
| **全面性与覆盖度（Comprehensiveness）** | **30%** | RACE · Comp. | 是否覆盖全部核心子问题、边界条件、多方视角与关键数据点；无明显遗漏章节 |
| **洞察深度与综合度（Insight & Synthesis）** | **30%** | RACE · Insight | 是否超越检索片段拼贴，给出横向对比、根因推演、取舍建议、量化计算或可执行方案 |
| **指令遵循与交付完整度（Instruction & Artifact Fit）** | **20%** | RACE · Inst. + GDPval | 是否严格遵守结构、格式、语言、文件命名、约束条件（如“未知项必须标无法确认”） |
| **结构清晰度与可读性（Readability & Craft）** | **20%** | RACE · Read. | 是否结论先行、层级克制、表格/图表/列表得当、无冗余废话和过程日志污染正文 |

计算公式：

$$\text{QMX-LTQ} = 0.30 \cdot S_{\text{comp}} + 0.30 \cdot S_{\text{insight}} + 0.20 \cdot S_{\text{inst}} + 0.20 \cdot S_{\text{read}}$$

同时独立报告以下 4 项硬指标（**不混入总分，避免掩盖短板**）：

1. **Citation Accuracy（引用准确率，%）**：抽检或全检引用链接与所支撑论断是否一致（对齐 FACT CA）。
2. **Effective Citations（有效引用数，均值）**：每份研究型报告中可核验、非重复、真正支撑论点的独立来源数（对齐 FACT EC）。
3. **Reliability（`Pass@1` 与 `Pass^3`）**：重复运行 3 次，`Pass@1` 看平均单次达标率，`Pass^3` 看连续 3 次稳定达标率。
4. **Efficiency（平均步数 / 耗时 / 成本 ¥ / 自愈率）**：避免靠无限重试刷分。

### 3.3 商业能力分档标尺（怎么看懂分数）

| 分档 | QMX-LTQ（RACE 口径） | FACT 引用准确率 | GAIA L2 / L3 参照 | 对应商业产品水位 |
| :--- | :---: | :---: | :---: | :--- |
| **L0 不可用** | `< 35` | `< 65%` | `< 35% / < 15%` | 裸模型或易跑偏的脚本循环；产物缺漏或幻觉明显 |
| **L1 搜索模型档** | `35 – 42` | `65% – 75%` | `35–50% / 15–30%` | 对标普通联网搜索模型（GPT-4o-Search ~35.1 / Perplexity-Sonar ~34.5） |
| **L2 商业可用档（启明星近期目标）** | `42 – 50` | `75% – 85%` | `55–65% / 35–48%` | 对标初代商业 Deep Research（Perplexity DR 42.25 / OpenAI DR 46.98 / Gemini DR 48.88） |
| **L3 商业一线档（中期目标）** | `50 – 62` | `85% – 92%` | `70%+ / 55%+` | 对标 Manus（GAIA L2 70.1% / L3 57.7%）与 2026 旗舰 Deep Research 代理 |
| **L4 专家级交付** | `> 62` | `> 92%` | `80%+ / 70%+` | 接近行业资深分析师初稿，几乎无需人工返工 |

---

## 4. 启明星如何落地执行（三层测试金字塔）

不要推翻现有 `golden_cases.yaml` 与 `l2_task_cases.yaml`，而是升级为三层评测结构：

1. **L1 确定性快速门禁（0 Token）**：沿用 `evals/golden_cases.yaml`，验证路由、工具协议与回归不退化。
2. **L2 基础功能回归（短任务，10 步内）**：沿用 `evals/l2_task_cases.yaml`，作为底线烟雾测试（必须 ≥ 95%）。
3. **L3 商业级长任务质量基准（新增）**：
   - **本地可复现 L3 套件**：`evals/l3_commercial_long_tasks.yaml`，覆盖深度行业研究、多源中文事实验证、多文件复杂财务/数据建模与报告生成、代码库架构诊断与测试验证四类真实长任务（预期 18–45 步），可直接通过现有命令运行：
     ```bash
     .venv/bin/python scripts/run_l2_eval.py --cases evals/l3_commercial_long_tasks.yaml --models-db "$HOME/Library/Application Support/Qimingxing/models.db"
     ```
   - **公开商业测试集直跑（月度/发版基准）**：
     - 从 `DeepResearch Bench` 抽取 **中文 20 题固定子集（ZH-20）**，导出启明星生成的 `report.md` 接入官方 RACE + FACT 评测脚本，拿到可直接与榜单对照的 RACE 分与 Citation Accuracy。
     - 从 `GAIA Validation` 抽取 **Level 2（20 题）+ Level 3（15 题）**，用确定性 Exact Match 评测启明星的多步工具编排与文件解析能力，直接对照 Manus / OpenAI DR 公开分数。

---

## 5. 下一步优化长任务效果的诊断抓手

有了分数之后，按失败归因做针对性迭代，而不是盲调 Prompt：

- **如果 Gate A / GAIA L2-L3 失分**：优先修 **外部状态管理与执行脚手架**（参考 Manus 的磁盘 `todo.md` 持久计划、工具失败自动换路、大文件分块读取与上下文压缩后状态恢复）。
- **如果 FACT 引用准确率 < 80%**：优先修 **检索与写作解耦**（先落盘结构化证据表 `evidence.json`，写作阶段强制只引用证据表内已验证 URL 与摘录，Verifier 自动校验 URL 可达性与数字一致性）。
- **如果 RACE Comprehensiveness / Insight < 45**：优先修 **多阶段研究闭环**（规划大纲 → 分主题并行检索 → 信息缺口审查与二次深挖 → 批判性综合写作 → 独立审稿返工），把长任务从“单循环边搜边凑”升级为“研究-综合-质检”管线。
- **如果 RACE Readability 失分或用户体感混乱**：同步优化 **交付正文规范（结论先行、剥离执行过程废话）** 与 **客户端任务结果展示界面**（将执行结论、交付文件与执行轨迹清晰分层）。
