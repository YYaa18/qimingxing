---
kind: release
status: published
applies_to: v2.3.0
---

# 启明星 v2.3.0 发布说明

> 发布日期：2026-12-07
> 基线：`V2.2.0`（`1c83bea`）→ `v2.3.0`

## 概览

v2.3.0 交付四大核心升级：**「脉络（Veins）」工作区知识图谱空间**、**活文档（Live Doc）与智能表格（Live Sheet）深度体验打磨**、**全局原生自定义控件与对话渲染升级**，以及 **交互式 UI Surface、Wiki 自动整理与 Agent Harness A/B 评测体系**。工作区中的文档、表格、文件夹、对话、需求与备注由此全面打通。

## 主要更新

### 1. 脉络（Veins）：工作区知识图谱与上下文关系层

- **一级空间入口与双层架构**：左侧边栏新增独立 `脉络` Space（青色语义色 `#38BDF8` / `#0284C7`），采用「脉络库（`⊞ 拓扑卡片` 微缩画布预览 / `≡ 精简列表` 双视图 + 状态筛选 + 实时搜索）」⇄「顶部无缝多标签详细画布」双层架构，并接入顶部 `< / >` 历史路由。
- **5 类节点与严格右键指向规范**：支持根节点、分支大节点（语义色标与 `▾/▸` 折叠）、叶子子节点（**文件夹作为一等公民**、智能表、活文档、历史对话、附件，以及非文件纯内容节点 `需求内容` / `想法与要点`）、跨分支组合节点（紫色描边与虚线汇聚边）与自由空白节点（虚线边框、空白画布指哪建哪、自由拖拽持久化坐标）。严格区分节点右键与画布空白处公共右键。
- **冷启动挂载、端口拉线与按需多选**：新增工作区统一资源库聚合检索弹窗（`/api/veins/library`）锁定目标分支多选挂载；悬停节点边缘青色端口可拖拽实时贝塞尔曲线连线；默认隐藏复选框，通过右键或 `⌘/Shift + 单击` 按需多选并组合跨分支节点。
- **通用编辑模态框与独立备注**：支持角色自适应属性栏、正文实时字数统计、独立琥珀色边框 `💬 备注` 区与 `⌘↵` 保存。
- **自然语言维护与全局检索 1-Hop 扩散**：画布右侧集成可折叠 `QMXChatComposer` 对话栏；后端落地本地 SQLite + FTS5 索引（`brain/veins/store.py`）与 `search_veins`、`get_resource_vein_context`、`mutate_vein_node` 三个 Agent 工具；普通对话支持脉络被动召回、引用资源自动 1-Hop 关联扩散，并在全局 `@` 选择器开放脉络引用。

### 2. 活文档（Live Doc）深度优化

- **实时标题派生与标签同步**：修复删除默认「未命名文档」标题后 Tab 与顶栏名称不同步的问题；支持顶栏点击行内重命名、`< 文档` 返回按钮与离开页面自动 `flushSave()`。
- **编辑与 AI 续写体验**：补充空白文档 H1 占位引导、代码块完整 `.hljs-*` 语法高亮、不透明富文本 Inline AI 预览卡片（支持替换未命名空壳与「插到下方」插入选项），以及右下角实时字数统计与 TOC 大纲浮层。

### 3. 智能表格（Live Sheet）深度升级

- **原生顶栏与标题同步**：新增 44pt 原生标题栏（`< 表格`、点击行内改名、行列统计徽标与 `QMXDropdownButton` 操作菜单），后端 `SheetStore` 支持 `set_title` / `rename_table` 并实时同步工作区标签页。
- **表格画布与 `⌘J` AI 面板**：表头新增 `+ 添加列` 入口、空表交互式引导卡、分段视图/渲染模式切换器与非原生自定义下拉箭头；升级 `⌘J` 侧边 AI 助手（`Enter` 发送、快捷提示词芯片、Markdown 渲染与引用清洗、内联变更提案 CTA 与清空会话）。

### 4. 全局自定义原生控件、对话渲染与网盘布局修复

- **统一自定义控件体系**：新增 `QMXDropdownButton`、`QMXSelectField`、`QMXDropdownOption` 与 `QMXDropdownPanel`，全面替换 Today、Drive、QuickEntry、`QMXChatComposer`、ThreadDetail 与设置页中的 macOS 原生下拉/按钮/边框输入样式。
- **对话渲染与代码高亮**：新增多语言代码高亮器 `QMXCodeSyntaxHighlighter` 与行内代码着色；新增 `qmxSanitizeDisplayMarkdown` 清洗泄露的内部方括号标记与检索编号引用，同时保留代码块、链接与待办复选框。
- **路由与网盘布局稳定性**：侧边栏 `< / >`（`⌘[` / `⌘]`）兼容专职助手内层路由；右侧快速预览面板固定于独立右栏，底部分页条固定于列表底部，不再随滚动漂移。

### 5. 交互式 UI Surface、Wiki 自动整理与评测基建

- 新增 `render_ui_surface` 沙箱交互式可视化卡片工具与 `QMXInteractiveHTMLView` 宿主渲染组件。
- 新增 Wiki 后台异步整理服务（`brain/wiki/organizer.py`）与 Outbox 投递队列，以及 Worker Harness A/B 对比评测脚本与基线矩阵。
- 优化直接上传附件在 L3 上下文预算中的优先级（`priority_l3_sections`），并精简工具 Schema Token 占用。

## 验证

| 验证维度 | 结果 |
| :--- | :--- |
| Python `pytest` 全量回归 | `949 passed, 0 failed` |
| macOS Swift `XCTest` 全量回归 | `245 passed, 0 failed` |
| `editor_web` Vitest 回归 | `10 passed, 0 failed` |
| `sheet_web` Vitest 回归 | `41 passed, 0 failed` |
| UI Catalog 严格校验 | `65 entries`，`21 page contracts`，`0 drift`，`0 warning` |
| 设计 Token | `29/29 bindings match` |
| 文档链接与差异检查 | `710` 个 Markdown 文件链接通过，`git diff --check` 通过 |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 现有配置、文档、智能表、Worker 配置与本地记忆完整保留；脉络数据自动存储于工作区根目录 `veins.db`。
- 本版无 Protocol 破坏性变更；新增 `vein` / `vein_node` 上下文引用类型与工具接口均向后兼容。
