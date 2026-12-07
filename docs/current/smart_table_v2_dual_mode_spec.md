# 智能表格 V2：双模式自研引擎与「文档 ↔ 表格」双向互嵌方案

> 状态：已定稿（技术路线：双模式引擎 + 自研轻量电子表格内核 + 飞书式文档/表格互嵌 + 防巨石模块化架构）  
> 更新日期：2026-12-07

---

## 1. 背景与目标

当前启明星的智能表格（`.qtable.json` + `sheet_web`）采用 **Record / Schema 驱动的多维表格模型**，非常适合台账、CRM、项目跟踪等结构化明细数据；但真实办公场景中大量文件属于 **Cell / Grid 驱动的自由电子表格 / 报表型表格**：

- 多级表头与跨列合并（如季度/月份分组表头）
- 纵向跨行合并分类（如部门/客户/大类合并）
- 单据与表单型排版（报价单、报销单、预算表、财务报表、排班表——顶部标题与键值对、中间多个异构子表、底部汇总与签字区）
- 任意 A1 坐标公式与跨 Sheet 引用（`=SUM(C5:C12)`、`Sheet2!B4`）

与此同时，文档与表格在真实工作中并不是孤立的：周报、复盘、PRD 里需要实时嵌入表格视图与动态数字；台账与报表里也需要直接挂载和预览活文档。

本方案确立三大核心目标：
1. **双模式表格引擎**：保留现有「结构化智能表（`.qtable.json`）」，新增**自研轻量内核的「自由电子表格（`.qsheet.json`）」**，统一在「表格」空间管理，导入 `.xlsx` 自动分流且支持 AI 双向互转。
2. **「你中有我、我中有你」双向互嵌**：打通 `editor_web`（智能 Word / 活文档）与 `sheet_web`（双模式智能表格），实现实时表格块嵌入、行内动态指标芯片、表格内活文档列/引用芯片，以及全链路血缘与 AI 跨面协同。
3. **工具栏交互精简 + 防巨石模块化架构**：将表格双行拥挤工具栏收口为单行 42px 下拉菜单架构，同时先立清晰抽象与分层骨架，彻底避免继续膨胀 `main.ts` / `sheet_tools.py` 等巨石文件。

---

## 2. 双模式表格架构设计

### 2.1 模式对比与自动分流

| 维度 | 模式 A：结构化智能表（现有） | 模式 B：自由电子表格（新增） |
| :--- | :--- | :--- |
| **存储文件** | `sheets/<slug>.qtable.json` | `sheets/<slug>.qsheet.json` |
| **数据模型** | `schema.columns` + `rows[{row_id}]` + `views` | `sheets[{sheet_id, name, cells, merges, col_widths, row_heights, frozen, styles}]` |
| **典型场景** | 台账、明细清单、项目管理、机票记录 | 报价单、预算表、财务报表、排班表、复杂 Excel |
| **核心优势** | 强类型字段、筛选/持久化视图、看板/甘特/仪表盘、AI 列 | 任意合并单元格、多 Sheet、A1 公式、富样式、无损 `.xlsx` 读写 |
| **导入自动判定** | 单 Sheet + 单行规范表头 + 无合并单元格 | 存在合并单元格、多 Sheet、多区域表单或复杂坐标公式 |

> 导入 `.xlsx` 时后端自动给出推荐模式，也允许用户在导入时或打开后随时通过 AI 将选区在两种模式间转换。

### 2.2 自研自由电子表格存储协议（`.qsheet.json`）

采用**稀疏单元格字典**存储，避免空单元格膨胀，兼容乐观锁 `revision` 与 `.snapshots/` 自动快照机制：

```json
{
  "schema_version": 1,
  "kind": "workbook",
  "title": "2026 Q1 部门预算表",
  "revision": "a1b2c3d4e5f6",
  "active_sheet": "s1",
  "sheets": [
    {
      "sheet_id": "s1",
      "name": "总预算",
      "row_count": 60,
      "col_count": 16,
      "frozen": { "rows": 2, "cols": 1 },
      "col_widths": { "0": 140, "1": 120 },
      "row_heights": { "0": 36 },
      "merges": [
        { "r1": 0, "c1": 0, "r2": 0, "c2": 6 },
        { "r1": 2, "c1": 0, "r2": 5, "c2": 0 }
      ],
      "cells": {
        "0:0": { "v": "2026 Q1 部门预算总表", "s": "st_title" },
        "2:0": { "v": "研发部", "s": "st_group" },
        "2:4": { "f": "=SUM(C3:D3)", "v": 125000, "fmt": "¥#,##0" },
        "3:5": { "v": "详见立项说明", "doc_ref": { "path": "docs/q1-rd-plan.md", "title": "Q1 研发立项" } }
      }
    }
  ],
  "styles": {
    "st_title": { "bold": true, "fontSize": 15, "align": "center", "bg": "#F5F6F8" },
    "st_group": { "bold": true, "valign": "middle" }
  },
  "linked_docs": []
}
```

### 2.3 自研前端网格内核（`sheet_web/src/workbook/`）

保持 100% 离线、轻量、与启明星设计 Token 完全统一：
- **虚拟渲染网格**：复用虚拟滚动思路，增加 `MergeIndex` 合并映射表（`O(1)` 查询某坐标是否为合并主格、被覆盖格及其跨行/跨列像素尺寸）。
- **离线公式引擎**：通过 `IFormulaEngine` 抽象接入纯前端无网络依赖的 `HyperFormula`（支持 `SUM` / `AVERAGE` / `IF` / `SUMIF` / `VLOOKUP` / `XLOOKUP` / 跨 Sheet 引用），编辑后自动重算依赖链。
- **核心交互**：
  - 选区框选、合并/取消合并单元格、自动填充柄、Tab/方向键跳过合并覆盖格
  - 底部多 Sheet 标签栏（新建、重命名、切换、复制）
  - 精简格式化菜单（加粗、对齐、填充色、数字格式、冻结窗格）
  - Excel / 飞书剪贴板 HTML `<table>`（含 `rowspan`/`colspan`）与 TSV 双向粘贴

### 2.4 自由表 AI 协同工具集

| 工具名 | 风险等级 | 职责 |
| :--- | :---: | :--- |
| `workbook_inspect_layout` | `safe` | 返回多 Sheet 列表与**语义布局摘要**（自动识别标题区、合并表头层级、子表边界、汇总行、公式依赖），让模型先看懂版式 |
| `workbook_read_range` | `safe` | 按 `Sheet!A1:G30` 读取单元格值、公式、合并范围与样式标记 |
| `workbook_highlight` | `safe` | 直接在桌面端打开的自由表中定位滚动、高亮指定单元格/区域（例如标出公式异常或核对差异）并支持一键清除高亮 |
| `workbook_propose_edits` | `confirm` | 非破坏性修改提案：写入单元格/公式、合并或拆分单元格、插入/删除行列（自动修正公式偏移）、新增 Sheet；确认后落盘并保留快照 |
| `workbook_convert_mode` | `confirm` | 双模式互转：将自由表选区解合并并规范化为 `.qtable.json`；或将结构化智能表按模板排版生成 `.qsheet.json` |

---

## 3. 智能 Word 与智能表格：「你中有我、我中有你」

### 3.1 Word 中有表格（`editor_web` 嵌入实时表格与动态指标）

#### A. 实时表格块（Live Sheet Embed Block）
- **触发方式**：在活文档中输入 `/table`、`/sheet`、`@表格`，或直接粘贴智能表路径/链接。
- **支持嵌入对象**：
  1. 结构化智能表的指定持久化视图（如 `tickets.qtable.json` 的 `view_2`「已改签」，支持表格/看板/仪表盘模式）
  2. 自由电子表格的指定 Sheet 或矩形区域（如 `budget.qsheet.json` 的 `总预算!A1:G20`）
- **Markdown 源码表示**（声明式引用，保持文档轻量与单一数据源）：
  ```markdown
  :::sheet-embed{path="tickets.qtable.json" view="view_2" mode="table" height="320"}:::
  :::sheet-embed{path="budget.qsheet.json" sheet="总预算" range="A1:G20"}:::
  ```
- **交互能力**：
  - 文档内实时渲染交互式网格，支持**原地编辑单元格**并直接写回源表；源表更新后文档内自动刷新。
  - 块顶部提供紧凑工具条：源表标题、视图/区域切换、刷新、一键全屏展开到表格工作台。

#### B. 行内动态指标芯片（Inline Metric Pill）
- **使用场景**：在周报、复盘、财务摘要正文中嵌入实时数字，如：
  > 本月核查发现 `[[metric:tickets.qtable.json#view=view_2&agg=count]]` 条真实改签记录，预算总计 `[[metric:budget.qsheet.json#sheet=总预算&cell=E18]]`。
- **交互能力**：渲染为轻量行内芯片（浅底色 + 微小表格图标 + 实时数值），悬停展示来源表与计算规则，点击直接跳转到源表并聚焦对应视图/单元格。

### 3.2 表格中有 Word（`sheet_web` 关联与预览活文档）

- **结构化智能表「活文档」字段（增强 `doc` / `wikilink` 类型）**：
  - 每行记录可直接绑定已有活文档，或一键「新建并关联文档」（自动按当前行标题创建文档并建立双向血缘）。
  - 点击单元格或打开行详情抽屉时，支持在侧边抽屉内**直接预览与轻编辑该活文档**，无需离开表格上下文。
- **自由电子表格单元格 `@文档` 引用芯片**：
  - 任意单元格或批注中输入 `@` / `[[` 唤出工作区文档选择器，生成带图标的文档芯片；悬停显示摘要，点击侧滑打开对应活文档。

### 3.3 统一血缘与 AI 跨面协同

- **双向血缘同步**：
  - 后端在保存活文档或智能表时，自动解析 `:::sheet-embed:::`、`[[metric:...]]`、`doc_ref` 与 `doc` 列，写入统一关联索引。
  - 活文档「关联邻居」显示文内嵌入的表格与指标；表格「画廊与血缘」显示引用本表的活文档及具体引用视图/单元格。
  - 「脉络」空间自动感知文档与表格的引用关系，可直接挂载到同一条工作脉络中。
- **AI 跨面协同工具**：
  - `doc_insert_sheet_embed`：在活文档指定位置插入实时表格块或动态指标芯片。
  - `sheet_link_doc`：为智能表指定行或自由表单元格批量新建/绑定活文档。

---

## 4. 工具栏交互精简与信息架构合并（双模式统一规范）

当前表格内存在**双行工具栏**（顶部视图标签 + 搜索 + 撤销/重做 + 字段 + AI 提案 + 脚本配方 + 新建行；第二行又叠放 5 个呈现模式按钮 + 冗余的 `视图：全部` / `N 行` 标签），导致表格主体上方叠加了 4 层栏位、视觉拥挤。

改造方案将表格内部工具栏统一收敛为 **1 行 42px 极简工具栏**，仅把最高频动作保留为独立控件，其余全部归口到下拉菜单：

### 4.1 结构化智能表（`.qtable.json`）单行工具栏布局

| 区域 | 控件 | 交互与收敛策略 |
| :--- | :--- | :--- |
| **左侧** | **`视图：全部 ▾`** 下拉菜单 | 替代横向平铺的视图标签组；展开后列出全部持久化视图（当前项打勾），底部分隔线后放 `+ 新建视图` 与 `管理视图…` |
| **左侧** | **`主表格 ▾`** 呈现模式下拉菜单 | 替代整条第二行 `.render-mode-bar`；展开后在 `主表格 / 看板泳道 / 甘特时间线 / 汇总仪表盘 / 画廊与血缘` 间切换 |
| **左侧（按需）** | 动态上下文操作芯片 | **平时完全隐藏**（不再重复显示 `视图：全部`、`N 行`）；仅在 AI 筛选生效时显示 `AI 筛选：xxx · 显示全部 ×`，在画廊模式显示 `收起/展开血缘` |
| **右侧** | **搜索框** | 紧凑型单行搜索（聚焦略微展开，按 `Esc` 一键清空） |
| **右侧（按需）** | **`AI 提案 · N`** 强调徽章 | **仅在存在待审阅提案时独立浮出**，确保不漏看 AI 修改；无提案时自动隐藏，收纳进 `工具 ▾` |
| **右侧** | **`工具 ▾`** 下拉菜单 | 统一收纳低频管理功能：`字段管理 (N 列)`、`AI 提案`、`脚本配方 (N)`、分隔线、`撤销 (⌘Z)`、`重做 (⇧⌘Z)` |
| **右侧** | **`+ 新建行`** 主按钮 | 保留为唯一黑色主操作按钮，高频直达 |

### 4.2 自由电子表格（`.qsheet.json`）单行工具栏布局

与结构化表保持同一 42px 高度与极简克制风格：
- **左侧**：`格式 ▾` 下拉菜单（加粗、对齐、填充色、数字格式、冻结窗格） + **独立高频按钮** `合并 / 拆分单元格` + 按需显示的 `AI 高亮 · 清除 ×` 芯片
- **右侧**：搜索框 + 条件显示的 `AI 提案 · N` 徽章 + `工具 ▾` 下拉菜单（插入/删除行列、提取选区为结构化智能表、导入/导出 `.xlsx`、撤销/重做） + 底部轻量 **Sheet 标签栏**

### 4.3 兼容性约束
- 原有按钮 ID（`#fields-button`、`#scripts-button`、`#undo-button`、`#redo-button`、`#proposals-button`、`[data-view-add]`、`[data-render-mode]`）保留在对应下拉菜单项上，确保键盘快捷键与现有前端交互测试零破坏。

---

## 5. 架构分层与防巨石模块化设计

现有 `sheet_web/src/main.ts`（已超 4,300 行）和 `brain/tools/sheet_tools.py`（已超 1,300 行）已出现明显的巨石化趋势。本次 V2 改造**先搭抽象与骨架，再填业务**，严格禁止继续往现有大文件里直接追加逻辑。

### 5.1 工程红线（Anti-Monolith Guardrails）
- **单文件行数上限**：所有新建模块严格控制在 **300–500 行以内**；单函数不超过 60 行。
- **抽离优先于追加**：修改 `main.ts` 或 `sheet_tools.py` 时，先抽离出独立模块并保留轻量兼容入口，绝不原地继续膨胀。
- **面向接口而非 `if/else` 分支**：工具栏、桥接层、提案队列、血缘索引、文档互嵌均面向统一抽象接口编程，新增第 3 种表型（如透视表/表单）或新嵌入块时做到零侵入扩展。

### 5.2 前端 `sheet_web/` 分层骨架（插件化引擎模式）

```text
sheet_web/src/
├── main.ts                      # 极简启动入口（<120 行）：初始化 Bridge + Toolbar + 按文档 kind 挂载引擎
├── core/
│   ├── engine.ts                # ISheetEngine 统一接口（核心抽象）
│   ├── bridge.ts                # WKWebView 消息收发、事件总线与动作分发器
│   ├── toolbar.ts               # 声明式单行工具栏 + 通用 DropdownMenu 组件
│   ├── drawer_host.ts           # 抽屉容器管理器（提案 / 脚本 / 文档侧滑预览复用）
│   └── types.ts                 # 跨模式共享基础类型（Payload、Selection、ToolbarDescriptor）
├── record/                      # 结构化智能表引擎（从原 main.ts 渐进迁出）
│   ├── record_engine.ts         # RecordEngine implements ISheetEngine
│   ├── grid.ts                  # 虚拟行表格
│   ├── views.ts                 # 看板 / 甘特 / 仪表盘 / 画廊数据模型
│   ├── field_drawer.ts          # 字段管理抽屉
│   └── view_drawer.ts           # 视图管理抽屉
├── workbook/                    # 自研自由电子表格引擎（全新独立模块）
│   ├── workbook_engine.ts       # WorkbookEngine implements ISheetEngine
│   ├── model.ts                 # 稀疏单元格矩阵 + MergeIndex 合并索引 + 选区计算
│   ├── formula_adapter.ts       # IFormulaEngine 抽象 + HyperFormula 适配器（可替换）
│   ├── grid_renderer.ts         # 支持合并单元格与冻结窗格的虚拟渲染器
│   ├── clipboard.ts             # HTML (rowspan/colspan) 与 TSV 双向粘贴编解码
│   └── sheet_tabs.ts            # 底部多 Sheet 标签栏
└── embed/
    └── embed_host.ts            # 供 editor_web 复用的轻量嵌入宿主（共享同一渲染内核）
```

**核心抽象 `ISheetEngine` 契约：**
```ts
export interface ISheetEngine {
  readonly kind: "record" | "workbook";
  mount(container: HTMLElement): void;
  load(payload: SheetEnvelope): void;
  destroy(): void;
  getContextSnapshot(): SurfaceContextSnapshot;
  getToolbarDescriptor(): ToolbarDescriptor;   // 声明式返回左侧/右侧菜单项，由 core/toolbar.ts 统一渲染
  handleSurfaceAction(action: string, args: Record<string, unknown>): ActionResult;
  undo(): void;
  redo(): void;
}
```
> 通过 `getToolbarDescriptor()` 和 `handleSurfaceAction()`，单行工具栏、撤销/重做、AI 提案抽屉和宿主桥接完全不关心当前打开的是结构化表还是自由表。

### 5.3 后端 `brain/sheet/` 与 `brain/tools/sheet/` 分层骨架

```text
brain/sheet/
├── base_store.py                # BaseSheetStore 抽象基类：路径安全、乐观锁 revision、原子写、.snapshots/、.trash/
├── store.py                     # SheetStore(BaseSheetStore)：结构化表 .qtable.json 领域逻辑
├── workbook_store.py            # WorkbookStore(BaseSheetStore)：自由表 .qsheet.json 读写与 op 校验
├── workbook_layout.py           # 纯函数语义布局解析器：识别合并表头、子表边界、汇总行（供 AI 使用）
├── xlsx_codec.py                # openpyxl 双向编解码器 + detect_xlsx_mode() 自动分流器
├── converter.py                 # 双模式互转服务（自由表选区解合并 ↔ 结构化表模板排版）
├── lineage.py                   # 统一血缘解析器（文档嵌入块 / 动态指标 / doc 列 / doc_ref 单元格）
├── formula.py / relations.py / scripts.py / assist.py   # 现有专职模块保持独立

brain/tools/sheet/               # 将原巨石 sheet_tools.py 拆为专职子模块（原文件保留 re-export 兼容）
├── __init__.py
├── read_tools.py                # sheet_read, sheet_query
├── view_tools.py                # sheet_control_view, sheet_save_view
├── mutation_tools.py            # sheet_propose_diff, sheet_script_save, sheet_run_script
├── workbook_tools.py            # workbook_inspect_layout, workbook_read_range, workbook_highlight, workbook_propose_edits, workbook_convert_mode
└── embed_tools.py               # doc_insert_sheet_embed, sheet_link_doc
```

### 5.4 桌面端 `shell_macos/` 与活文档 `editor_web/` 边界

- **macOS 桥接动作路由**：将 `LiveSheetSurfaceBridge.swift` 中的大 `switch` 拆分为按命名空间注册的轻量化 Handler（`sheet.*`、`workbook.*`、`embed.*`），新增动作只需注册对应路由，不修改核心桥接类。
- **活文档嵌入插件化**：在 `editor_web/src/embeds/` 中独立封装 `SheetEmbedNode`、`MetricPillNode` 和 `EmbedDataClient`，通过统一 REST/Bridge 契约与后端交互，不污染活文档核心排版与 Diff 逻辑。

---

## 6. 分阶段实施路线与验收清单

### Phase 0 — 框架骨架搭建与工具栏瘦身（先立架构）
- **前端**：搭建 `sheet_web/src/core/`（`engine.ts`、`bridge.ts`、`toolbar.ts`），将单行 42px 下拉菜单工具栏以声明式方式落地，并把现有结构化表逐步收口到 `ISheetEngine` 接口。
- **后端**：抽出 `BaseSheetStore` 公共存储基类，并将 `brain/tools/sheet_tools.py` 无痛拆分为 `brain/tools/sheet/` 子包（原导入路径保持 100% 兼容）。
- **验收**：`sheet_web` 头部高度减少 ~40px，视觉控件收敛为 5 个核心入口；新模块单文件均 `<400` 行；现有 Python 与 `vitest` 测试全部通过。

### Phase 1 — 自研自由电子表格内核与无损 Excel
- 后端：`workbook_store.py`、`workbook_layout.py`、`xlsx_codec.py` 及对应 HTTP API。
- 前端：`sheet_web/src/workbook/` 实现 `WorkbookEngine`（`MergeIndex` 虚拟网格、多 Sheet 标签、选区合并/拆分、`HyperFormula` 适配器、剪贴板解析）。
- AI 工具：`brain/tools/sheet/workbook_tools.py` 接入 Router/Worker/权限与桌面端动作路由。
- 验收：导入含合并单元格与多 Sheet 的真实 `.xlsx` 报表可完整还原、支持原地合并/编辑/公式重算、AI 可读懂版式并高亮或提案修改、导出 `.xlsx` 不丢合并与公式。

### Phase 2 — 智能 Word 中嵌入实时表格与动态指标
- `editor_web/src/embeds/` 新增 TipTap 自定义节点 `SheetEmbedNode`（复用 `sheet_web/src/embed/` 轻量渲染器）与 `MetricPillNode`。
- 后端新增单块嵌入查询/写回接口与 `doc_insert_sheet_embed` 工具。
- 验收：在活文档输入 `/table` 或让 AI 插入「已改签」视图/预算汇总数字，源表修改后文档内实时刷新，点击芯片可跳转定位源表。

### Phase 3 — 智能表格中嵌入活文档、双模式互转与统一血缘
- `sheet_web` 落地结构化表「活文档」列侧滑预览/一键新建、自由表单元格 `@文档` 引用芯片。
- 落地 `converter.py` + `workbook_convert_mode` / `sheet_link_doc` 工具与 `lineage.py` 统一血缘索引。
- 验收：表格内可直接侧滑预览/编辑关联活文档；活文档、双模式表格与「脉络」互相可见完整血缘；AI 可跨文档与双模式表格联合执行任务。
