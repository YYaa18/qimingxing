---
kind: adr
status: accepted
applies_to: v2.4.0+
baseline: 2e7b6d5
last_verified: 2026-12-10
---

# ADR-0008：插件宿主与沙箱化信任分层（Plugin Host & Sandboxed Trust Tiers）

> **已接受｜Phase 0–4 已实现并通过本仓库回归、macOS 真机 Seatbelt 与安装版验收；Windows 仅验证 Fail-Closed 契约。**
> 关联文档：[插件系统规格](../current/plugin-system-spec.md)、[插件系统实施计划](../current/plugin-system-implementation-plan.md)、[安全模型](../../SECURITY.md)、[ADR-0001 Host Capability](0001-host-capability-bridge.md)、[ADR-0005 连接器与事件触发器](0005-connector-catalog-and-event-driven-triggers.md)、[ADR-0006 统一对话内核](0006-unified-conversation-kernel.md)

## 1. 背景与问题（Context）

启明星保留 Python Brain、原生 SwiftUI 壳、统一对话内核与 Worker 流水线，不将其重写为微内核。插件接入需要同时满足四项约束：

1. 第三方代码不能获得 Brain 主进程权限，也不能通过本地高信任回环 API 提权。
2. 安装、升级、回滚与热重载不能激活半成品，也不能残留旧代际的能力引用。
3. 工具执行、审批与缓存不能因并行、子代理、事件触发或 PTC 入口而绕过统一门禁。
4. 卡片动作与安装审批必须可由服务端确定性验证，不能依赖客户端拼接 Prompt 或信任客户端声明。

本 ADR 只记录架构决策、协议增量与验收条件。实施状态以对应代码、测试和真机验收证据为准。

## 2. 决策（Decision）

采用**稳固双轨内核 + 可逆插件宿主 + 三级信任分层**。所有插件能力都经过同一个生命周期与执行边界；信任等级只决定进程和网络隔离方式，不授予绕过审批、Mandate 或 Hook 的权限。

### 2.1 三级信任分层

| 等级 | 清单标识 | 允许载荷 | 执行与隔离边界 |
| :--- | :--- | :--- | :--- |
| **Tier 0** | `declarative` | 技能、Worker 预设、连接器、静态卡片与模板命令 | 零本机代码执行；仅静态元数据与净化后的展示资源 |
| **Tier 1** | `sandboxed` | Tier 0 全部，以及 `runtime/stdio_host.py`、`hooks.json` | 独立 OS 硬沙箱子进程；macOS Seatbelt `strict_exec`，无硬沙箱平台 Fail-Closed |
| **Tier 2** | `in_process_trusted` | Tier 1 全部，以及 `runtime/inproc_entry.py` | Brain 主进程内执行；仅仓库内置官方套件，或显式开发者模式并经签批与哈希锁定 |

Tier 0/1/2 不是权限递增的快捷开关。局部作用域只能收窄全局已激活插件的能力，不能激活全局禁用、未授权或隔离中的插件。

### 2.2 不可变代际与原子切换

1. 插件包落盘到 `<plugins_root>/<plugin_id>/generations/<pkg_sha256[:12]>/`；代际目录写入后不可变。
2. `current.json` 仅通过原子替换切换当前代际，并保留上一代供一键回滚；禁止先删除旧包再写新包。
3. 启动与每次重载前校验整包 SHA-256 清单；哈希失配立即撤销能力并进入 `quarantined`。
4. 安装审批绑定 `pkg_sha256`、权限、宿主版本与过期时间；一次性 `staging_id` / `challenge` 在提交时消费，过期、重放或绑定内容变化均拒绝。
5. 配置或密钥变化递增 `config_epoch`，使旧缓存与旧 Tier-1 子进程立即失效；Keychain 账号绑定稳定的 `plugin_id:field_name`，不随代际变化。

### 2.3 Tier-1 全局断网与宿主受控外联

- Tier-1 子进程的 Seatbelt 策略保持**全局 `(deny network*)`**。严禁为了连接宿主代理而放行 `localhost`、`127.0.0.0/8` 或 `::1`；否则沙箱可直接访问按本地高信任模型运行的 Brain API。
- 受控外联只通过继承的 `stdin/stdout` JSON-RPC 管道调用宿主 `host.http_fetch(url, method, headers, body)`。
- 宿主 `SafePluginHttpFetcher` 强制校验 `allowed_domains`、HTTPS 与端口、每次重定向以及 DNS 解析后的目标 IP；拒绝回环、私网、链路本地和云元数据地址，以防 SSRF 与 DNS Rebinding。
- 未声明 `allowed_domains` 时禁止调用 `host.http_fetch`。Windows 或其他无法提供硬沙箱的环境对 Tier-1 与兼容 Hook 桥接 Fail-Closed。

### 2.4 单调 Hook 与唯一执行管线

1. 串行、并行只读批次、`subagent_explore`、`batch_map` 与 PTC 都收敛到唯一单次工具调用管线。
2. `tools/pre_execute` 接收深冻结参数快照，物理禁止改参；审批摘要与实际执行消费同一 canonical digest。
3. `tools/guard` 采用单调拒绝折叠：只允许弃权或拒绝，不存在可覆盖拒绝的 `Allow` 分支；缓存命中同样必须经过 guard。
4. `tools/pre_execute` 与 `tools/guard` 超时、抛错或返回畸形结构时 Fail-Closed 拒绝执行；`tools/post_execute` 的 Block 禁止写成功结果与缓存。
5. Hook 按确定性 `(priority, plugin_id)` 排序。前台 Turn、后台 Worker、自动升级、子代理与事件任务必须对称传递冻结的 `ScopedPluginView(plugin_id, generation_hash, config_epoch)`。
6. 事件触发任务强制 `strict_packs=True`，空 `allowed_packs` 不得回退全工具面，并保持零审批缓存。

### 2.5 Phase 0 向后兼容协议契约

协议版本保持 `1.0`，只增加可选字段，不改变既有必填字段或默认值。

**确定性卡片动作**

`CardAction` 保留 `kind: prompt | copy | dismiss` 及 `kind="prompt"`、`prompt=""` 默认值，并增加可选能力元数据：

- `handler="plugin_action"` 显式选择确定性插件动作，不把新动作伪装成 Prompt 型动作。
- `card_id`、`thread_id`、`plugin_id`、`action_id`、`expires_at` 必须完整绑定；`expires_at` 为 Unix 毫秒时间戳。
- `args` 必须为 JSON 对象。协议层校验结构与必填绑定，宿主在执行前再按已注册 action 的参数 Schema 校验语义、权限与风险等级。
- 未提供 `handler` 的旧动作保持原行为；携带不完整插件绑定的动作必须拒绝，不得静默退化为 Prompt。
- 服务端负责防重放、过期、卡片归属、线程归属与权限校验。客户端提交的字段不是能力凭证，不能绕过宿主验证。

**插件安装审批扫描**

`tool.approval_request` 增加可选 `plugin_install_scan` 对象，旧审批请求保持缺省 `null`，既有 `details` 不变。扫描对象只携带提交挑战所需的最小绑定：

- `plugin_id`、`staging_id`、`pkg_sha256`、`trust_tier`；
- `permissions`、`host_version`、`challenge`、`expires_at`。

`pkg_sha256` 必须为 64 位小写十六进制，`expires_at` 必须为正。挑战的一次性、TTL、权限交集与提交绑定仍由服务端 staging/审批实现强制执行，协议模型本身不替代这些运行时检查。

## 3. 替代方案（Alternatives Considered）

- **所有插件都在 Brain 主进程运行**：实现简单，但第三方代码可直接接触凭据、SQLite 与高信任回环 API，否决。
- **Tier-1 放行回环网络并使用本地 HTTP 代理**：会导致沙箱可直接访问 Brain API，形成逃逸提权路径，否决；改为 `stdio` RPC 宿主代理。
- **先删除旧代际再写入新代际**：中断时可能同时丢失旧版本与新版本，否决；改为不可变代际与原子指针切换。
- **允许 guard 返回 Allow 覆盖前置拒绝**：无法保证单调安全，且缓存与并行路径容易产生不一致，否决。
- **把确定性卡片动作拼成 LLM Prompt**：引入模型延迟、不确定性与额外成本，且无法可靠绑定卡片和线程，否决。

## 4. 后果（Consequences）

- **正向**：第三方代码默认隔离；回环提权路径被内核策略封堵；升级、审批与执行绑定可确定性验证；旧 Protocol v1.0 客户端可忽略新增字段并继续处理既有卡片动作。
- **代价**：需要维护不可变代际、staging 挑战、沙箱子进程与宿主 HTTP 代理；Tier-1 外联多一次 IPC；无硬沙箱平台无法运行代码插件。
- **兼容边界**：新增字段是协议契约，不表示旧客户端已经支持确定性动作或安装扫描卡。新客户端仍需实现对应 UI 与宿主路由；旧客户端不得自行解释或执行插件能力。

## 5. 状态与验收门槛（Acceptance Gate）

本 ADR 已达到 `status: accepted`。验收证据与边界如下：

- Phase 0–4 对应实现与专项测试完成，安装、升级、回滚、重放/过期挑战与故障注入验收通过。
- macOS 真机验证 Tier-1 无法直接访问公网、`127.0.0.1:18790`、凭据与未授权路径；仅声明域名可经宿主代理访问，重定向与 DNS 解析后的私网目标被拒绝。
- 串行、并行、子代理与 PTC 的审批/执行参数 digest 一致，guard 单调性与安全 Hook Fail-Closed 测试通过。
- 安装版真机完成 Tier-1/2 长按审批、确定性卡片动作过期/重放拒绝及真实 WebKit 交互验收。
- 全量 Python / Swift 回归、Schema 漂移检查、文档链接检查与 `git diff --check` 通过。

Windows 当前只验收“无硬沙箱时拒绝执行”的契约，不代表已有 Windows 硬沙箱实现。Phase 4 性能门禁使用受控微基准，不代表外部真实 LLM E2E。
