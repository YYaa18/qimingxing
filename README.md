# 启明星（Qimingxing）— v2.7.0

> **v2.7.0** 启明星可以在动手前从原始需求推导验收标准，在交付前独立复核汇总结果，并从已验证的任务中提炼可复用的技能。[发布说明](docs/releases/release-notes-v2.7.0.md) · [文档入口](docs/README.md)

原生 macOS AI 桌面助手与双核本地协同工作台（**Live Document 活文档 + AI Smart Table 智能表格**）。采用 **晨雾暖纸 + 拂晓深靛**（Stitch DESIGN_V2）视觉体系、Protocol v1.0 **12/12 全量 macOS Host Capabilities** 原生桥接、双 Surface（`live_doc` / `live_sheet`）协同协议，以及完全本地化的三层长期记忆与沙箱计算引擎。

---

## 核心特性

- **从原始需求到最终验收**
  - 对适用的后台推理任务，Router 在生成答案前确定可检查的要求、边界条件和反例。你可以直接描述目标和限制，无需事先写出完整的测试方案。
  - 汇总后，独立验收调用逐项核对原始需求、交付内容和分支证据。发现遗漏或矛盾时，可定位到相关分支局部返工，保留已通过的成果。缺少必要验证时，任务会保留未验证状态。

- **从交付经验中学习技能**
  - 自动学习开启时，Worker 在任务结束后异步复盘。模型依据验收记录判断是否值得沉淀，提炼适用条件、操作步骤、检查方法和反例。验收被拒的任务只记录教训。
  - 例如，先分析两家门店的付费率为何分别上升、合计却下降，再核对两条产线的不合格率。模型可以复用“固定原有权重，分开计算组内变化与构成变化”的方法，并用新数据独立复算。遇到无关任务时可以跳过。
  - 新生成的 `SKILL.md` 作为候选方法保存在本地 SQLite 中，限同一会话的纯推理任务选用。它不会自动安装到全局，也不会增加工具权限。选择与复盘会消耗模型预算，可通过 `tools.skills.auto_learn` 关闭自动学习。

- **多 Worker 协作与动态重规划**
  - 例如，要求“核对各门店两期净销售变化，再根据下周报价找出预算内最优推广组合”。模型可以分别核算经营指标和推广方案，交叉检查后由主责汇总。无需指定并行。
  - 可按授权配置分支的数据范围、依赖和替补。复核缺失时可只重试复核，局部错误可调整分工并返工。已通过的分支保留原成果，最终交付仍须独立验收。
  - 系统按当前会话中的历史质量、费用和技能选择角色。分工取决于任务与可用预算，单人完成也是有效选择。

- **交付验证与经验复用**
  - 经授权可回放 Python 纯函数、验证 SQLite 事务与撤销、复算 Excel 公式、在浏览器中检查页面和交互，并通过真实截图开展视觉复核。
  - 本地复算和页面验证分别需要 LibreOffice、Playwright Chromium。视觉复核需要配置视觉模型。环境不可用时会保留未验证状态。
  - 同一会话的 Worker 可试用彼此的经验，验证后再吸收。子任务样本如需修正，须独立复算，不得覆盖主任务的验收要求。

- **前台对话与后台 Worker**
  - 模型可将独立核算、情景推演等任务交给后台，短追问和交互看板可留在前台。收到任务回执后，快捷面板显示任务状态。
  - 通过 `task_dispatch` 省略能力包或传入 `packs=[]` 时，Worker 仅做文本推理，不开放业务工具或联网检索。系统仍会保存内部任务记录和报告。
  - Worker 按任务预算执行和复核，语义验收不可用时保留未验证状态。涉及金额或数据库变更时，请在执行前核对输入、计算和回滚条件。

- **任务恢复与技能发现**
  - 重启后检查任务租约、最新检查点和操作回执。可能发生过写入且结果不明时，暂停等待确认。
  - 模型可按任务需要发现并读取适用技能。技能不能扩大任务已有授权。

- **快捷面板与可视化**
  - 清空多行草稿后回收输入区占用的高度。长问题可展开，回答支持分层待办、分隔线和表格预览。
  - 交互看板支持深浅主题，可用趋势、结构和贡献分解展示数据。

- **长程任务无损引用压缩与 KV-Cache 引擎（v2.4.0）**
  - **无损引用归档（`obs_id` + 结构化目录卡）**：替代 4K–6K 一刀切截断，保留完整工具输出原件并自动生成含 URL、Markdown 标题与表格表头行号的目录索引卡，支持按需精确回查。
  - **API 真实读数锚定 + 三层有效预算**：基于上一轮真实 `usage.prompt_tokens` 锚定估算并结合模型延迟安全上限（慢推理 `64K` / 快速大窗口 `160K`），按 **72% 软折叠 / 88% 语义压缩 / 96% 应急** 分档触发。
  - **7 项前缀缓存保护**：全局静态 L0 系统前缀、两级工具 Schema 掩码拦截、SHA-256 零 Token 内容指纹去重、暖前缀续写返工（Warm-Prefix Rework）、Anthropic 双块 System 断点与尾部 `<system-reminder>`、OpenAI `prompt_cache_key` 亲和、前台多轮高低水位批淘汰（Hysteresis Watermark），以及 `CACHE_MISS_SPIKE` 骤降监控。
  - **多后端联网检索与可靠验收**：支持 DeepSeek + Tavily（`/search` + `/extract`）多后端自动路由、`lxml` Markdown 提取与 SPA/Playwright 兜底；支持 XML/JSON `<tool_call>` 解析、双模式 `openpyxl` 公式验收回显与必需交付路径校验。

- **商业级 L3 长任务评测标准（QMX-LTQ）**
  - 对齐 DeepResearch Bench（RACE+FACT）、GAIA、BrowseComp / BrowseComp-ZH、GDPval 与 Terminal-Bench / OSWorld，沉淀 [长任务商业评测标准](docs/current/long-task-commercial-benchmark-standard.md) 与 `evals/l3_commercial_long_tasks.yaml` 真实长任务套件。

- **任务结果展示原生重构（Deliverable-First Editorial Brief）**
  - 任务详情页重构为「交付物优先编辑简报 + 292pt 安静检查器右栏」，宽屏（`>= 820pt`）双栏分治、窄屏自动切分段控件标签页，统一去重聚合文档/附件/结果引用。

- **事件触发器、连接器目录与弹性网关**
  - 内置 `EventTriggerEngine`、`WebhookAdapter`（HMAC 验签）、`FileWatchAdapter`、`EmailPollAdapter` 与 macOS 原生事件适配器，配合 `TriggerGuard` 降权上限、异步驻留审批卡与多槽位自动熔断自愈网关。

- **脉络（Veins）知识图谱工作区（v2.3.0）**
  - 独立「脉络」知识空间，支持 5 类节点、贝塞尔端口连线、跨分支组合、本地 SQLite FTS5 索引与普通对话 1-Hop 上下文扩散，以及 `QMXDropdownButton` 等全局统一原生自定义控件。

- **Stitch v3.0 统一外壳与响应式工具栏**
  - 今天、文档、表格、对话、产物与专职代理统一为双浮层工作台，侧栏、窗口按钮和顶栏对齐同一基线。
  - 浏览栏与详情栏统一为 52pt／44pt 两档，并按宽、中、窄三档自动收缩；窄窗下搜索收起为放大镜弹窗，次要按钮转入菜单。

- **Workers 对话式工作台与执行闭环**
  - 专职代理改为“对话共创主区 + 可收起属性检查器”，支持自然语言新建或修改配置、引用工作区资料和隔离 Worktree 试跑。
  - Worker 权限与成本预算覆盖普通工具、动态工具和模型原生联网；验收失败可按上限自动返工。

- **7 天进化提案前后对照**
  - 配置优化提案支持完整 Diff、应用后实时 7 天观察进度，以及成功率、平均步数、单次成本和踩坑复发率对照。
  - 指标劣化会明确提醒，支持查看 YAML 与 Git 提交记录并一键回滚。

- **执行透视镜分支对比**
  - 健康任务默认折叠，失败或存在未自愈踩坑时自动展开；可并列比较已放弃分支与当前采用分支的步数、墙钟耗时、踩坑次数和结果。

- **UI Catalog 共享原语与预览基线**
  - 新增响应式顶栏、磨砂玻璃工具栏控件等稳定原语，并登记 Workers 工作台、窄宽压力测试、侧栏折叠及检查器状态预览。

- **契约式思考控制与独立思考流**
  - QuickEntry 支持「思考（auto） / 极速（off） / 深度（deep）」三档切换，并通过 Protocol v1.0 可选字段向后兼容透传。
  - 新增 `output.reasoning_delta` 独立事件与可折叠思考微条；思考内容不进入正文、TTS 或 SQLite 消息正文。
  - DeepSeek、StepFun、Gemini 请求体按厂商能力映射；DeepSeek 关闭思考时自动禁用不兼容的客户端工具。

- **虚拟文件夹与网盘式工作区**
  - 文档、智能表、对话与产物支持独立标签页、两栏网盘、面包屑、搜索排序、网格/列表、拖拽归类和右键操作。
  - 支持标签拖拽排序、框选与键盘多选、批量移动/锁定/删除，以及文件夹安全解散和锁定保护。

- **数据安全与防丢基建**
  - Provider API Key 自动迁移至 macOS Keychain，SQLite 仅保存占位引用。
  - 文档与智能表支持可视化回收站、安全恢复和彻底清除；知识库 ZIP 备份排除回收站、快照、数据库与密钥。

- **厂商设置与额度可观测性**
  - StepFun 思考强度、Step Plan Credit 消耗进度、DeepSeek 账户余额查询；附属接口失败均优雅降级，不阻塞主流程。

- **响应速度与 Prefix Cache 优化**
  - 四套确定性 Router 工具桶、L1 会话快照、L3 优先槽位、并行预处理、行内零检索快路径。
  - 文本尾帧立即发送，图片来源与标注并发处理，`output.turn_end` 先于数据库落库以尽快解锁 UI。

- **AI Smart Table 智能表格工作台（`live_sheet` · v2.0.0 新核心）**
  - **离线虚拟滚动引擎（`sheet_web/`）**：零外部 CDN 依赖打包为单文件离线 WebView（`156 KB`），支持 13 种列类型（`text` / `long_text` / `select` / `multi_select` / `number` / `currency` / `formula` / `checkbox` / `date` / `url` / `wikilink` / `relation` / `lookup` / `rollup` / `ai` / `attachment`），内置撤销/重做、单元格区间复制粘贴、搜索排序、乐观锁并发保护（`409`）与 CSV/XLSX 导入导出。
  - **5 种多维视图与原生拖拽**：主表格、**看板泳道**（跨泳道拖拽即时修改状态）、**甘特时间线**（横向拖拽调整 ISO 起止日期）、**汇总仪表盘**（自动 KPI / 分组分布 / Top 记录）、**画廊与数据血缘**（展示公式/跨表关联/视图上下游血缘）。
  - **服务端计算与 AI 协同闭环**：服务端实时公式求值、跨表 `relation` / `lookup` / `rollup` 聚合、AI 列批量生成、行详情批注与本地附件管理、`⌘J` 表内流式协同 AI，以及所有 AI / 脚本变更先入 **AI 提案队列** 审阅后落盘。
  - **Seatbelt 沙箱脚本与复用配方**：支持表内 Python 脚本编辑、审批历史记录、单次/批量沙箱运行、图表预览与一键升级为跨表复用配方（Recipe）。
  - **QuickEntry 跨工作区联动**：支持 `@` 上下文引用活文档与智能表，支持将对话中的 Markdown 表格或结论一键沉淀为新建智能表或自动列映射追加至现有表格。

- **Live Document 活文档工作台（`live_doc`）**
  - 离线 TipTap v2 编辑器（`editor_web/`），Markdown 双向无损编解码（支持 WikiLink、任务清单、Callout、表格、本地多媒体），原位 Inline Diff 修订边栏、四阶段行内 AI 协同与斜杠菜单方案 B（520px 左右联动双面板 + 多模态预览）。

- **Protocol v1.0 · 12/12 全量 Host Capabilities 与跨平台解耦**
  - macOS 原生壳通过签名 `Qimingxing.app` 统一承接全部 12 项宿主能力（EventKit 日历/提醒 4 项、剪贴板/桌面动作 2 项、Finder/浏览器/备忘录/邮件自动化 6 项），遵循 Fail-Fast 契约；非 macOS 环境由 `NoopPlatformAdapter` 优雅降级且零隐式 `osascript` 调用。

- **QuickEntry 悬浮快问 & 统一原生 macOS 工作区**
  - `⌥Space` 随手唤起、`⌘K` 全局跨类跳转、`⌘\` 专注模式、`Today Hub`（EventKit 日程 + 后台任务三段微轨 + 最近活文档）、系统设置 9 偏好页，以及 Router / Worker 物理隔离、双模式浏览器自动化、多源实图搜索与离线图表/Mermaid 渲染。

---

## 架构概览

采用**星型本地三层解耦架构**（`ws://127.0.0.1:18790/ws` + loopback HTTP API）：

- `protocol/`：Pydantic v2 通信协议与信封模型（Single Source of Truth），定义 `host_capabilities` 与双 Surface（`live_doc` / `live_sheet`）协同协议，支持一键导出 `protocol.schema.json`。
- `brain/`：FastAPI WebSocket / HTTP 大脑服务：
  - `context_builder.py`、`context_budget.py`、`context_compactor.py`：Prefix-Cache 友好 4 层静动分层 Prompt 拼装（含高低水位批淘汰）、三层模型有效窗口预算与 API 锚定两阶段压缩器。
  - `veins/`、`connectors/`、`triggers/`：脉络知识图谱（SQLite + FTS5）、连接器目录与事件触发器引擎（Webhook / FileWatch / EmailPoll / macOS 原生事件）。
  - `sheet/` & `app/routes/sheet.py` & `tools/sheet_tools.py`：智能表 `.qtable.json` 持久化存储、乐观锁、公式引擎、跨表关联/Lookup/Rollup、AI 列填充、附件资产、自主任务表、Seatbelt 脚本/配方引擎与提案队列。
  - `wiki/` & `app/routes/wiki.py`：活文档知识库、双链索引、异步整理服务与文档/表格共享的行内流式协同引擎（`inline_assist.py`）。
  - `platform/`：`HostCapabilityBroker` 与 `SurfaceBroker`（支持 `live_doc` + `live_sheet` 双 Surface 路由）以及非 macOS `NoopPlatformAdapter`。
  - `memory/`：后端无关的三层长期记忆子包（`SQLiteMemoryStore` WAL/FTS5、动态分类注册表、热/冷消息分离、RRF 混合检索留槽、`MemoryExtractor` 冲突消解与运维 `cli.py`）。
  - `llm/gateway.py`、`tools/observation_store.py`、`tools/web_search.py`、`hub/`、`worker.py`、`worker_runner.py`、`worker_verifier.py`、`watchdog.py`、`doc_office.py`、`browser_runtime.py`。
  - `telemetry/`：有界异步 Trace、SQLite Span 索引、Digest、Distiller 与人工确认的 Worker 进化提案。
- `editor_web/` & `sheet_web/`：TypeScript + Vite 单文件离线前端，分别构建至 `shell_macos/Sources/QimingxingUI/Resources/LiveDocEditor/index.html` 与 `LiveSheetTable/index.html`。
- `senses/` & `mock_senses/`：跨平台桌面感官客户端（`WindowProvider` + `PrivacyGuard` + `ScreenCapture`）及离线模拟器。
- `shell_macos/`：原生 Swift 6 / SwiftUI 桌面壳（QuickEntry、Workspace 模块化视图、任务结果编辑简报、LiveDoc/LiveSheet `WKWebView` 双宿主桥接、Veins、Connectors、Settings、MenuBar、12 项 Host Capabilities 提供者）。
- `.stitch/`：32 份 DESIGN_V2 历史 UI 参考稿；当前 UI 资产以 `ui-catalog/` 与 `design-tokens.json` 为准。
- `tests/`：全量自动化测试集（**1101 Python pytest** + **271 Swift XCTest** + **62 Vitest**）。

---

## 快速开始

### 1. 安装 Python 依赖（以 `pyproject.toml` 为单一事实来源）

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
```

### 2. 配置模型与密钥（可选，也可在设置中心图形化配置）

```bash
cp config.example.yaml config.yaml
export DEEPSEEK_API_KEY="your-key"
```

### 3. 构建并安装原生 macOS 应用（推荐）

```bash
# 编译 Swift 壳 + 打包独立 Python 3.12 运行时 + 本地签名 + 安装到 /Applications/Qimingxing.app
./scripts/build_macos_app.sh --install

# 如需同时生成离线 DMG 安装包
./scripts/build_macos_app.sh --dmg --install
```

安装完成后直接打开 `/Applications/Qimingxing.app`，使用 `⌥Space` 唤起 QuickEntry，或从菜单栏进入主工作区（`⌥W`）。

### 4. 开发期脚本启动（Brain + Senses）

```bash
./qimingxing.sh start     # 一键后台启动 Brain + Senses
./qimingxing.sh status    # 查看运行状态
./qimingxing.sh logs      # 查看实时日志
./qimingxing.sh restart   # 重启服务
./qimingxing.sh stop      # 一键停止
```

如需更新离线编辑器或智能表前端 bundle：

```bash
cd editor_web && npm ci && npm run build
cd ../sheet_web && npm ci && npm run build
```

### 5. 导出协议 Schema 与长期记忆运维 CLI

```bash
python -m protocol.export_schema

python -m brain.memory.cli list --type facts
python -m brain.memory.cli search "Python"
python -m brain.memory.cli inspect <id>
python -m brain.memory.cli export backup.jsonl
python -m brain.memory.cli reindex

# 回环只读健康检查与记忆调试
curl http://127.0.0.1:18790/health
curl http://127.0.0.1:18790/api/memory/debug
```

### 6. 运行全量自动化测试

```bash
# Python 后端、协议与智能表/活文档测试
.venv/bin/pytest -q

# Live Document & AI Smart Table 前端类型检查与单测
(cd editor_web && npm run typecheck && npm test)
(cd sheet_web && npm run typecheck && npm test)

# macOS Swift 原生壳测试（建议单独运行）
cd shell_macos && swift test
```

---

## 版本历史

- **v2.7.0**　新增任务前验收标准生成、汇总结果独立复核与局部返工，以及基于验收证据的自主复盘、技能生成和同会话复用。见 [发布说明](docs/releases/release-notes-v2.7.0.md)。
- **v2.6.0**　自主拆解、并行分工、局部重规划、交付验证和经验复用。见 [发布说明](docs/releases/release-notes-v2.6.0.md)。
- **v2.5.0**　新增前后台自主分工、纯推理 Worker、交付复核、持久化恢复和技能发现，改进快捷面板高度与内容展示。见 [版本差异](https://github.com/YYaa18/qimingxing/compare/v2.4.0...v2.5.0)。
- **v2.4.0**：长程任务商业评测标准（QMX-LTQ）与 L3 套件、无损引用归档 + API 真实 Token 锚定 + 三层有效预算、7 项极致 KV-Cache 引擎、多后端联网检索（DeepSeek + Tavily）、双模式 Excel 公式验收、任务结果展示原生重构，以及事件触发器/连接器目录与弹性网关。详见 [docs/releases/release-notes-v2.4.0.md](docs/releases/release-notes-v2.4.0.md)。
- **v2.3.0**：脉络（Veins）知识图谱工作区、活文档与智能表深度升级、全局自定义原生控件、交互式 UI Surface 与实机验收精修。详见 [docs/releases/release-notes-v2.3.0.md](docs/releases/release-notes-v2.3.0.md)。
- **v2.2.0**：Worker 执行与进化闭环、Stitch v3.0 统一外壳、响应式工具栏、7 天进化提案对照、执行透视镜分支对比与 UI Catalog 原语归档。详见 [docs/releases/release-notes-v2.2.0.md](docs/releases/release-notes-v2.2.0.md)。
- **v2.1.0**：契约式思考强度与独立思考流、虚拟文件夹网盘、Keychain/回收站/ZIP 备份、StepFun 与 DeepSeek 额度查询，以及 Router/上下文/尾端响应性能优化。详见 [docs/releases/release-notes-v2.1.0.md](docs/releases/release-notes-v2.1.0.md)。
- **v2.0.1**：双主题精修、首次使用引导、Step Router V1、快捷键速查、诊断脱敏与智能表绘制修复。详见 [docs/releases/release-notes-v2.0.1.md](docs/releases/release-notes-v2.0.1.md)。
- **v2.0.0**：AI Smart Table 智能表格完整三期落地（`live_sheet` 双 Surface 协同、5 视图与拖拽、13 类字段/公式/跨表关联/AI 列、Seatbelt 沙箱脚本与配方、QuickEntry 跨表沉淀）及 `WorkspaceRootView` 模块化拆分。详见 [docs/releases/release-notes-v2.0.0.md](docs/releases/release-notes-v2.0.0.md)。
- **v1.9.0**：Live Document 活文档协同工作台、18 屏 Stitch v2.1 视觉统一、Protocol v1.0 12/12 全量 macOS Host Capabilities 桥接。详见 [docs/releases/release-notes-v1.9.0.md](docs/releases/release-notes-v1.9.0.md)。
