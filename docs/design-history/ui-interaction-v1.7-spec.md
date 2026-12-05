# 启明星（Qimingxing）UI 交互设计增量与重构规范（v1.6 – v1.7）
> 设计史｜本文保留用于追溯设计演化与工程决策，不代表当前实现。

> 文档状态：定稿待评审（基于 `v1.6.0` 真实代码基线审计）
> 适用范围：`shell_macos/` 原生客户端（SwiftUI + AppKit）及配套 Brain 本地接口
> 前置基线：[interaction-prompt-spec.md](interaction-prompt-spec.md)（Prompt 0–8）、[system-one-llm-wiki-plan.md](system-one-llm-wiki-plan.md)、[p2-p3-task-capability-evolution-plan.md](../archive/plans/p2-p3-task-capability-evolution-plan.md)

---

## 一、现状盘点与设计原则

### 1.1 `v1.6.0` 代码基线已落地能力（无需重复设计）

经核对 `shell_macos/Sources/QimingxingUI/` 与 `brain/` 源码，以下 UI/交互能力已完整落地：

- **原生交互五件套**：折耳磁吸托盘（`DropPocketController.swift`）、对讲机语音（`WalkieTalkieVoiceController.swift`）、屏幕圈选问答（`SpatialLassoController.swift`）、光标原位替换（`GhostWriteEngine.swift`）、产物拖出即交付（`FilePromiseDrag.swift`）。
- **高危审批队列**：`ApprovalSheetController.swift` 已落地 `0.45s` 长按确认、触觉反馈、Reduce Motion 冷却降级与 `1 / N` 队列切换。
- **富媒体与主题体系（v1.4）**：原生 Swift Charts（`QMXChartView`）、离线 Mermaid（`QMXDiagramView`）、Metrics / Timeline / Comparison 结构化卡片、外观主题切换（`QMXAppearanceMode`）与菜单栏重组。
- **独立工作区 Wiki 骨架**：`WorkspaceRootView.swift` 与 `WorkspaceStore.swift` 已接入左栏「动态 / 知识（日记 / 主题库 / 来源库）」与 `/api/wiki/*` 基础读取。

### 1.2 本次增量聚焦的 4 大缺口

1. **设置中心配置断层与过载**：`brain/config_io.py` 已暴露 `model_routing.decision`、`decision.*`、`wiki.*`、`background_tasks` 认知 3 开关（`plan_enabled` / `critic_enabled` / `parallel_readonly_tools`）与 `watchdog_enabled`，但前端尚未展示；同时「模型与路由」单页已严重过长。
2. **工作区 Wiki 详情页 4 处可用性缺陷**：430pt 窄右栏顶栏按钮挤压标题、`onOpenTable` 空回调导致 Wiki 宽表点不开、底部 1 跳关联不换行且点击 `skill:*` 避坑项报错、缺少 Tag 筛选与外部修改后的刷新入口。
3. **后台任务轨迹、沙箱与审批语义缺失**：任务详情未区分「规划 → 执行 → 验收/返工」阶段与 `python_sandbox` 内核隔离/拦截态；审批弹窗未映射 Wiki 写入、沙箱及 P3 外部技能安装扫描结果。
4. **技能、避坑经验与定时任务无用户入口**：后端已沉淀 `skills`（含 P2 避坑）、`scheduled_tasks` 与 `today_usage`，但原生壳尚无可视化管理与观测入口。

### 1.3 必须守住的 3 条克制边界

- **主浮窗与侧翼做减法**：Quick Entry（760pt）与附着侧翼（380pt）只承载“当前一轮”的即时上下文，不塞入 Wiki、技能管理或复杂认知设置。
- **延续 Quiet Native 视觉令牌（Prompt 0）**：全部新增组件严格使用 `DesignSystem.swift` 中的 `QMXTheme` 令牌（`window` / `surface` / `surfaceRaised` / `surfaceMuted` / `field` / `hairline`、`accent` / `success` / `warning` / `danger`）、圆角梯度（`22 / 20 / 14 / 9 / 5pt`）与 `.qmxProminent` / `.qmxSecondary` / `.qmxDestructive` / `.qmxIcon` 按钮样式，不新增独立窗口形态。
- **只做高质感阅读与轻量管控**：Wiki 与技能正文大段编辑统一交由外部编辑器（Obsidian / VS Code），不在 Swift 中手搓重型 Markdown 编辑器。

---

## 二、模块一：设置中心重构与新配置暴露（修订 Prompt 7）

涉及文件：`SettingsModels.swift`、`SettingsViewStore.swift`、`SettingsRootView.swift`

### 2.1 左侧导航分组重组（210pt 侧栏，6 页 → 8 页）

窗口尺寸维持 `860×580pt`（最小 `760×520pt`），左侧 `.sidebar` 导航由 2 组调整为 3 组，职责边界清晰：

| 分组 | 分页名称 | SF Symbol | 副标题 | 保存机制 |
| :--- | :--- | :--- | :--- | :--- |
| **核心设置** | 通用与外观 | `gearshape` | 启动、外观、通知与系统权限 | 即时生效 |
| **核心设置** | 模型与路由 | `cpu` | 服务商池、能力槽位与 System One | 底部保存 |
| **核心设置** | 语音与隐私 | `waveform.and.mic` | 隐私模式与语音闭环 | 底部保存 |
| **知识与能力** | **知识与后台** *(新增)* | `books.vertical` | 本地 Wiki、后台认知与沙箱隔离 | 底部保存 |
| **知识与能力** | **技能与经验** *(新增)* | `sparkles` | 避坑经验、外部技能与定时任务 | 即时生效 |
| **系统与扩展** | 快捷键 | `command` | 全局与壳内快捷键 | 底部保存 |
| **系统与扩展** | 浏览器自动化 | `safari` | 隔离浏览器与 live 接管 | 底部保存 |
| **系统与扩展** | MCP 服务 | `puzzlepiece.extension` | 第三方 MCP Server | 即时生效 |

### 2.2 「模型与路由」页：槽位分组 + 补齐 `decision`（System One）

将原「能力路由」长列表拆分为 4 个逻辑分区，减少视觉压迫感，并将原「后台任务」区块迁移至「知识与后台」页：

1. **对话与感知**：`对话（chat）`、`识图 / 看屏 / OCR（vision_ocr）`、`后台快任务（fast_utility）`。
2. **后台执行与认知**：保留「后台 Worker 跟随对话模型」「规划 / 返工模型跟随 Worker」「交付验收 Critic 跟随 Worker」三枚开关，关闭开关时就地展开对应 `slotRow`。
3. **决策快筛（System One）** *(新增)*：
   - 开关：「启用独立 System One 决策模型（`decision`）」。
   - 开启后显示 `slotRow("决策模型", slot: $store.decisionSlot, kind: .fast)`；未配置或关闭时，行下以 `11pt` `textTertiary` 说明：「未单独指定时，自动回退至「后台快任务」模型执行 Watchdog、召回精筛与 Critic 快筛。」
   - 底部折叠区 `DisclosureGroup("高级决策阈值")`：收纳 `timeout_sec`、`watchdog_min_confidence`（0.70）、`recall_min_noul`（0.65）、`critic_fastpass_noul`（0.85）、`critic_fastpass_score`（4.0），默认收起，不干扰普通用户。
4. **语音与生图**：`图像生成`（自动探测开关 + 槽位）、`语音识别（asr）`、`语音合成（tts + 音色）`。

### 2.3 新增「知识与后台」分页布局

采用原生 `.grouped` 表单分 4 个 `Section`：

- **Section 1：本地知识库（LLM Wiki）**
  - `Toggle("启用本地知识库（LLM Wiki）", isOn: $store.wikiEnabled)`
  - `Toggle("后台任务完成后自动沉淀主题页与日记", isOn: $store.wikiAutoCompile)`（依赖总开关）
  - 存储目录行：等宽路径展示（`wiki.root_dir`）+「更改目录…」按钮（调用 `NSOpenPanel` 选目录）+「在访达中打开」按钮。
  - 折叠区 `DisclosureGroup("沉淀与召回门槛")`：`read_min_noul`（0.70）、`write_min_noul`（0.75）、`journal_min_noul`（0.70）。
- **Section 2：后台任务认知引擎**
  - `Toggle("重启后自动恢复中断的后台任务", isOn: $store.autoResumeTasks)`（从原路由页迁入）
  - `Toggle("任务执行前自动规划（Planner）", isOn: $store.planEnabled)`
  - `Toggle("交付前独立语义验收（Critic）", isOn: $store.criticEnabled)`
  - `Toggle("只读工具并行执行", isOn: $store.parallelReadonlyTools)`
  - `Toggle("启用停滞看门狗（Watchdog）", isOn: $store.watchdogEnabled)`
- **Section 3：Python 代码沙箱（`python_sandbox`）**
  - `Toggle("启用本地 Python 数据分析沙箱", isOn: $store.sandboxEnabled)`
  - `Toggle("强制 macOS Seatbelt 内核隔离（fail-closed）", isOn: $store.sandboxUseSeatbelt)`，副标题说明：「开启后拒绝联网与越界读取；若系统隔离不可用则直接拦截，绝不降级裸跑。」
- **Section 4：今日用量概览（只读状态卡）**
  - 单行紧凑指标卡（复用 `surfaceRaised` + `0.5pt` hairline）：展示 `今日调用 N 次` · `今日费用 ¥X.XX` · `前缀缓存命中率 XX%`，右侧附小号刷新按钮（数据源：`GET /api/memory/debug` 的 `today_usage`）。

---

## 三、模块二：独立工作区 Wiki 详情页精修（修订 Prompt 4）

涉及文件：`WorkspaceRootView.swift`、`WorkspaceStore.swift`

### 3.1 修复 430pt 右栏顶栏挤压

独立工作区默认 `920×620pt`（最小 `820×540pt`），扣去左栏 `190pt` 与中栏 `300pt` 后，右栏净宽仅 `430pt`（最小 `330pt`）。原 `wikiDetail` 顶栏并排 4 个全文字按钮会严重挤占标题空间。

**新顶栏结构（高度 `52pt`，左右内边距 `24pt`）**：

```text
[ < ]  页面标题（18pt Semibold, lineLimit(1), truncationMode(.tail)）   [🔒]  [↻ 更新]  [⋯]
```

- **返回键 `<`**：仅在 `!store.wikiHistory.isEmpty` 时显示，`.qmxIcon`。
- **标题区**：主标题 `18pt Semibold`，下方以 `10.5pt monospaced` `textTertiary` 显示相对路径（如 `topics/qimingxing-architecture.md`）；若 `page.isPrivate == true`，路径旁附 `warning` 色极简胶囊「私密 · 不参与召回」。
- **右侧 3 个紧凑控件**：
  1. **私密切换图标钮**（`.qmxIcon`）：`lock.fill`（激活态 `warning`）/ `lock.open`，悬停 `qmxTooltip` 提示「设为私密（不参与自动召回）」/「恢复自动召回」。
  2. **主动作按钮**（`.qmxSecondary`）：`Label("更新", systemImage: "arrow.triangle.2.circlepath")`（约 `68pt` 宽），点击带路径唤起 Quick Entry。
  3. **更多菜单 `⋯`**（`Menu` + `.qmxIcon`）：收纳「在 Finder 显示」「在外部编辑器打开」「复制文件路径」「复制 Markdown 原文」。

### 3.2 接通 Wiki 内表格大窗预览

将 `wikiDetail` 中 `MarkdownMessageView` 的空回调 `onOpenTable: { _ in }` 替换为：

```swift
onOpenTable: { table in
    store.openCardTable(table, media: nil, contextTitle: page.title)
}
```

确保 Wiki 主题页里的宽表（>4 列）点击「媒体区 →」后，与对话内表格一致，自动拉起独立宽表大窗并支持复制 TSV / 拖出 CSV。

### 3.3 1 跳关联区：流式换行 + 避坑项安全分流

原 `wikiNeighborSection` 的 `HStack` 会横向溢出，且点击 `pitfalls`（`skill:skill_xxx`）会误调 `openWikiPage` 报错。

- **布局升级**：改用流式自动换行布局（复用或抽取 `QMXFlowLayout(spacing: 6, lineSpacing: 6)`），不再截断在 `prefix(4)`（改为默认展示最多 `8` 项，超出显示 `+N` 展开）。
- **可读标签清洗**：芯片文本剥离目录前缀与 `.md` 后缀（如 `topics/invoice-sop.md` 显示 `invoice-sop`，优先取后端返回标题；`skill:skill_xxx` 显示技能名）。
- **三类芯片语义与点击行为**：
  - `关联主题`（图标 `books.vertical`）：点击切换当前页并入栈 `wikiHistory`。
  - `引用来源`（图标 `link`）：点击切换打开 `sources/` 胶囊页。
  - `关联避坑`（图标 `exclamationmark.triangle` + `warning` 语义点）：点击**不调 `openWikiPage`**，改为在芯片下方弹出轻量 `Popover`（宽 `300pt`），展示该避坑技能的标题、触发条件与避坑要点，底部提供「前往技能管理 →」跳转按钮（打开设置中心「技能与经验」页并定位该项）。

### 3.4 中栏增加 Tag 筛选与手动刷新

- `wikiTimeline` 顶栏改为 `HStack`：`搜索知识库` 输入框 + 右侧 `28×28pt` 刷新图标按钮（`.qmxIcon`，`arrow.clockwise`，用于外部编辑 `.md` 后一键刷新列表与计数）。
- 当当前分类存在标签时，搜索框下方展示一行 `26pt` 高横向无滚动条 Tag 筛选胶囊（`全部` + 高频标签），选中态使用 `QMXTheme.accentSoft` 底色与 `QMXTheme.accent` 文字。

---

## 四、模块三：后台任务轨迹、沙箱反馈与审批语义升级（修订 Prompt 4 & Prompt 6）

涉及文件：`WorkspaceRootView.swift`、`ApprovalSheetController.swift`、`Models.swift`

### 4.1 后台任务详情页升级（`WorkspaceRootView.itemBody(.task)`）

将原单段纯文本摘要升级为 4 层清晰结构（垂直间距 `12pt`）：

1. **顶部沉淀跳转条（条件展示）**：若 `wikiTopicPath` 非空，保留「已沉淀至主题：{title} →」芯片，置于标题下方最显眼位置。
2. **状态与阶段轨迹条**：
   - 顶行：语义状态胶囊（`running` 蓝、`waiting_approval` 琥珀、`completed` 绿、`failed / stalled` 红）+ 进度百分比 + 若任务调用过 `python_sandbox`，旁挂极简灰色胶囊「`lock.shield` 沙箱隔离」。
   - 阶段步进条（横向 3–4 节点，复用 `QMXTheme.accent` / `success` / `textTertiary`）：`规划` → `执行` → `验收`（若有返工，在 `验收` 节点旁以 `warning` 色标注 `返工 ×N`）；若后端暂未下发细粒度阶段列表，则按 `status` 与 `progress` 自动推导当前高亮节点。
3. **摘要与安全拦截说明卡**：
   - 常规态：`resultSummary` / `currentStep` 渲染于 `surfaceRaised` 卡片内。
   - **拦截/停滞态**（`blockReason` 或 `watchdogReason` 非空）：单独渲染一张 `warning.opacity(0.10)` 浅底 + `0.5pt` `warning.opacity(0.35)` 描边的提示卡，左侧 `exclamationmark.shield.fill` 图标，右侧用清洗后的自然语言说明原因（例如「已拦截：沙箱脚本尝试通过符号链接访问授权目录外的文件」「已拦截：当前系统不支持内核沙箱隔离，已安全中止执行」），严禁直接输出原始 Python traceback 或路径堆栈。
4. **产物媒体网格与快捷动作**：保留现有 `MediaStripView(mode: .expanded)` 与「打开产物文件夹 / 快速预览 / 复制文件 / 在访达中显示」，并为表格/代码/文件产物接入已有的 `FilePromiseDrag` 拖出即交付能力。

### 4.2 审批弹窗扩展（`ApprovalSheetController.swift`）

- **补齐新工具的语义化标题（`humanTitle`）与来源（`sourceText`）**：
  - `wiki_compile` → 「允许更新本地知识库主题页？」（来源：来自启明星知识库）
  - `journal_append` → 「允许写入今日知识库日记？」（来源：来自启明星知识库）
  - `python_sandbox` → 「允许在隔离沙箱中运行分析脚本？」（来源：来自 Python 沙箱）
  - `skill_install` → 「允许安装外部领域技能？」（来源：来自外部技能源 · Tier A/B）
  - `skill_manage` → 「允许修改或卸载技能配置？」（来源：来自启明星技能管理）
- **补齐字段中文映射（`humanKey`）**：新增 `topic_path`（主题页）、`source_tier`（来源等级）、`scan_summary`（安全扫描）、`risk_flags`（风险项）、`writable_paths`（可写目录）、`use_seatbelt`（内核隔离）。
- **高危长按判定扩展（`ApprovalDetailOrder.requiresHold`）**：除 `high` / `danger` / `browser_act` 外，外部技能安装（`skill_install`）当扫描存在 `warning` 或以上风险项时，强制触发 `0.45s` 长按确认 + 触觉反馈。
- **P3 双层安全扫描摘要卡（条件渲染）**：当 `item.toolName == "skill_install"` 时，在 `detailsCard` 顶部置顶一块紧凑扫描结果栏：左侧状态灯（绿=双层扫描通过 / 琥珀=需人工复核 / 红=高危拦截）+ 规则扫描/语义扫描结果标签 + 权限范围摘要。

---

## 五、模块四：技能、避坑经验与定时任务管理（新增 Prompt 10）

涉及文件：`SettingsRootView.swift`（或拆分为独立 `SkillsSettingsPane.swift`）、`BrainClient.swift`

### 5.1 「技能与经验」分页结构（设置中心内，不另开新窗）

顶部采用 `Picker(.segmented)` 三段切换（`maxWidth: 360pt`），默认选中第一项：

1. **避坑与自学习（P2）**：
   - 顶部轻量开关行：「任务完成后自动沉淀避坑经验（`tools.skills.auto_learn`）」+ 刷新按钮。
   - 列表行（每行 `surfaceRaised` 卡片，圆角 `12pt`）：
     - 顶行：类型小胶囊（`避坑` 琥珀色 / `经验` 蓝灰色）+ 标题 + 适用 Pack 标签（如 `doc_office`、`web_research`）+ 右侧行内 `Toggle`（启停）。
     - 副行：一行触发场景摘要 + 命中次数（如 `已复用 4 次`）。
     - 点击展开 `DisclosureGroup`：查看完整触发条件、规避步骤、关联 Wiki 主题（可点击跳转工作区），底部提供 `.qmxDestructive`「删除」按钮（二次确认）。
2. **外部领域技能（P3 预留/同步落地）**：
   - 顶部说明条 +「扫描/刷新」按钮；若当前无已安装外部技能，显示清晰空态说明（如何通过对话 `skill_discover` 发现并经双层安全扫描后安装）。
   - 已安装技能卡片：
     - 顶行：状态点（`active` 绿 / `disabled` 灰 / `quarantined` 红）+ 技能名 + 来源等级徽章（`Tier A` / `Tier B`）+ 行内启停开关。
     - 战绩条（等宽 `10.5pt` `textTertiary`）：`使用 N 次 · Critic 一次通过率 XX% · 返工 N 次`。
     - 展开 `Overlay 伴生心得`：分区展示 `适用边界（when_to_use）`、`不适用（when_not_to_use）`、`最佳实践（best_practices）`、`本地避坑（local_pitfalls）`，支持「在访达中打开目录」「重置心得」「卸载」。
     - 若文件 SHA-256 校验失败进入 `quarantined` 态，卡片顶部显示 `danger` 色警示条「技能文件已被外部改动，已自动隔离」+「重新校验 / 卸载」按钮。
3. **定时任务（Scheduler）**：
   - 列出当前 `scheduled_tasks`：任务标题、类型胶囊（`纯提醒 · 零 Token` / `定时摘要`）、调度规则（如 `每日 22:00`）、下次执行时间、状态开关与「取消任务」按钮，解决此前只能通过自然语言查/删定时任务的盲区。

### 5.2 配套最小 Brain 本地接口清单

| 接口 | 状态 | 用途 |
| :--- | :--- | :--- |
| `GET / POST /api/config/settings` | **已存在**（需补 `decision` / `wiki` / `python_sandbox` / `skills` 写入透传） | 设置中心读写配置 |
| `GET /api/wiki/index`、`page`、`search`、`POST /api/wiki/privacy` | **已存在** | 工作区知识库列表、详情、检索与私密切换 |
| `GET /api/memory/debug` | **已存在** | 获取 `today_usage`、`skills`、`scheduled_tasks` 概览 |
| `GET /api/skills`、`POST /api/skills/{id}/toggle`、`DELETE /api/skills/{id}` | **待新增（轻量）** | 「技能与经验」页列表、启停、Overlay 查看与删除 |
| `GET /api/scheduled_tasks`、`DELETE /api/scheduled_tasks/{id}` | **待新增（轻量）** | 定时任务列表与取消 |

---

## 六、可直接复用的系统级 Prompt 增补稿

以下提示词可直接追加或替换 [interaction-prompt-spec.md](interaction-prompt-spec.md) 中的对应章节，并继续配合 **Prompt 0（Quiet Native Design System）** 使用：

### Prompt 4 增量修订：独立工作区「知识」融合与精修

```text
在独立工作区窗口（WorkspaceRootView，920×620pt，最小 820×540pt）中完善「动态 + 知识（LLM Wiki）」双分组体验，保持 380pt 附着侧翼（WorkspaceWingView）轻量不动：

1. 左栏（190pt）：保留「动态（今天/全部/对话/任务/产物）」与「知识（日记/主题库/来源库）」两组筛选及等宽计数徽章。
2. 中栏（300pt）知识列表：搜索框右侧配 28×28pt 刷新图标按钮（重载外部修改的 .md）；存在标签时在搜索框下方展示 26pt 横向 Tag 筛选胶囊。
3. 右栏（净宽 330–430pt）Wiki 详情页：
   - 顶栏严禁并排 4 个全文字按钮挤压标题；收敛为「条件返回键 < + 18pt 标题（下附 monospaced 路径与私密胶囊）+ 私密锁图标钮（.qmxIcon）+ 短主按钮「更新」+ 更多菜单 ⋯（Finder 显示 / 外部编辑器打开 / 复制路径 / 复制 Markdown）」。
   - 正文 MarkdownMessageView 必须将 onOpenTable 接通 store.openCardTable，支持在独立宽表大窗打开 Wiki 表格。
   - 底部 1 跳关联区使用流式换行布局（禁止单行溢出 HStack），显示可读标题而非裸路径；点击 topics/sources 跳转并入栈 wikiHistory；点击 pitfalls（skill:*）弹出 300pt 避坑详情 Popover（含跳转技能管理入口），严禁调用 openWikiPage。
4. 后台任务详情页：顶部保留「已沉淀至主题 →」跳转芯片；正文增加「规划 → 执行 → 验收（含返工次数）」阶段轨迹条与「沙箱隔离」角标；blockReason / watchdogReason 渲染为独立 warning 提示卡并清洗原始堆栈。
```

### Prompt 7 增量修订：设置中心导航重组与 System One / 知识 / 后台配置

```text
将设置中心（SettingsRootView，860×580pt，左侧 210pt .sidebar）重构为三组 8 页：
- 核心设置：通用与外观、模型与路由、语音与隐私
- 知识与能力：知识与后台、技能与经验
- 系统与扩展：快捷键、浏览器自动化、MCP 服务

关键分页要求：
1. 模型与路由：将能力槽位按「对话与感知」「后台执行与认知」「决策快筛（System One）」「语音与生图」分 4 组呈现；新增 decision 槽位及开关，未配置时提示自动回退至后台快任务模型；decision 阈值收纳在默认关闭的 DisclosureGroup 中。
2. 知识与后台：包含本地 Wiki（开关、自动沉淀开关、目录选择与 Finder 打开、折叠阈值）、后台认知引擎（重启续跑、Planner、Critic、只读并行、Watchdog 开关）、Python 沙箱（总开关 + Seatbelt fail-closed 开关）以及只读「今日用量概览」单行指标卡（调用次数、费用、缓存命中率）。
```

### Prompt 10（新增）：技能、避坑经验与定时任务管理

```text
在设置中心「技能与经验」分页内采用顶部三段切换（避坑与自学习 / 外部领域技能 / 定时任务），严禁另开独立大窗：
1. 避坑与自学习：顶部提供 auto_learn 开关；卡片展示类型胶囊（避坑/经验）、标题、Pack 标签、复用次数与行内启停开关，展开查看触发条件、规避步骤及关联 Wiki 入口，支持二次确认删除。
2. 外部领域技能：展示状态点（active/disabled/quarantined）、Tier A/B 来源徽章、战绩条（使用次数/Critic 一次通过率/返工次数）与行内启停开关；展开查看 overlay.json 伴生心得（适用/不适用/最佳实践/本地避坑）并支持打开目录、重置心得与卸载；被篡改进入 quarantined 态时顶部显示 danger 警示条。
3. 定时任务：列出任务标题、类型（纯提醒/定时摘要）、调度规则、下次运行时间与取消操作。
4. 审批弹窗联动（ApprovalSheetController）：补齐 wiki_compile、journal_append、python_sandbox、skill_install、skill_manage 的中文语义标题与字段映射；skill_install 顶部置顶双层安全扫描摘要卡，存在 warning 及以上风险项时强制启用 0.45s 长按确认与触觉反馈。
```

---

## 七、分阶段落地排期与验收 DoD

| 阶段 | 范围 | 依赖 | 验收标准（DoD） |
| :--- | :--- | :--- | :--- |
| **P0（立即可做，半天–1 天）** | ① 修复 `WorkspaceRootView.swift` Wiki 详情 4 处硬伤（顶栏收敛、表格回调、1 跳流式换行与避坑 Popover、刷新与 Tag 筛选）；② `SettingsRootView.swift` 拆出「知识与后台」页，补齐 `decision` 槽位、Wiki 配置、Worker 3 认知开关与今日用量卡；③ 补齐 `ApprovalSheetController` 新工具文案映射。 | 仅需极小后端补丁（`save_settings_to_yaml` 透传 `decision` / `wiki` / `python_sandbox`） | 820pt 最小窗宽下 Wiki 标题无挤压、宽表可弹窗、1 跳芯片换行无溢出且点击 `skill:*` 不报错；设置页保存 `decision` / `wiki` / 认知开关后重载一致；XCTest 全绿。 |
| **P1（随 v1.7 技能闭环同步）** | ① 新增「技能与经验」设置页（避坑、外部技能 Overlay 心得、定时任务）；② 后台任务详情阶段轨迹条与沙箱安全拦截卡；③ `skill_install` 双层安全扫描审批卡。 | Brain 补 `/api/skills` 与 `/api/scheduled_tasks` 轻量接口及任务阶段字段 | 可视化启停/删除避坑技能与定时任务；`quarantined` 态高亮拦截；`skill_install` 高危项强制 `0.45s` 长按确认；同步更新 `docs/design-history/interaction-prompt-spec.md`。 |
