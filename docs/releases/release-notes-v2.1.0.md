---
kind: release
status: published
applies_to: v2.1.0
---

# 启明星 v2.1.0 发布说明

> 发布日期：2026-12-05
> 基线：`v2.0.1`（`697fbbe`）→ `v2.1.0`

## 概览

v2.1.0 聚焦「可控思考、独立推理流、网盘式工作区、数据安全与响应速度」：在保持 Protocol v1.0 向后兼容的前提下，补齐三档思考模式与独立思考事件，交付虚拟文件夹、多选锁定、Keychain、回收站和 ZIP 备份，并完成 Router、上下文装配和轮次尾端的系统性性能优化。

## 主要更新

### 1. 契约式思考控制与独立思考流

- Protocol v1.0 向后兼容扩展：
  - 新增 `ThinkingMode = "off" | "auto" | "deep"`。
  - `InputTextPayload` 与 `InputActionPayload` 新增可选 `thinking_mode`。
  - 新增 `output.reasoning_delta` 事件；旧客户端可忽略，不影响正文流。
- QuickEntry 新增「思考（auto） / 极速（off） / 深度（deep）」循环切换，选择持久化到 `UserDefaults`。
- 新增可折叠思考微条：等待首字时展示实时尾部预览，正文开始后折叠为耗时摘要，可展开完整思考内容。
- 思考内容与正文、TTS、SQLite `messages.content` 严格隔离；每轮仍只发送一次 `output.turn_end`。
- DeepSeek、StepFun、Gemini 按厂商协议映射思考参数；DeepSeek 关闭思考时自动禁用不兼容的客户端工具，修复真实 HTTP 400。
- 无思考内容的轮次显示「已完成」，不再误显示「已思考」。

> **StepFun 能力边界**：官方 `reasoning_effort` 支持 `low / medium / high` 等档位，没有 off。`step-router-v1` 的「极速」当前降至最低推理强度，仍可能返回思考内容，无法完全关闭。

### 2. 虚拟文件夹与网盘式工作区

- 文档、智能表、对话与产物支持独立空间标签页和两栏网盘布局。
- 支持面包屑、搜索、排序、网格/列表视图、双击新标签打开、拖拽归类与右键菜单。
- 支持标签拖拽排序、框选与 `⌘` / `⇧` 键盘多选、批量移动/锁定/删除。
- 文件夹与文件支持锁定保护；删除文件夹时安全提升子文件夹和内容，避免数据丢失。
- 虚拟文件夹元数据持久化到 `virtual_folders.json`。

### 3. 数据安全与防丢基建

- Provider API Key 自动迁移至 macOS Keychain，SQLite 仅保存 `keychain:<provider_id>` 占位引用。
- 文档与智能表新增回收站、安全恢复和彻底清除；恢复时避免覆盖现有文件。
- 知识库 ZIP 备份包含文档、主题、日记、来源、资产和智能表，并生成备份清单。
- 备份严格排除 `.trash/`、`.snapshots/`、SQLite 数据库、API Key 与其它密钥。

### 4. 厂商设置与额度可观测性

- StepFun 新增思考强度配置，支持模型特定档位规范化。
- Step Plan Credit 用量进度显示套餐、总额、剩余、已用百分比与到期时间。
- DeepSeek 余额查询显示可用状态、币种、总额、赠送余额与充值余额。
- 所有余额/用量接口均增加异常、非有限数值、超大整数、非法 URL、缺失 Key 与非环回访问防护；附属能力失败不阻塞主流程。

### 5. Router、上下文与响应性能

- 新增 `quick` / `live_doc` / `live_sheet` / `full` 四套静态有序 Router 工具桶，常规场景 Schema 体积显著缩减且同桶字节级稳定。
- L1 用户画像按活跃 Session 冻结，显式失效前避免后台记忆更新击穿 Prefix Cache。
- 新增 L3 优先槽位，活跃 Surface 锚点、`base_revision` 与选中文本不再被长附件截断。
- 能力目录移入 L0 静态前缀；无依赖预处理并发执行，召回命中的 `touch_fact` 异步旁路。
- 行内协同快路径跳过 Wiki、记忆、Embedding 与技能检索；慢路径并发拉取并补齐用量记账。
- 轮次尾端立即 Flush 文本，图片来源消歧优先使用确定性规则，图片下载与来源标注并发且统一 2.5 秒预算。
- `output.turn_end` 先于数据库持久化发送，落库通过 `asyncio.shield` 保护；新增 `turn_end_tail_ms` 观测指标。

### 6. 构建、视觉与工程收尾

- 重新设计 AppIcon 为高分辨率矢量风格晨星标记。
- 完善双主题 Token、原生浮层、智能表与编辑器样式。
- 修复 macOS CI Python 运行时、UI 快照数量和协议 Schema 同步问题。
- 补充 `sheet_web` Node 类型声明，使类型检查与 Vitest 可稳定执行。

## 验证

| 验证维度 | 结果 |
| :--- | :--- |
| Python `pytest` 全量回归 | `601 passed, 1 skipped` |
| macOS Swift `XCTest` 全量回归 | `192 passed, 0 failed` |
| `sheet_web` 类型检查与 Vitest | `40 passed`，`tsc --noEmit` 通过 |
| `editor_web` 类型检查与 Vitest | `8 passed`，`tsc --noEmit` 通过 |
| 桌面端构建、签名与实机走查 | 安装成功、签名有效、App / Brain / Senses 正常运行 |
| 思考流实机验收 | StepFun / DeepSeek 思考透传与折叠展开通过；DeepSeek off 无思考微条 |
| 协议兼容性 | 每轮一次 `output.turn_end`，旧客户端忽略思考事件不影响正文 |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 配置、文档、智能表与虚拟文件夹元数据保留；Provider Key 首次启动时自动迁移至 Keychain。
