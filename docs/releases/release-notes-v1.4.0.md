---
kind: release
status: published
applies_to: v1.4.0
---

# 启明星 v1.4.0 发布说明

> 发布日期：2026-11-30
> 基线：v1.3.0（`5e8676e`）→ `main` @ `v1.4.0`
> 验证：**329 pytest / 114 XCTest**；打包 verifier 与 `PANEL_VERIFY PASS` 全绿；暗/浅色双模式预览图、实时 `/api/artifacts` 接口与 `/Applications/Qimingxing.app`（389 MB）实机验收通过

## 概览

v1.4.0 聚焦于 **Rich Media, Native Charts & Shell Polish**：解决此前对话中“万物皆表格”的问题，引入多源免 Key 配图搜索、文生图、原生图表与离线 Mermaid 图表渲染，并根据真机反馈深度打磨工作区图片网格、状态栏菜单结构、外观主题切换、投喂口袋文档兼容性与超长卡片展示体验：

- **表格克制与媒体分流（Phase 1）**：约束模型仅在 2 列以上数值/状态/属性对比时使用表格，图片检索、趋势对比、流程架构、指标概览与步骤拆解分别路由到真实配图、图表、Mermaid 与结构化卡片。
- **免 Key 多源搜图、文生图与内联配图（Phase 2）**：聚合 Wikimedia Commons、Openverse 与 Tavily（有 Key 优先、无 Key 零配置回退），新增通用文生图工具 `image_generate` 并自动提取 Markdown 内联图片回传媒体舞台。
- **原生 Swift Charts、离线 Mermaid 与结构化卡片（Phase 3）**：基于系统 `Charts` 与自研离线解析器原生绘制柱状图/折线图/饼图（含 CSV 导出）及流程图/时序图，并提供 Metrics / Timeline / Comparison 结构化原生卡片。
- **全端体验与稳定性打磨**：重构工作区 `MediaWrapGridLayout` 自适应图片网格、菜单栏分组精简留白、新增 `⌥I`（光标处插入）与 `⌥W`（打开工作区）全局快捷键、系统/浅色/深色外观主题实时切换、投喂口袋支持 Office 与 25 MB 附件上传、以及 Quick Entry 超长卡片平滑内滚防裁切。

---

## 亮点

### 1. 表格克制与媒体形式引导（Phase 1）

- **系统提示词约束**：更新 `brain/prompts.py`（`BASE_SYSTEM_PROMPT`），明确图片检索直接呈现媒体条而非文字/URL 表格，趋势与占比优先输出 `chart` JSON 块，架构/时序优先输出 `mermaid` 代码块，步骤与对比优先输出结构化卡片或列表。
- **解析层单列表保护**：`brain/rich/tables.py` 要求有效 Markdown 表格表头至少 2 列，杜绝单列列表或装饰性分隔符被误识别为表格卡片。

### 2. 免 Key 多源搜图、文生图与内联配图（Phase 2）

- **多源聚合搜图**：在 `brain/tools/image_search.py` 中新增 `WikimediaCommonsImageProvider`（CC 协议图库、返回英文搜索词优先检索与作者/许可署名）与 `OpenverseImageProvider`，与 `TavilyImageProvider` 组成 `CompositeImageSearchProvider`，在 `auto` 模式下零 Key 也可直接搜到实景照片与配图。
- **通用文生图工具**：新增 `brain/tools/image_gen.py`（`image_generate`），支持 OpenAI Compatible `images/generations` 与 Gemini 原生图片生成；路由层新增 `image_gen` 模型槽位及设置中心「图像生成（Image Gen）」路由配置。
- **内联图片自动提取**：新增 `brain/rich/images.py`，自动下载、去重、缓存（`MediaCache.save_bytes`）回答 Markdown 中的远程/本地图片 URL 并挂载到当轮 `media` 列表。

### 3. 原生 Swift Charts、离线 Mermaid 与结构化卡片（Phase 3）

- **原生图表渲染**：在 `shell_macos/Package.swift` 链接系统 `Charts`，通过 `QMXChartSpec` 与 `QMXChartView` 原生渲染 `bar` / `line` / `pie`（含多系列、图例、悬浮/明细提示、切换原码与一键导出 CSV）。
- **离线 Mermaid 流程图 & 时序图**：新增 `QMXMermaidParser` 与 `QMXDiagramView`，支持 `flowchart` / `graph`（`TD`/`LR`、胶囊/矩形/菱形/圆形节点及实线/虚线/粗箭头连线）与 `sequenceDiagram` 原生离线绘制，无需 WebView 与联网 CDN。
- **结构化原生卡片**：`QMXOutputCardView` 与 `QMXStructuredCardViews` 支持 `metrics`（指标网格 + 正负变化色调）、`timeline`（`done` / `active` / `pending` 步骤时间线）与 `comparison`（双栏结构化对比）。

### 4. 工作区网格、菜单栏、主题设置、投喂口袋与长卡片修复

- **工作区动态缩放网格**：在 `MediaStripView.swift` 中以自研 `MediaWrapGridLayout` 替代动态缩窄易错位的 `LazyVGrid(.adaptive)`，并用固定圆角容器隔离 `.aspectRatio(.fill)` 缩略图、保证同行图文顶部齐平，彻底消除横竖图混排与动态拉窄时的堆叠越界问题。
- **菜单栏结构重排与全局快捷键**：`MenuBarController` 按「操作（呼出对话 / 光标处插入 / 投喂口袋 / 屏幕圈选问答）→ 窗口与设置（打开工作区 / 设置与 API Key）→ 后台任务 → 偏好开关 → 退出」分段并消除上下多余留白；新增默认全局快捷键 `⌥I`（光标处插入）与 `⌥W`（打开工作区），可在设置中自定义录制。
- **外观主题（Theme）设置**：新增 `QMXAppearanceMode`（`跟随系统` / `浅色` / `深色`），支持在状态栏弹出菜单与「设置 → 通用与外观」中实时切换并持久化保存。
- **投喂口袋文件兼容与报错提示**：`brain/artifact_store.py` 扩展支持 `.docx` / `.xlsx` / `.xlsm` / `.pptx`（含 PPTX 幻灯片文本提取）、`.heic`/`.bmp`/`.tiff` 与常见代码/文本后缀，单文件上限提升至 `25 MB`；`EdgeDropHostView` 修复成功接收拖拽后被 `draggingEnded` 误收起的问题，且上传失败通过 `BrainClient.uploadArtifactDetailed` 明确弹框告知原因，不再静默消失。
- **Quick Entry 超长卡片内滚防裁切**：为 `cardsView` 增加基于屏幕可用高度的 `maxCardsContentHeight` 上限与自适应内滚，固定顶部输入框、底部工具栏及动作条布局优先级，避免长卡片撑出窗口边界导致上下工具栏与圆角被裁切。

---

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 本机自签名；重打包后若系统 TCC 状态变化，可通过内置拖放授权卡或「系统设置 → 隐私与安全性」重新勾选辅助功能与屏幕录制权限。

---

## 验证

| 项 | 结果 |
|---|---|
| pytest | `329 passed` |
| XCTest | `Executed 114 tests, with 0 failures`（含 `RichVisualsTests` 与新增布局/菜单/主题/长卡片回归用例） |
| 打包 verifier & 生命周期 | `--verify-streaming` / `--verify-phase1` / `--verify-phase2` / `--verify-phase3` / `--verify-insert` 全绿；`PANEL_VERIFY PASS` |
| 预览与实机接口核验 | 暗/浅色 `UIPreviewDumper`、多宽度图片网格（`268/400/620/1114pt`）、超长卡片 `760×760` 视图与 `/api/artifacts`（`.swift` / `.docx` `200 OK`）验证通过 |
| 打包与安装 | `./scripts/build_macos_app.sh --install` 完成并安装到 `/Applications/Qimingxing.app`（`389M`） |
