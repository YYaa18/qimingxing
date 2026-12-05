# 启明星（Qimingxing）能力进化进度盘点与 P3–P4 实施方案
> 历史工程计划｜本文保留用于追溯设计演化与工程决策，不代表当前实现。

> 当前代码基线：[`v1.7.0`](https://github.com/YYaa18/qimingxing/releases/tag/v1.7.0) 正式发布版（`main: d64f8d8`，`414 pytest passed / 1 skipped`，`125 XCTest passed`，截至 `2026-12-01`）；本地 `main` 已合入 P3/P4 与真实 L2 门禁，`461 pytest passed / 1 skipped`（P4 新增 38 条回归），`130 XCTest passed`
>
> 前置文档：`docs/archive/plans/p2-p3-task-capability-evolution-plan.md`
> 参考架构：[CosmosMind-ai/RSI-Harness](https://github.com/CosmosMind-ai/RSI-Harness)（[Genome 组件开发协议](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/README.md)、[harness-rsi 文档](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/harness-rsi.md)）与 [MetaRSI-v1](https://finance.sina.com.cn/roll/2026-09-09/doc-inirense5729757.shtml)

## 0. 全局工程红线（延续并强化）

1. **SQLite 唯一入口**：全仓仅允许 `brain/memory/sqlite_store.py` 与 `brain/model_config_store.py` 导入 `sqlite3`。
2. **JSONL 快照 v6.0 向后兼容**：`SNAPSHOT_SCHEMA_VERSION` 保持 `"6.0"`；任何 `memory_skills` 新增字段必须带默认值并走幂等 `ALTER TABLE`。
3. **Router / Worker 物理隔离与 KV Prefix-Cache 守护**：`ROUTER_TOOL_NAMES` 保持静态锁定，**任何外部技能执行工具与新增的 WorkerProfile（Genome 层）严禁触碰 Router 表面**。
4. **密钥与隐私零泄漏**：沙箱子进程、外部技能扫描器、宏观取证报告与可分享 Profile 导出均须经过 `config.redact_secrets()` 及发布前脱敏门禁。
5. **配置双源同步**：新增配置项同步更新 `brain/config_models.py`、`brain/config_io.py`、`config.example.yaml`（涉及模型槽位时同步 `brain/model_config_store.py`）。

## 1. 当前项目进度盘点（代码实测对齐）

基于 `v1.7.0` 正式发布版，原 `docs/archive/plans/p2-p3-task-capability-evolution-plan.md` 中 **Sprint 1–3 已完成落地并通过 3×19 真实基线验收，Sprint 4–5（P3 外部技能）与部分知识新陈代谢项尚未实施**：

| 模块 | 状态 | 已落地代码 / 验收测试 | 剩余缺口 |
| :--- | :--- | :--- | :--- |
| **P2-2 失败避坑经验 + 精准门控召回** | **已完成** | `brain/memory/skills.py`（`learn_from_trace`、`learn_pitfall_from_trace`、`infer_pack_tags`）、`brain/memory/skills_usage.py`（`search_skills` 含 `allowed_packs` 与 `min_score`、`record_skill_outcome` 豁免 `pitfall` 误杀）、`brain/app/routes/skills.py`、`tests/test_skill_antipatterns.py`、`tests/test_skills_api.py`、`shell_macos/Tests/QimingxingTests/SkillsP1Tests.swift` | 无核心阻塞；`/api/skills` 中 `"external": []` 待 P3 填充 |
| **P2-1 受控 Python 沙箱** | **已完成** | `brain/tools/python_sandbox.py`（AST 预检、macOS Seatbelt、洁净子进程、产物回流）、`brain/worker.py`（归入 `doc_office`/`dev_ops` 与 `_WRITE_TOOLS`）、`tests/test_python_sandbox.py` | 待 P3-2 承接 Tier B 外部脚本执行 |
| **System One 决策层（`decision` 槽位）** | **已完成** | `brain/decision_router.py`（已接入 `task_runner.py`、`worker_watchdog.py`、`worker_context.py`、`worker_verifier.py`、`worker_runner.py`，原生设置可见 Gemini `gemini-decision-1`）、`tests/test_decision_router.py`、`tests/test_wiki_system_one_loop.py` | 待接入 P3 `security_scanner.py` 作为可选快速风险初筛层 |
| **知识新陈代谢（§4.3）** | **已完成（P3-1）** | `SkillStatus` 增加 `cold`、`last_used_at` 迁移与 `archive_cold_skills`；`python -m brain.memory.cli consolidate` 支持确定性 L1 合并、`--apply` 与冷技能归档；`skills --status cold` 可查 | 低胜率自动降权目前仍由 `record_skill_outcome` 现有规则负责，后续可按 30/60 天窗口细化 |
| **P3 外部领域技能自进化闭环** | **P3-1 MVP + P3-2 主路径已完成** | `brain/skills/`（`ExternalSkillsConfig`、`security_scanner`、`external_store`、`discovery`、`overlay_learner`）、`brain/tools/skill_tools.py`（discover/load/install/manage）、Tier B `skill_load(script=...)` + `external_skills` Pack 内置 `python_sandbox`、`/api/skills` external 列表/启停/卸载/重新校验/重置心得、L2 `l2_external_skill_01` 与本地 `browser_01`，`tests/test_external_skills.py` | **未做**：Tier C MCP；Tier B 脚本仍需 Worker 显式选择 `python_sandbox` |
| **P4 WorkerProfile + 宏观取证 + 防漂移** | **已完成并合入 `main`** | `brain/skills/profile_store.py` / `profile_merge.py`（六域三态补丁、种子哈希、路径/符号链接防护、工具收窄）、`macro_forensics.py` + `list_feedback`、`contracts/*.dev.md` + `contract_loader.py`、`test_surface_guard.py`、`redaction_gate.py`、`promotion.py` + L2 `--gate`/`forensics` CLI、`l2_worker_profile_01`、返工落盘守卫、`tests/test_worker_profiles.py`、`tests/test_macro_forensics.py`、`tests/test_promotion.py`；macOS 原生「Worker 配置」页与外部技能管理强化 | **未做**：减法仍要求人工确认 + 外部 L2 回放结果文件 |

### 1.1 v1.7.0 正式验收基线（后续 P3 / P4 不退化红线）

启用 Gemini `gemini-decision-1` 决策快筛后的 **3×19 真实基线**（显著高于无 decision 的 3× 中位数 `16/19 = 84.2%`；末跑 21 次 decision 调用、仅 5 次生成式 Critic，fastpass 稳定生效）：

| 基线范围 | Pass（中位数） | Score | 步数 | 耗时 | 成本 | 备注 |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| **全量 3×19** | **18/19 (94.7%)** | `.9711` | `10.79` | `33.1s` | `¥1.2021` | Run 1 18/19 · Run 2 19/19 · Run 3 17/19 |
| **Common 17** | **16/17 (94.1%)** | `.9676` | `10.88` | `32.1s` | `¥1.0335` | 对比 v1.6.0（94.1% / `¥1.3399`），通过率持平且步数、耗时、成本全面下降 |

本轮已验证的关键工程前提：
- **可核验轨迹 Judge（`e0fb097`）**：Judge 现接收最多 24 步工具轨迹（`ask_user` / `doc_generate` 等），已修复 `ambiguous_01` 因看不到澄清记录产生的误判。
- **L0 导航懒加载范式已验证**：`l2_wiki_reuse_02` 已走通真实 Worker 自动写门控 + L0 导航懒加载，P3 外部技能的 L0/L1/L2 渐进披露可直接复用同一模式。
- **已知评测波动**：`browser_01`（3 跑 2 败，受实时网页与模型逐字复制波动影响）与 `research_02`（3 跑 1 败）需在 P4-4 自动回归门禁启用前完成去波动治理。

### 1.2 P4 真实 L2 门禁实跑（2026-12-01）

**首轮（19 例基线）**
- 基线：用 v1.7.0 三次 19 例报告的逐项中位数生成
  `evals/reports/l2-v1.7.0-baseline-median.json`（18/19、`.9711`、`10.79` 步、`¥1.2021`）。
- 运行：`scripts/run_l2_eval.py --gate`，Worker 实际路由为 `deepseek-flash`，Judge 为
  `worker_critic`（deepseek-flash），共 21 次 Gemini decision、6 次生成式 Critic。
- 本次实际跑了 20 例（含 P3 新增 `l2_external_skill_01`），**共同 19 例复算**：
  18/19 = 94.7%（与基线持平）、`.9763`（+0.01）、`11.21` 步（+3.9%）、
  `¥1.3383`（+11.3%），均未触发退化阈值，**门禁 PASS**。
- 唯一失败为 `l2_ambiguous_01`：返工后 `summary.md` 未真正落盘，Judge 判 0.55；
  该用例在基线上本身有 0.95/1.0/1.0 的波动。
- 报告：`evals/reports/l2-20261201-120117.json`（被 `.gitignore` 排除，仅本地留存）。

**新 21 例 3× 中位数基线（当前门禁基线）**
- 新增 `l2_worker_profile_01`：前置任务挂载禁用 `doc_generate` 的 Profile，主任务切换到
  `eval_profile_open`，要求先被 `argument_narrowing` 拦截一次，再用 `doc_generate` 成功产出
  `summary.md`；同时校验 `QMX-PROFILE-914`、`max_steps=14` 与 checkpoint 投影。
  用例单跑 1/1、3× 中均 3/3 通过。
- 三次 21 例结果：
  - Run 1：21/21、`.9976`、10.90 步、`¥1.3282`
  - Run 2：21/21、`.9767`、10.95 步、`¥1.4311`
  - Run 3：20/21、`.9619`、10.86 步、`¥1.4794`（`l2_research_02` 编造未核实数字失败）
- 中位数基线：**21/21 = 100.0%**、`.9767`、`10.90` 步、`¥1.4311`，落盘为
  `evals/baselines/l2-p4-baseline-21.json`（已入库；含 21 个 case id，无本机路径）。
- 用新基线复核：Run 1/2 门禁 PASS，Run 3 因通过率下降 4.8% FAIL，说明门禁方向正确。
  旧 19 例基线保留作历史对照；后续门禁请使用 21 例基线文件。
- 已知波动：`l2_research_02` 仍会因实时搜索/模型编造失败；新基线中位数为 100%，
  单次波动会直接触发门禁，这是有意选择（宁严勿松），需要时按 3× 中位数重跑。
- 返工落盘守卫：`worker_bundle.verify_rework_disk_change()` 已接入；Run 2 的
  `l2_code_02` 实际触发「返工声称修正但 mtime/大小未变化」告警并进入 Judge 问题列表，
  `l2_ambiguous_01` 新 3× 全部通过。

## 2. 未完成主线：P3 外部领域技能自进化与知识新陈代谢

> 设计原则：**保留启明星在「在线双向技能学习 + 只读原件/可写 Overlay 分离 + 三道安全防线 + 渐进披露」上的既有优势**，不照搬 [RSI-Harness](https://github.com/CosmosMind-ai/RSI-Harness) 的静态整包打包方式。

### 2.1 外部技能分级与目录规范（`data/external_skills/<slug>/`）

| 级别 | 形态 | 阶段 | 安全与执行约束 |
| :--- | :--- | :--- | :--- |
| **Tier A** | 纯方法论包（`SKILL.md` + `references/*.md`） | P3-1（MVP） | 无可执行代码；双层安全扫描 + 人工审批落盘 + `<untrusted_external_skill>` 边界隔离 |
| **Tier B** | 带 Python 脚本技能包（`SKILL.md` + `scripts/*.py`） | P3-2 | 复用 `brain/tools/python_sandbox.py` AST 扫描规则，脚本强制仅在 `python_sandbox` 内运行 |
| **Tier C** | 外部开源 MCP Server | 远期 | 校验启动命令与仓库元数据 → 生成受限 `mcp_servers` 配置 → 全量 CONFIRM 挂载 |

目录结构严格分离**只读上游原件**与**本地可演化心得**：

```text
data/external_skills/<slug>/
├── SKILL.md          # 上游原件（只读，启动与加载前校验 SHA-256）
├── references/       # 可选参考文档（只读，L2 按需单文件加载）
├── scripts/          # 可选 Python 脚本（Tier B，只读）
├── manifest.json     # skill_id、slug、tier、source_url、commit_sha、files_sha256、status、security_scan
└── overlay.json      # 伴生心得（when_to_use / when_not_to_use / best_practices / local_pitfalls，每类上限 5 条 + telemetry）
```

### 2.2 三道安全防线与核心模块（新增 `brain/skills/` 与 `brain/tools/skill_tools.py`）

1. **`brain/skills/security_scanner.py`**：
   - 第一道锁（确定性规则）：白名单后缀（`.md/.txt/.json/.yaml/.yml/.py`）、禁止 symlink 逃逸与超限大文件（单文件 ≤ 200 KB，总包 ≤ 2 MB）、拦截零宽字符/超长 Base64/越权注入模式，Tier B 复用 `python_sandbox` AST 红线。
   - 可选快速初筛：若 `DecisionRouter.available`，先执行 `Noul` 注入检测 + `Score` 风险定级。
   - 第二道锁（独立安全 Critic）：包裹 `<skill_candidate_payload>` 以空工具列表 `[]` 调用 `@slot:worker_critic` 核对声明意图与实际行为，`high`/`blocked` 硬拦截，`low`/`medium` 送原生审批弹窗确认。
   - 第三道锁（运行时完整性）：每次 `skill_load` 前校验 `files_sha256`，被篡改立即置为 `quarantined`。
2. **`brain/skills/external_store.py` & `discovery.py` & `overlay_learner.py`**：
   - 管理 `data/external_skills/` 生命周期、可信源白名单检索、同步元数据到 `memory_skills` / `memory_fts`，并打通 `brain/app/routes/skills.py` 的 `"external"` 返回列表与启停/卸载操作。
   - 任务结束后根据 `checkpoint["injected_external_skills"]` 更新 `overlay.json` 的 `telemetry`，满足首次使用 / 发生返工 / 每累计 3 次使用时异步增量更新伴生心得；`staged` 首次通过 Critic 验收自动转正为 `active`；`uses >= 4` 且 `(failures + reworks) / uses >= 0.6` 自动降权。
3. **`brain/tools/skill_tools.py`（4 个受控工具，严禁进入 `ROUTER_TOOL_NAMES`）**：
   - `skill_discover`（`safe`）：搜索候选技能并对比返回。
   - `skill_load`（`safe`）：L1 加载 `SKILL.md` + `overlay.json`，L2 按需加载 `references/` 单文件。
   - `skill_install`（`confirm`，永不缓存审批）：暂存下载 → 双层扫描 → 审批落盘。
   - `skill_manage`（`confirm`）：查看战绩、启停、隔离或卸载。
4. **三级渐进披露接入（`brain/worker_context.py`）**：
   - 复用 `l2_wiki_reuse_02` 已验证的 L0 导航懒加载模式：初始上下文仅注入 L0 目录卡（~35–50 tokens/条），不预加载完整 `SKILL.md`；Worker 显式调用 `skill_load` 后再进入 L1/L2。

### 2.3 知识新陈代谢收尾（`brain/memory/`）

- **技能冷热分层（`skills_usage.py` + `cli.py`）**：在 `SkillStatus` 扩展 `"cold"`；连续 60 天未命中或低胜率触发降权的技能从 `memory_fts` 热索引移出，仍保留在 `memory_skills` 表中供显式检索与恢复。
- **L1 画像离线压缩（`brain/memory/cli.py`）**：新增 `python -m brain.memory.cli consolidate`，合并冗余 L1 `memory_facts` 并将旧条目标记为 `superseded`，长期锁死 L1 Token 预算与 Prefix-Cache 命中率。

### 2.4 P3 附属低风险项：评测集去波动

这是不改变评测标准、只降低环境噪声的 P3 附属项，优先在 P3/P4 回归对比前完成：

- **`browser_01` 本地化**：用进程内/本地 HTTP fixture 提供固定 HTML 页面（标题与首段固定），替换实时 `https://example.com`；保留原有「标题 + 英文首段逐字复制 + URL」确定性检查和 rubric。
- **`research_02` 去网络依赖（可选）**：若仍需外网检索，至少固定允许域名与离线 fallback fixture；否则改为本地只读资料页，避免搜索结果漂移影响 P3/P4 基线。
- **验收**：`browser_01` 连续 3 次 100% 通过且不再因页面语言/渲染差异失败；新旧用例 rubric 与确定性检查不降低，仅替换数据来源。

## 3. P4 新增补充：融合 RSI-Harness 的四项进化架构升级

> 核心定位：启明星已经解决了「技能文本层在线自进化」；P4 借鉴 [RSI-Harness](https://github.com/CosmosMind-ai/RSI-Harness) 与 [MetaRSI-v1](https://finance.sina.com.cn/roll/2026-09-09/doc-inirense5729757.shtml)，把进化面从「单条 Skill 文本」扩展到**「Worker 运行配置壳 + 跨会话宏观取证 + 防漂移契约 + 规则晋升与减法」**。

### 3.1 P4-1：Worker 侧 `WorkerProfile`（轻量 Genome 三态补丁层）

在不改动 `ROUTER_TOOL_NAMES` 的前提下，将目前写死在 `brain/worker.py` 中的 `WORKER_PACK_TOOLS` 组合与 `WorkerMandate` 边界抽象为可版本化、可分享的 **WorkerProfile 补丁包**（存放在 `data/worker_profiles/<slug>/`）：

- **三态补丁合并语义**（参考 [Genome 组件开发协议](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/README.md)）：
  - **字段缺省** → 继承 `WorkerMandate` 与 `WORKER_PACK_TOOLS` 底座默认值；
  - **字段为 `null`** → 显式重置回底座默认；
  - **字段有值** → 覆盖（对象递归合并，数组整体替换）；无充分证据的字段一律留空。
- **6 个互斥组件域**（加载期越界字段 fail-fast）：
  1. `instructions`：仅追加 Worker 领域执行约束（`append_worker_prompt`），不覆写核心安全红线。
  2. `packs_and_tools`：`allowed_packs` 预设、内置工具 `enable`/`disable` 补丁、`argument_narrowing`（如限制 `shell_exec` 参数模式或写路径模板）。
  3. `mandate`：`max_steps`、`max_prompt_tokens_total`、`max_wall_seconds`、`browser_mode`、`allowed_domains`、`require_approval_risks` 补丁。
  4. `skills`：与启明星自进化技能层无缝衔接——声明 `visibility`（`strict` / `scoped` / `inherit`）、`allowed_tags`、固定挂载的 `skill_id`（`evolution_mode: "evolve" | "pinned"`），**绝不把自进化技能静态锁死在 Profile 目录内**。
  5. `integrations`：场景关联的 `mcp:<server>` 挂载声明。
  6. `verifier`：场景级额外验收条款模板（供 `worker_verifier.py` 追加，不可削弱底座 Layer 1 硬校验）。
- **状态清理约束**：会话/任务切换 `WorkerProfile` 时，禁止闭包捕获旧 Profile 常量，且必须显式释放上一个 Profile 禁用的工具收窄状态，避免泄漏到下一个任务（参考 [Genome 组件开发协议](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/README.md)）。
- **内置种子无损更新**：系统预置 Profile 首次复制到 `data/worker_profiles/` 时记录 `.profile-seed.json` 内容哈希与 `profile_id`；上游更新仅刷新未改动且 ID 一致的副本，绝不覆盖用户本地修改。

### 3.2 P4-2：基于 `work_history` + `message_feedback` 的跨会话宏观取证盘点

启明星现有的 `SkillManager` 是**单次任务结束后的微观实时学习**；P4 新增离线/按需触发的宏观取证器（`brain/skills/macro_forensics.py`），弥补跨会话模式盲区（参考 [harness-rsi 文档](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/harness-rsi.md)）：

1. **有界采样与先聚合（绝不把整份长 `trace_json` 灌入上下文）**：
   - 从 SQLite 的 `work_history`、`message_feedback` 与 `memory_skills` 按时间窗/工作目录/Pack 分组抽样，先用纯 Python 计算确定性统计：工具调用直方图、高频失败/返工工具与错误类型、高频 `writable_paths` 目录、用户点踩聚类、长期零命中或高失败率 Skill 列表。
2. **场景标尺过滤与选择性精读**：
   - 仅对高信号聚类（如同类任务出现 ≥ 3 次或返工率 ≥ 40%）按需抽读关键 `trace_json` 片段；区分「强证据但与目标场景无关（丢弃）」与「契合场景但证据薄（向用户追问）」。
3. **落盘前全案预审 + 人工确认协议**：
   - 产出结构化进化提案（新建/更新 `WorkerProfile` 补丁、合并碎片化 `memory_skills`、淘汰低效 Skill），完整展示每条改动的**原话、参数与证据链**；用户未确认前绝不落盘，确认后自动跑静态 `validate` 校验。
4. **自指扩展边界**：
   - 遵循「除了 Agent 自己拿不到的东西，什么都不写成代码」原则：Python 只提供有界 SQL 聚合与交互确认原语，归类判据与提案写作方法论放在可迭代的内部契约/Skill 文档中。

### 3.3 P4-3：进化契约化、防漂移测试（Surface Guard）与发布前脱敏门禁

1. **进化 Prompt 与组件契约单源化**：
   - 将 `brain/memory/skills.py` 中硬编码的 `_SKILL_DISTILL_PROMPT`、`_PITFALL_DISTILL_PROMPT` 与 `WorkerProfile` 6 份组件契约抽离到 `brain/skills/contracts/*.dev.md`；契约明确列出「作用域、允许字段、三态语义、运行时投影函数、红线与校验方式」，防止「文档承诺、运行时不读」的幽灵优化（[Genome 组件开发协议](https://github.com/CosmosMind-ai/RSI-Harness/blob/main/docs/genome/README.md)）。
2. **自动化 Surface Guard 测试（`tests/test_surface_guard.py`）**：
   - 借鉴 [RSI-Harness](https://github.com/CosmosMind-ai/RSI-Harness) 的 `test/pi-surface.test.ts`，在 CI 自动扫描 `WorkerMandate` 字段、`WORKER_PACK_TOOLS` 工具注册表与 `WorkerProfile` 投影层及契约文档：新增底座开关或工具若未在投影层接线或未显式标记豁免，测试直接变红。
3. **发布前隐私脱敏门禁（`brain/skills/redaction_gate.py`）**：
   - 补齐 [RSI-Harness README](https://github.com/CosmosMind-ai/RSI-Harness) 明确标注尚未实现的发布前脱敏检查：导出或分享任何 `WorkerProfile` / 技能包前，强制扫描并拦截本机绝对路径（如 `/Users/...`）、内网域名/IP、API Key/Token 特征及私有业务标识。

### 3.4 P4-4：基于 `eval_l2_runner.py` 的「避坑规则晋升 + 做减法」闭环

结合 [MetaRSI-v1](https://finance.sina.com.cn/roll/2026-09-09/doc-inirense5729757.shtml)「验证决定自我改进前沿」「能力与载体无关，成本与载体有关」以及启明星现成的 `eval_l2_runner.py`（只读不可写评测集，天然防止放宽标准刷分）：

1. **门禁去波动前置项**：先将 `evals/l2_task_cases.yaml` 中受实时网页波动影响的 `browser_01`（v1.7.0 3 跑 2 败）改造为可控本地页面，避免外部环境噪声误杀自动回放验收。
2. **正向晋升（Skill 文本 → 确定性约束）**：当某条 `pitfall`、`anti_patterns_json` 或 `overlay.json` 中的 `local_pitfalls` 在 `work_history` 中被反复触发（例如 ≥ 3 次），宏观取证器提出将其晋升为 `WorkerProfile` 的 `argument_narrowing` 或 `verifier` 确定性校验规则。
3. **回放验证与安全做减法**：以 **v1.7.0 3×19 中位数（18/19 = 94.7%、10.79 步、¥1.2021）**为不退化红线，在 `eval_l2_runner.py` 上对比「晋升前 vs 晋升并删除原 Skill 冗余文本后」的通过率、步数与成本；确认无退化后移除冗余 Prompt/Skill 条目，实现**能力固化在低成本载体、上下文持续瘦身**。

## 4. 实施排期与文件改动总表

### 4.1 推荐迭代顺序

1. **阶段 A（P3-1 MVP + 知识新陈代谢收尾）— 已完成 2026-12-01**：`ExternalSkillsConfig`、Tier A 外部技能（安全扫描 + `SKILL.md`/`overlay.json` 分离 + L0/L1/L2 渐进披露 + `/api/skills` external 联调）、`memory_skills` 冷分层与 `cli.py consolidate` 均已落地；423 pytest / 125 XCTest。
2. **阶段 B（P3-2 Tier B 脚本技能 + L2 用例加固）— 主路径已完成**：`skill_load(script=...)` 读取 `scripts/*.py`，`external_skills` Pack 内置 `python_sandbox`；`browser_01` 已改本地 HTTP fixture 并 3/3 通过；新增 `l2_external_skill_01`（L0 导航 + `skill_load` + 对账 SOP）且 1/1 通过。剩余：Tier C MCP、WorkerProfile 下的更强执行契约。
3. **阶段 C（P4-1 + P4-3 WorkerProfile 三态补丁与防漂移门禁）— 已完成**：WorkerProfile 六域加载/三态合并/静态校验、种子无损更新、任务级工具收窄与状态隔离；`contracts/*.dev.md` 单源契约、`test_surface_guard.py` 与 `redaction_gate.py` 已落地。
4. **阶段 D（P4-2 + P4-4 跨会话宏观取证与 L2 晋升减法闭环）— 已完成**：`macro_forensics.py` 有界聚合 `work_history` + `message_feedback` + `memory_skills`，`promotion.py` 产出晋升/减法提案，`scripts/run_l2_eval.py --gate` 与 `memory.cli forensics` 接入不退化门禁；减法必须人工确认且回放通过。

### 3.5 P4 实施落地状态（2026-12-01）

| 项 | 已实现 | 验收 |
| :--- | :--- | :--- |
| P4-1 三态补丁 | `data/worker_profiles/<slug>/profile.json`；缺省继承、`null` 重置、值覆盖；数组整体替换；六域越界 fail-fast；`.profile-seed.json` 哈希保护用户修改 | `tests/test_worker_profiles.py`（11） |
| P4-1 运行期接线 | `TaskDispatchTool.profile_id` → `WorkerRunner._run_task` 解析 → 有效 mandate / max_steps / timeout / 子注册表 / 参数收窄 / system prompt / verifier criteria / checkpoint `effective_mandate`；任务结束不残留工具禁用状态 | 运行期用例断言 checkpoint 与提示注入；`tests/test_worker_profiles.py` |
| P4-1 安全边界 | profile id 正则、根目录逃逸与符号链接拒绝、256KB 上限、`writable_paths` 不可由 Profile 扩大、live 浏览器必须带域名白名单；禁止把 isolated 升级为 live、禁止新增未批准域名/下载/private browser | 单元用例 |
| P4-1 管理入口 | `python -m brain.memory.cli worker-profiles list/validate/export/import`；导出强制经过脱敏门禁，共享导入由 `allow_shared_import` 开关控制 | `tests/test_worker_profiles.py` |
| P4-1 原生 UI | 设置侧栏「Worker 配置」：Profile 列表/六域详情/结构化编辑（三态继承-重置-覆盖）/高级 JSON/新建/导出/导入/删除本地/设默认；外部技能页补齐完整性、来源、返工与安全扫描展示 | `WorkerProfileModelsTests`、`tests/test_worker_profiles_api.py`、`settings_worker_profiles.png` |
| P4-1 真实 L2 | `l2_worker_profile_01`：前置禁用 `doc_generate` → 主任务切换 Profile 后释放；`forbidden.md` 被参数收窄拦截、`summary.md` 成功生成；checkpoint 校验 profile id / narrowing / max_steps。单跑 1/1，3× 中 3/3 | `evals/l2_task_cases.yaml`、`tests/test_eval_l2.py` |
| 返工落盘守卫 | `verify_rework_disk_change()`：返工文本声称修正/更新，但交付文件 mtime 与 size 均未变化时直接判不通过；Run 2 的 `l2_code_02` 已实际触发 | `tests/test_worker_plan_critic.py` |
| P4-2 宏观取证 | `list_feedback` + `list_work_history(since_ts)`；工具直方图、失败率、输出目录频次、点踩聚类、低效/冷技能、重复触发技能合并；所有证据经脱敏后输出 | `tests/test_macro_forensics.py` |
| P4-3 契约/防漂移 | 6 份组件契约 + 2 份提炼 Prompt 单源；`contract_loader` 由运行时读取；Surface Guard 校验 `WorkerMandate` 字段、`PROFILE_DOMAINS`、投影 checkpoint、Router 冻结集合、Pack 工具存在性 | `tests/test_surface_guard.py`（6） |
| P4-3 脱敏门禁 | 绝对家目录/Windows 路径、私网 IP、内网域名、Bearer/API Key/AWS/GitHub/Google/Slack/私钥/凭据参数、可配置业务标识；Profile 导出与共享导入强制扫描 | `tests/test_macro_forensics.py` |
| P4-4 晋升/减法 | 重复避坑 → verifier 条款提案；减法候选在人工确认 + L2 通过率/均分/步数/成本不退化后才允许删除；`--gate` 与 `forensics --delete-skills` 双重门禁 | `tests/test_promotion.py`（6） |

### 4.2 待改动与新增文件清单

| 阶段 | 文件路径 | 操作 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **P3-1** | `brain/config_models.py`、`config_io.py`、`config.example.yaml` | 修改 | 新增 `ExternalSkillsConfig`、`WorkerProfilesConfig` 及冷热分层阈值 |
| **P3-1** | `brain/skills/__init__.py`、`security_scanner.py` | 新增 | 确定性规则/AST 扫描 + 可选 `DecisionRouter` 初筛 + 零工具安全 Critic |
| **P3-1** | `brain/skills/external_store.py`、`discovery.py`、`overlay_learner.py` | 新增 | `data/external_skills/` 生命周期、SHA-256 校验、可信源发现与 `overlay.json` 伴生演化 |
| **P3-1** | `brain/tools/skill_tools.py`、`brain/worker_context.py`、`worker_runner.py`、`brain/app/routes/skills.py` | 新增/修改 | `skill_discover/load/install/manage`、L0/L1/L2 渐进披露、战绩回写与 `/api/skills` 外部技能列表 |
| **P3-1** | `brain/memory/models.py`、`skills_usage.py`、`cli.py` | 修改 | `SkillStatus` 增加 `"cold"` 技能冷热分层、`cli.py` 新增 `consolidate` 压缩 L1 画像 |
| **P4-1/3** | `brain/skills/profile_store.py`、`profile_merge.py`、`redaction_gate.py` | 新增 | `WorkerProfile` 目录加载、三态补丁合并、种子哈希无损更新、静态 `validate` 与发布前脱敏门禁 |
| **P4-1/3** | `brain/skills/contracts/*.dev.md`、`brain/worker.py`、`brain/memory/skills.py` | 新增/修改 | 6 份单源组件契约、抽离硬编码进化 Prompt、Worker 侧挂载 `WorkerProfile` 与切换状态释放 |
| **P4-2/4** | `brain/skills/macro_forensics.py`、`brain/eval_l2_runner.py`、`evals/l2_task_cases.yaml` | 新增/修改 | `browser_01` 本地化稳定、跨会话 `work_history` 有界聚合取证、人工预审提案与 L2 回放验证 |
| **测试** | `tests/test_external_skills.py`、`tests/test_worker_profiles.py`、`tests/test_surface_guard.py`、`tests/test_macro_forensics.py` | 新增 | 覆盖外部技能安全与渐进披露、三态补丁与热切换释放、Surface Guard 防漂移、脱敏门禁与宏观取证 |
