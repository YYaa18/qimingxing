# 启明星 (Qimingxing) 后端 Agent 架构优化计划（P0–P2）

> **文档状态**：已完成（2026-12-06，P0–P2 全部 6 项已落地并通过回归）
> **适用范围**：`brain/` 后端 Agent 编排、工具沙箱、上下文与缓存引擎、多模型适配、持久化续跑与自进化评测闭环。
> **跨平台约束**：当前在 **macOS** 优先落地生产级能力，但所有 OS 相关边界（尤其是沙箱、进程树控制、文件系统策略、网络隔离）必须通过 `brain/platform/` 抽象层隔离，确保后续迁移 **Windows** 时只需实现对应 Provider，无需修改上层 `tools/` 与 `worker_runner.py`。

---

## 1. 背景与现状评估

### 已具备的一线能力
- **双轨执行与自动升级**：前台 Router + 后台隔离 Worker（`task_dispatch` / `task_followup` / `task_inspect` / `task_cancel`），支持结构化前台→后台升级门控（`escalate_after_steps`）。
- **细粒度权限与治理**：Capability Packs + `WorkerMandate`（`writable_paths` / `allow_network` / `shell_policy` / `surface_write_policy`）+ `WorkerProfile` 参数收窄 + 审批作用域绑定。
- **并发、止损与自进化**：同轮只读工具并行批处理、两连错熔断、实时 Steer 纠偏、Git Worktree 隔离交付、Verifier 验收 + Critic 返工，以及 **QMX Trace + 踩坑蒸馏 + 人类确认的配置进化闭环**。

### 对照一线主流 Agent 的 6 项核心代差
1. **P0-1 执行沙箱**：`shell_tool.py` / `python_sandbox.py` 仍依赖正则与词法软拦截，缺少 OS 级内核硬隔离。
2. **P0-2 缓存与长上下文**：`_fold_old_tool_outputs` 原地改写历史消息破坏 KV Cache；缺少语义 Compaction；`AnthropicAdapter` 未接工具调用与 `cache_control`。
3. **P1-1 编排解耦与工具发现**：`worker_runner.py`（99KB）/ `executor.py`（64KB）单体膨胀；工具 Schema 每步全量注入。
4. **P1-2 多代理并发扇出**：Worker 内部缺少独立上下文窗口的轻量只读 Subagent 并发探索。
5. **P1-3 断点续跑与模型容灾**：长任务崩溃/重启缺少第 N 步精确 Resume，缺少跨厂商限流 Failover。
6. **P2-1 评测与进化闭环**：线上踩坑 Trace 尚未与 `eval_runner.py` / `proposals.py` 回归门禁自动打通。

---

## 2. 总体推进路线与状态跟踪

| 阶段 | 编号 | 优化主题 | 核心产出 | 状态 |
|---|---|---|---|---|
| **P0** | **P0-1** | 跨平台 OS 级硬沙箱 | `brain/platform/sandbox/` 抽象 + macOS Seatbelt + Windows Provider 契约 + 接入 `shell_tool` / `python_sandbox` | ✅ 已完成（43/43 回归通过） |
| **P0** | **P0-2** | Append-only 缓存与结构化 Compaction | 前缀缓存友好化 + 语义 Compaction + `AnthropicAdapter` 补齐 + `context_budget` 放宽 | ✅ 已完成（43/43 回归通过） |
| **P1** | **P1-1** | 核心编排管道化拆解 + 工具渐进暴露 | 拆解 `worker_runner.py` 为阶段管道 + MCP/低频工具按需展开 | ✅ 已完成（43/43 回归通过） |
| **P1** | **P1-2** | 轻量只读 Subagent 并发扇出 | Worker 内部受控 Subagent（最大深度 1、并发 ≤ 3、共享预算） | ✅ 已完成（18/18 回归通过） |
| **P1** | **P1-3** | Durable Checkpoint 续跑与多模型 Failover | 第 N 步精确 Resume + 指数退避与备选槽位自动切换 | ✅ 已完成（23/23 回归通过） |
| **P2** | **P2-1** | 踩坑 Trace → 自动 Eval 回归门禁 | 真实踩坑一键沉淀回归用例 + 提案应用前自动跑门禁 | ✅ 已完成（16/16 回归通过） |

---

## 3. P0-1：跨平台 OS 级硬沙箱设计（macOS 优先 + Windows 迁移友好）

### 3.1 架构原则（为 Windows 迁移铺路）
1. **策略与执行彻底解耦**：业务层（`WorkerMandate`、`ShellTool`、`PythonSandboxTool`）只构造平台无关的 `SandboxPolicy`，绝不直接拼装 `sandbox-exec` 参数、SBPL 语法或 Windows Win32 句柄。
2. **统一环境变量与敏感路径净化**：跨平台共用的敏感目录屏蔽清单（`.ssh`, `.aws`, `.kube`, `.gnupg`, `.env`, `config.yaml` 等）与环境变量白名单在抽象层统一处理，各 OS Provider 负责在内核/进程边界强制落实。
3. **显式能力声明 + Fail-Closed 门控**：每个 Provider 必须声明 `SandboxCapabilities`；当调用方要求 `strict_enforcement=True`（例如无人值守后台 Worker、`allow_network=False` 或 `shell_policy=safe_only`）且当前平台 Provider 不具备所需硬隔离能力时，**显式拒绝或降级为强制人工审批**，绝不静默裸跑。
4. **可观测性一致**：每次沙箱执行在 `SandboxExecutionResult` 中返回 `backend_name`（如 `macos_seatbelt` / `windows_appcontainer` / `noop`）与 `enforcement_mode`（`os_enforced` / `soft_fallback`），写入 `TraceSpan` 便于透视镜审计。

### 3.2 目录与模块规划
```text
brain/platform/sandbox/
├── __init__.py           # 对外导出 SandboxPolicy / SandboxProvider / resolve_sandbox_provider
├── policy.py             # 平台无关数据模型：SandboxPolicy, SandboxCapabilities, SandboxExecutionResult
├── provider.py           # SandboxProvider 协议 + 公共路径规范化/环境变量净化/进程清理工具
├── macos_seatbelt.py     # macOS 生产实现：SBPL 规则编译器 + /usr/bin/sandbox-exec 执行器
├── windows_provider.py   # Windows 迁移契约与骨架：Job Object + Restricted Token / AppContainer 规范与探测
└── noop.py               # 受控回退实现（仅非 strict 模式或显式测试模式可用）
```

### 3.3 核心接口契约

```python
@dataclass(frozen=True)
class SandboxPolicy:
    cwd: str
    readable_paths: tuple[str, ...] = ()       # 显式允许读取的业务目录（含系统运行时只读根）
    writable_paths: tuple[str, ...] = ()       # 严格允许写入的根目录（映射自 mandate.writable_paths + tmp）
    denied_paths: tuple[str, ...] = ()         # 显式禁止读取的敏感路径（~/.ssh, ~/.aws 等）
    allow_network: bool = False                # False 时内核层阻断出站/入站网络
    allowed_hosts: tuple[str, ...] = ()        # 预留：未来支持按域名/代理放行
    env_allowlist: tuple[str, ...] = (         # 默认剥离 API Key / Token 等敏感环境变量
        "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
        "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
    )
    timeout_sec: int = 30
    max_output_bytes: int = 256 * 1024
    max_memory_mb: int = 1024                  # 供 Windows Job Object / Linux rlimit 使用
    strict_enforcement: bool = True            # True 时不允许静默降级为无沙箱裸跑

@dataclass(frozen=True)
class SandboxCapabilities:
    filesystem_write_isolation: bool
    filesystem_read_deny: bool
    network_isolation: bool
    process_tree_termination: bool
    memory_limit: bool

@dataclass(frozen=True)
class SandboxExecutionResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    backend_name: str
    enforcement_mode: Literal["os_enforced", "soft_fallback"]
    policy_denied_hint: bool = False
```

### 3.4 平台实现路线

#### macOS 实现（本次 P0-1 直接落地）：`MacOSSeatbeltSandbox`
- 基于系统内置 `/usr/bin/sandbox-exec -p <sbpl_profile>`（零第三方依赖）。
- SBPL 编译规则：
  - 默认 `(version 1)` + `(deny default)` 或受控 `(allow process* sysctl-read mach-lookup)` + 系统只读根（`/usr`, `/bin`, `/sbin`, `/System`, `/Library`, `/opt/homebrew`, `/private/etc`）只读放行。
  - 显式 `(deny file-read* ...)` 屏蔽所有敏感目录（`~/.ssh`, `~/.aws`, `~/.kube`, `~/.gnupg`, `~/.config/gh`, 仓库 `.env` / `config.yaml`）。
  - 严格 `(deny file-write*)`，仅对 `policy.writable_paths`（`realpath` 展开后）与独立临时目录放行 `(allow file-write* (subpath ...))`。
  - 当 `policy.allow_network == False` 时，不授予 `(allow network*)`，内核层彻底阻断 curl/python urllib/socket 外联。
  - 进程组管理：`start_new_session=True` + 超时/取消时 `os.killpg(..., SIGKILL)`，防止孤儿进程残留。

#### Windows 迁移实现（本次 P0-1 预留完整骨架与契约）：`WindowsSandboxProvider`
- 后续在 Windows 开发时，**仅需填充 `windows_provider.py`**，推荐两层递进：
  1. **标准本机硬沙箱（Win32 Native，零虚拟化开销）**：
     - **进程树与资源限制**：`CreateJobObject` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + `JobMemoryLimit`（替代 POSIX `killpg`）。
     - **文件系统隔离**：`CreateAppContainerProfile` / `Restricted Token` + 对 `policy.writable_paths` 授予临时 ACL 写权限，屏蔽 `%USERPROFILE%\.ssh` 等敏感目录。
     - **网络隔离**：AppContainer 默认无 `internetClient` capability（天然内核断网）；仅在 `allow_network=True` 时附加 `SECURITY_CAPABILITY_INTERNET_CLIENT`。
  2. **高危代码可选强隔离**：针对需要完整 Linux/Python 生态的重任务，后续可扩展为 WSL2 / Windows Sandbox Provider，复用同一 `SandboxProvider` 接口。

### 3.5 上层工具接入与策略映射
- `brain/tools/shell_tool.py`：
  - 新增从 `ctx.worker_mandate` + `ShellToolConfig` 构造 `SandboxPolicy` 的辅助函数。
  - 替换裸 `asyncio.create_subprocess_shell` 为 `sandbox.execute_shell(command, policy)`。
  - 保留原有 `_SENSITIVE_PATH_RE` 与 `classify_risk` 作为前置快速拦截，形成「应用层快速拒绝 + OS 内核层兜底防逃逸」双保险。
- `brain/tools/python_sandbox.py`：
  - 复用同一 `SandboxProvider.execute_argv([python_bin, script_path], policy)`，确保 Python 子进程同样受 `writable_paths` 和 `allow_network` 内核约束。

### 3.6 P0-1 验收标准
- [x] `brain/platform/sandbox/` 单元测试覆盖 SBPL 生成、路径逃逸、环境变量剥离、Windows 骨架能力探测与 Fail-Closed 行为。
- [x] macOS 实测：在 `allow_network=False` 下 `curl` / `python3 -c "import urllib..."` 被内核阻断；写入 `writable_paths` 之外的文件（如 `/tmp/outside.txt` 或 `~/.ssh`）返回 `Operation not permitted`；写入 `writable_paths` 之内正常成功。
- [x] `shell_tool.py` 与 `python_sandbox.py` 现有单测全量通过，无回归。

---

## 4. P0-2：Append-Only 前缀缓存与结构化 Compaction

### 目标与改动点
1. **保持消息前缀稳定（KV Cache 友好）**：
   - `brain/tools/executor.py`：停止在循环中原地覆写历史 `role: "tool"` 消息；改为记录溢出水位并在阈值触发 Compaction。
   - `brain/providers.py`：
     - 补齐 `AnthropicAdapter` 的 `tools` 转换、流式 tool_use 解析、`max_tokens` 读配置而非写死 2048，并对 System Prompt + 末尾工具定义 + 近期断点注入 `cache_control: {"type": "ephemeral"}`。
     - 评估 `DeepSeekAdapter._with_latest_reminder` 的插入位置，避免频繁变动破坏前序消息缓存。
2. **两段式结构化 Compaction**：
   - 新增 `brain/context_compactor.py`：当 `working_messages` 达到模型有效窗口的 70%（由 `context_budget.py` 结合模型真实窗口动态放宽，不再死卡 25%）时，调用 `@slot:fast_utility` 生成结构化状态摘要（`goal` / `verified_facts` / `modified_files` / `pitfalls_to_avoid` / `next_step`），保留最近 2 轮原始消息开启新窗口，并写入 Trace Span（`component="context_compaction"`）。
3. **可观测性指标**：
   - 在 `TraceSummary` 与执行透视镜中统计并展示 `cache_hit_ratio = cached_tokens / prompt_tokens`，直接量化优化收益。

---

## 5. P1 阶段：编排解耦、并发扇出与持久化续跑

### P1-1：核心编排管道化拆解 + 工具渐进暴露
- 将 `brain/worker_runner.py`（99KB）按职责拆分为：
  - `brain/worker_stages/plan.py`（计划生成与动态更新）
  - `brain/worker_stages/execute.py`（工具循环接入与 Steer 注入）
  - `brain/worker_stages/verify.py`（Deterministic Verifier + Critic 返工）
  - `brain/worker_stages/deliver.py`（Worktree 摘要、Wiki 归档与事件派发）
- 在 `brain/tools/registry.py` 引入 **Progressive Tool Discovery**（核心工具常驻 Schema，MCP 与低频工具仅暴露名称/简介索引，按需由 `tool_expand` 动态展开）。

### P1-2：轻量只读 Subagent 并发扇出
- 在 `brain/tools/orchestration_tools.py` 新增 `subagent_explore` 工具（仅对 Worker 暴露）：
  - 硬约束：`max_depth = 1`（禁止套娃）、`max_concurrency = 3`、强制只读 mandate（`writable_paths = []`）、共享父任务 Token/成本预算。
  - 每个 Subagent 拥有独立上下文窗口与独立 `parent_span_id`，在执行透视镜中呈现为可折叠的子树节点。

### P1-3：Durable Checkpoint 续跑与多模型 Failover
- 将每步 `working_messages`、`plan_state`、`worktree_branch`、`usage_ledger` 原子写入 SQLite Checkpoint 表，支持 App 重启或网络中断后从第 N 步精确 `resume`。
- 在 `brain/llm_router.py` 增加标准指数退避（处理 429 / 502 / 503）与可配置的备选槽位自动 Failover。

---

## 6. P2 阶段：踩坑 Trace → 自动 Eval 回归门禁

- 新增 `brain/telemetry/eval_export.py`：支持将指定踩坑 Trace 一键脱敏导出为 `eval_l2_runner.py` 可回放的测试用例。
- 在 `ProposalService.apply` 前置可选「Dry-Run 回归门禁」：用该 Worker 近 30 天的历史踩坑用例跑一遍候选 `after_yaml`，对比通过率后再提交人工最终确认。
