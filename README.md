# 启明星（Qimingxing）— v2.2.0

> 当前版本：**v2.2.0**。本版交付 Worker 执行与进化闭环、Stitch v3.0 统一外壳、7 天提案对照、执行透视镜分支对比与 UI Catalog 原语归档。文档入口见 [docs/README.md](docs/README.md)。

原生 macOS AI 桌面助手与双核本地协同工作台（**Live Document 活文档 + AI Smart Table 智能表格**）。采用 **晨雾暖纸 + 拂晓深靛**（Stitch DESIGN_V2）视觉体系、Protocol v1.0 **12/12 全量 macOS Host Capabilities** 原生桥接、双 Surface（`live_doc` / `live_sheet`）协同协议，以及完全本地化的三层长期记忆与沙箱计算引擎。

---

## 核心特性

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
  - `sheet/` & `app/routes/sheet.py` & `tools/sheet_tools.py`：智能表 `.qtable.json` 持久化存储、乐观锁、公式引擎、跨表关联/Lookup/Rollup、AI 列填充、附件资产、Seatbelt 脚本/配方引擎与提案队列。
  - `wiki/` & `app/routes/wiki.py`：活文档知识库、双链索引与文档/表格共享的行内流式协同引擎（`inline_assist.py`）。
  - `platform/`：`HostCapabilityBroker` 与 `SurfaceBroker`（支持 `live_doc` + `live_sheet` 双 Surface 路由）以及非 macOS `NoopPlatformAdapter`。
  - `context_builder.py`：Prefix-Cache 友好 4 层静动分层 Prompt 拼装（`L0 静态人设` → `L1 稳定画像` → `L2 滚动摘要/近期原文` → `L3 召回记忆/活跃 Surface/焦点/OCR`）。
  - `memory/`：后端无关的三层长期记忆子包（`SQLiteMemoryStore` WAL/FTS5、动态分类注册表、热/冷消息分离、RRF 混合检索留槽、`MemoryExtractor` 冲突消解与运维 `cli.py`）。
  - `hub/`、`worker.py`、`worker_runner.py`、`watchdog.py`、`doc_office.py`、`browser_runtime.py`、`rich_content.py`、`media_cache.py`。
  - `telemetry/`：有界异步 Trace、SQLite Span 索引、Digest、Distiller 与人工确认的 Worker 进化提案。
- `editor_web/` & `sheet_web/`：TypeScript + Vite 单文件离线前端，分别构建至 `shell_macos/Sources/QimingxingUI/Resources/LiveDocEditor/index.html` 与 `LiveSheetTable/index.html`。
- `senses/` & `mock_senses/`：跨平台桌面感官客户端（`WindowProvider` + `PrivacyGuard` + `ScreenCapture`）及离线模拟器。
- `shell_macos/`：原生 Swift 6 / SwiftUI 桌面壳（QuickEntry、Workspace 模块化 7 子视图、LiveDoc/LiveSheet `WKWebView` 双宿主桥接、Settings、MenuBar、12 项 Host Capabilities 提供者）。
- `.stitch/`：32 份 DESIGN_V2 历史 UI 参考稿；当前 UI 资产以 `ui-catalog/` 与 `design-tokens.json` 为准。
- `tests/`：全量自动化测试集（**723 Python pytest** + **215 Swift XCTest** + **48 Vitest**）。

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

- **v2.2.0**：Worker 执行与进化闭环、Stitch v3.0 统一外壳、响应式工具栏、7 天进化提案对照、执行透视镜分支对比与 UI Catalog 原语归档。详见 [docs/releases/release-notes-v2.2.0.md](docs/releases/release-notes-v2.2.0.md)。
- **v2.1.0**：契约式思考强度与独立思考流、虚拟文件夹网盘、Keychain/回收站/ZIP 备份、StepFun 与 DeepSeek 额度查询，以及 Router/上下文/尾端响应性能优化。详见 [docs/releases/release-notes-v2.1.0.md](docs/releases/release-notes-v2.1.0.md)。
- **v2.0.1**：双主题精修、首次使用引导、Step Router V1、快捷键速查、诊断脱敏与智能表绘制修复。详见 [docs/releases/release-notes-v2.0.1.md](docs/releases/release-notes-v2.0.1.md)。
- **v2.0.0**：AI Smart Table 智能表格完整三期落地（`live_sheet` 双 Surface 协同、5 视图与拖拽、13 类字段/公式/跨表关联/AI 列、Seatbelt 沙箱脚本与配方、QuickEntry 跨表沉淀）及 `WorkspaceRootView` 模块化拆分。详见 [docs/releases/release-notes-v2.0.0.md](docs/releases/release-notes-v2.0.0.md)。
- **v1.9.0**：Live Document 活文档协同工作台、18 屏 Stitch v2.1 视觉统一、Protocol v1.0 12/12 全量 macOS Host Capabilities 桥接。详见 [docs/releases/release-notes-v1.9.0.md](docs/releases/release-notes-v1.9.0.md)。
