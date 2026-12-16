# 安全模型与已知边界

> 更新：2026-12-06
> 适用版本：`main`（基线 `f61a51d`，含 v2.1.0 与未发布的 Worker v2 / Trace）
> 对照：[当前架构](docs/current/architecture.md)、[Host Capability ADR](docs/adr/0001-host-capability-bridge.md)、[Surface ADR](docs/adr/0002-live-doc-workbench-and-surface-protocol.md)、[Trace 安全约束](docs/agents/trace-observability.md)

启明星是**单用户、本机运行**的桌面 AI 助手。本文说明它信任什么、防御什么、以及明确不防御什么。

## 1. 信任模型

- Brain 只绑定回环地址（`127.0.0.1` / `::1`）。`QIMINGXING_HOST` 覆盖已移除；非回环配置会被忽略。
- 原生壳、Senses、外部头像客户端都通过回环 HTTP / WebSocket 连接。
- **不引入 per-launch token，也不给本地进程加鉴权**。同用户下的任意进程都可以调用本机 API；这是“高信任本地”的明确取舍。
- 目标不是防御同一用户下的恶意进程，而是挡住网页、DNS rebinding 和误操作。

## 2. 浏览器来源门禁

HTTP 与 WebSocket 统一检查：

- **Host 白名单**：`127.0.0.1:<port>`、`localhost:<port>`、`[::1]:<port>`；测试环境仅允许 `testserver`。
- **Origin 白名单**：空 Origin（原生客户端 / 顶层导航）或精确回环 Origin；拒绝 `Origin: null` 与所有外部网页 Origin。
- **写请求 Content-Type**：只接受 `application/json`；`/api/artifacts` 上传允许 `multipart/form-data`；`text/plain`、`application/x-www-form-urlencoded` 返回 415。
- **不添加 CORS 响应头**；浏览器即使发出请求也读不到结果。
- OAuth 回调是空 Origin 的顶层 GET，由 `state` 校验兜底；不额外豁免其他规则。

回归：`tests/test_security_gate.py`。

## 3. 工具审批

- 审批按 **client 身份**隔离，不跨客户端共享。
- 默认记住粒度是 **`tool + canonical args`**：同一工具、同一参数集合才会自动通过；换参数重新确认。
- shell 保留更窄的**非变更命令前缀** scope；变更类命令（重定向、管道、`rm`、`git push` 等）不缓存。
- MCP 写操作与后台任务默认**不缓存**（`approval_scope_key()` 返回 `None`）。
- 审批 UI 文案为「允许本次相同操作」，不承诺「始终允许此工具」。
- 拒绝或超时的审批不会重试同一操作；Agent 被要求直接汇报。

回归：`tests/test_approval_scope.py`、`tests/test_tools_engine.py`、`tests/test_security_gate.py`。

## 4. Shell 与文件

- **默认拒绝**：只有工作区内的只读 / 白名单前缀命令算 `safe`；其余走审批。
- **凭据硬拒绝**：`.ssh/`、`id_rsa` / `id_ed25519` / `id_ecdsa`、`.aws/`、`.kube/`、`.docker/config.json` 等路径直接拦截，即使命令本身是 `cat`。
- Artifact ID 只接受 `^[A-Za-z0-9_-]{1,64}$`；删除前解析真实路径并确认落在 artifact 根目录内，拒绝 `..` / 越界。
- 输出按上限截断，不把整段进程输出无界读入内存。

回归：`tests/test_security_gate.py`、`tests/test_tools_engine.py`。

## 5. MCP 子进程

- stdio MCP 子进程只继承最小环境变量 allowlist（`PATH`、`HOME`、`SHELL`、`TERM`、`LANG`、`TMPDIR` 等）；父进程 API Key 不透传。
- 服务端专属密钥只能通过每个 server 的 `env:` 显式配置。
- OAuth token 目录位于 `~/Library/Application Support/Qimingxing/mcp_oauth`，不写签名 bundle；旧目录只做一次性迁移。

## 6. 密钥与日志

- 日志 / 错误输出对已配置密钥、`Bearer`、`sk-` 形态做脱敏；常见云凭据格式仍在持续补齐。
- 不引入遥测；不上传使用数据。
- 截屏与桌面上下文只在用户开启对应隐私模式时采集；敏感窗口按隐私规则隐藏。

## 6.1 插件信任与执行边界

- 插件包使用 `qmx-plugin.yaml` 声明权限与贡献；安装、升级与回滚通过不可变代际和原子 `current.json` 切换，加载前校验整包 SHA-256。
- Tier 0 只允许声明式技能、Worker 预设、连接器、静态卡片与模板命令，不执行本机代码。
- Tier 1 代码只运行在 macOS Seatbelt `strict_exec` 子进程，Windows 或无硬沙箱环境 Fail-Closed；子进程全局禁止网络，外联仅由宿主白名单代理执行，绝不直接访问 Brain 回环 API。
- 插件密钥使用 Keychain/DPAPI 安全存储，不明文回退；配置只保存哨兵，运行时按 `config_epoch` 缓存并按次解析。
- `tools/pre_execute` 不能改写参数，`tools/guard` 只能单调拒绝；安全 Hook 超时或异常时拒绝执行，不能降级为放行。
- 确定性卡片动作使用服务端签发的一次性能力凭证，绑定卡片、线程、插件、动作与过期时间，拒绝重放与越权。
- 超长工具输出在落盘前统一脱敏，写入会话/任务私有的 `0700` 目录与 `0600` 文件；模型侧只接收头尾摘要和持久 `obs_id`，Hook 与卡片消费者仍保留完整结果。
- Python 沙箱 PTC 仅使用本次任务专属 Unix Domain Socket，校验同 UID peer 与任务级能力 Token，并限制帧、参数、响应、并发、速率和调用次数；每次调用仍经过唯一工具执行管线，物理拒绝递归沙箱、Shell 与任务派发。
- 在线插件商店只接受官方 GitHub 仓库目录与 Release 路径；下载全程校验 HTTPS、精确域名、公网 IP、重定向、大小、ZIP SHA-256 与 normalized tree digest，不接受目录下发任意 URL。
- 为兼容透明代理的 fake-IP DNS，官方商店客户端仅对固定 GitHub 官方域名额外接受 `198.18.0.0/15` 基准测试地址段；TLS 主机名校验、精确域名、重定向与 digest 校验保持不变，运行时插件外联代理不启用该例外。
- 在线安装不绕过本地审批：只下载并调用 `prepare`，仍必须消费一次性 challenge、展示真实权限并完成 Tier 1/2 长按确认后才能 `commit`；不提供自动安装或静默更新。

## 7. 明确接受的残余风险

- 同用户下的任意本地进程可以调用 Brain API、安装/启动 MCP 命令、读取配置；本轮不防御。
- 本地 HTTP 没有 token；如果以后要防同用户恶意进程，再引入 token 或 Unix socket peer credentials。
- AX 写回依赖目标 App 的可访问性实现；不支持的控件会降级为复制，而不是静默失败。
- 云端推理意味着请求会发往用户配置的模型厂商；启明星不承诺离线可用。

## 8. 报告问题

请在仓库 issue 中描述影响与复现步骤；**不要贴 API Key、token、截图中的隐私内容**。如果仓库启用了 GitHub Security Advisory，优先使用私密报告通道。
