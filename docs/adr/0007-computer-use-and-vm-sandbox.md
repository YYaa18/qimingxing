---
kind: adr
status: proposed
applies_to: v2.4.0 + main
baseline: 133697e
last_verified: 2026-12-10
---

# ADR-0007: Computer-Use Execution Plane & Optional Lume VM Sandbox

## Status

Proposed (2026-12-10)

## Context

启明星当前已具备四类桌面侧执行能力，但仍存在两处结构性空白：

1. **通用原生桌面 GUI 操作缺失**：现有 `macos_apps` 仅覆盖具备 AppleScript/EventKit 接口的少数原生应用，`browser_tools` 仅覆盖 Playwright 浏览器页面，`screen_tool` 为只读按需看屏；对无 API 的桌面软件（IM、专业设计/剪辑软件、企业客户端、系统设置面板等）尚无结构化 GUI 操控能力。
2. **高危与有副作用任务缺少整机级隔离沙箱**：`brain/platform/sandbox/macos_seatbelt.py` 与 Git Worktree 仅提供进程/文件系统级隔离，无法安全承载会改动全局环境、安装系统级依赖、或执行端到端 GUI 交互测试的后台 Worker 任务。

开源项目 `trycua/cua`（Computer-Use 2.0 基础设施）提供了三类核心能力：基于 Accessibility Tree 优先与视觉回退的 **Cua Driver**（支持后台不抢焦点操作）、标准 **Cua MCP Server**，以及基于 Apple Silicon `Virtualization.framework` 的近原生速度本地虚拟机管理工具 **Lume**。我们需要明确它与启明星架构的集成边界，避免引入双套 Agent 循环、破坏隐私与审批不变量或拖累安装包体。

## Decision

1. **只复用执行层，编排与控制权 100% 保留在启明星 `brain/`**
   - 仅接入 `trycua/cua` 的执行基础设施（Cua MCP Server、Cua Driver 驱动能力、Lume 虚拟机管理）；**不引入** `cua-agent` 独立的推理循环、记忆系统或模型路由。
   - 所有推理规划、工具调用、上下文压缩、权限审批、秘密脱敏与 Trace X-Ray 均继续由启明星 `LLMRouter`、`ToolExecutor`、`WorkerRunner` 与 `TraceEmitter` 统一接管。
2. **沿用渐进式工具发现，不污染常驻 `ROUTER_TOOL_NAMES`**
   - 桌面 GUI 控制作为按需加载的延迟工具包（`computer_use` deferred pack）注册，并在 `WORKER_PACK_TOOLS` 中独立声明 `computer_use` pack，保持前台默认工具前缀稳定与 KV-Cache 命中率。
3. **坚持 `brain/` 单一安全与隐私执法点（继承 ADR-0001 与 ADR-0005）**
   - **宿主机直控（Host GUI Mode）**：所有写/交互类动作（点击、输入、快捷键、窗口操作）风险等级至少为 `confirm`；每次执行前必须在 `brain/` 侧强制校验目标应用与窗口标题，命中敏感应用黑名单（密码管理器、钥匙串、网银、支付、系统安全设置与用户自定义隐私应用）直接硬阻断（`blocked`），不得依赖外部驱动自过滤。
   - **事件触发器硬隔离**：来自 `external_untrusted` / 自主触发规则（ADR-0005）的任务**禁止**操控宿主机桌面 GUI；无人值守 GUI 自动化仅允许在隔离 VM 沙箱（`lume_vm`）内运行。
   - **单次失败不静默降级**：声明使用隔离 VM 执行的 Worker 若 Lume 不可用或启动失败，直接返回结构化错误，禁止静默降级到宿主机桌面执行。
4. **Lume VM 沙箱作为可选外置引擎，严禁内置为必装依赖**
   - Lume 依赖 Apple Silicon（macOS `Virtualization.framework`），单镜像占 20–40GB 磁盘、运行时占 4–8GB 内存。
   - 作为设置页中可选启用的沙箱后端（`seatbelt` 默认，`lume_vm` 按需启用），未安装或非 Apple Silicon 平台优雅降级为不可用状态提示，不影响启明星核心安装与运行。
5. **开源许可边界（仅依赖 MIT 核心层）**
   - 仅集成 `trycua/cua` 仓库中采用 **MIT License** 的核心组件（CLI、Driver/SDK、MCP Server、Lume）；不依赖或打包受 FSL-1.1-MIT 等非标准条款约束的商业模块（如 Cua Spaces）。

## Alternatives Considered

- **直接嵌入 `cua-agent` 作为子 Agent 黑盒**：被否决。会导致双套 LLM 路由/计费账本割裂、无法复用启明星三层记忆与 Live Surface 上下文，且无法在每个单步动作前插入启明星的隐私黑名单与审批门禁。
- **完全自研 macOS 虚拟机与跨 OS 后台 GUI 驱动**：被否决。从零维护 `Virtualization.framework` 镜像生命周期、无人值守初始化与 AX/视觉融合驱动工程成本极高；通过清晰抽象接口（`ComputerUseDriver` 与 `SandboxProvider`）桥接 Lume/Cua，同时保留未来替换底层驱动的自由度。
- **使用 Docker Linux 容器替代 Lume macOS VM**：部分场景可行，但无法运行 macOS 原生应用与验证启明星自身或桌面办公流；Lume 同时支持 Apple Silicon 上的 macOS VM 与 Linux VM，覆盖更完整。

## Consequences

- **正向**：
  - Phase 1 通过现有 MCP 体系可零侵入完成真实场景验证；
  - Phase 2 补齐启明星通用原生桌面 App 操作短板，且不破坏现有冻结工具集、安全红线和 Trace 体系；
  - Phase 3 为高危后台 Worker 提供真正的整机级沙箱隔离与快照回滚能力。
- **代价与约束**：
  - 宿主机直控需引导用户授予 macOS 辅助功能（Accessibility）与屏幕录制权限；
  - 执行核由本地安装脚本按固定版本供给（见 [ADR-0010](0010-runtime-asset-distribution.md)）：不申请 Developer ID、不走商店分发，因此没有应用内一键安装与自动更新，用户需显式运行一次脚本；
  - 需维护截图脱敏、临时截图阅后即焚（复用 `ArtifactStore` 清理机制）与 `Cancel` 热键即时中断契约；
  - Lume VM 模式下需提供清晰的磁盘占用与镜像管理 UI，避免用户本机空间被静默耗尽。

## References

- [多模态桌面协同总需求（语音 × 屏幕演化画布 × Computer-Use）](../current/multimodal-desktop-copilot-spec.md)
- [ADR-0001 Host Capability Bridge](0001-host-capability-bridge.md)
- [ADR-0004 Provider-Agnostic Voice](0004-provider-agnostic-voice.md)
- [ADR-0005 Connector Catalog & Event Triggers](0005-connector-catalog-and-event-driven-triggers.md)
- `brain/platform/sandbox/policy.py`、`brain/tools/registry.py`、`brain/tools/mcp_client.py`
