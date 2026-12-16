---
kind: spec
status: draft
applies_to: v2.4.0 + main
baseline: 133697e
last_verified: 2026-12-10
---

# 多模态桌面协同总需求：公共语音 × 屏幕演化画布 × Computer-Use

> 草案总需求｜将 [ADR-0004 公共语音架构](../adr/0004-provider-agnostic-voice.md)、**屏幕演化画布（Screen Co-Canvas，原屏幕圈选深度进化）** 与 [ADR-0007 Computer-Use 与 Lume VM 沙箱](../adr/0007-computer-use-and-vm-sandbox.md) 合并为一份统一的端到端产品与工程规格，作为单一权威需求基线推进分阶段实施。

---

## 1. 需求目标与产品定位

启明星要解决的不是三个孤立功能，而是桌面 AI 助手从「文本问答」迈向「**看得见、讲得清、画得动、动手干**」的统一交互闭环：

1. **听得见、讲得清（Voice — ADR-0004）**：建设厂商无关的公共语音层（Tier 0 零 Key 本地 / Tier 1 任意模型 Pipeline / Tier 2 Realtime 全双工打断）与非阻塞独立会议域（`MeetingSession` + `AudioCaptureHub`）。
2. **指得准、画得动（Screen Co-Canvas）**：将现有 `SpatialLassoController` 进化为可双向演化的**屏幕演化画布**——一键全屏/选区入画布，AI 用聚光灯、编号徽章、动态箭头、悬浮注释与激光笔**和语音帧级同步讲解**，用户随时点选、圈画或语音打断追问，并一键沉淀为 Live Doc（含 Mermaid）、Veins 脉络或会议视觉书签。
3. **动手干、不抢屏（Computer-Use & Lume VM — ADR-0007）**：只复用 `trycua/cua` 的 MIT 执行层（Cua MCP / Cua Driver / Lume），走「CLI → Python → Playwright → AX Tree → 视觉坐标」五级混合执行链，补齐无 API 桌面软件操控与 Apple Silicon 虚拟机副工位隔离，全部控制面、安全审批与 Trace 留在启明星 `brain/`。

### 非目标
- 不嵌入 `cua-agent` 独立编排环，不引入双套 LLM 路由/记忆/审批链，不依赖 FSL-1.1-MIT 商业模块。
- 不在画布中自建独立录音器、播放器或厂商私有语音分支（必须复用 ADR-0004 公共语音层）。
- 不将 Lume VM 或大体积镜像打包进启明星默认 `.app` 安装包；无云 Key 用户必须保有完整 Tier 0 本地能力。

---

## 2. 三大端到端标杆用户故事

### Story A：全屏流程图「边听边画」导览与实时打断共创
1. 用户按下全屏画布快捷键（或在圈选时点「全屏入画布」），将屏幕上的复杂架构图/流程图捕获进 **Screen Co-Canvas**。
2. 用户语音或文字说：「一步步给我讲清楚这个流程图每个节点在做什么」。
3. 启明星识别节点边界框与流向，按步骤展开 **语音 × 画布双轨导览**：
   - 播报第 ① 步语音的同一瞬间，周围压暗、**聚光灯平滑移至节点 ①**、弹出编号徽章与精简注释卡；
   - 讲到流转时沿连线**动态绘制流动箭头**，镜头平滑跟进至节点 ②、③……
4. 用户随时**语音打断**或**点击/荧光笔圈出节点 ③**：「等等，这里超时了怎么办？」
   - 语音立即停播，聚光灯定格在节点 ③，启明星在其旁拉出红色异常分支批注并口头解释；
5. 讨论定稿后，一键导出为 **Live Doc（附标注图快照 + 逆向生成的 Mermaid + 分步讲解笔记）** 或存入 **Veins 脉络库**。

### Story B：在线会议「不中断录音」私密画布拆解
1. `MeetingSession` 正在后台执行本地录音与转写（菜单栏显示独立会议状态，不占用 QuickEntry Turn）。
2. 对方共享了一份密密麻麻的系统流程图/财报图，用户一键将其捕获进 **Screen Co-Canvas** 私下提问。
3. 得益于 `AudioCaptureHub` 单次采集与事件域隔离，画布语音输入与解说**绝不中断或污染会议录音**；演进后的画布可一键存为 **`meeting.bookmark` 视觉书签** 挂回会议时间轴。

### Story C：跨孤岛软件的「智能表 + Computer-Use + 泊车审批 / 副工位」闭环
1. 用户在 **Smart Sheet** 维护多行待办/客户/录入数据，或通过 **Spatial Lasso** 圈选老旧客户端按钮定义一次操作。
2. 启明星按**五级混合执行链**处理：前序计算用 Python/文档工具，只在无 API 桌面软件处调用 `computer_use`（宿主机 AX Tree 后台交互，或派发到 **Lume VM 数字分身副工位** 彻底不抢主屏鼠标）。
3. 遇到扫码登录、2FA 或最终「提交/发送」前自动进入 **`waiting_approval` 泊车态**，在 Today Hub 弹出前后对比截图审批卡由人确认；成功流程可沉淀为 **`memory_skills` 混合 UI 宏**，下次秒级回放。

---

## 3. 统一系统架构与协同数据流

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                     macOS SwiftUI 原生壳（统一投影与交互）                   │
│  QuickEntry │ ScreenCanvasView(Overlay/Workbench) │ VoiceOrb & Playback    │
│  Workspace(Docs/Sheets/Veins/Today Hub)           │ MeetingPanel           │
│                     ▲                                    ▲                 │
│           AudioCaptureHub（单路采麦）          CanvasPlaybackConductor      │
└─────────────────────┼────────────────────────────────────┼─────────────────┘
                      │  Protocol v1.0（增量扩展，向后兼容） │
                      │  voice.* │ meeting.* │ surface.screen_canvas │ output.*
                      ▼                                    ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                        Brain 单一控制面（brain/）                           │
│  VoiceSessionService   │ Hub Turn / ConversationKernel │ WorkerRunner      │
│  (Tier 0/1/2 能力协商)  │ (surface_canvas_* 隔离线程)    │ (Mandate/Worktree)│
│           └────────────┴──────────────┬────────────────┴─────────┘         │
│                                       ▼                                    │
│      ToolExecutor（统一审批门禁 + 隐私窗口黑名单 + 秘密脱敏 + Trace X-Ray）   │
└───────┬───────────────────────────────┼───────────────────────────────┬────┘
        ▼                               ▼                               ▼
  RealtimeVoiceProvider         canvas_choreograph             Computer-Use & Sandbox
  ├─ PipelineVoiceAdapter       (WalkthroughCue &              ├─ Phase 1: Cua MCP
  ├─ GoogleLiveAdapter           CanvasOp 矢量指令)             ├─ Phase 2: CuaDriver
  └─ StepFun/OpenAI Adapter                                    └─ Phase 3: LumeVMSandbox
```

---

## 4. 模块设计规格

### 4.1 公共语音与会议域（复用 ADR-0004 已批准契约）

完全遵循 [ADR-0004](../adr/0004-provider-agnostic-voice.md) 边界，本需求不复制第二套语音协议：

- **三档无 Key 降级矩阵**：
  - **Tier 0（零 Key 本地）**：`AVSpeechSynthesizer` + Apple 本地 ASR + 本地会议录音/FTS5 检索/规则纪要；无云 Key 也可在画布中本地语音加便签、朗读已有批注。
  - **Tier 1（任意视觉/文本模型 + `PipelineVoiceAdapter`）**：本地 ASR → 视觉/文本 LLM → 分段预取 TTS；无需 Google Key 即可完整跑通「流程图音画同步导览」。
  - **Tier 2（`RealtimeVoiceProvider`：Google Live / StepFun / OpenAI）**：全双工语音对话、真实 `voice.interrupted`（barge-in）打断、以及通过 `ToolBridge` 在口播同时调用 `canvas_choreograph` 与常规工具。
- **公共组件复用**：画布底栏直接嵌入 ADR-0004 公共组件 `VoiceOrb`、`VoicePlaybackControls`（暂停/倍速/进度/完成回调）与 `VoiceTranscriptView`，UI 不出现任何厂商名称判断。
- **协议微扩展（向后兼容）**：`voice.output.audio.start` 增加可选 `cue_id: Optional[str] = None` 字段，用于音画同步精准锚定。

### 4.2 屏幕演化画布（Screen Co-Canvas）

#### 4.2.1 双模式与三层数据结构
- **入口**：在现有 [SpatialLassoController.swift](../../shell_macos/Sources/QimingxingUI/Features/Interactions/SpatialLassoController.swift) 扩展「**全屏画布**」与「**框选入画布**」双入口，支持在 **轻叠层模式（Overlay，快问快走、`Esc` 秒退）** 与 **演化工作台模式（Workbench，原生 SwiftUI Pan/Zoom + 步骤目录 + 对话轨道）** 间一键切换。
- **三层矢量模型（`ScreenCanvasDocument`）**，统一使用 **`[0..1000, 0..1000]` 归一化坐标**（与 Retina DPI 和画布缩放解耦）：
  1. **Layer 0（底图与语义锚点）**：高清截屏快照（源应用/窗口元信息）+ 可选 Computer-Use **AX Tree 边界框融合层**（原生控件精确锚点，弥补纯视觉偏移）。
  2. **Layer 1（AI 标注与导览层）**：按 `element_id` 与 `step_id` 管理的结构化矢量图元，支持显隐、撤销、以及**用户拖拽校准坐标**（校准后回写为后续追问事实源）。
  3. **Layer 2（用户批注层）**：用户点选节点、套索框选、手绘荧光笔/箭头、贴便签；每次追问自动把用户新增矢量坐标与选中 `element_id` 注入上下文。

#### 4.2.2 AI 画布指令集（`surface_type = "screen_canvas"` / `canvas_choreograph`）

| 指令 `op` | 关键参数 | 交互效果 |
| :--- | :--- | :--- |
| `spotlight` | `box: [x1,y1,x2,y2]`, `dim_opacity: 0.55`, `camera_fit: bool` | 压暗周围、聚光灯平滑聚焦目标节点并自动运镜居中 |
| `highlight_box` | `id`, `box`, `badge?`, `label?`, `role` (`info`/`accent`/`warning`/`success`) | 绘制语义高亮框与步骤编号徽章（① ② ③） |
| `arrow` | `id`, `from: [x,y]`, `to: [x,y]`, `label?`, `animated: bool` | 沿流程图连线绘制动态流向箭头 |
| `callout` | `id`, `anchor_id \| box`, `title`, `body`, `side` | 节点旁吸附防重叠悬浮注释卡（支持自动避让布局） |
| `laser_trace` | `points: [[x,y], ...]`, `duration_ms` | 讲解时的瞬时激光笔轨迹，说完淡出 |
| `clear` | `scope` (`spotlight` \| `step` \| `all`) | 清理局部或全部标注 |

#### 4.2.3 音画同步编排（`WalkthroughCue` + `CanvasPlaybackConductor`）
- **Tier 1（Pipeline TTS 精确同步）**：Brain 输出有序 `WalkthroughCue[]`（每项含 `cue_id`、`title`、`narration`、`canvas_ops[]`）→ 按 `cue_id` 流水线预合成下一段 TTS → `CanvasPlaybackConductor` 监听 `voice.output.audio.start(cue_id)` 在首帧派发对应 `canvas_ops`；支持底部步进条与「点击画布节点 ② 跳转重听」。
- **Tier 2（Realtime 全双工驱动）**：实时语音流中模型边讲边经 `voice.tool.call` 触发 `canvas_choreograph`；收到 `voice.interrupted` 立即停播并定格当前焦点，围绕用户打断提问叠加新标注分支。

#### 4.2.4 资产沉淀与内核隔离
- 画布使用独立 `surface_canvas_<id>` 线程 ID（遵循 [ADR-0006](../adr/0006-unified-conversation-kernel.md)），不污染主对话线程；可一键将画布摘要带入主工作区对话、一键导出 **Live Doc（标注快照 + Mermaid + 分步笔记）**、存入 **Veins 脉络库**、或挂为 **会议视觉书签（`meeting.bookmark`）**。

### 4.3 Computer-Use 执行层与可选 Lume VM 沙箱（遵循 ADR-0007）

#### 4.3.1 七大差异化协同模式
1. **五级混合执行链**：CLI/本机技能/MCP → Python → Playwright → AX Tree 后台点击 → 视觉坐标点击；GUI 仅做最后一公里胶水。
2. **示范即技能（Show Once, Replay Forever）**：将首次操作成功的 AX 路径、快捷键与锚点沉淀进 `memory_skills`；后续确定性秒级回放，仅界面改版时唤起视觉模型自愈并生成改进提案。
3. **智能表驱动批量 GUI**：Smart Sheet 双向打通无 API 软件（按行批量填单回写截图 / 后台翻页采集列表入表）。
4. **泊车交接棒（Co-Pilot Baton Pass）**：95% 繁琐步骤后台完成，临门提交/扫码/2FA 前进入 `waiting_approval` 泊车态，Today Hub 弹出对比截图审批卡交人确认。
5. **所指即所控 + 画布反哺**：Spatial Lasso / Screen Co-Canvas 圈选绑定精确 AX/坐标；若画布底图来自 Figma/飞书画板/白板，演化定稿后可经审批通过 `computer_use` / MCP 写回源软件。
6. **数字分身副工位（Lume VM）**：素材拖入 Drop Pocket 交给 Apple Silicon 隔离 VM 跑 Keynote/专业软件/端到端测试，成品与步骤缩略图回流工作区。
7. **全桌面 AI 副驾**：QuickEntry 借 AX Tree 读懂闭源软件整页表单，结合本地知识库后台代填。

#### 4.3.2 三阶段执行层接口
- **Phase 1（MCP 预设零侵入验证）**：在 `brain/connectors/builtin.py` 增加可选 `cua_desktop`（`mcp_stdio`，默认关闭），经 `ToolExecutor` 施加 `confirm` 风险与敏感窗口拦截。
- **Phase 2（原生延迟工具包 `computer_use`）**：在 `brain/tools/computer_use.py` 以 `deferred=True` 注册 `cu_observe`（`safe`，AX Tree 优先 + 按需缩略图）、`cu_act`（`confirm`，支持元素 ID 或 `[0..1000]` 归一化坐标）、`cu_app_focus`（`confirm`，后台优先）、`cu_wait`（`safe`），并在 `WORKER_PACK_TOOLS["computer_use"]` 独立建包；抽象 `ComputerUseDriver`（`brain/platform/computer_use.py`）。
- **Phase 3（可选 Lume VM 沙箱）**：在 `brain/platform/sandbox/lume_vm.py` 实现 `LumeVMSandbox`（对接 `lume serve`，Apple Silicon 检测、磁盘 `< 25GB` 拒绝拉取、APFS CoW 秒级克隆、仅白名单产物目录拷回 `bundle_path`、自动销毁 GC）；`WorkerMandate` 新增 `sandbox_backend: Literal["seatbelt", "lume_vm"] = "seatbelt"` 与 `allow_host_gui: bool = False`。

---

## 5. 统一安全、隐私、许可与可观测红线

1. **单一执法点（ADR-0001）**：所有隐私窗口过滤、敏感路径屏蔽、动作风险判定、秘密脱敏（`config.redact_secrets()`）均在 `brain/` 强制执行，不信任外部驱动或宿主自过滤。
2. **宿主机 GUI 禁区与凭据拦截**：
   - `1Password`、`Bitwarden`、`Keychain Access`、`System Settings`（安全/登录项）、网银/支付窗口、以及宿主机 `Terminal` 均纳入 GUI 硬阻断黑名单（命令执行走受 `macos_seatbelt` 约束的 `shell_exec`）；
   - `cu_act(action="type")` 命中密码框（`AXSecureTextField`）默认硬阻断；
   - 全屏捕获进入画布前自动执行隐私窗口检查与马赛克/拒绝策略；原始临时截图经 `ArtifactStore` 阅后即焚，未显式保存的画布关闭即销毁。
3. **不可信触发器隔离与无静默降级（ADR-0001 / ADR-0005）**：
   - 来自外部不可信事件触发器的任务强制 `allow_host_gui = False`，若使用 `computer_use` 必须运行在 `lume_vm`；
   - 声明 `sandbox_backend="lume_vm"` 或声明语音/宿主能力失败时，直接返回结构化错误，**禁止静默降级至宿主机桌面**。
4. **全局紧急中断（Kill Switch）**：`cancelHotkey` / `input.cancel` 必须同时覆盖：释放 GUI 按键/鼠标状态、中止在途语音播报（`voice.interrupted`）并定格画布动画，且不影响后台独立的 `MeetingSession` 录音。
5. **开源许可与可观测边界**：
   - 仅依赖 `trycua/cua` 的 **MIT License** 核心层，排除 FSL-1.1-MIT 商业模块；
   - Trace Span（遵循 [trace-observability.md](../agents/trace-observability.md)）仅记录 `session`、`cue`、`interruption`、`canvas_op`、`cu_act` 与耗时/降级指标，**严禁落盘原始音频、逐 Token 事件或未脱敏截屏**。

---

## 6. 统一里程碑路线图（M0 → M4）

| 里程碑 | 核心交付 | 解锁的用户闭环 |
| :--- | :--- | :--- |
| **M0：公共协议底座 + MCP 快验** | ① ADR-0004 P0（公共 `VoiceEvent` 含可选 `cue_id`、`VoiceCapabilities`、`FakeRealtimeProvider`）；<br>② 协议增量定义 `surface_type="screen_canvas"` 与 `WalkthroughCue` / `CanvasOp` Schema；<br>③ Computer-Use Phase 1：`cua_desktop` MCP 预设模板与敏感窗口/审批兜底。 | 公共语音契约可测；Cua MCP 可在真实 Mac 上零侵入试跑。 |
| **M1：屏幕演化画布 + Tier 0/1 音画同步** | ① `SpatialLasso` 进化为 `ScreenCanvasView`（全屏/选区捕获、Overlay/Workbench 双模式、Pan/Zoom、`spotlight`/`highlight_box`/`arrow`/`callout`/`laser_trace` 渲染与防重叠避让）；<br>② ADR-0004 P1 核心（`AudioCaptureHub`、`VoicePlaybackControls`、`VoiceOrb`、`PipelineVoiceAdapter`、零 Key `AVSpeechSynthesizer`）；<br>③ Brain `canvas_choreograph` 工具 + 端侧 `CanvasPlaybackConductor`。 | **完整跑通 Story A（Tier 1 档）**：全屏抓流程图 → 语音与聚光灯/动态箭头同步分步讲解 + 步进条/点节点跳转重听。 |
| **M2：双向共创 + 会议域 + 原生 `computer_use`** | ① 画布用户层（点选/套索/荧光笔/便签追问、拖拽校准坐标）+ 一键沉淀 Live Doc（含 Mermaid）与 Veins；<br>② ADR-0004 `MeetingSession` 本地录音/转写检索 + 画布一键挂为 `meeting.bookmark`；<br>③ `computer_use` 延迟工具包（`cu_observe`/`cu_act`/`cu_app_focus`/`cu_wait` + `ComputerUseDriver` + AX 锚点融合至画布 Layer 0）。 | **完整跑通 Story B**（开会不中断录音私密拆图）；通用桌面 App 进入受控 AX 优先操控时代。 |
| **M3：Realtime 全双工打断 + 技能/表格协同** | ① ADR-0004 P2（`GoogleLiveVoiceAdapter` 等 `RealtimeVoiceProvider` 接入）；<br>② 画布自动升级 Tier 2 全双工实时边聊边画 + `voice.interrupted` 语音打断分支批注；<br>③ 示范即技能（UI 宏沉淀进 `memory_skills`）+ Smart Sheet 批量 GUI 与泊车审批交接棒 + 画布定稿反哺原白板。 | **Story A 升级全双工真人白板体验**；**跑通 Story C 混合执行闭环**。 |
| **M4：Lume VM 副工位沙箱与全量验收** | ① `LumeVMSandbox` 可选后端（APFS CoW 克隆、磁盘/内存守护、白名单产物导出、自动 GC）；<br>② 设置页沙箱管理面板与任务详情只读 VM 状态胶囊；<br>③ 合同测试、安全红队测试、真机烟雾测试与 UI Catalog 登记（0 drift）。 | **跑通 Story C 副工位隔离模式**；后台 Worker 安全执行高危 GUI/环境测试任务。 |

---

## 7. 统一验收门禁

- **契约与零 Key 测试**：同一套 Fake Provider 事件流在不同语音 Provider 下驱动完全一致的画布与 `VoiceStageView`；无云 Key 环境下 Tier 0 会议录制、画布本地朗读与批注均可正常完成且零云请求。
- **音画同步指标**：Tier 1 分段预取播报下，音频起播与画布 `spotlight`/`arrow` 切换延迟 `< 150ms`；步间切换无明显卡顿；点击任意节点或触发打断立即停播并精准定格。
- **会议隔离验证**：会议录制期间使用屏幕画布语音问答、停止 QuickEntry Turn 或取消 GUI 任务，均不得中断本地会议录音。
- **安全红队测试**：敏感 App/窗口黑名单、`AXSecureTextField` 拦截、外部不可信触发器禁止宿主机 GUI、Lume 不可用拒绝静默降级、以及 Trace 零原始音频/未脱敏截图 100% 通过单测。
- **工程门禁**：`protocol.schema.json` 同步、`scripts/ui_catalog.py check && pages --strict` 0 drift、`scripts/check_docs_links.py` 0 错误、Python 与 Swift 全量测试绿灯。
