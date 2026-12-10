# 启明星脉络级可观测性与自查框架规范（Meridian Observability & Self-Introspection Spec）

> **文档状态**：设计草案（仅沉淀架构与规范，暂不进入开发）  
> **创建日期**：2026-12-09  
> **关联资产**：
> - 现有遥测底座：`brain/telemetry/`（`models.py` / `emitter.py` / `pipeline.py` / `query.py` / `distiller.py`）
> - 既有追踪规范：`docs/current/trace-observability-evolution-spec.md`、`docs/current/workers-and-trace.md`
> - 前端交互原型：`monitor_prototype.html`（已验证脉络流转与节点切片交互）

---

## 1. 设计目标与核心定位

本规范旨在将「人体脉络式实时监控」从单纯的前端视觉效果，升级为**启明星（Qimingxing）底层可用的任务级可观测性与自查（Self-Introspection）基础设施**。

核心确立四大原则：

1. **自查优先（AI-First Introspection）**：监控数据不仅给人看，更是一套**启明星自己可以调用的底层诊断工具**。当用户追问「刚才为什么这么慢」「为什么没查到我的笔记」「哪个功能套件断连了」，或 Worker 需要复盘失败分支时，启明星能直接查询自身脉象与任务切片并给出准确归因。
2. **任务级监控（Task-Level Tracing）**：以每一次完整「任务（Task）」而非零散日志为顶层聚合单元，完整串联一个问题/指令从入口触发、跨套件并行流转、踩坑回流到最终交付的全链路脉络与各节点处理切片。
3. **强制性框架规范（Mandatory Component Contract）**：将可观测性沉淀为框架级接口契约与自动化门禁——**每个功能套件都必须按规范声明并接入，任何新增组件如果不接入就无法通过启动自检与 CI 契约测试**，从机制上杜绝遗漏。
4. **多端同源（Single Source of Truth）**：脉络可视化前端、启明星内置自查工具、运维 CLI、以及 `telemetry/distiller.py` 的 7 天进化闭环，全部消费同一份组件注册表与任务 Trace 底座，零重复造轮子。

---

## 2. 与现有 `brain/telemetry/` 的关系与现状缺口

启明星当前已在 `brain/telemetry/` 构建了有界异步追踪底座（`TraceSpan`、`PitfallCode`、`TraceEmitter`、`BoundedTracePipeline`、SQLite Span 索引）。本框架在其之上演进，重点补齐以下四个缺口：

| 维度 | 现有状态（v2.2.0） | 目标状态（Meridian 框架） |
| :--- | :--- | :--- |
| **组件标识** | `TraceSpan.component` 为自由字符串，易拼写漂移或漏报 | 强约束注册表 `ComponentRegistry`，所有组件必须注册元数据与标准 `component_id` |
| **实时脉象** | 偏事后 Span 落库查询，缺少各套件实时健康心跳视图 | 每个组件强制提供 `health_probe()`，统一聚合推送实时脉象（在线/繁忙/降级/异常） |
| **监控粒度** | 以离散 Span 和 Worker 分支为主，前端/自查缺少统一任务树 | 统一 `TaskTrace` 顶层实体，覆盖对话 Turn、Worker、行内协同、会议等全类型任务 |
| **消费与门禁** | 主要服务执行透视镜与 Distiller，缺少 AI 自查工具与防遗漏门禁 | 提供启明星自查工具集 + 路由/工具挂载强制校验 + Pytest 覆盖率 CI 门禁 |

---

## 3. 核心支柱一：强制性组件接入框架规范（防遗漏机制）

为了保证后续每新增一个功能套件、工具、Surface 或宿主能力都不会脱离监控视野，所有组件必须遵守「**声明即注册、挂载即校验、运行即切片**」的统一框架。

### 3.1 组件声明清单（`ComponentManifest`）

每个功能套件必须在模块初始化时向全局 `ComponentRegistry` 注册一份声明清单：

```python
class MeridianZone(str, Enum):
    SPINE = "spine"          # 中轴督脉：入口、上下文拼装、大脑路由、输出落盘
    LEFT_SENSE = "left"      # 左脉感知与记忆：Senses、Memory、Wiki 知识库
    RIGHT_ACTION = "right"   # 右脉执行与协同：Workers、Sandbox、Host、LiveSheet/LiveDoc

class ComponentManifest(BaseModel):
    component_id: str                 # 唯一点分标识，如 "brain.router" / "memory.fts5" / "surface.live_sheet"
    display_name: str                 # 人类与脉络图可读名称，如 "Memory 三层记忆"
    suite: str                        # 所属大套件：entry / senses / memory / context / router / worker / host / surface / output
    meridian_zone: MeridianZone       # 在脉络拓扑中的所属经络区域（前端据此自动布局，无需硬编码）
    upstream_ids: list[str] = []      # 合法上游组件 ID 列表（用于拓扑连线与异常流转校验）
    downstream_ids: list[str] = []    # 合法下游组件 ID 列表
    criticality: Literal["core", "optional", "degradable"] = "core"
    owner_module: str                 # 归属 Python/Swift 模块路径，便于自查定位代码
```

### 3.2 组件必须实现的统一契约（`MonitorableComponent`）

所有纳入框架的组件必须实现以下 3 项最小契约（Python 侧通过 `Protocol` / 基类 + 装饰器落地，Swift 宿主侧通过 Protocol v1.0 握手声明落地）：

1. **实时健康探针（`health_probe() -> ComponentVitals`）**
   - 要求无副作用、低开销（单次 `< 20ms`）、支持缓存。
   - 返回标准生命体征：`status`（`healthy` / `busy` / `degraded` / `down`）、`latency_p95_ms`、`active_concurrency`、`degrade_reason`（降级原因，如无密钥走 `NoopPlatformAdapter`）以及可选关键水位（如队列积压、额度余量、记忆条目数）。
2. **标准执行切片埋点（`@traced_component` / `task_span()`）**
   - 任何参与任务处理的方法必须通过统一上下文管理器自动开启与收口 `TraceSpan`，自动记录 `task_id`、`parent_span_id`、`component_id`、`duration_ms`、`outcome` 与 `pitfall_code`。
   - 禁止在业务代码里手写裸字符串组件名。
3. **结构化三段式切片脱敏器（`slice_serializer`）**
   - 每个组件定义自己的轻量化切片摘要格式：**输入信号（Input）→ 内部加工（Processing）→ 输出传递（Output）**。
   - 强制经过 `AppConfig.redact_secrets()` 做 Fail-Closed 脱敏与长度截断（摘要上限 400 字符），严禁把密钥、整篇长文档原文或未脱敏敏感内容写入实时流。

### 3.3 四层「防遗漏」自动化门禁（Anti-Omission Guardrails）

仅靠开发自觉一定会漏接，必须通过四层硬约束把规范焊死在工程流程中：

1. **挂载期强校验（Registration-Coupled Mounting）**
   - 工具注册表（`tools/`）、FastAPI 业务路由、Worker 加载器、Surface 注册器与 Host Capability 桥接器在注册新能力时，**强制要求传入已在 `ComponentRegistry` 登记的 `component_id`**；未登记或拼写不匹配时，在开发/测试环境直接抛出 `UnregisteredComponentError`（Fail-Fast）。
2. **启动期拓扑自检（Boot-Time Integrity Audit）**
   - `brain` 启动完成时自动校验 `ComponentRegistry`：检查是否存在缺失 `health_probe()` 的组件、指向不存在节点的 `upstream_ids / downstream_ids`、或无归属组件的孤立工具，并在启动诊断日志与 `self_verify_coverage()` 中明确标出。
3. **CI / Pytest 架构契约测试（硬门禁）**
   - 在 `tests/` 新增专门的 `test_observability_contract.py` 架构测试套件，纳入必跑 CI：
     - 扫描全部已注册 Tools、HTTP/WS Routes、Workers、Surfaces、Host Capabilities，断言 **100% 绑定有效 `component_id`**；
     - 对所有已注册组件自动冒烟调用 `health_probe()`，断言返回值符合 `ComponentVitals` Schema 且不抛异常；
     - 校验每个核心套件至少有一条端到端任务级 Trace 覆盖断言。
4. **团队与 AI 编码规范固化**
   - 在 `CODING_STANDARDS.md` 与 `AGENTS.md` 中新增「新增功能套件必检清单」，要求任何新模块 PR 必须同时包含：① `ComponentManifest` 注册；② `health_probe()` 实现；③ `@traced_component` 埋点；④ 契约测试通过。

---

## 4. 核心支柱二：任务级监控模型（Task-Level Tracing）

以「一次完整任务」为顶层聚合对象，兼容启明星所有并发业务形态。

### 4.1 统一任务模型（`TaskTrace`）

- **覆盖的 4 类任务（`task_type`）**：
  1. `quickentry_turn`：QuickEntry 悬浮快问与主对话单轮问答
  2. `worker_job`：专职代理多步执行与 Worktree 试跑任务
  3. `surface_assist`：Live Document / AI Smart Table 行内 `⌘J` 协同与 AI 列填充
  4. `meeting_session`：后台会议录制、转写与实时理解会话
- **任务顶层字段**：
  - `task_id`（与 `trace_id` 统一关联）、`task_type`、`session_id`、`trigger_source`（如 `quickentry` / `live_sheet` / `worker`）
  - `query_preview`（脱敏后的问题/指令摘要）、`reasoning_mode`（`auto` / `off` / `deep`）
  - `status`：`queued` → `running` → `branching` → `retrying` → `delivered` / `failed` / `degraded`
  - 聚合指标：`total_duration_ms`、`ttft_ms`（首字延迟）、`prompt_tokens`、`cached_tokens`、`cache_hit_ratio`、`estimated_cost_cny`、`activated_components[]`、`pitfall_count`、`retry_count`
  - 关联树：`spans[]`（复用并扩展现有 `TraceSpan`，通过 `parent_span_id` 表达串行与并行分叉，通过 `recovery_span_id` + `is_abandoned` 表达踩坑回流弧与分支对比）

### 4.2 实时双流事件协议（本地 WebSocket `/ws/monitor`）

复用现有 `BoundedTracePipeline` 的 `ws_dispatcher` 能力，对外提供两条解耦的只读实时流：

1. **器官脉象流（`monitor.vitals_snapshot`）**
   - 每 2–3 秒广播一次（或在任一组件状态跃迁时立即推送），包含所有已注册组件的 `ComponentVitals` 与拓扑关系清单。
2. **任务脉冲流（`monitor.task_event`）**
   - 事件类型：`task.started`、`span.started`、`span.progress`、`span.finished`、`task.finished`。
   - 仅承载轻量摘要（组件 ID、阶段、状态、耗时、简短 `chip` 标签与脱敏预览），不阻塞主对话；完整大载荷按 `span_id` 走只读 HTTP 接口按需懒加载。

### 4.3 性能与隔离红线

- **零阻塞主链路**：遵循现有 `BoundedTracePipeline` 有界队列与丢弃背压策略，监控队列满或前端断开时绝不影响主对话与工具执行。
- **Fail-Closed 脱敏**：脱敏异常时宁可置空预览文本，也绝不输出未脱敏内容。

---

## 5. 核心支柱三：启明星「自查（Self-Introspection）」底层工具集

将上述底座封装为一组**只读、结构化、AI 友好**的底层诊断能力，以同一套 Service 实现同时暴露给 **Brain 内置工具（供启明星/Worker 自查）**、**本地回环 HTTP API** 与 **运维 CLI**。

### 5.1 四个核心自查原语

| 工具 / 能力名 | 输入参数 | 返回核心信息 | 典型自查场景 |
| :--- | :--- | :--- | :--- |
| **`self_check_vitals`** | `suite?`, `only_unhealthy?` | 所有已注册套件的实时状态、P95 延迟、降级原因、连接健康度、队列与额度水位 | 用户问「日历工具怎么不好用了？」或启动自检排查哪个套件离线/降级 |
| **`self_inspect_task`** | `task_id`（支持 `"last"` / `"last_failed"`）, `include_slices?` | 任务的完整脉络路径、并行分支、耗时最长的 Top-3 节点、Prefix Cache 命中率、每个经过组件的 Input/Processing/Output 切片 | 用户问「你刚才为什么等了 5 秒？」「为什么没用到我上次记的预算规则？」 |
| **`self_diagnose_pitfalls`** | `window_hours`, `component_id?`, `pitfall_code?` | 按组件与 `PitfallCode` 聚合的踩坑分布、回流重试成功率、未自愈异常样本列表 | 启明星定期自省、定位高频故障套件，并为 `telemetry/distiller.py` 的 7 天进化提案提供证据 |
| **`self_verify_coverage`** | 无 | 注册表拓扑完整性报告、已挂载但未接入监控的盲区清单、探针超时/异常列表 | 开发期与版本发布前一键自检，确认无新增组件遗漏监控 |

### 5.2 自查安全与防递归约束

- **严格只读**：自查工具不得修改任何业务数据、配置或记忆，只输出诊断事实与建议。
- **防无限递归**：自查工具自身的 Span 标记 `internal_introspection = true`，在 `self_inspect_task("last")` 中默认跳过自查对话本身，避免「查自己查自己」的死循环。
- **分级可见性**：默认只返回脱敏后的摘要与指标，涉及用户隐私片段时遵循 `PrivacyGuard` 与既有脱敏规范。

---

## 6. 核心支柱四：人体脉络图可视化消费层（已验证原型规范）

前端脉络图作为这套底层框架的**可视化透视镜**，不单独维护硬编码架构图，而是直接消费 `ComponentRegistry` 的拓扑清单与 `/ws/monitor` 双流事件：

- **自动生长的经络拓扑**：画布按 `meridian_zone`（中轴督脉 / 左脉感知记忆 / 右脉执行协同）与 `upstream_ids / downstream_ids` 自动渲染节点与贝塞尔经脉。**未来只要按规范新增并注册了组件，脉络图就会自动长出对应器官节点**。
- **三层视觉与交互规范**（已在 `monitor_prototype.html` 验证）：
  1. **宏观脉象层**：节点呼吸频率映射繁忙度，色温映射健康态（拂晓靛/青 = 正常流转，森绿 = 健康完成，琥珀 = 踩坑降级/回流，赤红 = 故障熔断）。
  2. **任务造影层**：选中或实时追踪某条任务时，未经过的支路压暗，激活路径以 60fps 流光粒子呈现串行传导、并行裂变汇流及虚线踩坑回流弧；底部提供可拖拽的**时间轴回放条（Trace Scrubber）**。
  3. **器官切片检查器**：点击任意节点或经脉，侧栏展示该组件对当前任务的 **输入信号 → 内部加工 → 输出传递** 三段切片与关键指标（如 `L0–L3` Token 占比条）。
- **视觉体系**：严格对齐 `design-tokens.json`，默认提供 **暗夜造影模式（Herdr Graphite Dark）**，支持一键切换 **晨雾暖纸模式（Crisp Paper Light）**。

---

## 7. 启明星首期必接组件基线清单

落地时，以下 9 大核心套件作为首批标准节点纳入 `ComponentRegistry`：

| `component_id` | 展示名称 | 所属经络 | 核心健康探针指标 | 关键切片信息 |
| :--- | :--- | :--- | :--- | :--- |
| `entry.quickentry` | QuickEntry 入口 | 中轴督脉 | WS 连接态、响应延迟 | 原文摘要、`@` 引用、思考档位 |
| `senses.desktop` | Senses 桌面感官 | 左脉感知 | 采集守护进程态、隐私守卫态 | 活跃窗口/Surface 焦点、OCR 字节数 |
| `memory.store` | Memory 三层记忆 | 左脉感知 | SQLite WAL/FTS5 延迟、条目数 | 检索词、召回条数与得分、冲突消解结果 |
| `brain.context` | ContextBuilder 拼装 | 中轴督脉 | 拼装延迟、平均 Cache 命中率 | `L0–L3` Token 占比、Prefix Cache 命中率 |
| `brain.router` | Brain Router 中枢 | 中轴督脉 | 模型连通性、TTFT、账户额度水位 | 意图分类、思考流耗时、命中的工具桶 |
| `worker.runner` | Workers 专职代理 | 右脉执行 | 并发槽位、Seatbelt 沙箱可用性 | 分支号、执行步骤、验收与踩坑回流原因 |
| `host.capabilities` | Host Capabilities | 中轴督脉 | 在线宿主数、12/12 能力覆盖度 | RPC 能力名、执行宿主/降级适配器、耗时 |
| `surface.workbench` | Surface 活工作台 | 右脉执行 | `live_doc`/`live_sheet` 桥接态 | 目标文档/表路径、乐观锁版本、Diff 提案摘要 |
| `telemetry.output` | Output & Telemetry | 中轴督脉 | 异步队列水位、丢包数、SQLite 写入态 | 尾帧耗时、总成本、Trace 落盘状态 |

---

## 8. 后续分阶段实施路线图（供后续立项排期）

> 注：本阶段仅完成设计沉淀，以下路线图待确认后再择期分步开发。

1. **Phase 1 · 框架规范与防遗漏底座**
   - 在 `brain/telemetry/` 新增 `registry.py`（`ComponentManifest`、`ComponentRegistry`、`MonitorableComponent`、`@traced_component`）；
   - 将现有 9 大核心套件完成声明式注册，并把 `TraceSpan.component` 约束到注册表；
   - 落地 `tests/test_observability_contract.py` 架构契约测试与 `CODING_STANDARDS.md` / `AGENTS.md` 规范条目。
2. **Phase 2 · 任务级模型与启明星自查工具**
   - 补齐 `TaskTrace` 顶层聚合模型与 SQLite 查询视图；
   - 实现 `self_check_vitals`、`self_inspect_task`、`self_diagnose_pitfalls`、`self_verify_coverage` 四个核心原语，并同步暴露为 Brain 内置工具、本地 HTTP API 与 CLI 命令。
3. **Phase 3 · 实时双流推送与原生工作区集成**
   - 在 `brain/telemetry/pipeline.py` 与 FastAPI 路由开放 `/ws/monitor` 双流推送；
   - 将 `monitor_prototype.html` 演进为 `monitor_web/` 离线单文件包（对齐 `editor_web/`、`sheet_web/` 工程模式），接入真实 `/ws/monitor` 数据并嵌入 `shell_macos` 原生工作区。
