---
status: accepted
applies_to: v2.3.0 + main
baseline: 632a8c0
last_verified: 2026-12-07
---

# ADR-0004：Provider-Agnostic 公共语音架构与 Google Live 接入边界

> 状态：accepted  
> 实施状态：未开始  
> 本文记录架构决策与增强方案，不代表当前已经实现。当前行为仍以代码、`protocol/models.py`、生成 Schema 与测试为准。

## 决策摘要

启明星的语音能力采用 **Provider-Agnostic 公共语音架构**：

1. SwiftUI、Hub、Turn、工具执行与 Trace 只依赖公共语音契约，不依赖 Google、StepFun 或 OpenAI 的私有实时消息。
2. Google Live / Gemini Live 作为 `RealtimeVoiceProvider` 的一个适配器接入，不新增一套专用 UI、Turn 或工具链。
3. 语音体验由统一能力协商驱动：全双工、打断、转写、工具调用、会话恢复等能力由 Host 与 Provider 的能力交集决定。
4. 现有 ASR → LLM → TTS 链路包装为 `PipelineVoiceAdapter`，作为明确的能力降级路径，而不是另写一套实时逻辑。
5. 语音工具调用复用现有 `ToolCallRequest`、`ToolExecutor`、审批、权限、Host Capability Broker 与 Trace。
6. 在公共契约之上建设一套可复用的语音舞台、音频结果卡与场景配方；StepFun Audio 的设计只作为体验参考，不复制其营销长页。
7. 会议是独立的后台会话域：本地录音、转写索引和实时理解不占用 QuickEntry Turn，不阻塞文档、表格、Worker 或其他对话，并支持多项工作同时进行。
8. Google Key 不是会议或语音的前提。产品提供零 Key 本地档、任意文本模型档和 Realtime 增强档；缺少 Provider 时只隐藏或降级对应增强能力，不阻塞本地会议闭环。

## 背景

### 产品与体验参考

[StepFun Audio](https://audio.stepfun.com/#top) 将 TTS、ASR、Realtime、声音设计与音乐生成组织为“能力卡片 → 可试听 Demo → 基准证据 → 场景模板 → 创作流程”的产品官网。值得借鉴的是：

- 用任务和收益解释能力，而不是先暴露模型名称。
- 音频、波形、进度、歌词和播放控制直接可交互。
- 将复杂生成过程拆成可理解的阶段。
- 用场景卡激发使用想象。
- 用可视化证据建立信任。

启明星不照搬其长页、榜单、Web 字体或大圆角皮肤，而是把这些原则转译为原生 macOS 的 QuickEntry 结果舞台与 Workspace 工作台。

### 当前代码事实

基线 `632a8c0` 的现状：

- `ProviderAdapter` 只负责 HTTP 请求构建、缓存用量归一化和超时策略，不是实时会话抽象：`brain/providers.py:155`。
- `GeminiNativeAdapter` 只调用 `generateContent` / `streamGenerateContent`，没有 Gemini Live / Google Live 接入：`brain/providers.py:275`。
- 协议已有 `audio.input_start/chunk/end` 与 `audio.output_start/chunk/end`，但 Host 能力只声明 `audio_output`：`protocol/models.py:75`、`protocol/models.py:453`。
- Brain 当前先缓存整段 PCM，再执行 ASR，随后启动文本 Turn：`brain/hub/core.py:1291`。
- TTS 是文本流期间的分句合成与广播：`brain/hub/turns.py:1249`、`brain/hub/core.py:1472`。
- macOS 当前存在两条输入路径：Apple `SFSpeechRecognizer` 本地识别后提交文本，以及 Senses PCM → Brain ASR：`shell_macos/Sources/QimingxingUI/Features/Interactions/WalkieTalkieVoiceController.swift:222`。
- `BrainClient` 直接持有音频播放器并解释 `audio.output_*`，没有发送 `audio.input_*` 的公共 API：`shell_macos/Sources/QimingxingUI/Core/Transport/BrainClient.swift:774`。
- 模型发现只保留支持 `generateContent` 的 Gemini 模型，Live 模型会被过滤：`brain/model_discovery.py:91`。

因此，Google Live 不能直接扩展 `GeminiNativeAdapter`，也不能在 SwiftUI 或 Hub 中解析 Gemini WebSocket 消息。

## 替代方案

### 方案 A：为 Google Live 新增专用链路

- 在 SwiftUI 中新增 Google Live 页面。
- 在 Hub 中解析 Gemini WebSocket 消息。
- 为 Google Live 单独实现打断、工具调用和播放控制。

不采纳。该方案会让厂商私有事件泄漏到公共层，后续接入 StepFun Realtime、OpenAI Realtime 时必然复制分支。

### 方案 B：扩展现有 `ProviderAdapter`

- 在 `ProviderAdapter` 上增加 `connect`、`send_audio`、`receive_event`。

不采纳。现有 `ProviderAdapter` 的职责是同步 HTTP 请求构建；实时语音需要异步会话、事件流、取消、重连和生命周期管理，强行合并会破坏两类抽象的边界。

### 方案 C：独立 Provider-Agnostic 语音层

- 新增公共 `RealtimeVoiceProvider` 接口。
- 新增 `VoiceSession` 编排层。
- Google Live、StepFun Realtime、OpenAI Realtime 各自实现适配器。
- 现有 ASR/TTS 包装为 `PipelineVoiceAdapter`。

采纳。该方案隔离厂商差异，复用现有工具与观测体系，并允许 UI 只依赖稳定契约。

## 架构

```text
SwiftUI Voice Stage
  ↕ VoiceSessionSnapshot / VoiceCommand
VoiceSessionController（公共媒体与会话控制）
  ↕ 统一 Protocol Events
Brain VoiceSessionService
  ↕ RealtimeVoiceProvider
  ├─ GoogleLiveVoiceAdapter
  ├─ StepFunRealtimeVoiceAdapter
  ├─ OpenAIRealtimeVoiceAdapter
  └─ PipelineVoiceAdapter（ASR → LLM → TTS）

MeetingSession（独立后台会话域）
  ├─ MeetingRecorder → 本地音频与时间戳
  ├─ LocalTranscriptIndex → 转写、说话人、检索
  └─ VoiceSession（可选）→ 实时理解、提醒、翻译
```

`MeetingSession` 不隶属于 QuickEntry Turn，也不复用某个 `turn_id` 作为生命周期标识；它拥有独立的 `meeting_id`、取消范围、事件流、用量预算和持久化状态。

音频输入路径：

```text
麦克风
 → AudioInputRouter
 → canonical PCM
 → Brain VoiceSessionService
 → RealtimeVoiceProvider
 → 厂商 API
```

音频输出路径：

```text
厂商 API
 → RealtimeVoiceProvider
 → 统一 VoiceEvent
 → Brain VoiceSessionService
 → AudioOutputRouter
 → 扬声器
```

### 层职责

| 层 | 职责 | 禁止事项 |
| :--- | :--- | :--- |
| Host Media I/O | 录音、播放、音量、设备选择、打断、播放进度 | 解析厂商事件、持有 API Key |
| Audio Capture Hub | 单次采集、多消费者订阅、输入租约、回声抑制 | 为每个功能重复打开麦克风 |
| VoiceSession | 状态机、session/turn ID、取消、barge-in、重连、usage、事件转发 | 直接执行工具、依赖厂商 SDK |
| MeetingSession | 独立会议生命周期、本地录音、转写索引、实时理解、预算与产物 | 占用 QuickEntry Turn、阻塞其他任务 |
| RealtimeVoiceProvider | `connect/send_audio/receive_events/interrupt/close/capabilities` | 接触 SwiftUI、直接写 UI |
| Provider Adapter | 私有协议、鉴权、codec、事件归一化、会话恢复 | 绕过 ToolBridge 执行工具 |
| ToolBridge | 将语音工具调用映射到现有工具执行与审批链 | 复制一套权限或 Trace |
| Turn/Memory Integration | 公共语音事件接入现有 Turn、持久化、用量和渲染 | 为实时链路复制业务逻辑 |

## 公共契约

### `VoiceCapabilities`

统一能力字段：

- `audio_input`
- `audio_output`
- `full_duplex`
- `interruption`
- `input_transcript`
- `output_transcript`
- `tool_calling`
- `session_resumption`
- `streaming_output`
- `supported_languages`
- `available_voices`
- `input_sample_rate`
- `output_sample_rate`
- `codec`

有效能力由下式决定：

```text
Effective Capabilities = Host Capabilities ∩ Provider Capabilities
```

规则：

- 必需能力缺失时 Fail-Fast，不静默假装支持。
- 可选能力缺失时明确降级，例如退回按键说话、隐藏打断按钮、仅音频播放。
- 能力声明遵循 ADR-0001：已声明能力失败必须显式报错。

### `VoiceProfile`

用户选择公共配置，而不是厂商参数：

- 默认 / 低延迟 / 高质量
- 按键说话 / 免手操作
- 语言
- 是否允许打断
- 是否朗读回答
- 隐私模式

Provider 的 model、voice name、WebSocket 参数留在 Adapter 配置中。

### `VoiceCommand`

UI 只发送公共指令：

```text
start
send_audio
send_text
interrupt
stop
cancel
```

### `VoiceEvent`

所有 Provider 归一化为中性事件：

```text
voice.session.started
voice.session.capabilities
voice.input.transcript.partial
voice.input.transcript.final
voice.output.transcript
voice.output.audio.start
voice.output.audio.chunk
voice.output.audio.end
voice.turn.started
voice.turn.ended
voice.interrupted
voice.tool.call
voice.error
```

现有 `audio.output_*` 作为兼容事件保留，由 Brain 边界统一转换；新客户端只依赖公共语音事件。

### 音频格式

公共媒体层使用 canonical PCM：

- 输入：PCM s16le，单声道，默认 16 kHz。
- 输出：PCM s16le，单声道，默认 24 kHz。
- 厂商 codec、采样率或封装差异由 Adapter 或媒体路由层转换。
- 播放层需要支持完成回调、进度、停止与抖动缓冲，不只接收匿名 PCM 块。

## 公共 UI 与体验增强

### 1. QuickEntry Spotlight 空状态

空状态从“输入框”升级为轻量能力舞台：

- 一句任务导向标题，例如“现在，想完成什么？”
- 一个语音入口和一个文本入口。
- 五张任务卡：语音备忘、会议访谈、文档朗读、选中即用、交给 Worker。
- 最近结果与可继续任务。
- 不展示营销指标，不引入长页滚动。

### 2. 统一语音舞台

只实现一套组件：

- `VoiceStageView`
- `VoiceOrb`
- `VoiceTranscriptView`
- `VoicePlaybackControls`
- `AudioResultCard`
- `VoiceCapabilitySettings`

统一状态：

```text
idle → listening → thinking → speaking → interrupted
```

要求：

- 主舞台不出现厂商 Logo 或厂商名称。
- Provider 只在设置页和执行回执中展示。
- 音色列表来自 `available_voices`。
- 波形反映真实音量，不随机播放。
- 支持 `reduce motion`，不自动播放音频。
- 语音工具调用复用现有审批 Sheet 和权限模式。

### 3. 结果卡与执行回执

结果卡统一为“产物 + 回执”：

- 音频结果卡：波形、时长、转写、摘要、行动项、播放、倍速、保存到 Wiki、存为文档。
- Worker 进度卡：理解 → 规划 → 执行 → 验证 → 交付。
- 文档/表格结果卡：预览、Diff、接受/拒绝、打开工作区。
- 执行回执：模型路由、工具、权限、耗时、估算成本、产物位置。

StepFun 的榜单可信度在启明星中转译为“真实执行事实”，不引入 Elo 或营销分数。

### 4. 场景配方

首批场景：

- 会议纪要
- 采访转写
- 课堂笔记
- 口述待办
- 文档朗读
- 选中内容改写
- 表格整理
- Worker 多步任务

每个配方定义默认输入模态、预期产物、所需权限和完成动作。

## 会议：独立、非阻塞的后台会话

会议不是 QuickEntry 的模态页，也不是一个普通 `Turn`。它是与文本对话、文档编辑、表格操作、Worker 并行的后台会话域。

### 设计原则

- **本地录音优先**：无论 Google Live 是否连接，本地录音与时间戳都持续写入。
- **会议与 Turn 解耦**：会议使用 `meeting_id`，QuickEntry 使用 `turn_id`，取消范围互不影响。
- **单项失败隔离**：实时理解断线只降级实时能力，不停止录音；Worker 失败不停止会议；QuickEntry 报错不影响会议转写。
- **多项工作并行**：会议进行时仍可输入问题、编辑文档、操作表格、运行 Worker、发起其他语音会话。
- **统一音频采集**：麦克风或系统音频只采集一次，由多个消费者订阅，避免重复抢麦和回声。

### 会议状态

```text
idle
 → preparing
 → recording
 → live
 → degraded
 → paused
 → finalizing
 → completed
```

| 状态 | 本地录音 | 实时理解 | 用户可见含义 |
| :--- | :--- | :--- | :--- |
| `idle` | 否 | 否 | 未开始 |
| `preparing` | 准备中 | 未连接 | 检查权限、设备和存储 |
| `recording` | 是 | 关闭 | 仅本地录制与转写 |
| `live` | 是 | 已连接 | 本地录制 + 云端实时理解 |
| `degraded` | 是 | 重连中或不可用 | 录音安全，实时能力暂时降级 |
| `paused` | 暂停 | 暂停 | 用户主动暂停 |
| `finalizing` | 正在收尾 | 已停止 | 写入索引、生成摘要 |
| `completed` | 已保存 | 已停止 | 可检索、可回放 |
| `failed` | 尽量保留已写数据 | 已停止 | 明确错误与恢复入口 |

UI 必须同时展示两条独立状态：

```text
本地录音中 01:24:36
实时理解已降级，录音不受影响
```

不能用一个绿色圆点掩盖实时连接已经失败。

### 全局会议状态与入口

- 菜单栏显示会议状态、计时和本地保存指示。
- QuickEntry 顶部或底部显示非模态会议胶囊，可展开会议面板。
- Workspace 的“今天 / 产物”中显示进行中的会议和最近会议。
- 会议面板可以是侧翼或独立窗口，但不替换当前文档、表格或对话。
- 用户切换到其他功能时，会议继续在后台运行。

### 音频采集与并发

`AudioCaptureHub` 负责统一采集：

```text
麦克风 / 系统音频
 → AudioCaptureHub
   ├─ MeetingRecorder
   ├─ Meeting ASR / Live Provider
   ├─ QuickEntry 语音输入
   └─ 其他显式订阅者
```

规则：

- 每个设备同一时间只打开一个真实音频采集会话。
- QuickEntry 语音输入在同一路音频上标记自己的时间段，不停止会议录音。
- 会议录制使用独立的时间轴，不与 QuickEntry 的 `turn_id` 混用。
- QMX 自己的 TTS 输出不得回灌会议录音；通过输出路由、耳机检测或回声抑制避免自激。
- 高优先级本地录音使用有界队列；UI 卡顿不得阻塞音频写入。

### 事件与数据隔离

会议事件使用独立命名空间：

```text
meeting.started
meeting.recording
meeting.live_state
meeting.transcript.segment
meeting.bookmark
meeting.decision
meeting.action_item
meeting.paused
meeting.ended
meeting.error
```

会议产物包括：

- 本地压缩音频文件。
- 带起止时间戳的转写分段。
- 说话人标签与置信度。
- 决定、待办、风险、书签。
- 本地全文检索索引。
- 实时理解用量与费用记录。

会议工具调用携带 `origin_meeting_id`，但仍进入统一审批、权限和 Trace 链。

### 失败与降级策略

- Google Live 断线：进入 `degraded`，自动分段重连，本地录音继续。
- 本地 ASR 失败：保留音频，后续可重新转写。
- 磁盘写入失败：显式告警并停止录制，不能假装仍在保存。
- 用户停止 QuickEntry：只取消对应 `turn_id`，不影响会议。
- 用户停止会议：只结束 `meeting_id`，不影响 Worker 或其他对话。
- 资源紧张时优先保本地录音，可暂停或降低实时理解频率。

### 费用与预算

会议拥有独立预算和用量视图：

- 显示当前会议音频输入分钟、输出分钟、估算费用。
- 支持单次会议预算上限。
- 到达上限后自动降级为本地录制，不中断会议。
- 实时理解使用的 Token/音频分钟不混入普通对话费用。

## 能力档位与无 Key 策略

启明星不能要求每个用户都拥有 Google Key。语音与会议能力分为三档，Google Live 只属于第三档的一个可选 Provider。

### Tier 0：本地 essentials（零 Key，默认可用）

目标：用户不配置任何云模型，也能完成会议基本闭环。

能力：

- 本地会议录音与时间戳。
- 本地音频播放、拖动、倍速、书签。
- Apple 平台本地 ASR；支持设备端识别时强制本机识别。当前 `SFSpeechRecognizer` 是“优先本地”，不保证所有 Mac 严格离线；严格离线档需要 SpeechAnalyzer 或 WhisperKit 等本地模型。
- 本地转写全文检索、关键词跳转；可复用现有 FTS5 基础设施。
- 手动书签、笔记、决定与待办标记。
- 自动章节、高频词、关键句抽取等规则化“机械纪要”；可复用 `brain/context_compactor.py` 的确定性抽取式 fallback 思路。
- 基于规则的决定/待办候选，必须由用户确认。
- Markdown、SRT、VTT、音频导出。
- 系统 `AVSpeechSynthesizer` 朗读文档或转写。
- 本地语音输入转文字后插入当前输入框。

限制：

- 不保证高质量语义摘要。
- 不保证说话人分离；说话人分离需要可选的本地模型或额外音频通道。
- 不保证语义问答、自动翻译或开放式工具调用。
- 不调用云 API，不产生模型费用，但消耗本地 CPU、电量和存储。

### Tier 1：任意文本模型 + Pipeline Voice

用户配置 DeepSeek、StepFun、OpenAI、Anthropic、OpenAI-compatible 文本模型或本地 OpenAI-compatible endpoint 后启用，不要求 Google，也不一定需要真实云 Key。

能力：

- 高质量会议摘要、决定、行动项、风险与主题。
- 对历史会议做语义问答。
- 跨会议检索与比较。
- 生成周报、邮件、文档、表格更新提案。
- 文本翻译。
- `PipelineVoiceAdapter`：本地 ASR → 文本 LLM → 系统/云 TTS。
- 分块滚动摘要：每隔一段时间分析本地转写，接近“半实时会议助手”。

限制：

- 不是原生全双工语音模型。
- 打断通常表现为停止播放和取消当前 Pipeline Turn。
- 延迟高于 Realtime，情绪与副语言理解较弱。

### Tier 2：Realtime 增强

用户配置任意 `RealtimeVoiceProvider` 后启用，例如 Google Live、StepFun Realtime、OpenAI Realtime。

能力：

- 全双工自然对话。
- 语音打断与 barge-in。
- 低延迟语音到语音。
- 音频情绪与副语言理解。
- 实时翻译。
- 语音角色扮演。
- 对话中直接调用工具完成任务。

限制：

- 取决于具体 Provider 的能力协商。
- 需要对应 Provider 的 Key 或认证。
- 产生实时音频与文本/Thinking 费用。

### 强制规则

- 无 Key 用户可以开始、结束、检索和导出会议，不得被 Provider 设置页阻断。
- 本地录音与索引始终属于 Tier 0，不依赖任何云能力。
- 未配置 Realtime 时，UI 显示“实时理解未启用”，不是错误状态。
- Realtime 断线后优先降级到 Tier 1，再降级到 Tier 0，本地录音不中断。
- 已保存的会议音频与转写是 Provider 无关资产；以后新增模型 Key 可重新处理历史会议。
- 默认不上传音频；Tier 1/2 的云端处理必须由用户显式启用。
- 任何档位都不得静默假装支持的能力；能力降级必须可见。

### 当前代码差距

- 已有 Apple `SFSpeechRecognizer` 优先本地 ASR 基础，但当前实现不保证所有设备严格离线：`shell_macos/Sources/QimingxingUI/Features/Interactions/WalkieTalkieVoiceController.swift:222`。
- 已有 `AVSpeechSynthesizer` 系统朗读基础：`shell_macos/Sources/QimingxingUI/Core/Services/DesktopActions.swift:436`。
- 当前 Hub 流式 TTS 默认依赖云 Provider Key：`config.example.yaml:283`。
- 当前没有独立会议录音、落盘、导出和检索实现；这些必须在 Tier 0 中补齐。

## Google Live Adapter 边界

`GoogleLiveVoiceAdapter` 独占以下内容：

- Google 鉴权与 WebSocket 建连。
- Gemini Live model 与 voice 配置。
- setup、teardown、session resumption。
- Google JSON 消息与事件映射。
- 音频 MIME、codec 与采样率转换。
- VAD、打断、输入/输出转写。
- Function Calling 与公共 `ToolCallRequest` 的转换。
- 厂商错误码到公共错误类型的转换。

明确禁止：

- SwiftUI 引入 Google GenAI SDK。
- `BrainClient` 解析 Gemini Live 私有事件。
- Hub 或 Turn 主链出现 Google 专属分支。
- 为 Google Live 单独实现一套语音舞台、审批或 Trace。
- 在模型发现中直接放宽 `generateContent` 过滤；Chat 与 Live 能力必须分开发现。

## 工具、权限与可观测

- 语音工具调用通过 `ToolBridge` 转为现有 `ToolCallRequest`。
- 复用 `ToolExecutor`、审批、权限模式、Host Capability Broker。
- API Key 只保存在 Brain 配置中，不进入 SwiftUI。
- 隐私模式可禁用云端语音，本地 ASR/TTS 作为明确降级路径。
- Trace 只记录 session、turn、interruption、tool call 和关键状态切换。
- 禁止记录原始音频、逐 Token 事件或未脱敏转写。
- Trace 仍遵守 `docs/agents/trace-observability.md`：SQLite 是完整事实源，主链不同步落盘。

## 分阶段实施

### P0：公共语音契约与 Fake Provider

交付：

- 扩展 `protocol/models.py` 的 Host 能力与公共语音事件。
- 新增 `brain/voice/base.py`。
- 新增 `FakeRealtimeProvider`。
- 定义能力协商、事件契约和状态机测试。
- 新增 `docs/current/protocol-voice.md`，只描述已实现契约。

本阶段不接真实厂商，先证明公共层可测试、可替换。

### P1：公共语音舞台与旧链路迁移

交付：

- 新增 `VoiceSessionController`、`VoiceStageView`、`VoiceOrb`、`VoicePlaybackControls`。
- 抽象 `AudioInputRouter` / `AudioOutputRouter` 与 `AudioCaptureHub`。
- 新增独立 `MeetingSession`、`MeetingRecorder` 和本地转写索引基础。
- 将系统 `AVSpeechSynthesizer` 接入公共播放层，作为零 Key TTS。
- 改造 `BrainClient`、`AudioPlayer`、`WalkieTalkieVoiceController`。
- 将现有 ASR/TTS 包装为 `PipelineVoiceAdapter`。
- Apple Speech 降级为可选的本地识别 Provider。
- 保留旧 `audio.*` 事件兼容层。

### P2：Google Live Adapter

交付：

- 新增 `GoogleLiveVoiceAdapter`。
- 接入 Gemini Live WebSocket。
- 补齐 Live 模型发现与能力标识。
- 新增全局会议状态、会议面板、`recording/live/degraded` 并行状态 UI。
- 使用同一套 UI 验收转写、打断、播放、工具调用和会话恢复。

### P3：其他 Realtime Provider 与场景配方

交付：

- `StepFunRealtimeVoiceAdapter`。
- `OpenAIRealtimeVoiceAdapter`。
- 会议纪要、语音备忘、文档朗读等场景配方。
- Provider 能力矩阵与降级测试。

### P4：可观测与真实验收

交付：

- 语音 Trace 与执行回执。
- Contract Tests、故障注入、重连与打断测试。
- 真实 Live smoke test，单独执行并明确成本。
- UI Catalog 登记与快照验收。

## 文件边界

### 建议新增

| 文件 | 职责 |
| :--- | :--- |
| `brain/voice/base.py` | 公共实时语音事件、能力与 Provider 接口 |
| `brain/voice/session.py` | 会话状态机、打断、取消、重连 |
| `brain/voice/google_live.py` | Gemini Live 私有协议适配 |
| `brain/voice/pipeline.py` | 现有 ASR → LLM → TTS 公共回退实现 |
| `brain/voice/tool_bridge.py` | Live 工具调用与现有 ToolExecutor 的桥接 |
| `brain/meeting/base.py` | 会议状态、事件、产物与预算契约 |
| `brain/meeting/session.py` | 非阻塞会议生命周期与失败隔离 |
| `brain/meeting/recorder.py` | 本地音频录制、时间戳与持久化 |
| `brain/meeting/transcript.py` | 本地转写、说话人分段与全文检索 |
| `brain/meeting/extractive.py` | 零 Key 章节、关键词、关键句与规则化纪要 |
| `shell_macos/Sources/QimingxingUI/Features/Meetings/MeetingSessionStore.swift` | 全局会议状态与并发订阅 |
| `shell_macos/Sources/QimingxingUI/Features/Meetings/MeetingStatusBar.swift` | 菜单栏与 QuickEntry 会议状态入口 |
| `shell_macos/Sources/QimingxingUI/Features/Meetings/MeetingPanelView.swift` | 非模态会议面板与回放检索 |
| `docs/current/protocol-voice.md` | 公共语音协议当前契约，实施后创建 |
| `docs/adr/0004-provider-agnostic-voice.md` | 本决策 |

### 预计修改

| 文件 | 修改边界 |
| :--- | :--- |
| `protocol/models.py` | Host 能力、公共语音事件、codec/sample-rate 能力 |
| `protocol.schema.json` | 协议修改后重新生成 |
| `brain/hub/core.py` | 将录音/ASR/TTS 编排迁移到 VoiceSession |
| `brain/hub/turns.py` | 文本 TTS 与实时语音输出统一为公共出口 |
| `brain/config_models.py` | 独立 realtime voice 配置，不塞进 ASR/TTS 厂商字段 |
| `brain/model_catalog.py` | 增加 audio/realtime modalities |
| `brain/model_discovery.py` | 分开发现 Chat 与 Live 方法 |
| `shell_macos/Sources/QimingxingUI/Core/Transport/BrainClient.swift` | 改为调用公共 VoiceSession/Media I/O |
| `shell_macos/Sources/QimingxingUI/Core/Services/AudioPlayer.swift` | 公共播放器、codec、完成与进度 |
| `shell_macos/Sources/QimingxingUI/Core/Services/DesktopActions.swift` | 复用并扩展系统朗读为公共零 Key TTS |
| `shell_macos/Sources/QimingxingUI/Features/Interactions/WalkieTalkieVoiceController.swift` | Apple Speech 作为可选本地 Provider |
| `shell_macos/Sources/QimingxingUI/Features/QuickEntry/QuickEntryRootView.swift` | 接入非模态会议状态，不占用 Turn |
| `shell_macos/Sources/QimingxingUI/App/MenuBarController.swift` | 菜单栏会议状态与快捷控制 |
| `config.example.yaml` | 公共 realtime voice 配置示例 |
| `ui-catalog/catalog.json` | 语音舞台、播放控件、音频结果卡登记 |

## 验收标准

- 同一段 Fake Provider 事件流在 Google/StepFun 测试配置下渲染出相同 UI。
- 无任何云 Key 时，用户仍可开始/结束会议、本地转写、检索、回放、书签和导出。
- Tier 0 不产生云 API 请求；云端处理必须由用户显式启用。
- 新增文本模型 Key 后，可重新处理已有会议音频与转写，无需重新录音。
- SwiftUI 语音组件不存在厂商名称判断。
- 所有 Adapter 通过同一套事件契约测试。
- Provider 切换不需要修改 `VoiceStageView`。
- 语音工具调用与文本工具调用使用同一审批和权限链。
- 必需能力缺失时 Fail-Fast，可选能力缺失时明确降级。
- 音频播放支持暂停、进度、倍速、停止和完成回调。
- 会议进行时，QuickEntry 文本/语音、文档编辑、表格操作与 Worker 可同时运行。
- 停止或取消 QuickEntry Turn 不停止会议；停止会议不取消其他任务。
- Google Live 断线时本地录音继续，UI 明确进入 `degraded`。
- 同一麦克风不被多个功能重复打开，QuickEntry 语音输入不造成会议录音中断。
- 会议音频写入使用有界队列，UI 卡顿不阻塞本地录制。
- 会议拥有独立预算；到达上限后降级为本地录制，不中断会议。
- Trace 中不出现原始音频内容。
- 真实 Live 测试不进入默认 CI，避免持续产生费用。
- UI Catalog 0 warning，新组件具备 default / active / disabled / error 状态。
- 支持深色模式、VoiceOver 与 `reduce motion`。

## 后果

### 正面

- Google Live 接入变成“新增一个 Adapter”，而不是“新增一套语音产品”。
- 后续 StepFun、OpenAI Realtime 可以复用同一 UI、协议、工具链和 Trace。
- 现有 ASR/TTS 投资得以保留，并成为明确的降级路径。
- 语音能力成为可测试、可观测、可替换的公共平台能力。
- 会议成为独立后台会话，可与 QuickEntry、文档、表格、Worker 并行运行。
- 无 Google Key 用户仍拥有本地会议闭环，Provider 只增强能力，不构成使用门槛。
- 为未来 Windows WebView2 宿主保留同一套公共协议。

### 代价

- 前期需要建立契约、Fake Provider 和状态机测试，不能立即看到真实 Google Live 效果。
- 需要迁移现有音频入口和 TTS 播放路径，存在回归风险。
- 公共协议必须保持中性，Provider 的高级独有能力可能需要通过可选扩展表达。
- 会议要求单次音频采集、多消费者订阅和回声抑制，音频路由复杂度高于普通语音输入。
- 零 Key 档的摘要、说话人分离和语义能力弱于云端模型，UI 必须明确标注，不能伪装成 AI 纪要。
- Live 模型发现、配置和真实 API 验收需要额外维护。

## 非目标

- 不在本 ADR 中实现音乐生成或声音设计模型。
- 不复制 StepFun Audio 的营销长页、Elo 榜单或 Web 视觉皮肤。
- 不保证所有 Provider 提供完全相同的能力。
- 不替换现有文本 LLM 的 `ProviderAdapter` 体系。
- 不在 UI 层绕过权限、静默降级或隐藏模型路由。

## 参考

- [ADR-0001 Host Capability Bridge](0001-host-capability-bridge.md)
- [当前架构](../current/architecture.md)
- [Host Capabilities](../current/protocol-host-capabilities.md)
- [Gemini API 适配](../current/gemini-api-adaptation.md)
- [Trace 可观测指南](../agents/trace-observability.md)
- [UI Catalog AI Index](../../ui-catalog/AI_INDEX.md)
- [StepFun Audio](https://audio.stepfun.com/#top)
