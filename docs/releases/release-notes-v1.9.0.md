---
kind: release
status: published
applies_to: v1.9.0
---

# 启明星 v1.9.0 发布说明

> 发布日期：2026-12-03
> 基线：`v1.8.0`（`298933b`）→ `v1.9.0`
> 验证：**499 pytest passed / 1 skipped**、**151 XCTest passed**、**8 Vitest + TypeScript 零错误**；实机握手 `host_caps=12 surfaces=1`、`GET /health` `server_version=1.9.0`

## 概览

v1.9.0 是启明星面向商业级日常使用的首个完整稳定基线版本，围绕 **Live Document 活文档协同工作台**、**18 屏 Stitch v2.1「晨雾暖纸 + 拂晓深靛」统一视觉体系** 与 **Protocol v1.0 12/12 全量 Host Capabilities 跨平台桥接** 三条主线完成收官：

- **Live Document 活文档工作台与 `surface.*` 协同协议（#73–#76）**：内置离线 Notion 级 TipTap v2 编辑器、Inline Diff 修订引擎与右侧 240px 修订边栏（窄屏自动回退顶部横幅）；支持文档内四阶段行内 AI 协同（呼吸点骨架 → 原地流式起草 → 保留/重写/丢弃 + 续调条）、斜杠菜单方案 B（520px 左右联动双面板 + 多模态微缩预览，兼容中文输入法 `、` / 全角 `／` / `⌘/`），以及图片/音频/视频/链接多模态粘贴与拖拽。
- **18 屏 Stitch v2.1 商业级视觉与交互统一**：以 `design-tokens.json v2.1.0` 单源 Token 统一 `DesignSystem.swift` 与 `editor_web/src/styles.css`（晨雾暖纸 `#F5F3EE / #FAF9F6 / #FFFDF9` + 拂晓深靛 `#2F4F7F`，低蓝光炭墨暗色模式），全面落地主工作区（Today Hub + EventKit 日程、⌘K 全局跨类跳转、⌘\ 专注模式、长对话 3 轮静默折叠 + 追问芯片）、QuickEntry 悬浮快问终版（1A+2B+3B+4B，含双列多文件抽屉与双列模型切换抽屉）与系统设置顶栏 9 偏好页（无框暖纸分段排版、920×700 默认视口、全量 ≥12pt 可读字号与零 `sparkles` 残留）。
- **Protocol v1.0 12/12 全量 macOS Host Capabilities 桥接**：macOS 原生壳正式接管全部 12 项标准宿主能力（EventKit 日历/提醒 4 项、`NSPasteboard`/`DesktopActions` 2 项、签名 `Qimingxing.app` 承接的 Finder/浏览器/备忘录/邮件自动化 6 项），统一 TCC 自动化权限归属并坚持 Fail-Fast 契约；非 macOS 环境由 `NoopPlatformAdapter` 优雅降级且零隐式 `osascript` 调用。
- **后台任务引擎体验修复**：修复 Gemini 原生联网检索导致的任务进度回退问题，改为严格单调、感知里程碑的进度计算与客户端防乱序合并；对非视觉意图的 `web_research` 任务物理隔离 `web_image_search` 并拦截测试/占位搜图词，杜绝天气/调研任务附带无关图片。

## 亮点

### 1. Live Document 活文档协同工作台与 `surface.*` 协议

- **Protocol v1.0 增量扩展**：新增 `surface.context_changed`、`surface.action_invoke`、`surface.action_result` 与 `SurfaceBroker`（`brain/platform/surface_broker.py`），通过 L3 活跃文档上下文注入与 `doc_propose_diff` 工具让 AI 直接向正在编辑的活文档发起带基线校验（`base_revision` SHA-256）的增量修订。
- **离线 TipTap v2 编辑器（`editor_web/`）**：零外部 CDN 依赖打包至 `LiveDocEditor/index.html`，支持 Markdown 双向无损编解码（含 WikiLink、任务清单、Callout、表格、本地多媒体）、原位 Inline Diff（支持 `⌘Z` 撤销与批量接受/拒绝）、斜杠菜单方案 B 及文档内流式行内 AI（支持完整记忆、上下文与工具调用闭环）。
- **活文档工作台（`WorkspaceRootView.swift`）**：左侧「用户工作区 / AI 沉淀」双分组、独立解耦的左侧栏收起（`⌘⌥S`）与中栏专注模式（`⌘\`）、一键创建日记、对话一键沉淀为活文档、以及今天页/⌘K 跨筛选深链精确定位。

### 2. 18 屏 Stitch v2.1 视觉系统与细节收净

- **单源 Token 与深浅色一致**：全面对齐 `.stitch/DESIGN.md` 与 `design-tokens.json v2.1.0`，覆盖 Workspace、QuickEntry、Settings、MenuBar、Approval、TaskToast 与 TipTap 编辑器。
- **QuickEntry 悬浮快问终版（Screens 14–17）**：单行静默上下文条、全宽双列多文件管理抽屉、全宽双列模型切换抽屉（自动剥离厂商前缀与内部 Profile ID，展示上下文窗口与能力标签及「本地模型已就绪 · 零外发」状态）、可折叠耗时摘要与统一 48pt 底栏。
- **系统设置全页统一与发版打磨（Screen 18）**：独立顶栏 9 偏好标签页全部采用无框暖纸分段排版（含「模型与路由」与「浏览器自动化」迁移），默认窗口尺寸调优至 `920×700`；清理全仓残留的 `sparkles` 图标并统一替换；收敛局部 `<12pt` 小字号至 `≥12pt`。

### 3. 12/12 macOS Host Capabilities 桥接与跨平台解耦

- **原生框架优先**：`EventKitCapabilityProvider` 接管 `calendar.list`、`calendar.create`、`reminders.list`、`reminders.mutate`；`DesktopHostCapabilityProvider` 接管 `clipboard.read`、`desktop.action`。
- **签名 App 统一自动化**：新增 `AutomationHostCapabilityProvider` 与 `ProcessOSAScriptBacking`（`stdin` 传脚本 + `argv` 传参、零 Shell 插值、双管道并发排空、超时/取消即时回收子进程），接管 `desktop.get_selection`、`browser.tabs`、`notes.search`、`notes.create`、`mail.search`、`mail.draft`（严格只建可见草稿窗、零 `.send()` 外发调用）。
- **Fail-Fast 与零回退守卫**：`-1743` 准确映射为 `permission_denied` 并给出 `Qimingxing.app` 自动化授权引导；修复 `HostCapabilityDispatcher` 超时与取消竞态；隐私标签过滤、敏感路径校验与密钥脱敏强制留在 Brain 侧；`NoopPlatformAdapter("linux")` 下验证全部 12 项能力零子进程/零 `osascript` 调用。

### 4. 后台任务可靠性与稳定性

- **严格单调、里程碑感知进度**：`ToolExecutor` 在联网检索状态回调中透传当前 `step_idx`，`worker_runner.py` 新增 `compute_worker_progress_pct` 结合里程碑完成度与 Critic 验收/返工阶段平滑推进（`10% → 86% → 90% → 100%`），`BrainClient.swift` 新增 `monotonicTaskProgress` 防止乱序轮询拉回进度条。
- **视觉意图门禁与搜图净化**：非视觉任务在后台 Worker 工具面物理移除 `web_image_search`，并在 `ImageSearchTool` 拦截 `test`/`dummy`/`ignore`/`placeholder` 等占位探测词。

## 验证

| 项 | 结果 |
| :--- | :--- |
| pytest 全量回归 | `499 passed, 1 skipped`（含 `test_host_capabilities_protocol.py` 12/12 `NoopPlatformAdapter` 零 `osascript` 验收、`test_surface_protocol.py`、`test_orchestration.py`、`test_image_search.py`） |
| XCTest 全量回归 | `151 passed, 0 failed`（含 `HostCapabilitiesAutomationTests`、`HostCapabilitiesEventKitTests` 12 项握手断言、`LiveDocSurfaceTests`、`UXOverhaulTests`） |
| Editor Web 测试与类型检查 | `8 passed`（Vitest）+ `tsc --noEmit` 零错误 |
| 实机打包、签名与握手 | `./scripts/build_macos_app.sh --dmg --install` 生成 `dist/Qimingxing.app`（401 MB）与 `dist/Qimingxing-1.9.0-arm64.dmg`（**177 MB / 185,906,839 bytes**）；`codesign --verify --deep --strict` 通过，`CFBundleShortVersionString = 1.9.0`；`/health` 返回 `server_version=1.9.0`；`brain.log` 实测握手 `host_caps=12 surfaces=1` |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 离线安装包：`dist/Qimingxing-1.9.0-arm64.dmg`（177 MB）
