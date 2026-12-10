---
kind: plan
status: current
applies_to: v2.4.0+
baseline: 4d83eb9
last_verified: 2026-12-10
---

# 插件系统实施计划（二次交叉 Review 定稿版）

> **实施完成｜Phase 0–5 已按本计划提交并通过验收；性能数字为受控微基准，Windows 仅验证 Fail-Closed 契约。**
> 适用基线：`v2.4.0+ + feat/plugin-store@4d83eb9`｜最后核对：`2026-12-10`
> 关联规格：[插件系统架构与改造规格清单](plugin-system-spec.md)、[脉络级可观测框架草案](meridian-observability-framework-spec.md)、[ADR-0001 Host Capability](../adr/0001-host-capability-bridge.md)、[ADR-0005 连接器与事件触发器](../adr/0005-connector-catalog-and-event-driven-triggers.md)、[ADR-0006 统一对话内核](../adr/0006-unified-conversation-kernel.md)、[安全模型](../../SECURITY.md)、[编码红线](../../CODING_STANDARDS.md)

## 1. 目标与边界

将 [插件系统架构与改造规格清单](plugin-system-spec.md) 落为可运行、可升级、可回滚、可验收的生产系统，同时保留现有 Python Brain、100% 原生 SwiftUI 壳、统一对话内核与 Worker 7 阶段流水线，不做微内核重写。

本计划在原始 Phase 1–4 前置一个**精简、高内聚的 Phase 0（事务、安全与契约基座）**，用于一次性封堵包切换、审批绑定、密钥存储、沙箱网络提权与执行链旁路中的 P0 隐患，同时**剔除过度工程**以控制交付半径。

明确不做（v1 硬边界）：

- 不重写 `llm`、`sessions`、`compaction`、`worker_runner` 为可卸载微内核插件。
- 不引入 Node.js、`pnpm`、`package.json` 或 YAML 动态代码表达式。
- 不引入浏览器动态 JS Bundle、React 插槽或非原生 SwiftUI 客户端插件 UI。
- **v1 不做跨第三方插件的 SemVer 依赖图求解**（v1 插件自包含，`requires` 仅限声明宿主内置服务/能力名）。
- **v1 不做直接 Git Clone 仓库导入器**（v1 仅支持本地目录与加固 `.zip` 离线包导入，直接消除 Git hooks/LFS/submodule 攻击面）。
- 不在本计划中实施 Meridian 草案的完整 `TaskTrace`、`/ws/monitor` 与 `self_*` 工具；Phase 4 只实现插件所需的最小组件注册、健康探针与降级恢复闭环。
- 不自动 push 代码，不提前 bump 产品版本；每个 Phase 单独提交，最终发布另行决策。

---

## 2. 两轮源码交叉 Review 关键修正总表

### 2.1 P0：安全、性能与缓存边界（开工前硬约束）

1. **Tier-1 域名白名单强制与回环提权封堵（极其关键）**
   - **源码隐患**：`SECURITY.md` 规定启明星回环 HTTP API（`127.0.0.1:18790`）采用无 Token 本地高信任模型；而 macOS Seatbelt `(deny network*)` 会整体阻断网络。若为了连接宿主 HTTP 代理而在 Tier-1 SBPL 中放行 `localhost / 127.0.0.1` TCP 网络，**沙箱内的恶意插件即可直接请求 `http://127.0.0.1:18790/api/...` 接管整个 Brain（沙箱逃逸提权）**。
   - **定稿方案**：**严禁在 Tier-1 Seatbelt 中放行任何 `localhost` / `127.0.0.1` IP 网络**。Tier-1 子进程保持全局 `(deny network*)` 内核断网；受控外联统一走已继承的 **`stdin/stdout` JSON-RPC 管道**调用宿主 `host.http_fetch(url, method, headers, body)`，由宿主 `SafePluginHttpFetcher` 强制校验 `allowed_domains`、HTTPS/端口白名单、每次重定向复验与 DNS 解析后私网/回环/元数据 IP 拦截（防 SSRF 与 DNS Rebinding）。未声明 `allowed_domains` 时禁止调用 `host.http_fetch`。

2. **插件密钥 Fail-Closed、稳定钥匙串账号与 `config_epoch` 非阻塞缓存**
   - **源码隐患**：① `brain/keychain.py:store_provider_key()` 在安全存储不可用或 `PYTEST_CURRENT_TEST` 下会静默回退返回明文；② `MacOSKeychainBackend.get_secret()` 是同步阻塞调用 `subprocess.run(["/usr/bin/security", ...])`（单次 `25~80ms`），若在 `asyncio` 主循环每次工具调用（如并行批次或 25 次 PTC）同步直调，会卡死主事件循环 `1~2s`；③ 若 Keychain 账号绑定 generation，每次插件小版本升级都会丢密钥或堆积历史残余条目。
   - **定稿方案**：
     - 独立实现 Fail-Closed 插件秘密存取（安全存储不可用时直接报错拒绝写入，单测显式注入内存 `FakeKeychainBackend`）；
     - Keychain / DPAPI 账号绑定稳定的 **`plugin_id:field_name`**（服务名 `com.qimingxing.plugin-secret`，不绑 generation），升级/回滚自动复用，仅在显式清除字段或卸载插件时删除；
     - 首次读取通过 `await asyncio.to_thread(...)` 异步载入绑定 `(plugin_id, config_epoch)` 的进程内内存缓存并注册进统一脱敏器；任何配置变更、密钥清除、重载或卸载立即递增 `config_epoch`、擦除内存缓存并重启对应 Tier-1 子进程，兼顾 **0 重启即时轮换** 与 **`O(1)` 零阻塞调用**。

3. **0-Token `/compact` 严守 L1/L2 分层（禁清 L1 快照 + 推进 SQLite 压缩游标）**
   - **源码隐患**：`brain/context_builder.py` 中 `_l1_snapshots` 是长期用户画像 `MemoryFact`（属于静态 `system` 首消息 L0+L1），而会话历史归属 **L2**（`rolling_summary` + `_recent_anchors` + SQLite 消息窗口）。若 `/compact` 调用 `invalidate_l1_snapshot()` 会无故打碎 `system` 首消息 KV-Cache；且若不推进 SQLite 会话的压缩消息水位游标，下一轮又会把旧消息从 SQLite 重新拉回上下文。
   - **定稿方案**：`/compact` 走纯确定性抽取摘要（0 LLM 调用），更新 `sessions.rolling_summary` 与新增的 `sessions.compacted_up_to_msg_id` 游标，仅调用新增的 `context_builder.reset_l2_anchor(session_id)`，**保持 `_l1_snapshots` 原封不动**。

4. **并行只读批次旁路收口为唯一单次调用管线**
   - **源码隐患**：`brain/tools/executor.py:_is_parallel_eligible()` 在 `worker_mandate is None` 时未校验 `ctx.allowed_tools`，且 `_run_parallel_group()` 直接调用 `tool.execute()` 绕过了串行路径门禁与缓存。
   - **定稿方案**：在 Phase 2 挂载 Hook 前，将串行、并行、`subagent_explore`、`batch_map` 与后续 PTC 全部收敛至同一单次调用管线；并行批次先完成全员 preflight，命中审批或 `PreToolAsk` 自动退化为串行屏障。

5. **前台 `ROUTER_TOOL_BUCKETS` 字节冻结与 2 步升级边界对齐**
   - **源码隐患**：`tests/test_surface_guard.py:104` 对 `ROUTER_TOOL_NAMES` 有精确集合相等断言，且前台 `turns.py` 默认 `escalate_after_steps=2`（第 3 步升级后台）。
   - **定稿方案**：`tool_expand` 在 Phase 2 作为一次性固定基线校准（同步更新路由基线单测），此后任何插件安装/启停/重载对 5 个静态桶的导出 Schema **保持字节零变化**；前台**仅允许 `read_only=True` 且 `default_risk="safe"` 的单步轻量插件工具**标记 `expose_in_router=True`（当轮内存展开，不跨轮污染桶），一切写操作或多步编排插件工具强制走 `task_dispatch` → 后台 `plugin:<id>` Pack。

6. **不可变代际目录、原子切换与 staging 一次性挑战绑定**
   - 插件落盘采用 `<plugins_root>/<plugin_id>/generations/<pkg_sha256[:12]>/` 不可变目录 + `current.json` 原子 `os.replace` 切换（保留上一代用于一键回滚，不能照搬先删旧包再写新包的非原子模式）。
   - `prepare` 生成绑定 `pkg_sha256`、`permissions`、`host_version` 与 `expires_at` 的 `staging_id` 及服务端一次性审批 `challenge`（防 UI 审批意图篡改与重放，同时如实遵循 `SECURITY.md` 同用户本地进程信任边界）。
   - `.zip` 导入严格校验总大小、条目数、路径深度/长度、压缩比（防压缩炸弹）、大小写路径碰撞、规范化相对路径以及解压后全树 `os.lstat` 零 symlink / 特殊文件。

7. **`ToolEffect` + `x-qmx-path-role` 参数路径语义 + 内核写路径交集**
   - 插件工具显式声明 `ToolEffect(read_fs, write_fs, network, exec_process, host_capabilities)`，且在 `parameters_schema` 中对路径入参标注 `"x-qmx-path-role": "read" | "write"`，使应用层 `WorkerMandate` 与敏感路径黑名单不依赖硬编码工具名即可精确预检。
   - Tier-1 沙箱在内核层仅对 `mandate.writable_paths ∩ plugin.writable_paths` 授予 `(allow file-write*)`，彻底兜底未标注参数名的越界写入企图。

8. **事件触发任务强制 `strict_packs` + 安全 Hook Fail-Closed + Checkpoint 防重放**
   - 所有 `origin.startswith("event_trigger")` 的任务强制 `strict_packs=True`，空 `allowed_packs` 绝不回退全工具面，且保持零审批缓存。
   - 安全类 Hook（`tools/pre_execute`、`tools/guard`）超时、抛错或返回畸形结构时一律 **Fail-Closed 拒绝执行**；`tools/result` 仅对宿主内部与 Tier-2 受信任进程内插件开放 `< 1ms` 同步只读回调。
   - Checkpoint v2 持久化 `plugin_scope` 指纹、已展开工具、PTC 剩余配额与 **`ObservationStore.next_seq`（防止恢复后从 `obs_001` 覆盖旧证据）**；对已发出但未拿到终态的带副作用工具记录 `in_flight_side_effect` 标记，恢复时对齐 `ADR-0001` **绝不自动重放**，而是回填确定性提示要求模型先只读核实或调用 `ask_user`。

### 2.2 P1：产品、UI、协议与文档治理

9. **确定性卡片动作路由**：扩展 `CardAction` 支持绑定服务端签发能力凭证的确定性插件 action handler（校验 card/thread/plugin/action/expiry 与风险等级），不再全部退化为拼接 LLM Prompt；HTML 沙箱卡片与 `icon.svg`/`DETAIL.md` 强制静态净化与断网 CSP。
10. **核心命令归属与内置打包**：`/compact`、`/plugins` 归属宿主核心命令（不依赖外部插件即可在无 Provider 态运行，且插件命令禁止 shadow 核心命令）；定义内置官方插件只读资源路径与用户态配置覆盖分离。
11. **文档、ADR 状态与 WebKit 验收门禁规范**：
    - Phase 0 新建的 `ADR-0008` 初始状态必须为 **`status: proposed`**，待全量实施并通过真机验收后才翻转为 `accepted`；
    - `docs/README.md` 将未实施的 `draft` 规格/计划单列于「规划与设计草案」小节，不混入已实现的「当前权威文档」主表；
    - `--dump-ui` headless 模式对 `WKWebView` 仅渲染静态占位，因此插件 `qmx.interactive_html` 卡片必须走安装版真机或真实 WebKit 交互验收（如实标注 preview fidelity）。

---

## 3. Phase 0：事务、安全与契约基座（精简聚焦版）

### 3.1 基线记录、分支与 ADR 草案

- 运行并记录当前全量 pytest / Swift XCTest / UI Catalog 基线，区分既有基线状态与新增改动。
- 从 `main` 创建 `feat/plugin-system` 分支。
- 新增 `docs/adr/0008-plugin-host-and-sandboxed-trust-tiers.md`（**`status: proposed`**），记录三级信任分层、不可变代际、Tier-1 断网 + `stdio` RPC 外联代理及 Hook 单调安全决策，同步更新 `docs/adr/README.md`。
- 在 `YYaa18/qimingxing` 建立 1 个父 Issue 与 Phase 0–4 子 Issue。

### 3.2 新增基座模块

```text
brain/plugins/
├── package.py          # 本地目录与加固 .zip 导入、大小/条目/压缩比/碰撞限额、全树 lstat 禁 symlink、SVG/HTML 静态净化
├── generations.py      # generations/<sha256[:12]>/ 不可变目录、current.json 原子切换、保留上一代一键回滚、启动孤儿修复
├── staging.py          # staging 绑定 digest/permissions/host_version/expiry、一次性审批 challenge、TTL 与配额清理
├── secrets.py          # Fail-Closed 钥匙串/DPAPI 读写（plugin_id:field 账号）、config_epoch 内存缓存 + asyncio.to_thread、统一脱敏注册
└── effects.py          # ToolEffect 模型、x-qmx-path-role 参数路径提取与 Worker/Session/Event 权限交集计算
```

### 3.3 协议增量契约

- 在 `protocol/models.py` 向后兼容扩展确定性卡片动作元数据与审批扫描载荷字段，重新导出 `protocol.schema.json` 并通过协议兼容性测试。

### 3.4 Phase 0 验收门禁

- [x] 安装/升级/回滚在故障注入（中途抛错/断电模拟）下原子恢复，不激活半成品代际，上一代可一键回滚。
- [x] `staging_id` 与审批 `challenge` 重放、过期、哈希/权限篡改 commit 均被确定性拒绝。
- [x] `.zip` 路径逃逸（`..`）、symlink、大小写路径碰撞、超压缩比炸弹、恶意 `<script>` SVG 均被拦截。
- [x] 插件秘密在安全存储不可用时 Fail-Closed 拒绝落盘；`config_epoch` 即时失效、异步冷读与统一脱敏注册单测通过；`plugins.patch.yaml` / SQLite / HTTP / WS / 日志 / Trace 的接入级零明文验收已随 Phase 1 `patch_store` 与 REST 完成。
- [x] `ToolEffect` + `x-qmx-path-role` 与 `WorkerMandate` / `EventMandatePolicy` 路径及网络权限交集断言全绿。

---

## 4. Phase 1：Tier-0 宿主、REST API 与 0-Token 命令快车道

### 4.1 宿主与声明式包挂载

新增 `brain/plugins/{manifest,fiber,kernel,patch_store,command_registry}.py` 与 `brain/app/routes/plugins.py`，挂载入 `brain/main.py`、`RouteDeps`、`Hub` 与 `BackgroundTaskRunner`：

- 严格 Pydantic v2 清单解析：拒绝重复 YAML key、自定义动态 tag、远程 `$ref` 与不受控 JSON Schema 关键字；校验 SemVer、`engines.qimingxing`、平台及 `requires` 内置能力名。
- `PluginFiber` LIFO 可逆注销、工具/命令命名空间冲突保护、启动/重载校验 SHA-256 失败立即转 `quarantined` 并撤销已注册项；为 `ConnectorRegistry` 与 `WorkerSpecStore` 补齐可逆注销句柄。
- `LegacyExtSkillPluginAdapter` 无感兼容现有 `ext_*` 技能包；Tier-0 原生挂载 `skills/`、`workers/`、`connectors/`、`cards/` 与模板命令。
- 六类 Loopback REST 接口（`GET /api/plugins`、`POST /prepare`、`POST /commit`、`PATCH /{id}`、`POST /{id}/reload`、`DELETE /{id}`）覆盖 `expected_revision` 乐观锁冲突（409）、密钥清除、升级/回滚与全路径错误脱敏。

### 4.2 0-Token 命令快车道与统一 Turn 收尾

- 在 `brain/hub/turns.py` 解析 `active_session_id` 后、**解析模型 Profile 前**拦截命令（无云端 Provider Key 时 `/compact`、`/plugins` 仍可正常执行）。
- 修复 `_start_turn` 在首个 `await` 前未占位 active turn 的并发竞态；抽出统一 `TurnFinalizer`，保证正常对话与命令快车道在 `output.text` / `output.card` / `output.turn_end`、多端镜像、取消、异常、TraceSpan 与 SQLite 历史落库上严格 **Exactly-once**（命令不写 LLM usage）。
- 内置命令保留命名空间（禁止插件 shadow）；未命中已注册命令的 `/xxx` 输入原样走现有 `extract_slash_skill_ids` 领域技能流程。
- `/compact` 执行纯确定性抽取摘要，原子更新 `sessions.rolling_summary` 与 `sessions.compacted_up_to_msg_id` 水位游标，仅重置 `context_builder.reset_l2_anchor(session_id)`，**不失效 `_l1_snapshots`**。

### 4.3 Phase 1 验收门禁

- [x] `prepare → commit → enable → command → reload → upgrade → rollback → uninstall` 全链路 E2E 通过。
- [x] 热启停/重载/卸载后 `ToolRegistry`、`ConnectorRegistry`、`WorkerSpecStore`、`PluginCommandRegistry` 零残留引用。
- [x] 无任何模型 Provider 配置时 `/compact`、`/plugins` 及 Tier-0 插件命令正常执行，Mock LLM 断言 0 请求，WS 帧携带正确 `thread_id` 且 `turn_end` 严格单次发送。
- [x] `/compact` 后下一轮对话仅加载压缩水位之后的新消息 + 新 `rolling_summary`，且会话 `_l1_snapshots` 命中率保持 100% 不被清空。

---

## 5. Phase 2：统一执行管线、Hook 总线、Scope 与 Tier-1 硬沙箱

### 5.1 唯一单次工具调用管线

在 `brain/tools/executor.py` 抽取唯一单次执行入口，供串行、并行批次、`subagent_explore`、`batch_map` 与后续 PTC 共同调用：

```text
取消检查
→ 工具查找与 JSON/Schema 校验
→ 深冻结参数快照（生成唯一 canonical digest）
→ allowed_tools 独立校验 + ToolEffect / WorkerMandate / x-qmx-path-role 路径交集
→ WorkerProfile 参数收窄
→ tools/pre_execute（无改参返回分支；超时/异常 Fail-Closed 拒绝）
→ 4 档权限门（decide_tool_permission）与用户审批（消费同一参数 digest）
→ tools/guard（单调拒绝折叠；缓存命中同样必过 guard；超时/异常 Fail-Closed 拒绝）
→ 结果缓存读取（含 plugin generation + config_epoch）或实际执行
→ tools/post_execute（强制脱敏；若 Block 则禁止写缓存与成功 Observation）
→ 结果缓存写入
→ TraceSpan / 消息历史 / Spill 预览
→ tools/result（仅宿主内置与 Tier-2 同步 <1ms 只读回调，异常捕获隔离）
```

- 并行只读批次先对全组执行 preflight；任一成员需要用户审批或返回 `PreToolAsk` 时退化为串行屏障。

### 5.2 Hook 总线与双执行链 Scope 对称传递

新增 `brain/plugins/{hook_bus,scope}.py`：

- 实现 7 个标准 Hook、确定性 `(priority, plugin_id)` 排序、超时控制与单插件连续 3 次非安全 Hook 异常自动 `degraded` 降级。
- `ScopedPluginView` 冻结 `(plugin_id, generation_hash, config_epoch)` 快照，在前台 `turns.py`、后台 `worker_runner.py`、`escalate_after_steps=2` 自动升级、`subagent_explore` 与 `batch_map` 之间对称传递。
- 所有 `origin.startswith("event_trigger")` 任务强制 `strict_packs=True`，默认剥离未列入规则 `allowed_plugins` 白名单的代码插件，保持零审批缓存。
- Checkpoint v2 保存 `ScopedPluginView` 指纹、已展开 `deferred` 工具、PTC 配额、`ObservationStore.next_seq` 及 `in_flight_side_effect` 防重放标记。

### 5.3 工具渐进暴露、`ToolResult` 扩展与 Tier-1 硬沙箱

- `ToolResult` 在本阶段尾部追加可选 `structured_value` 与 `card_intent`，保持现有位置参数调用 100% 兼容。
- 一次性完成 `tool_expand` 路由基线校准并更新冻结单测；此后插件安装/启停/重载对 `ROUTER_TOOL_BUCKETS` 的导出 Schema **字节零变化**。前台仅允许 `read_only=True` + `safe` 单步工具声明 `expose_in_router=True`（L3 尾部目录 `<= 240 tokens`，热变更仅追加尾部 `<system-reminder>`）；后台自动映射 `plugin:<id>` Pack（工具数 `>= 6` 自动 `deferred`），`subagent_explore` 仅继承 `safe + read_only` 插件工具。
- 新增 `brain/plugins/sandbox_bridge.py`：
  - 复用 `MacOSSeatbeltSandbox(mode="strict_exec")`、`build_sanitized_env`、进程组清理、凭据黑名单与 `mandate.writable_paths ∩ plugin.writable_paths` 内核写白名单；Windows 或无硬沙箱环境严格 Fail-Closed。
  - 限制子进程 RLIMIT（内存/CPU/文件大小/fd）、有界 JSON-RPC 帧长、并发度、空闲回收与崩溃退避；配置变更（`config_epoch` 递增）或禁用时立即终止旧子进程组。
  - **外联安全**：SBPL 保持 `(deny network*)`，通过 `stdio` JSON-RPC `host.http_fetch` 宿主代发强制执行 `allowed_domains` 与防 SSRF/DNS Rebinding 校验（绝不放行沙箱对 `127.0.0.1` 的直接网络访问）。
  - `compat_hooks_bridge`（`.claude` / `.codex` `hooks.json`）强制运行于同一 `strict_exec` 断网硬沙箱内，单次超时 `3000ms`，严禁裸 `subprocess`。

### 5.4 Phase 2 验收门禁

- [x] 串行、并行批次与子代理 Hook 执行顺序一致；审批摘要与实际执行参数 digest 100% 一致。
- [x] `guard` 单调拒绝不可被覆写，缓存命中路径同样经过 `guard`；安全 Hook 超时/抛错严格拒绝执行。
- [x] 事件触发任务在空 `allowed_packs` 下绝不回退全工具面。
- [x] 插件安装、启停、重载前后，5 个 `ROUTER_TOOL_BUCKETS` 的 canonical Schema 字节零变化。
- [x] macOS 真机 Seatbelt 验证：Tier-1 插件读取 `~/.ssh`、写未授权目录、直接 `socket/urllib` 连公网或连 `127.0.0.1:18790` Brain API 全部被内核阻断；仅声明内的 `allowed_domains` 可经宿主 `host.http_fetch` 访问，且重定向到 `127.0.0.1`/私网 IP 被宿主拦截。
- [x] Windows / 无硬沙箱模拟环境下 Tier-1 与 `hooks.json` 严格 Fail-Closed。
- [x] Checkpoint 崩溃恢复不扩权、不自动重放未确认副作用工具、不覆盖既有 `obs_xxx` 证据文件。

---

## 6. Phase 3：原生 SwiftUI 管理面、分级审批与确定性卡片动作

### 6.1 设置面板与分级安装审批

- 在 `shell_macos/Sources/QimingxingUI/` 新增 `PluginsSettingsPane`、`PluginConfigFormView`、`PluginsModels` 与 `BrainClient+Plugins`，挂载至 `SettingsRootView`「知识与扩展」。
- `PluginConfigFormView` 消费后端受控 JSON Schema 子集（`string` / `integer` / `number` / `boolean` / `enum` / `x-qmx-secret`），密文字段仅展示「已安全存储 / 清除重填」遮罩态；完整覆盖加载、空态、错误、409 版本冲突与 `degraded/quarantined` 状态横幅。
- `ApprovalSheetController` 新增 `pluginInstallScanCard`，消费服务端一次性 `challenge`；Tier 1/2 强制 `0.45s` `HoldToApproveButton` 长按确认（同时保留 Reduce Motion / 键盘 / VoiceOver 无障碍等效确认路径）。

### 6.2 Composer、Worker Studio 与确定性卡片动作

- `QMXChatComposer` / `ComposerPaletteModel` 置顶「⚡ 快捷指令（即时执行）」分组；`WorkersCenterView` 右侧检查器支持选择 `plugin:<id>`。
- `ToolResult.card_intent` 接入 `QMXOutputCardView` 与断网 CSP 沙箱 `QMXInteractiveHTMLView`（`default-src 'none'`、禁顶层导航与外链、静态净化 `icon.svg`/`DETAIL.md`）。
- 落地确定性卡片动作路由：服务端签发绑定 `(card_id, thread_id, plugin_id, action_id, expires_at)` 的能力凭证，在 `Hub._handle_action` 中校验防重放与权限后直接派发至插件确定性 action handler，同时 100% 兼容既有 `dismiss`、`more_hint` 与 Prompt 型卡片动作。

### 6.3 UI Catalog 登记与真机视觉验收

- 在 `ui-catalog/catalog.json` 登记 `swift.plugin-config-form` 与页面契约，补齐深浅色、长文案、错误/隔离态预览 fixture。
- **如实区分预览保真度**：`--dump-ui` headless 仅验证原生 SwiftUI 布局无回归；涉及 `QMXInteractiveHTMLView` 的插件交互卡片必须通过安装版真机真实 WebKit 渲染与交互验收。

### 6.4 Phase 3 验收门禁

- [x] `swift test` 全量、release 构建及 `python3 scripts/ui_catalog.py build && check --strict-pages` 零报错、零新增样式基线违规。
- [x] `--dump-ui --no-panel-lifecycle` 原生页面离屏快照无异常回归。
- [x] 安装版真机验收：Schema 表单保存、Keychain 遮罩与清除、免重启热启停、Tier-1 长按审批、确定性卡片动作（含过期/重放拒绝）及真实 WebKit HTML 卡片交互全部通过。
- [x] 键盘导航、焦点环、Reduce Motion 与 VoiceOver 标签核验通过。

---

## 7. Phase 4：统一大输出 Spill、Python 沙箱 PTC 与最小脉络可观测

### 7.1 前后台统一 Spill 与结构化输出校验

- 前后台统一 `4000-token` 超长输出 Spill，复用并扩展 `ObservationStore`：会话/任务私有 `0700`/`0600` 目录、原子写、持久化递增 `obs_id`，任何文本落盘前强制经统一脱敏器清洗。
- 插件工具返回的 `structured_value` 在进入缓存、卡片渲染或 PTC 返回值前强制通过插件 `output_schema` 校验。

### 7.2 Python 沙箱版 PTC（`qmx_runtime.call_tool`）

在 `brain/tools/python_sandbox.py` 实现单次任务专属本地 IPC 与只读 `qmx_runtime` 客户端：

- 在受限私有临时目录创建单任务专属 Unix Domain Socket（仅在本次 `python_sandbox` 的 Seatbelt SBPL 中精确放行该 `path-literal` unix-socket，保持 TCP/UDP `(deny network*)`；Windows 下在硬沙箱就绪前保持 Fail-Closed）。
- 校验一次性任务能力 Token、单帧大小、并发度与单脚本调用上限（默认 `max_ptc_calls = 25`）。
- 每次 `call_tool` RPC 回到宿主后**必须穿过 Phase 2 的唯一单次工具调用管线**（完整执行 Mandate、参数收窄、`pre_execute`、权限/审批、`guard`、`post_execute` 与 `parent_span_id` 指向本次 `python_sandbox` 的子 `TraceSpan`）。
- 物理禁止递归调用 `python_sandbox`、`shell_exec`、`task_dispatch`、`subagent_explore`、`batch_map`；任务结束、超时或取消时级联终止子调用并清理 socket 文件与进程组。

### 7.3 最小 Meridian 插件健康桥接

在现有 `brain/telemetry/` 上实现轻量插件健康桥接（不扩大到完整 Meridian 大工程）：

- 新增最小 `ComponentRegistry` / `ComponentManifest` / `health_probe()` 协议，每个挂载插件自动注册 `plugin.<id>`。
- 汇总沙箱子进程存活、队列水位与 Hook 熔断状态，联动 `degraded / recovered` 去重软提示并反映在本地健康诊断接口中。

### 7.4 Phase 4 验收门禁

- [x] 20+ 次跨插件工具批量查询在单轮 `python_sandbox` PTC 脚本内完成，主模型上下文 Token 消耗显著低于传统多轮 Tool Call。
- [x] PTC 内触发审批拦截、`guard` 拒绝、递归调 `python_sandbox/shell_exec` 拒绝、超时取消与 socket 清理全部通过，`TaskTraceXRayView` 正确呈现父子 Span 树。
- [x] Trace 热路径微基准：单工具 Span 额外开销 `p95 < 1ms`，长任务总延迟增加 `< 1%`。
- [x] 插件连续超时自动 `degraded` 与重载后 `recovered` 状态流转准确、告警去重不刷屏。

Phase 4 性能证据（`tests/test_plugin_phase4_performance.py`）：24 次结构化调用累计上下文 `87,211 → 6,921 tokens`（减少 `92.06%`）；真实 TraceEmitter 准入 `p95 ≈ 0.015–0.017ms`；以固定 `5ms` 模拟 Provider 延迟、五轮中位任务总量计算，增量约 `0.28%`。该证据不冒充外部真实 LLM E2E。

### Phase 5：DSH 兼容插件商店与在线分发

- [x] 独立 Public `qmx-plugin-store` 仓库提供目录 Schema、确定性 ZIP 构建、CI 与首个 DSH 兼容包。
- [x] 启明星后端安全拉取官方目录、流式下载 Release Asset、校验 ZIP/tree digest，并复用现有 prepare/commit 审批链路。
- [x] 原生设置页提供「已安装 / 在线商店」视图，支持安装、更新、离线缓存与错误状态。
- [x] 从公开商店完成真实在线安装、Worker 任务、更新与回滚验收；主应用每日契约工作流通过。

---

## 8. 建议提交边界与收口准则

| 提交序列 | 范围 |
| :--- | :--- |
| `docs` | [plugin-system-spec.md](plugin-system-spec.md)、本实施计划、`ADR-0008 (status: proposed)`、`docs/README.md` 与 `docs/adr/README.md` 索引 |
| `phase-0` | `package.py`、`generations.py`、`staging.py`、`secrets.py`、`effects.py` 及协议增量 Schema |
| `phase-1` | Tier-0 `PluginKernel/Fiber`、Loopback REST、0-Token 命令快车道、`TurnFinalizer` 与 `/compact` L2 游标 |
| `phase-2` | `ToolExecutor` 唯一单次管线、`PluginHookBus`、`ScopedPluginView`、Tier-1 Seatbelt 沙箱 + `stdio` `http_fetch` 及 Checkpoint v2 |
| `phase-3` | 原生 SwiftUI `PluginsSettingsPane`、Schema 表单、长按审批卡、确定性卡片动作与 `UI Catalog` |
| `phase-4` | 前后台统一 Spill、`PythonSandboxTool` PTC 本地 IPC、最小插件健康探针与性能基准证据 |
| `docs-acceptance` | 勾选已实测通过的规格 Checklist、更新 `architecture.md` / `SECURITY.md`、将实测通过后的 `ADR-0008` 翻转为 `accepted` |

每个 Phase 提交前必须通过：新增专项单测 + 既有全量回归 + `python3 scripts/check_docs_links.py` + `git diff --check`。受环境限制（如无真实 Windows 硬沙箱环境时仅验证 Windows Fail-Closed 契约）的条目必须如实标注，绝不虚报或提前勾选。
