---
kind: release
status: published
applies_to: v1.2.0
---

# 启明星 v1.2.0 发布说明

> 发布日期：2026-11-30
> 基线：v1.0.4（`c8cf544`）→ `main` @ `v1.2.0`
> 验证：**317 pytest / 101 XCTest**；CI 五 job 全绿；安装包 **388 MB**，`codesign --deep --strict` 通过

## 概览

v1.2.0 是自 v1.0.4 以来最大的一次产品与工程收口，主题是 **Native Interaction Model**：

- 启明星从「对话窗口 + Web 控制台」收敛为**原生 macOS 能力层**：多入口、单舞台、结果可就地生效。
- 选中文字 → Services / 快捷键 → Quick Entry → **原位替换 / 撤销** 闭环落地。
- 新增 **光标处插入**（`insert`）：无选区也能把结果写进目标 App，并支持 10 秒撤销。
- 原生卡片、窗口仲裁、安全门禁、包体与 CI 全部收口。

## 亮点

### 1. 选中即用（v1.1）

- 3 个系统服务：**用启明星改写 / 解释 / 总结**；handler 只捕获，不阻塞等待模型。
- 顶部结果条：**原位替换 / 复制 / 保存 / 工作区**；改写 turn 只输出可替换文本本体。
- 10 秒撤销：先重选区、核对文本，再写回原文；不依赖目标 App 的原生 Undo 栈。
- 防自阻焦点校验：允许 QE 自身或来源 App；切到第三个 App 时降级为复制 + 提示。
- Safari **只读**：网页正文不出现「原位替换」；Safari 写回按产品决策不做。

### 2. 光标处插入（v1.2）

- 菜单栏新增 **「光标处插入」**：捕获可编辑焦点与光标上下文，QE 显示「插入 · <App> 光标处」。
- 结果条显示「插入」（⌘↩）：先折叠选区，再在光标处写入，**绝不覆盖已有文本**。
- 10 秒撤销：重选插入范围 → 核对 → 删除；失败则保留内容并提示。
- 焦点策略与替换一致：第三 App / 不可编辑目标降级为复制。
- 新增 `--verify-insert` 验收：进程内 NSTextView 完成 insert → 校验 → undo。

### 3. 原生结果与卡片

- `output.card` 原生渲染：标题、徽标、Markdown、动作；卡片动作走本地 registry 校验，未知动作拒绝。
- 纯卡片回合也落库：assistant `content` 回填 + `cards_json`；工作区重启可回放。
- 回答内 Markdown 表格：原生 `NSTableView` 大窗口、横向滚动、表头同步；卡片表格去重。
- 删除 `body_web`：`GET /` 只返回服务描述 JSON，不再打包 Web 控制台。

### 4. 窗口与焦点仲裁

- 新增 `WindowCoordinator` / `FocusArbitrator` / `PanelFactory`：Quick Entry、Settings、Workspace、Media、Approval 统一 present/dismiss/suspend/restore。
- 决策：打开 Settings 时 QE 挂起；Workspace 只接管 key、保留并排；Media 关闭后 key 回到 Workspace。
- Approval 为可成为 key 的独立浮窗；Permission 最高优先级但不抢 key。

### 5. 安全收口

- 本地 HTTP：loopback 绑定；Host / Origin / Content-Type 门禁；无 CORS。
- artifact 路径穿越修复；ID 白名单 + 根目录 containment。
- Shell：默认拒绝；凭据目录硬拒绝（`.aws` / `.kube` / `.docker` / `.ssh` 等）；工作区外写操作审批。
- 输出脱敏：`AKIA/ASIA`、`ghp_` / `github_pat_`、`xox*`、`AIza`、PEM 私钥。
- MCP：stdio 环境 allowlist + per-server `env:`；OAuth token 迁到 `Application Support/Qimingxing/mcp_oauth`。
- 审批 remember scope 收口到 **`tool + canonical args`**，UI 文案为「允许本次相同操作」。

### 6. 工程与性能

- Swift 目标拆分：`QimingxingUI` library + 薄 `QimingxingApp`；源码按 `App / Core / Features / UI / Preview` 布局。
- 巨石拆分：`main.py` 1,161→502、`hub/core.py` 3,207→1,617、`sqlite_store.py` 2,517→264、`config.py` 2,069→72；`QuickEntryPanel` / `StreamingEngine` / Workspace / Media / Settings 均按文件拆分。
- `UIPreviewDumper` 改为 `#if DEBUG`，不再进入 release 包；verifier 保留在 release。
- 包体 **417.5 MB → 388 MB**。
- CI 五 job：python-tests / swift-build / swift-tests / ui-snapshots / package-smoke；新增 schema 漂移检查、离屏 28 张截图、真实 `.app` 打包与签名验收。

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 本机自签名（无 Developer ID）；重建后如 TCC 失效，需在「隐私与安全性」重新授权辅助功能 / 屏幕录制 / 输入监控。
- 首次安装后首启约 3.0 s；稳定态冷启动到 Quick Entry 约 **1.0 s**，空闲 RSS 约 **345 MB**。

## 验证

| 项 | 结果 |
|---|---|
| pytest | 317 passed |
| XCTest | 101 passed |
| 打包 verifier | streaming / phase1 / phase2 / phase3 / insert 全 PASS |
| UI 截图 | 深/浅各 32 张，PANEL_VERIFY PASS |
| 签名 | `codesign --verify --deep --strict` PASS |
| CI | 五个 job 全绿 |

## 已知限制

- **Safari 写回不做**：Safari 仅支持读取选区（解释 / 总结 / 复制 / 存工作区）；页面输入框与地址栏不提供原位替换。
- **光标插入依赖辅助功能权限**，且目标必须是可编辑控件；第三 App / 不可编辑目标会降级为复制。
- **App-Aware Sidecar 暂缓**：需求不足，Phase 8 不做；`WindowRole.sidecarSuggestion` 仅保留被动角色占位。
- `brain/tools/macos_apps.py` 巨石拆分按决策跳过。
- 第三方 App 不做全量承诺；当前验收覆盖 TextEdit、备忘录、Safari 只读正文。
- Gemini 默认 profile 在部分网络环境（代理）下可能返回 HTTP 400；切换 DeepSeek 或修正代理后正常。
