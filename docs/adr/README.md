# Architecture Decision Records

> ADR 记录长期决策、替代方案与后果，不承载逐阶段实施日志。已被取代的 ADR 保留并链接新决策。

| ADR | 决策 | 状态 |
| :--- | :--- | :--- |
| [0001 Host Capability Bridge](0001-host-capability-bridge.md) | Protocol v1.0 上的原生宿主能力桥接 | accepted |
| [0002 Live Document Workbench](0002-live-doc-workbench-and-surface-protocol.md) | Live Document 与 `surface.*` 协同协议 | accepted |
| [0003 Smart Table Workbench](0003-live-sheet-workbench-and-quickentry-context.md) | Smart Table、持久化配方与 QuickEntry 跨工作区上下文 | accepted |
| [0004 Provider-Agnostic Voice](0004-provider-agnostic-voice.md) | 公共语音会话分层、Google Live 适配边界与语音体验增强 | accepted |
| [0005 Connector Catalog & Event Triggers](0005-connector-catalog-and-event-driven-triggers.md) | 声明式连接器目录、事件驱动引擎与不可信来源降权审批契约 | proposed |
| [0006 Unified Conversation Kernel](0006-unified-conversation-kernel.md) | 统一对话内核（`thread_id == session_id`）、双表面投影与 `/api/threads` 契约 | accepted |
| [0007 Computer-Use & VM Sandbox](0007-computer-use-and-vm-sandbox.md) | 接入 Cua 执行层（MCP / Driver）与可选 Lume VM 沙箱，控制面与安全门禁留在 `brain/` | proposed |
| [0008 Plugin Host & Sandboxed Trust Tiers](0008-plugin-host-and-sandboxed-trust-tiers.md) | 可逆插件宿主、三级信任分层、不可变代际与单调安全执行契约 | accepted |
| [0009 DSH-Compatible Plugin Store](0009-dsh-compatible-plugin-store.md) | 独立 Public 商店仓库、官方目录、安全下载与复用本地审批 | accepted |
| [0010 Runtime Asset Provisioning](0010-runtime-asset-distribution.md) | 可执行运行时由本地安装脚本供给：固定版本、SHA-256、本机重签名与固定路径 | proposed |

当前接口契约见 [docs/current/protocol-*.md](../current)。
