---
kind: spec
status: current
applies_to: v2.4.0+
baseline: 4d83eb9
last_verified: 2026-12-10
---

# 启明星插件系统架构与改造规格清单（DSH 机制引入方案）

> **当前参考｜Phase 0–4 已实现并通过本仓库回归与 macOS 真机沙箱验收；Windows 仅验证 Fail-Closed 契约。**
> 适用基线：`v2.4.0+ + feat/plugin-store@4d83eb9`｜最后核对：`2026-12-10`
> 关联规范：[当前架构](architecture.md)、[安全模型](../../SECURITY.md)、[编码红线](../../CODING_STANDARDS.md)、[ADR-0001 Host Capability](../adr/0001-host-capability-bridge.md)、[ADR-0002 Surface 协议](../adr/0002-live-doc-workbench-and-surface-protocol.md)、[ADR-0005 连接器与事件触发器](../adr/0005-connector-catalog-and-event-driven-triggers.md)、[ADR-0006 统一对话内核](../adr/0006-unified-conversation-kernel.md)、[脉络级可观测框架草案](meridian-observability-framework-spec.md)、[实施计划（二次交叉 Review 定稿版）](plugin-system-implementation-plan.md)、[UI Catalog 规范](../agents/ui-catalog.md)

---

## 1. 结论与适用边界

### 1.1 核心架构结论

本方案吸收 **DSH（`deepseek-ai/deepseek-harness`）** 基于 Cordis 微内核的六项核心设计（`Fiber` 可逆生命周期、单调守卫与禁改入参 Hook 协议、`ScopedLayers` 作用域分层、无代码静态元数据与配置自动投影、尾部增量 KV-Cache 守护、PTC 程序化工具调用），并结合启明星 **Python `brain` + 100% 原生 SwiftUI `shell_macos` + 跨平台 OS 硬沙箱** 的实际底座进行本土化重构：

1. **采用「稳固双轨内核（Solid Kernel）+ 类 Cordis 可逆插件宿主（`PluginFiber`）+ 三级 OS 沙箱信任分层（Tier 0/1/2）」**，不将核心对话、记忆与 Worker 7 阶段流水线微内核化重写。
2. **四轨合一收敛**：将现有的外部技能包（`ext_*`）、连接器与触发器清单（`ADR-0005`）、裸 MCP 服务、以及新增的工具 / Hook / 0-Token `/command` / `WorkerSpec` 预设统一收口为单一声明式插件单元（`qmx-plugin.yaml`）。
3. **安全等级超越 DSH 原版**：拒绝 DSH「所有宿主插件在主进程全权限裸跑」的做法，第三方代码插件默认关入 **Tier-1 OS 硬沙箱子进程**（macOS Seatbelt `strict_exec` 全局禁网 + `stdio` RPC 宿主受控外联代理 / Windows Fail-Closed），彻底隔绝 `127.0.0.1` 回环 API 提权风险。
4. **100% 守护 KV Prefix Cache**：一次性校准 `tool_expand` 基线后，前台 `ROUTER_TOOL_NAMES` 5 个静态工具桶保持字节级冻结；插件工具仅通过 L3 动态尾部 diff 索引（限单步只读）或后台 `plugin:<id>` Pack 渐进暴露。

### 1.2 改造核心价值

- **对用户（开箱与体感）**：安装 1 个插件包即可同时就位「工具 + 技能 + `@专职代理` + `/快捷指令` + 触发器模板 + 原生设置表单」，支持不可变代际一键回滚与逆序干净卸载；启停插件与轮换 Keychain 密钥全程**免重启热生效**；确定性 `/快捷指令` 无云端 Provider 也能 0-Token 毫秒级直出；本地 Claude Code / Codex 的 `Skills + hooks.json` 可在硬沙箱内安全复用。
- **对 Agent 执行力（速度、成本与质量）**：通过 `PythonSandboxTool` 本地 IPC 程序化工具调用（PTC），将几十轮批量工具往返压缩为沙箱内单轮循环脚本，大幅降低上下文 Token 消耗；通过 `tools/guard` 与 `tools/post_execute` 实现代码级事前防呆与事后自动打回自愈。
- **对工程演进（止胖解耦与资产化）**：终结 `brain/tools/__init__.py`（70+ 工具）的单体膨胀，新增垂直能力从「改 6 个核心文件 + 手写 Swift 设置页」降为「新建 1 个插件目录」；个人通过 Trace 蒸馏出的避坑经验与 `WorkerSpec` 可一键打包跨设备迁移或分享。

### 1.3 现状与取舍总表（`[当前已实现]` / `[目标新增/改造]` / `[明确不做]`）

| 能力域 | 状态标记 | 详细边界说明 |
| :--- | :--- | :--- |
| 双轨执行、4 层 `ContextBuilder`、`ADR-0006` 统一线程、Worker 7 阶段与 Worktree | `[当前已实现]` | 作为稳固内核保留，插件只挂载扩展点，不替换核心调度循环 |
| `ToolRegistry` 字典序 Schema、`deferred` + `tool_expand`（零步数成本）、5 个静态 Router 桶 | `[当前已实现]` | 位于 `brain/tools/registry.py` 与 `brain/worker.py`，直接作为插件工具渐进暴露底座 |
| 跨平台沙箱（`MacOSSeatbeltSandbox` / `WindowsSandboxProvider`）与 `keychain.py` | `[当前已实现]` | 位于 `brain/platform/sandbox/` 与 `brain/keychain.py`，插件秘密新增独立 Fail-Closed 封装 |
| `ExternalSkillStore` (`ext_*`)、`ClientSkillCatalog` (`compat:*`)、`ADR-0005` 连接器与触发器 | `[当前已实现]` | 保持 100% 向下兼容；`ext_*` 自动视为 Tier-0 插件，插件 `connectors/` 委托现有引擎执行 |
| `qmx-plugin.yaml`、不可变代际回滚、`PluginFiber` 热插拔、`ScopedPluginView` 作用域 | `[目标新增/改造]` | 新增 `brain/plugins/` 子包，支持原子升级/回滚、免重启热重载与故障隔离 |
| 唯一单次工具执行管线 + `PluginHookBus`（禁改入参 + 单调 `guard` + 后置纠偏）+ 沙箱 `hooks.json` 桥 | `[目标新增/改造]` | 收口串行/并行/子代理/PTC 旁路，同步接入前台 `turns.py` 与后台 `worker_runner.py` |
| 0-Token `/command` 快车道、双轨 `ToolResult`、确定性卡片动作、Python 沙箱 PTC | `[目标新增/改造]` | 无 Provider 可运行核心命令；卡片支持确定性动作凭证；沙箱脚本批量调工具不占主上下文 |
| 原生 SwiftUI `PluginsSettingsPane`、JSON Schema 自动配置表单、分级长按安装审批卡 | `[目标新增/改造]` | 遵循 `ui-catalog/catalog.json` 契约，消费服务端一次性审批 `challenge` |
| 将 `llm` / `sessions` / `compaction` / `worker_runner` 重写为可卸载微内核插件 | `[明确不做]` | 避免破坏 `WorkerMandate` 只降不升、Durable Checkpoint Step-N 恢复与 Trace 因果确定性 |
| 引入 Node.js / `pnpm`、`package.json`、YAML `!!js` 动态表达式、跨插件依赖网或 Git Clone 导入 | `[明确不做]` | v1 插件保持自包含，仅支持本地目录与加固 `.zip` 离线包导入，保持轻量包体与最小攻击面 |
| 引入 `dsh.client` 浏览器动态 JS Bundle 或 React `ctx.slots` 全局前端插槽 | `[明确不做]` | 守护 100% 原生 SwiftUI 壳体验；插件 UI 仅走 Schema 表单与 `output.card` / 离线断网沙箱卡片 |
| 在插件启停时动态变动 `ROUTER_TOOL_BUCKETS` 或中途改写首条 System Prompt | `[明确不做]` | 严禁打碎 L0/L1 Token-0 KV Prefix Cache（防 `CACHE_MISS_SPIKE`） |

---

## 2. 统一插件包规范与三级信任模型

### 2.1 插件包标准目录结构与不可变代际存储

v1 支持**本地目录**与**加固 `.zip` 离线归档**导入（强制限制包大小、条目数、路径深度/长度、压缩比防炸弹、大小写碰撞与解压后全树 `os.lstat` 零 symlink/特殊文件）。安装与升级落盘至 `<plugins_root>/<plugin_id>/generations/<pkg_sha256[:12]>/` 不可变目录，通过原子替换 `current.json` 切换代际并保留上一代供一键回滚。**在不导入/不执行任何代码的前提下**，宿主即可读取静态元数据：

```text
<plugin_id>/
├── qmx-plugin.yaml       # [必填] 唯一权威声明清单（Pydantic v2 严格校验，严禁重复 key 与动态 tag）
├── icon.svg              # [可选] <= 128 KiB 纯静态净化图标（拒绝外链、事件属性与 <script> 标签）
├── locale/               # [可选] 静态展示元数据（0 代码执行读取）
│   ├── zh.json           # { "title": "...", "summary": "...", "detail": "docs/DETAIL.md" }
│   └── en.json
├── docs/
│   └── DETAIL.md         # [可选] 插件功能与权限说明文档（静态净化 Markdown 渲染）
├── skills/               # [可选] <skill_slug>/SKILL.md + references/（兼容 ExternalSkillStore）
├── workers/              # [可选] 6 要素 WorkerSpec YAML 预设（如 <worker_slug>.yaml）
├── connectors/           # [可选] ADR-0005 ConnectorManifest 与 TriggerRecipe YAML/JSON
├── cards/                # [可选] 离线断网 CSP 沙箱 HTML 卡片模板（qmx.interactive_html）
└── runtime/              # [可选] 代码运行时目录（仅 Tier 1 / Tier 2 存在）
    ├── stdio_host.py     # Tier 1: 在 OS 硬沙箱子进程内运行的 JSON-RPC 工具/命令/Hook/卡片动作处理器
    ├── hooks.json        # [可选] 兼容 Claude Code / Codex 的命令级 Hook 声明（强制走 Tier 1 沙箱）
    └── inproc_entry.py   # Tier 2: 仅限官方内置或开发者签批插件的进程内 apply(ctx, config) 入口
```

### 2.2 `qmx-plugin.yaml` 清单 Schema 契约

```yaml
manifest_version: 1
id: "jira_assistant"                    # ^[a-z0-9][a-z0-9_-]{1,62}$，全局唯一命名空间前缀
version: "1.2.0"                        # SemVer
trust_tier: "sandboxed"                 # "declarative" | "sandboxed" | "in_process_trusted"
platforms: ["darwin", "win32"]          # 缺省表示全平台通用
engines:
  qimingxing: ">=2.4.0 <3.0.0"          # 版本兼容门禁，不满足时拒绝激活并提示
requires: []                            # v1 仅限声明依赖的宿主内置服务名（禁止跨第三方插件依赖网）

permissions:                            # 显式最小权限声明（安装审批卡逐项高亮展示，运行时强制收窄）
  allow_network: true
  allowed_domains: ["api.atlassian.com"]# Tier-1 通过宿主 stdio RPC http_fetch 强制校验，沙箱本身保持内核断网
  readable_paths: ["$WORKSPACE"]        # 仅支持受控宏 $WORKSPACE / $PLUGIN_DIR / $PLUGIN_DATA 或用户授权目录
  writable_paths: ["$PLUGIN_DATA"]      # 默认空；严禁触碰 ~/.ssh, ~/.aws, ~/.kube, config.yaml 等凭据黑名单
  host_capabilities: []                 # 允许申请调用的 Host Capability 点分名（如 ["calendar.list"]）

config_schema:                          # 受控 JSON Schema 子集（禁远程 $ref），自动投影为 SwiftUI 原生设置表单
  type: "object"
  properties:
    base_url:
      type: "string"
      title: "Jira 服务地址"
      default: "https://api.atlassian.com"
    api_token:
      type: "string"
      title: "API Token"
      x-qmx-secret: true                # 密文字段：Fail-Closed 存入 Keychain/DPAPI (plugin_id:api_token)
    max_items:
      type: "integer"
      title: "单次拉取上限"
      default: 20
      minimum: 1
      maximum: 100
  required: ["base_url", "api_token"]

contributes:
  skills: ["skills/jira-triage"]
  workers: ["workers/jira_analyst.yaml"]
  connectors: ["connectors/jira_webhook.yaml"]
  commands:
    - name: "jira-sync"                 # 注册为 /jira-sync 0-Token 快捷指令（禁止 shadow 核心内置命令）
      description: "立即同步名下高优工单摘要卡"
      input_hint: "[项目Key，可选]"
      risk: "safe"
  tools:
    - name: "list_issues"               # 导出工具全名为 jira_assistant__list_issues
      description: "按条件查询工单列表并返回强类型结构化记录"
      default_risk: "safe"              # "safe" | "confirm" | "blocked"
      read_only: true
      concurrency_safe: true
      effects:                          # ToolEffect 显式权限效应声明（不依赖工具名猜测）
        read_fs: false
        write_fs: false
        network: true
        exec_process: false
      expose_in_router: false           # 仅允许 read_only=true 且 safe 的单步工具设为 true；写/多步工具必须 false
      parameters_schema:
        type: "object"
        properties:
          project: { type: "string" }
          export_path:
            type: "string"
            x-qmx-path-role: "write"    # 路径入参必须标注 read/write，供 Mandate 与敏感路径门禁精确预检
      output_schema: { ... }            # 校验 structured_value，供 PTC 与卡片模板消费
      card_template: "cards/issue_table.html"
  hooks:
    - point: "tools/post_execute"
      filter_tools: ["jira_assistant__create_issue"]
      timeout_ms: 1500
```

### 2.3 三级信任分级、网络回环隔离与完整性门禁

| 等级 | 标识 | 允许载荷 | 进程、网络与沙箱边界 | 安装与启动校验 |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 0** | `declarative` | `skills/`、`workers/`、`connectors/`（纯 HTTP MCP / Webhook）、`cards/`、纯模板 `/command` | **零本机代码执行** | 复用增强版 `scan_package()` 静态/SVG/HTML 净化扫描 + `@slot:worker_critic` 语义审查；服务端 `challenge` 审批确认 |
| **Tier 1** | `sandboxed` | Tier 0 全部 + `runtime/stdio_host.py` 或 `hooks.json` | `brain/platform/sandbox/` 独立子进程（macOS Seatbelt `strict_exec` / Windows Fail-Closed）；内核写权限取 `mandate.writable_paths ∩ plugin.writable_paths`；**SBPL 全局保持 `(deny network*)`（严禁放行 `127.0.0.1` 回环），外联仅走 `stdio` RPC `host.http_fetch` 宿主白名单代理** | 服务端绑定哈希与权限的一次性 `challenge` + `ApprovalModalView` 长按 `0.45s`（`HoldToApproveButton`）确认；锁定整包每文件 SHA-256 指纹 |
| **Tier 2** | `in_process_trusted` | Tier 1 全部 + `runtime/inproc_entry.py` 进程内 Python `apply(ctx, config)` | 运行在 `brain` 主进程 `PluginFiber` 内 | **默认对外部导入关闭**；仅限仓库内置官方套件，或显式开启「开发者本地插件模式」并经长按签批 + SHA-256 锁定 |

> **关键安全红线（封堵 `127.0.0.1` 回环提权）**：由于启明星回环 HTTP API（`127.0.0.1:18790`）按 `SECURITY.md` 采用无 Token 本地高信任模型，Tier-1 沙箱**绝对不能**在 Seatbelt 中放行 `localhost` / `127.0.0.1` 网络。需要访问 `allowed_domains` 的 Tier-1 插件只能通过 `stdio` JSON-RPC 请求宿主 `SafePluginHttpFetcher` 代发，宿主侧严格校验域名、HTTPS/端口、每次重定向目标及 DNS 解析后 IP（拒绝 `127.0.0.0/8`、`::1`、私网与链路本地地址，阻断 SSRF 与 DNS Rebinding）。

- **篡改自动隔离（Quarantine）**：启动与每次重载前校验整包文件 SHA-256 清单；一旦外部修改导致哈希失配，立即撤销已注册能力并置为 `status="quarantined"`。
- **向下无感兼容**：
  - `~/.qimingxing/external_skills/ext_*` 由 `LegacyExtSkillPluginAdapter` 自动映射为虚拟 Tier-0 插件，与显式安装的同名新插件冲突时按确定性优先级裁决；
  - `ClientSkillCatalog`（`.agents/skills`、`.claude/skills`、`.codex/skills` 等）保持默认只读；仅当用户显式开启对应包的「沙箱 Hook 桥接」并完成 Tier-1 长按签批后，才激活其 `hooks.json`。

---

## 3. Python 版类 Cordis 插件宿主（`brain/plugins/`）

### 3.1 模块职责划分

```text
brain/plugins/
├── __init__.py          # 导出 PluginKernel, PluginContext, ScopedPluginView
├── package.py           # 本地目录与加固 .zip 导入、大小/条目/压缩比/碰撞限额、lstat 禁 symlink、SVG/HTML 静态净化
├── generations.py       # generations/<sha256[:12]>/ 不可变目录、current.json 原子切换、保留上一代回滚、启动孤儿修复
├── staging.py           # staging 绑定 digest/permissions/host_version/expiry、一次性审批 challenge、TTL 与配额清理
├── secrets.py           # Fail-Closed 钥匙串/DPAPI 存取（plugin_id:field 稳定账号）、config_epoch 内存缓存 + asyncio.to_thread、统一脱敏注册
├── effects.py           # ToolEffect 模型、x-qmx-path-role 参数路径提取与 Worker/Session/Event 权限交集
├── manifest.py          # QmxPluginManifest 解析（禁重复 key / 动态 tag / 远程 $ref）、SemVer 与平台校验
├── fiber.py             # PluginFiber：维护 LIFO _disposers 栈、失败回滚与状态机（inactive/active/degraded/quarantined）
├── kernel.py            # PluginKernel：生命周期编排、命名空间冲突保护、reload/upgrade/rollback 与最小健康探针注册
├── scope.py             # ScopedPluginView：冻结 (plugin_id, generation_hash, config_epoch) 及 narrow-only 作用域合成
├── hook_bus.py          # PluginHookBus：7 个标准 Hook、确定性排序、安全 Hook Fail-Closed 与非安全 Hook 熔断降级
├── command_registry.py  # PluginCommandRegistry：核心与插件 0-Token /command 注册、保留名保护与参数解析
├── patch_store.py       # plugins.patch.yaml 乐观锁持久化（expected_revision）与 keychain: 哨兵映射
└── sandbox_bridge.py    # SandboxedPluginBridge：Tier-1 strict_exec 子进程管理、RLIMIT、有界 JSON-RPC 与 host.http_fetch 代理
```

### 3.2 `PluginFiber` 可逆副作用与非阻塞秘密访问契约

```python
DisposeFn = Callable[[], Union[None, Awaitable[None]]]

class PluginContext:
    plugin_id: str
    fiber: PluginFiber
    secrets: PluginSecretAccessor          # Fail-Closed 钥匙串 + (plugin_id, config_epoch) 内存缓存，异步 to_thread 加载

    def register_tool(self, tool: Tool, *, expose_in_router: bool = False) -> DisposeFn: ...
    def register_hook(self, point: HookPoint, handler: HookHandler, *, priority: int = 100) -> DisposeFn: ...
    def register_guard(self, guard_fn: ToolGuardFn) -> DisposeFn: ...
    def register_command(self, cmd: SlashCommandSpec) -> DisposeFn: ...
    def register_skill_dir(self, path: Path) -> DisposeFn: ...
    def register_worker_preset(self, spec: WorkerSpec) -> DisposeFn: ...
    def register_connector(self, manifest: ConnectorManifest) -> DisposeFn: ...
    def register_card_action(self, action_id: str, handler: CardActionHandler) -> DisposeFn: ...
```

- **逆序原子卸载**：调用 `await fiber.dispose()` 按 LIFO 逆序执行全部 `DisposeFn`，若挂载中途任一步失败亦立即逆序回滚已成功注册的部分，保证零半成品残留。
- **非阻塞秘密轮换**：禁止复用 `store_provider_key()` 的明文回退；冷读通过 `await asyncio.to_thread` 访问系统钥匙串/DPAPI 并缓存于当前 `config_epoch`，同时立即登记入全局统一脱敏器（覆盖 HTTP/WS/日志/Trace/stderr/Spill）。更新配置、清除密钥、重载或卸载时递增 `config_epoch` 并擦除旧缓存与旧 Tier-1 子进程，避免每次工具调用同步拉起 `/usr/bin/security` 阻塞事件循环。

### 3.3 三层配置与作用域合成（`ScopedPluginView`）

1. **Layer 1 — 插件默认层**：`qmx-plugin.yaml` 中 `config_schema.properties.*.default`。
2. **Layer 2 — 用户全局 Patch 层**：`<app_data_dir>/plugins/plugins.patch.yaml`（`0600` 原子写 + `expected_revision` 乐观锁，仅存非敏感配置与 `keychain:com.qimingxing.plugin-secret:<plugin_id>:<field>` 哨兵）。
3. **Layer 3 — 局部作用域层（`WorkerSpec` / `Session`）**：
   - `WorkerSpec.tools` 新增可选 `plugins: List[str]` 与 `disable_plugins: List[str]`；
   - **只降不升铁律（Narrow-Only Invariant）**：局部层只能收窄全局已激活插件的工具、路径或域名权限，严禁激活全局禁用/`quarantined`/未授权插件，也严禁突破 `WorkerMandate` 上限。

---

## 4. 唯一工具调用管线、Hook 总线与双执行链契约

### 4.1 唯一单次调用管线（收口并行与子代理旁路）

`brain/tools/executor.py` 将串行、并行只读批次、`subagent_explore`、`batch_map` 与 PTC 调用收敛至同一步进管线：

```text
取消检查 → 工具查找与 JSON/Schema 校验 → 深冻结参数快照（生成唯一 canonical digest）
→ allowed_tools 独立校验 + ToolEffect / WorkerMandate / x-qmx-path-role 路径交集 → WorkerProfile 参数收窄
→ tools/pre_execute（禁改入参；超时/异常 Fail-Closed 拒绝）
→ 4 档权限门与用户审批（消费同一参数 digest；并行批次命中审批或 Ask 时退化为串行屏障）
→ tools/guard（单调拒绝折叠；缓存命中同样必过 guard；超时/异常 Fail-Closed 拒绝）
→ 结果缓存读取（纳入 plugin generation + config_epoch）或实际执行
→ tools/post_execute（强制脱敏；若 Block 则禁写缓存与成功 Observation）
→ 结果缓存写入 → TraceSpan / 消息历史 / Spill 落盘 → tools/result（仅宿主与 Tier-2 同步 <1ms 只读回调）
```

### 4.2 7 个标准 Hook 位点与失败矩阵

| Hook 点位 | 模式 | 失败/超时策略 | 入参（只读快照） | 返回契约与硬性约束 |
| :--- | :--- | :--- | :--- | :--- |
| `turn/pre_step` | `waterfall` | 非安全类：隔离并计数降级 | `(step_ctx, user_text, active_surfaces)` | `PreStepEnter(extra_l3_blocks)` 或 `PreStepReject(notice)`；仅可向 L3 尾部追加有界文本（`<= 400 tokens`），严禁修改 L0/L1 |
| `tools/pre_execute` | `waterfall` | **安全类：Fail-Closed 拒绝** | `(tool_name, frozen_args, risk_level, exec_meta)` | `PreToolAllow` \| `PreToolAsk(reason)` \| `PreToolDeny(reason, pitfall_code)` \| `PreToolCancel`。<br>**铁律 1：物理禁止改写参数** |
| `tools/guard` | `monotonic_fold` | **安全类：Fail-Closed 拒绝** | `(tool_name, frozen_args, exec_meta)` | `None`（弃权）或 `GuardDenial(reason, pitfall_code)`。<br>**铁律 2：无 `Allow` 分支，任何拒绝不可被推翻，缓存命中必过** |
| `tools/post_execute` | `waterfall` | 超时/抛错：保留原结果并计数降级 | `(tool_name, frozen_args, tool_result, exec_meta)` | `PostToolAccept(additional_contexts=[])` 或 `PostToolBlock(feedback, pitfall_code)`；出站文本强制脱敏 |
| `tools/result` | `sync_observer` | 抛错捕获隔离（硬门禁 `< 1ms`） | 深冻结 `(ToolTraceStep, ToolResult)` | 仅限宿主内部与 Tier-2 进程内插件只读订阅；Tier-0 / Tier-1 不开放此点位 |
| `turn/stopping` | `serial` | 非安全类：隔离并计数降级 | `(stop_ctx, final_text_preview)` | 可选返回 `SteerRequest(prompt)`；**单 Turn / 单阶段全局最多触发 `1` 次自动 steer** |
| `llm/request_error` | `waterfall` | 非安全类：回退默认重试/Failover | `(error_info, attempt, slot_name)` | `None` 或 `ErrorRecoveryHint` |

### 4.3 双执行入口同步与 Checkpoint v2 契约

1. **前台 `brain/hub/turns.py`**：按 `active_session_id`（`ADR-0006` `thread_id`）冻结 `ScopedPluginView`（含 `(plugin_id, generation_hash, config_epoch)`）；触发 `escalate_after_steps=2` 自动升级时将冻结 scope 传入后台 Ticket。
2. **后台 `brain/worker_runner.py` + `brain/main.py`**：
   - `PluginKernel` 在 `lifespan` 中于 `MCPClientManager` / `ConnectorRegistry` 之后、`EventTriggerEngine` 之前启动，关闭时逆序先行卸载；
   - **事件触发严格隔离（对齐 `ADR-0005`）**：所有 `origin.startswith("event_trigger")` 任务强制 `strict_packs=True`（空 `allowed_packs` 绝不回退全工具面），默认剥离未列入规则 `allowed_plugins` 白名单的代码插件，且保持零审批缓存。
3. **Checkpoint v2 防扩权与防重放**：持久化 `ScopedPluginView` 指纹、已展开 `deferred` 工具、PTC 剩余配额、`ObservationStore.next_seq`（防止恢复后从 `obs_001` 覆盖旧证据）及 `in_flight_side_effect` 标记；若崩溃前带副作用工具已发出但未确认终态，恢复时对齐 `ADR-0001` **绝不自动重放**，向模型注入确定性提示要求先只读核实或询问用户。
4. **`compat_hooks_bridge`**：解析 `.claude/hooks.json` 与 `.codex/hooks.json`，一律在 `MacOSSeatbeltSandbox(mode="strict_exec", allow_network=False, strict_enforcement=True)` 内执行（超时 `3000ms`），无硬沙箱平台直接 Fail-Closed。

---

## 5. KV Prefix Cache 无损守护、双轨输出与 Python 沙箱 PTC

### 5.1 KV Prefix Cache 四重防退化约束

1. **前台 `ROUTER_TOOL_BUCKETS` 字节级冻结**：`tool_expand` 作为一次性基线校准纳入后，任何插件安装、启停、重载或卸载均不得改变 5 个静态桶的 canonical 导出 Schema。
2. **前台单步只读准入与 L3 尾部通知**：对齐前台 `escalate_after_steps=2` 轻舞台定位，仅允许 `read_only=True` 且 `default_risk="safe"` 的单步工具声明 `expose_in_router: true`（当轮内存展开，L3 尾部目录 `<= 240 tokens`）；多步或写工具一律走 `task_dispatch` → 后台 `plugin:<id>` Pack。会话中途启停插件严禁修改 `messages[0]`（L0/L1），仅在下一轮尾部追加 `<system-reminder>` 变更通知。
3. **后台 `plugin:<id>` Pack 与自动延迟加载**：`build_worker_registry` 原生识别 `plugin:<plugin_id>`；挂载插件工具数 `>= 6` 时自动置为 `deferred=True`，经 `_META_TOOL_NAMES` 零步数成本的 `tool_expand` 展开。
4. **`SubagentExploreTool` 只读守护**：仅继承 `default_risk == "safe"` 且 `read_only == True` 的插件工具。

### 5.2 双轨 `ToolResult` 与前后台统一 Spill

在 `brain/tools/base.py` 尾部追加可选字段（保持现有位置参数兼容）：

```python
@dataclass
class ToolResult:
    ok: bool
    output: str                                      # 供 LLM 对话历史消费的精简渲染文本
    summary: str = ""
    status: str = "ok"
    metadata: Dict[str, Any] = field(default_factory=dict)
    structured_value: Optional[Any] = None           # 经插件 output_schema 校验的无损强类型 JSON
    card_intent: Optional[Dict[str, Any]] = None     # 驱动 output.card 原生或离线沙箱 HTML 卡片
```

- **统一 `4000-token` Spill**：前后台超长输出统一经脱敏后原子写入会话/任务私有 `0700`/`0600` 目录（复用并持久化 `ObservationStore` 递增 `obs_id`），LLM 上下文仅接收头尾预览与读取句柄。

### 5.3 Python 沙箱版 PTC（`qmx_runtime.call_tool`）契约

1. **受限本地 IPC**：前台或后台 Worker 运行 `python_sandbox` 时，在私有临时目录创建单任务专属 Unix Domain Socket（仅在该次 `python_sandbox` 的 SBPL 中放行该 `path-literal` unix-socket，保持 TCP/UDP `(deny network*)`），配发单任务能力 Token、帧大小上限与单脚本 `max_ptc_calls = 25` 配额。
2. **零旁路宿主守门**：每次 `qmx_runtime.call_tool(name, args)` 回到宿主后，**完整穿过 §4.1 唯一单次调用管线**（含 Mandate、参数收窄、`pre_execute`、权限/审批、`guard`、`post_execute` 与 `parent_span_id` 指向本次 `python_sandbox` 的子 `TraceSpan`），直接向沙箱返回校验后的 `structured_value`。
3. **防递归与资源清理**：严禁递归调用 `python_sandbox`、`shell_exec`、`task_dispatch`、`subagent_explore`、`batch_map`；取消或超时级联终止子调用并清理 socket 与进程组。

---

## 6. 0-Token `/command`、REST API、卡片动作与原生 SwiftUI 承载

### 6.1 0-Token `/command` 快车道与统一 `TurnFinalizer`

- **前置派发**：在 `turns.py` 解析 `active_session_id` 后、**解析模型 Profile 前**匹配 `PluginCommandRegistry`（无云端 Provider 时内置核心命令 `/compact`、`/plugins` 仍可执行；插件命令禁止 shadow 核心命令）。
- **无竞态收尾**：修复 `_start_turn` 首个 `await` 前的 active turn 占位竞态，抽取统一 `TurnFinalizer` 确保 `output.text/card/turn_end`、镜像、取消、错误、TraceSpan 与 SQLite 历史 **Exactly-once**（0 LLM usage）。
- **`/compact` L2 精确压缩**：仅执行 0-LLM 确定性抽取摘要，原子更新 `sessions.rolling_summary` 与 `sessions.compacted_up_to_msg_id` 游标，调用 `context_builder.reset_l2_anchor(session_id)`，**绝不清空 `_l1_snapshots`**。

### 6.2 Loopback REST API 契约（`brain/app/routes/plugins.py`）

严格遵守 `SECURITY.md` 回环 `Host`/`Origin`/`application/json` 门禁与全路径错误脱敏：

| 方法与路径 | 职责说明 |
| :--- | :--- |
| `GET /api/plugins` | 返回插件列表（静态本地化信息、当前代际与可回滚上一代、信任等级、健康脉象、原语统计、遮罩态配置与 `config_schema`、`revision`） |
| `POST /api/plugins/prepare` | 预检目录/`.zip`：大小/碰撞/symlink 校验、清单校验、`scan_package()` 扫描，签发绑定哈希与权限的 `staging_id` 与一次性审批 `challenge` |
| `POST /api/plugins/commit` | 校验一次性 `challenge` 与 `staging_id`，写入不可变代际目录、原子切换 `current.json` 并热挂载 `PluginFiber` |
| `PATCH /api/plugins/{plugin_id}` | 校验 `expected_revision` 更新开关或配置（含 `x-qmx-secret` 写入/清除及 `config_epoch` 递增），自动热重载该插件 Fiber |
| `POST /api/plugins/{plugin_id}/reload` | 重新校验 SHA-256 并执行单插件 Fiber LIFO 卸载与重挂载 |
| `POST /api/plugins/{plugin_id}/rollback` | 原子切回保留的上一代不可变目录并热重载 Fiber |
| `DELETE /api/plugins/{plugin_id}` | 原子卸载 Fiber、清除对应 Keychain 秘密并移入回收站/清理目录 |

### 6.3 确定性卡片动作、最小脉络探针与原生 SwiftUI 承载

1. **确定性卡片动作**：服务端为插件卡片签发绑定 `(card_id, thread_id, plugin_id, action_id, expires_at)` 的能力凭证，`Hub._handle_action` 校验防重放与权限后直接调用插件确定性 action handler（同时兼容既有 `dismiss`、`more_hint` 与 Prompt 动作）。
2. **最小 Meridian 健康桥接**：在 `brain/telemetry/` 实现最小 `ComponentRegistry` / `ComponentManifest` / `health_probe()`（不扩散实施完整 Meridian 草案），登记 `plugin.<id>`，连续 3 次非安全 Hook 异常自动 `degraded` 并发送去重软提示。
3. **原生 SwiftUI 与 `UI Catalog`**：
   - `SettingsRootView`「知识与扩展」新增 `PluginsSettingsPane` + `PluginConfigFormView`（登记 `swift.plugin-config-form` 入 `ui-catalog/catalog.json`，密文字段只展示遮罩与清除态）；
   - `ApprovalModalView` 新增 `pluginInstallScanCard`（消费服务端 `challenge`，Tier 1/2 强制 `0.45s` `HoldToApproveButton` 长按并提供键盘/VoiceOver/Reduce Motion 无障碍路径）；
   - `QMXChatComposer` 置顶 `/快捷指令` 分组，`WorkersCenterView` 支持勾选 `plugin:<id>`；
   - **WebKit 验收保真度**：`--dump-ui` headless 仅覆盖原生 SwiftUI 布局；`QMXInteractiveHTMLView` 插件卡片必须通过安装版真机真实 WebKit 交互验收。

### 6.4 DSH 兼容插件商店与在线分发

1. **独立商店仓库**：`YYaa18/qmx-plugin-store` 保存经审核的 DSH 兼容包源码、`catalog.json`、Schema、确定性构建工具与 CI；不引入自建服务端。
2. **固定官方来源**：Brain 只从官方 `raw.githubusercontent.com` 目录地址拉取元数据，并只接受该仓库 GitHub Releases 的插件下载路径；目录中的任意 URL 不能直接成为下载目标。
3. **双重完整性校验**：下载前校验 ZIP 大小与 SHA-256，下载后由 `inspect_package()` 计算 normalized tree digest，并与目录中的 `tree_sha256` 比较。为兼容透明代理 fake-IP DNS，仅官方商店的固定 GitHub 域名允许 `198.18.0.0/15` 地址段，TLS 主机名校验与其他限制不变。
4. **复用本地安装链路**：在线安装只负责下载与 `prepare`，仍必须经过现有一次性 challenge、权限审批、Tier 1/2 长按确认和 `commit`；不支持自动安装或静默更新。
5. **兼容标签**：目录明确标注 DSH 上游包名、版本、固定 commit、许可和兼容等级；商店分发的是 QMX 兼容包，不声称可直接运行 DSH 原版插件。
6. **离线与缓存**：目录缓存写入私有 `0700`/`0600` 路径，带获取时间；网络失败时展示缓存与离线状态，安装仍要求显式操作。

详见 [ADR-0009 DSH 兼容插件商店与在线分发](../adr/0009-dsh-compatible-plugin-store.md)。

---

## 7. 分阶段实施 Checklist（Phase 0 – Phase 4）

> 详细提交边界与风险说明见 [实施计划（二次交叉 Review 定稿版）](plugin-system-implementation-plan.md)。未实测通过前不得勾选。

### Phase 0：事务、安全与契约基座
- [x] 建立 `feat/plugin-system` 分支、记录全量测试基线、新增 `ADR-0008 (status: proposed)` 及父子 Issue。
- [x] 实现 `brain/plugins/{package,generations,staging,secrets,effects}.py` 与协议增量 Schema。
- [x] 通过故障注入升级/回滚、`staging/challenge` 防重放、`.zip` 炸弹/symlink/SVG 净化拦截、Fail-Closed 钥匙串 + `config_epoch` 非阻塞缓存及 `ToolEffect` 路径交集单测。

### Phase 1：Tier-0 宿主、REST 与 0-Token 命令快车道
- [x] 实现 `brain/plugins/{manifest,fiber,kernel,patch_store,command_registry}.py`、`LegacyExtSkillPluginAdapter` 与 `brain/app/routes/plugins.py`。
- [x] 修复 `_start_turn` 占位竞态，落地统一 `TurnFinalizer`、无 Provider 前置 `/command` 快车道及不清空 `_l1_snapshots` 的确定性 `/compact`（含 `sessions.compacted_up_to_msg_id` 游标）。
- [x] 通过 `prepare → commit → command → reload → upgrade → rollback → uninstall` 全链路、LIFO 零残留与 0-LLM 调用验收。

### Phase 2：唯一调用管线、Hook 总线、Scope 与 Tier-1 硬沙箱
- [x] 收口 `ToolExecutor` 唯一单次调用管线（串行/并行/子代理/batch-map 共用），追加 `ToolResult(structured_value, card_intent)` 并完成结果缓存 epoch 版本化。
- [x] 实现 `PluginHookBus`（安全 Hook Fail-Closed）、双执行链 `ScopedPluginView` 对称传递、事件任务强制 `strict_packs=True` 及 Checkpoint v2（含 `ObservationStore.next_seq` 与副作用防重放标记）。
- [x] 实现 `SandboxedPluginBridge`（macOS Seatbelt `strict_exec` 全局 `(deny network*)` + `stdio` RPC `host.http_fetch` 域名/防 SSRF 代理；Windows Fail-Closed）与沙箱化 `compat_hooks_bridge`。
- [x] 通过 `ROUTER_TOOL_BUCKETS` 字节零变化、审批/执行参数 digest 一致性、`guard` 单调性及真机 Seatbelt 文件/回环网络阻断验收。

### Phase 3：原生 SwiftUI 管理面、分级审批与确定性卡片动作
- [x] 实现 `PluginsSettingsPane`、`PluginConfigFormView`、`pluginInstallScanCard` 长按审批、Composer 指令分组、Worker Studio `plugin:<id>` 选择及确定性卡片动作路由。
- [x] 完成 `ui-catalog/catalog.json` 登记并通过 `swift test`、release 构建、`ui_catalog.py check --strict-pages`、离屏快照、无障碍核验与安装版真机（含真实 WebKit 卡片）验收。

### Phase 4：统一 Spill、Python 沙箱 PTC 与最小脉络探针
- [x] 落地前后台统一 `4000-token` 脱敏 Spill、`PythonSandboxTool` 单任务 Unix Socket PTC（`qmx_runtime.call_tool` 走唯一调用管线 + 子 `TraceSpan` + 防递归）及最小 `ComponentRegistry` / `health_probe` 降级恢复闭环。
- [x] 通过 20+ 次 PTC 批处理省流对比、审批/递归拦截、socket 清理及 Trace 热路径性能门禁（单工具 Span `p95 < 1ms`，长任务延迟增量 `< 1%`）。性能证据为受控微基准：24 次调用上下文累计减少 `92.06%`，Trace 准入 `p95 ≈ 0.015–0.017ms`，确定性模拟长任务延迟增量约 `0.28%`；不代表外部真实 LLM E2E。

### Phase 5：DSH 兼容插件商店与在线分发

- [x] 独立 Public `qmx-plugin-store` 仓库、目录 Schema、确定性 ZIP、CI 与 DSH 上游来源/许可记录。
- [x] 官方目录缓存、安全流式下载、ZIP/tree 双 digest 校验、离线回退与现有 prepare/commit 审批复用。
- [x] 原生「已安装 / 在线商店」视图、安装/更新状态、UI Catalog 与 Swift 回归。
- [x] 真实在线安装 `dsh_fs_search`、Worker 搜索任务、`0.1.0 → 0.1.1` 更新与回滚验收；Trace 中两个插件工具 Span 均为 `ok`。
