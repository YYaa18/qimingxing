# 启明星（Qimingxing）System One 决策层 × 编译型 LLM Wiki × 原生工作区融合方案
> 设计史｜本文保留用于追溯设计演化与工程决策，不代表当前实现。

> 基线：`main` @ `db7205c`（已含 v1.5.0 P0/P1 + P2 Sprint 1 避坑技能与召回门控 + P2 Sprint 2 受控 Python 沙箱）
> 关联文档：`docs/design-history/journal-wiki-spec.md`、`docs/design-history/live-line-workspace.md`、`docs/archive/plans/p2-p3-task-capability-evolution-plan.md`
> 目标：在不引入独立图数据库、不守护额外第三方渲染进程的前提下，把 **System One 判别层（Gemini Decisions / TypeSafe Jev）**、**编译型本地 Markdown LLM Wiki** 与 **Swift 独立工作区窗口** 整合成一套“百毫秒门控导航 + 离线高密度编译 + 原生阅读与 1 跳关联”的完整知识闭环。

---

## 0. 整体协同逻辑

1. **System One 解决“高频判别”**：负责 Wiki 读导航（扫 `index.md` 选 0–2 篇主题页）、写门控（判断任务产出是否值得沉淀、归入哪篇主题页），同时直接加速既有链路中的 **Watchdog 裁决、上下文召回精筛、Critic 验收前置快筛**。
2. **LLM Wiki 解决“长期高密度知识”**：以本地 Markdown 文件夹为唯一事实来源，通过后台离线编译将零散任务结果浓缩为 `topics/<slug>.md`、`Journal/` 日记与 `sources/` 来源胶囊，并用现有 SQLite 的轻量边表 `wiki_links` 支撑 1 跳关联。
3. **原生独立工作区解决“人机共读与回溯”**：直接复用 v1.4.0 已经打磨好的原生 Markdown / Swift Charts / 离线 Mermaid / 结构化卡片 / 媒体网格渲染，把独立工作区从纯时间线流水账升级为「动态（过程）+ 知识（结论）」，不做重型编辑器、不动 380pt 侧翼（Wing）。

---

## 1. 全局工程红线

1. **SQLite 唯一入口**：全仓仅允许 `brain/memory/sqlite_store.py` 与 `brain/model_config_store.py` 导入 `sqlite3`（满足 `sqlite_discipline_jsonl6_01`）。轻量关系边表 `wiki_links` 建在现有 SQLite 中，不引入 Neo4j 等独立图数据库。
2. **JSONL 快照 v6.0 兼容**：`SNAPSHOT_SCHEMA_VERSION` 保持 `"6.0"`；Wiki 以 Markdown 目录为唯一事实来源，SQLite 仅存可随时重建的 FTS 与边表索引。
3. **配置与 `models.db` 双源同步**：新增 `decision` 槽位时同步更新 `brain/config_models.py`、`brain/config_io.py`、`brain/model_config_store.py`（初始化、加载、重置三处）与 `config.example.yaml`。
4. **零强制依赖与优雅回退**：未配置 `decision` 槽位或上游超时时，所有判别自动无感回退至现有 `@slot:fast_utility` JSON 模式；Wiki 读写异常绝不阻塞主对话或后台任务完成。
5. **安全与隐私底线**：Wiki 写入前强制经 `config.redact_secrets()` 脱敏；所有读写路径严格校验落在 `wiki_root` 目录内，拒绝上级目录穿越与符号链接逃逸；`private: true` 页面默认跳过自动召回与摘要。

---

## 2. Part A：System One 决策层（`decision` 槽位 + `brain/decision_router.py`）

### 2.1 模型选型与协议适配

基于 [TypeSafe AI 官方说明](https://typesafe.ai/blog/introducing-system-one-models-and-jev)、[Google Discriminative Models Codelab](https://codelabs.developers.google.com/codelabs/discriminative-models) 与 [OpenRouter Jev 1.14 文档](https://openrouter.ai/typesafe/jev-1.14)，System One 判别模型不生成自由文本，单次并行回答 `Choice`（最多 255 枚举项）、`Score`（2–10 级打分）、`Noul`（是/否概率 0–1），输出 Token 免费：

| 后端 | 模型 | 协议端点 | 输入模态 | 典型延迟 / 价格 | 适用定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **[Gemini Decisions](https://codelabs.developers.google.com/codelabs/discriminative-models)** | `gemini-decision-1` | `POST /v1beta/decisions` | 文本 + **图片/PDF/音视频** | ~300ms / $0.10 per 1M in（有免费档） | 首选（复用现有 Gemini 配置，支持多模态预判） |
| **[TypeSafe Jev](https://openrouter.ai/typesafe/jev-1.14)** | `jev-latest` / `jev-1.14` | `POST /v1/systemone` 或 OpenRouter Decisions API | 纯文本 / 结构化状态 | ~80–120ms / $0.042 per 1M in | 极速纯文本路由、看门狗、召回精筛 |
| **内置兜底** | `@slot:fast_utility` | 现有 `LLMRouter.stream_chat(..., json_mode=True)` | 文本 | ~1–2s | 未配置 `decision` 槽位、Mock 或上游超时降级 |

### 2.2 配置模型与 `models.db` 同步

- **`brain/config_models.py`**：
  - `ModelRoutingConfig` 新增 `decision: SlotRouteConfig`（默认空）。
  - `AppConfig.resolve_slot_profile("decision")`：未显式配置时返回 `None`，由 `DecisionRouter` 显式回退至 `@slot:fast_utility`（绝不误落回 `chat`）。
  - 新增 `DecisionConfig`：`enabled=True`、`timeout_sec=8.0`、`watchdog_min_confidence=0.70`、`recall_min_noul=0.65`、`critic_fastpass_noul=0.85`、`critic_fastpass_score=4.0`。
  - 新增 `WikiConfig`：`enabled=True`、`root_dir="~/Library/Application Support/Qimingxing/wiki"`、`auto_compile_enabled=True`、`read_min_noul=0.70`、`write_min_noul=0.75`、`journal_min_noul=0.70`。
- **`brain/model_config_store.py`**：将 `"decision"` 同步加入 `models.db` 的默认槽位清单（初始化、加载、重置）。
- **用量记账**：`UsageLedgerRecord.slot` 统一记为 `"decision"`，输出成本计 `$0`。

### 2.3 统一决策路由器（新增 `brain/decision_router.py`）

```python
@dataclass
class DecisionAnswer:
    choice: Optional[str] = None
    score: Optional[float] = None
    noul: Optional[float] = None
    confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)

class DecisionRouter:
    async def decide(
        self,
        *,
        state: Union[str, Dict[str, Any], List[Dict[str, Any]]],
        questions: Dict[str, Dict[str, Any]],
        timeout_sec: Optional[float] = None,
    ) -> Tuple[Dict[str, DecisionAnswer], LLMUsage, str]:
        """Return (answers, usage, backend_used: 'gemini_decisions'|'jev'|'fast_utility')."""
```

- 复用 `LLMRouter` 的共享 `httpx.AsyncClient` 连接池，避免重复 TLS 握手。
- 问题指令与选项描述使用简明英文或中英双语以提高概率校准稳定性；任何 HTTP 异常或超时均优雅降级至 `@slot:fast_utility`。

### 2.4 对既有 Worker 链路的 3 处加速

1. **语义看门狗（`brain/worker_watchdog.py`）**：规则层命中后并行问 `action: Choice(continue|nudge|escalate|abort)` + `stalled: Noul`；`confidence >= 0.70` 执行动作，低置信度保守返回 `continue`。
2. **上下文召回精筛（`brain/worker_context.py`）**：FTS5 + Pack 过滤粗召回最多 8 条候选后，若 `decision` 可用则并行问每条 `Noul` 相关性，仅保留 `noul >= 0.65`；超过 1.5s 自动退回 P2 的 `min_score` 门槛。
3. **Critic 验收前置快筛（`brain/worker_verifier.py`）**：Layer 1 结构深检通过后，先对每条 `acceptance_criteria` 并行发 `Noul` + 整体 `Score(1..5)`；全部 `noul >= 0.85` 且 `score >= 4.0` 直接放行跳过生成式 Critic，否则再唤醒 `@slot:worker_critic` 生成具体 `issues` 与 `rework_hint`。

---

## 3. Part B：编译型本地 LLM Wiki（Markdown + 轻量关系层）

### 3.1 目录规范（唯一事实来源）

默认根目录 `~/Library/Application Support/Qimingxing/wiki/`：

```text
wiki/
├── index.md                     # 精简总目录（每条 <= 40 tokens，专供 System One / Planner 秒级导航）
├── Journal/
│   └── YYYY/
│       └── YYYY-MM-DD.md        # 每日任务与讨论流水摘要（带 [[topics/...]] 双向链接）
├── topics/
│   └── <slug>.md                # 持续编译维护的高密度主题页（frontmatter + 结论 + 演进 + [[sources/...]]）
├── sources/
│   └── YYYY/
│       └── MM/
│           └── src_<id>.md      # 来源胶囊（原始 URL / 任务 ID / 摘录 / SHA-256）
├── assets/
│   └── YYYY/
│       └── MM/
│           └── <hash>.<ext>     # 本地归档附件（图片/PDF/图表，不留远程追踪链接）
└── .qimingxing/
    └── wiki_meta.json           # 同步水位与基础统计
```

### 3.2 轻量关系边表（替代独立图数据库）

在现有 SQLite（`brain/memory/schema.py`）新增轻量边表，并复用 `memory_fts`（`item_type='wiki'`）：

```sql
CREATE TABLE IF NOT EXISTS wiki_links (
    src_path TEXT NOT NULL,      -- 如 topics/qimingxing-architecture.md
    dst_path TEXT NOT NULL,      -- 如 sources/2026/12/src_a1b2c3d4.md 或 skill:skill_xxx
    relation TEXT NOT NULL,      -- mentions | derived_from | uses_skill | avoids_pitfall
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (src_path, dst_path, relation)
);
CREATE INDEX IF NOT EXISTS idx_wiki_links_dst ON wiki_links(dst_path);
```

每次写入或检测到外部修改 `.md` 时，解析 `[[...]]` 与 frontmatter 增量同步 `wiki_links` 与 `memory_fts`；删库后可通过 `brain/memory/cli.py wiki-reindex` 从纯 Markdown 目录一键全量重建。

### 3.3 脑侧模块与工具面

- **`brain/wiki/store.py`**：路径白名单校验、Frontmatter 解析与写回、`redact_secrets()` 脱敏、原子写入、`index.md` 维护、增量索引同步与 1 跳邻居查询。
- **`brain/wiki/compiler.py`**：离线合并编译——把新结论与目标 `topics/<slug>.md` 现有正文合并（更新过时结论、附带新 `sources/` 胶囊、保留人类手改标记区 `<!-- human-notes -->` 不覆盖）。
- **`brain/tools/wiki_tools.py`**（5 个工具）：
  - `wiki_search` / `wiki_read` / `wiki_neighbors`（均为 `safe`、`concurrency_safe=True`）：Router 仅开放 `wiki_search`、`wiki_read`；Worker 在 `web_research` / `doc_office` / `dev_ops` 开放全部 3 个只读工具。
  - `journal_append` / `wiki_compile`：归入 `knowledge_wiki` Pack（显式手动调用走 `confirm`，后台任务完成后自动归档受 `config.wiki.auto_compile_enabled` 控制）。

---

## 4. Part C：System One × LLM Wiki 读写协同闭环

### 4.1 读路径：零噪音懒加载（`brain/worker_context.py`）

Worker 启动组装上下文时并发执行（独立超时 1.5s，预算 ≤ 400 tokens）：
1. 读取精简 `index.md`（若超过 60 条，先用 FTS5 预筛 Top-15）。
2. 调用 `DecisionRouter.decide()` 对候选主题并行问 `Noul`，仅保留 `noul >= 0.70` 的 Top-2。
3. **只注摘要不塞全文**：在初始上下文中注入「路径 + 1 句摘要 + 1 跳邻居（含关联 `avoids_pitfall` 技能）」，提示 Worker 需要细节时主动调用 `wiki_read(path)` 懒加载；无合格命中则零 Token 占用。

### 4.2 写路径：高价值离线编译门控（`brain/worker_runner.py`）

后台任务完成且 `verify_ok == True` 后异步触发（不阻塞交付）：
1. 调用 `DecisionRouter.decide()` 一次并行问 3 题：`worth_archiving (Noul)`、`target_topic (Choice: __new_topic__ | 已有 slug)`、`append_journal (Noul)`。
2. `worth_archiving.noul < 0.75` 跳过主题页编译（防琐碎问答污染 Wiki），若 `append_journal.noul >= 0.70` 仅往当日日记追加 2 行摘要。
3. `worth_archiving.noul >= 0.75` 时：落盘 `sources/` 来源胶囊 → 异步编译合并 `topics/<slug>.md` → 刷新 `index.md` / `wiki_links` / `memory_fts` → 追加带 `[[topics/<slug>]]` 的当日日记 → 将 `wiki_topic_path` 与 `wiki_topic_title` 写入 `BackgroundTaskRecord.checkpoint` 与任务完成事件，供工作区任务卡直接展示跳转芯片。

---

## 5. Part D：原生独立工作区融合设计（不动 Wing，不做编辑器）

### 5.1 严格克制的设计边界

- **侧翼（`WorkspaceWing.swift`，380pt）完全不动**：只服务当前对话的即时上下文（对话 / 任务 / 产物），保持轻快。
- **只在 920×620 独立工作区（`WorkspaceRootView.swift`）做增量融合**：保留既有 `左栏 190pt | 中栏 300pt | 右栏 详情` 三栏结构。
- **定位为“高质感阅读 + 轻量操作台”**：不在 Swift 中手搓 Markdown 编辑器，不做 3D/力导向图谱画布；大段编辑点「外部编辑器打开」交给 Obsidian / VS Code / Typora。

### 5.2 Brain 侧 4 个本地 HTTP 接口（新增 `brain/app/routes/wiki.py`）

仅绑定 loopback，遵守现有 `_security_gate`（Host / Origin / Content-Type 校验）：

| 接口 | 方法 | 作用 | 返回核心字段 |
| :--- | :--- | :--- | :--- |
| `/api/wiki/index` | `GET` | 获取主题库、日记列表、来源库索引（支持 `?kind=topic\|journal\|source&tag=...`） | `items: [{path, title, kind, summary, tags, updated_at, private, link_count}]` |
| `/api/wiki/page` | `GET` | 读取单页 Markdown 原文与 1 跳图谱邻居（`?path=topics/...`） | `{path, title, kind, markdown, frontmatter, file_url, neighbors: {topics, sources, pitfalls}}` |
| `/api/wiki/search` | `GET` | 统一全文/标签检索 Wiki 页面（`?q=...&limit=30`） | 匹配页列表 + 命中片段摘要 |
| `/api/wiki/privacy` | `POST` | 切换页面 `private: true/false`（退出或恢复自动召回） | `{path, private}` |

### 5.3 Swift 原生独立工作区三栏改造

1. **左栏导航（190pt，`WorkspaceRootView.swift`、`WorkspaceModels.swift`）**：
   - 将原 5 项过滤器分为上下两组（带极轻分组标题，保持留白克制）：
     - **动态**：今天 · 全部 · 对话 · 任务 · 产物
     - **知识**：**日记**（补齐 [Live Line + Workspace](live-line-workspace.md) 4.3 预留项）· **主题库** · **来源库**
2. **中栏列表（300pt，`WorkspaceStore.swift`、`WorkspaceRootView.swift`）**：
   - 选中「动态」分组时维持现有按日期分组的时间线。
   - 选中「知识」分组时从 `/api/wiki/index` 拉取列表：
     - 「主题库」显示标题 + 最多 2 个标签胶囊 + 1 行摘要 + 来源/关联计数；
     - 「日记」按日期倒序展示每日聚合摘要；
     - 顶部搜索框在「知识」视图下走 `/api/wiki/search`（或「全部」视图下合并展示流水命中与 Wiki 命中）。
3. **右栏详情（复用现有原生 Markdown / Charts / Mermaid / 卡片组件）**：
   - **顶部轻量动作条**：
     - `在 Finder 显示`（`NSWorkspace.shared.activateFileViewerSelecting`）
     - `外部编辑器打开`（`NSWorkspace.shared.open(fileURL)`）
     - `让启明星更新这页`（唤起 Quick Entry 并预填带当前 Wiki 路径的追问上下文）
     - `设为私密` 开关（调用 `POST /api/wiki/privacy`）
   - **底部「1 跳关联区」**：
     - 3 行紧凑可点击芯片：`关联主题`（`[[topics]]`）、`引用来源`（`sources/`）、`关联避坑经验`（`pitfalls`）。
     - 点击主题/来源芯片直接在工作区内切换选中对应页面（带简单的返回栈 `← 返回上一页`），点击避坑芯片展开该条避坑摘要。
4. **任务详情卡双向打通**：
   - 当 `TaskStatusPayload` / `BackgroundTaskRecord` 携带已编译的 `wiki_topic_path`（可选增量字段，兼容旧协议）时，工作区里的**任务详情卡**顶部展示一行可点芯片：`已沉淀至主题：<标题> →`，点击直接切到「主题库」并定位该页。

---

## 6. 分阶段实施排期、文件改动总表与验收标准

### 6.1 推荐实施节奏

1. **Phase 1（System One 底座）**：新增 `decision` 槽位（含 `models.db`）与 `brain/decision_router.py`，接入 Watchdog、召回精筛与 Critic 前置快筛；跑 L2 对比延迟与成本降幅。
2. **Phase 2（LLM Wiki 脑侧存储 + 4 个 HTTP 接口）**：落地 `brain/wiki/`、`wiki_links` 边表、`brain/tools/wiki_tools.py`、`brain/app/routes/wiki.py` 与 `wiki-reindex` CLI。
3. **Phase 3（System One × Wiki 读写协同闭环）**：打通 `worker_context.py` 的 `index.md` 读导航懒加载与 `worker_runner.py` 的任务后写门控异步编译；跑真实任务验证 1–2 周沉淀质量。
4. **Phase 4（Swift 独立工作区融合）**：在 `shell_macos` 独立工作区接入左栏「知识」分组、主题/日记/来源列表、详情页动作条与底部 1 跳关联芯片、任务卡跳转。

### 6.2 文件改动总表

| 阶段 | 文件路径 | 操作 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **Phase 1** | `brain/config_models.py`、`config_io.py`、`model_config_store.py`、`config.example.yaml` | 修改 | 新增 `decision` 路由槽位、`DecisionConfig`、`WikiConfig` 与 `models.db` 持久化同步 |
| **Phase 1** | `brain/decision_router.py` | 新增 | 统一 `decide()` 适配器（Gemini Decisions / Jev / OpenRouter，自动回退 `fast_utility`） |
| **Phase 1** | `brain/worker_watchdog.py`、`worker_context.py`、`worker_verifier.py` | 修改 | Watchdog 置信度裁决、召回 `Noul` 精筛、Critic 前置快筛 |
| **Phase 2** | `brain/memory/schema.py`、`sqlite_store.py`、`backend.py`、`cli.py` | 修改 | `wiki_links` 边表、1 跳邻居查询、`memory_fts`（`item_type='wiki'`）与 `wiki-reindex` |
| **Phase 2** | `brain/wiki/__init__.py`、`store.py`、`compiler.py` | 新增 | Markdown 读写、脱敏与路径安全、`index.md` 维护、离线合并编译与来源胶囊 |
| **Phase 2** | `brain/tools/wiki_tools.py`、`brain/tools/__init__.py`、`brain/worker.py` | 新增/修改 | 5 个 Wiki 工具注册与 Router/Worker Pack 归属 |
| **Phase 2** | `brain/app/routes/wiki.py`、`brain/main.py` | 新增/修改 | 挂载 `/api/wiki/index`、`/api/wiki/page`、`/api/wiki/search`、`/api/wiki/privacy` |
| **Phase 3** | `brain/worker_context.py`、`worker_runner.py`、`protocol/models.py` | 修改 | `index.md` 读导航懒加载、写门控异步编译、任务状态可选回传 `wiki_topic_path` |
| **Phase 4** | `shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceModels.swift`、`WorkspaceStore.swift`、`WorkspaceRootView.swift` | 修改 | 独立工作区左栏「知识」分组、Wiki 列表/搜索、详情页动作条与底部 1 跳关联芯片、任务卡跳转（不动 `WorkspaceWing.swift`） |
| **测试** | `tests/test_decision_router.py`、`tests/test_llm_wiki.py`、`tests/test_wiki_system_one_loop.py`、`shell_macos/Tests/QimingxingTests/WorkspaceWikiTests.swift` | 新增 | 覆盖协议解析与回退、Critic 快筛、路径防逃逸与脱敏、`wiki_links` 重建、读写门控、Swift 工作区视图与跳转 |

### 6.3 核心验收标准

- **System One 兼容**：未配置 `decision` 槽位时全量 383+ Python / 114 Swift 既有测试零破坏全绿；配置决策端后，Critic 高置信度用例跳过生成式 Critic，Watchdog 低置信度不误中止。
- **Wiki 可持续与安全**：删除 SQLite 后执行 `wiki-reindex` 可 100% 从纯 Markdown 目录恢复 `wiki_links` 与 FTS 索引；路径穿越与符号链接逃逸被硬拒；敏感密钥在落盘前全部脱敏。
- **工作区融合体验**：`WorkspaceWing` 保持轻量无改动；独立工作区可在 1 秒内切换「动态 / 知识」、渲染原生富媒体 Markdown、通过底部芯片完成 1 跳跳转与返回，且从已完成任务卡可一键直达对应的 Wiki 主题页。
