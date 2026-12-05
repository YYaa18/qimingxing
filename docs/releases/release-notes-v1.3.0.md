---
kind: release
status: published
applies_to: v1.3.0
---

# 启明星 v1.3.0 发布说明

> 发布日期：2026-11-30
> 基线：v1.2.0（`c942f71`）→ `main` @ `v1.3.0`
> 验证：**317 pytest / 106 XCTest**；5 项打包 verifier 全绿；暗/浅色双模式预览图与重打包 `dist/Qimingxing.app`（388 MB）真机验收通过

## 概览

v1.3.0 聚焦于 **macOS Shell UX & Light Mode Polish**：基于真机实测与暗/浅色全量界面走查，系统性梳理并重构了 Quick Entry 对话流、设置中心与快捷键录制、全系浅色模式适配、工作区/媒体舞台、风险分级审批与系统权限引导体验：

- **Quick Entry 减噪与小表格内联**：移除重复动作条与 `EmotionBadge`，状态胶囊收敛为结果摘要，代码块支持独立复制，卡片及工作区内的 `<= 4` 列小表格直接内联渲染，支持整条卡片头折叠并允许面板自然回缩。
- **设置模型统一与交互式快捷键录制**：重排厂商与模型能力层级，区分“即时生效页”与“统一保存页”，并引入点击即录制的交互式快捷键键帽与菜单栏双向同步。
- **全系浅色模式原生适配**：移除投喂口袋、对讲语音胶囊与屏幕圈选弹窗的硬编码深色外观，修复浅色流光边界与按钮图标对比度，在明暗两套 macOS 主题下保持一致质感。
- **审批风险分级与清晰引导**：常规确认（`confirm`）支持单击或单次 `⌘↩`，高危动作保留 `0.45s` 长按防误触；权限引导准确展示应用图标与示意目标区，光标插入按权限缺失与未检测到光标精确分流提示。

---

## 亮点

### 1. Quick Entry 与回答卡片重排（Batch 1）

- **去重动作栏与结果反馈**：移除卡片顶部重复 `resultActionBar` 与已停用的 `EmotionBadge`，回答尾部保留单一动作栏（`复制`、`保存`、反馈与右对齐的`在工作区查看 →`），支持点击后原位显示`已复制`反馈；底部工具栏弱化 TTS 激活高亮并在功能键与“新对话”间增加分隔线。
- **完成态状态摘要**：新增 `QuickEntryRootView.completedStatusSummary(toolLabel:elapsedSec:)`，将工具完成后的状态胶囊从进行时态收敛为完成态结果（如 `正在联网检索…` → `已联网检索 · 7.6s`）。
- **Markdown 与小表格内联渲染**：保持 `StreamingBlockParser.inlineMaxColumns = 3` 以维持流式单调高度稳定，同时在 `MarkdownMessageView` 中支持 `<= 4` 列（最多 6 行预览）直接通过 `InlineMarkdownTableView` 内联展现，超出 4 列再退回摘要提示。
- **代码块卡片与面板回缩**：抽取带头栏与独立复制按钮的 `StreamingCodeBlockCard`；卡片整条头栏支持点击展开/折叠，并在 `MonotonicPanelHeightEngine` 中引入 `allowShrink: Bool` 以在卡片折叠及非流式结束态优雅收紧高度，消除短回答多余留白。

### 2. 设置体验统一、快捷键录制与菜单栏（Batch 2）

- **模型与路由重排**：「服务商与 API Key」置于顶部，各厂商冗长的模型能力清单收纳为折叠 `DisclosureGroup`，「音色」标签与 TTS 控件清晰对齐。
- **保存语义收敛**：「通用与外观」和「MCP 服务」等即时生效页隐藏全局`保存`按钮并标示即时生效；`cdpEndpoint` 并入 `SettingsViewStore.saveAll()` 统一保存（移除浏览器页孤立的`保存地址`按钮）；「添加自定义厂商」弹窗修复底部留白，提交即自动保存。
- **MCP 空态引导与术语去噪**：补充 `config.yaml` 配置提示与`打开配置文件`快捷按钮；去掉回答行数滑块的硬步长与 `0600` 等技术黑话。
- **交互式快捷键录制 & 菜单栏同步**：新增 `ShortcutRecorderField` 与 `ShortcutFormatter`，替代手输文本框并移除失效的 `toggleDockHotkey`，补全「投喂口袋」与「屏幕圈选问答」热键配置；菜单栏弹窗同步补充「屏幕圈选问答」入口与动态键帽显示。

### 3. 完整浅色模式适配（Batch 2）

- 移除 `DropPocketController`、`WalkieTalkieVoiceController`、`SpatialLassoController` 中硬编码的 `.darkAqua` / `.colorScheme(.dark)`，全面采用 `.popover` 毛玻璃材质与随主题自适应的前景色 tokens。
- 修复 `AmbientRimLight` 在浅色模式下使用 `Color.primary` 导致的胶囊边缘暗色光晕，以及 `EdgeShelfRootView` 在浅色模式下副按钮 SF Symbol 图标渲染发白问题。
- 优化投喂口袋快捷槽文案（`快速总结` / `提炼要点`）与暂存按钮（`带入` / `速览`）；`WalkieTalkieCapsuleView` 高度微调至 `62pt` 适配两行转录；`SpatialLassoPopover` 接入 `MarkdownMessageView`、增加一键复制并支持动态高度。

### 4. 媒体预览、工作区、审批与权限引导（Batch 3）

- **媒体预览降噪**：独立大窗（`.detached`）与单表场景自动隐藏`大窗口`、重复标题与单项胶片条；列数 `<= 4` 时隐藏无效的左右翻页箭头；来源胶囊列表尾部补充渐隐提示。
- **工作区对话列表与详情**：`WorkspaceThread` 新增 `displayTitle` 与 `isStaleWaiting`，过滤末句寒暄告别语占位并将超时 `waiting` 记录标为“未完成”；详情页顶部固定线程标题与`复制最近回答`、`继续对话`操作栏，并支持小表格内联渲染。
- **审批风险分级与详情排序**：`ApprovalDetailOrder` 按语义固定排列操作、目标、命令与原因；普通确认（`riskLevel == "confirm"`）支持单击`允许 ⌘↩`或单次 `⌘↩`；高危操作（`high` / `danger` / `browser_act`）保留清晰主按钮对比度的 0.45 秒`长按允许`防误触进度条。
- **权限引导与光标插入提示分流**：`PermissionGuideHelper.appDisplayIcon` 多级兜底加载应用图标（避免显示通用白板图标），右侧靶区使用虚线并标注“系统设置窗口（示意）”；`beginInsertEntry()` 区分 `!AXIsProcessTrusted()`（错误提示 + `去拖放授权`）与“未检测到文本光标”（警告提示）。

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
| pytest | `317 passed` |
| XCTest | `Executed 106 tests, with 0 failures`（含新增 `UXOverhaulTests`） |
| 打包 verifier | `--verify-streaming` / `--verify-phase1` / `--verify-phase2` / `--verify-phase3` / `--verify-insert` 全 PASS |
| UI 预览导图 | 暗/浅色全量视图（各 36 张）视觉走查通过，双模式 `PANEL_VERIFY PASS` |
| 打包与真机验证 | `./scripts/build_macos_app.sh` 产出 `dist/Qimingxing.app`（388M），真机实测通过 |
