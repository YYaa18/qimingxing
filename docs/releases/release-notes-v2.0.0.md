---
kind: release
status: published
applies_to: v2.0.0
---

# 启明星 v2.0.0 发布说明

> 发布日期：2026-12-03
> 基线：`v1.9.0`（`454bcb9`）→ `v2.0.0`
> 验证：**571 pytest passed / 1 skipped**、**174 XCTest passed**、**38 sheet_web Vitest + 8 editor_web Vitest（TypeScript 零错误）**、**55/55 全链路点击验收通过**；实机握手 `host_caps=12 surfaces=2`（`live_doc` + `live_sheet`）、`GET /health` `server_version=2.0.0`

## 概览

v2.0.0 标志着启明星正式进化为 **「活文档 + 智能表格」双核原生 AI 协同工作台**：在 v1.9.0 稳定基线之上完整交付 **AI Smart Table（`live_sheet`）Phase 1–3 全链路能力**，同时完成 `WorkspaceRootView` 模块化重构与协议技术债收口，形成完整的 32 屏 Stitch DESIGN_V2 本地协同体验。

---

## 核心亮点

### 1. AI Smart Table 智能表格工作台（`live_sheet` · Phases 1–3）

- **Phase 1 · 协议、存储、双 Surface 桥接与 QuickEntry 沉淀**
  - 扩展 `SurfaceBroker` 与 macOS `LiveSheetSurfaceBridge` 注册第二块原生 Surface（`surfaces=2`：`live_doc` + `live_sheet`），支持活跃表格上下文注入、聚焦行定位与 `base_revision` 乐观锁（`409` 冲突保护）。
  - 实现 `.qtable.json` 持久化存储、SQLite 索引、CSV/XLSX 导入导出，以及 QuickEntry 跨工作区 `@` 上下文引用与「沉淀为新智能表 / 智能列映射追加至现有表」双模式工作流。
- **Phase 2 · Seatbelt 沙箱脚本、复用配方与审批闭环**
  - 支持表内 Python 脚本新建、编辑、删除、审批状态与历史追踪、单次与批量参数化运行、图表结果预览，以及将成熟脚本一键升级为跨表复用配方（Recipe）。
  - 沙箱脚本与 AI 变更均遵循 **提案队列（Proposals）** 审阅机制，支持逐项高亮预览、拒绝与确认落盘。
- **Phase 3 · 13 类字段引擎、5 种多维视图与表内协同 AI**
  - 离线单文件虚拟滚动表格前端（`sheet_web/`，打包后 `156.73 kB` / gzip `41.54 kB`），支持 13 种列类型、服务端公式求值、跨表 `relation` / `lookup` / `rollup`、AI 列批量生成、行详情批注与本地附件上传/打开/移除、撤销/重做与多单元格复制粘贴。
  - **5 种多维呈现方式**：主表格、**看板泳道**（跨泳道拖拽实时改分组字段）、**甘特时间线**（横向拖拽调整 ISO 日期）、**汇总仪表盘**（自动 KPI / 分组统计 / Top 记录）、**画廊与数据血缘**（展示公式、可读跨表关联名称与视图上下游血缘）。
  - **表内 `⌘J` 流式协同 AI**：共享流式助手管线与记忆/工具能力，对话历史在同表编辑后持续保留。

### 2. 全功能实机验收与关键修复

- **macOS `WKWebView` 原生对话框桥接**：为 `LiveSheetTableView.swift` 补齐 `WKUIDelegate`（`NSAlert` 承载 `alert` / `confirm` / `prompt`），修复删除视图、删除字段、删除行、删除脚本 4 处确认弹窗在 macOS 原生壳中静默返回 `false` 的 P0 阻塞问题。
- **专注模式与抽屉体验打磨**：修复 `WorkspaceRootView+Sheets.swift` 在 `⌘\` 折叠目录与红绿灯避让下的标题遮挡和整表 62pt 缩进问题；行详情批注/附件保存改为原地刷新不关闭抽屉；血缘面板解析可读关联名称、甘特表头动态展示标题列名、字段抽屉按列类型动态显隐配置项。

### 3. 架构清理与测试加固

- **Workspace 模块化拆分**：将原 3,992 行 `WorkspaceRootView.swift` 拆分为 7 个高内聚特性文件（`+Sidebar`、`+Detail`、`+ThreadDetail`、`+Sheets`、`+TodayHub`、`+CommandPalette` 等）。
- **协议与测试收口**：同步 `docs/current/protocol-surface.md`，补齐 `GhostWriteEngine`、`ReconnectPolicy`、`ProcessSupervisor` Swift 单元测试，彻底清理 `brain/tools/macos_apps.py` 残留 JXA/`osascript` 逻辑。

---

## 验证

| 验证维度 | 结果 |
| :--- | :--- |
| Python `pytest` 全量回归 | `571 passed, 1 skipped` |
| macOS Swift `XCTest` 全量回归 | `174 passed, 0 failed` |
| `sheet_web` 类型检查与 Vitest | `38 passed` + `tsc --noEmit` 零错误，离线 bundle `156.73 kB` |
| `editor_web` 类型检查与 Vitest | `8 passed` + `tsc --noEmit` 零错误 |
| 智能表端到端实机点击验收（Playwright + Live Brain） | `55 / 55 passed`，0 console/page error |
| 桌面端构建、签名与实机握手 | `./scripts/build_macos_app.sh --install` 签名有效，`/health` 返回 `server_version=2.0.0`，握手 `host_caps=12 surfaces=2` |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
