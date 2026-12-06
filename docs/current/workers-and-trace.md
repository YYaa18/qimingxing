---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---

# Worker v2、Trace 与 Evolution 当前行为

> 当前参考｜适用于 main@f61a51d。完整设计见 [Trace & Evolution 规格](trace-observability-evolution-spec.md)，工程约束见 [Agent 指南](../agents/trace-observability.md)。

## 1. Worker 执行契约

- 任务提交时创建 Ticket，冻结 `WorkerMandate` 与 `WorkerSpec` 快照。
- 运行时只能收窄权限，不能通过实时 WorkerSpec 扩权。
- Git 支持时创建独立 worktree；shell cwd 绑定到隔离 worktree。
- 工具并行只用于明确只读操作；写操作、审批和 mandate 校验保持串行。
- Verifier 失败任务标记 `failed`，不能被 `completed` 掩盖。
- 只有 `ready_for_review` 可合并；合并与任务完成通过 transition lock 串行化。
- 失败、取消、超时清理 worktree 与 steer 队列；ready-for-review 保留供审查。

## 2. Trace 契约

- `trace_id` 串联前台 Turn、Ticket、Worker、Verifier 与 Git 交付。
- 后台保留 `ctx.turn_id=task_id`，新增 `origin_turn_id` 记录来源。
- SQLite `trace_spans` 是完整事实源；Ticket `events.jsonl` 只保存生命周期与审计事件。
- 主链只做内存 Span 创建与有界入队；SQLite、JSONL、WS 均异步。
- 禁止逐 Token 埋点；只记录模型轮次、工具调用与关键状态切换。
- Dry-Run 使用 `run_mode="dry_run"`，不进入 prod analytics、Distiller 或提案。
- Trace 默认保留 30 天，不进入备份 snapshot。

## 3. 踩坑与自愈

9 类确定性编码：

```text
TOOL_SCHEMA_ERROR
PATH_MANDATE_VIOLATION
SAFETY_BLOCKED
APPROVAL_DENIED
LOOP_REPEAT
VERIFIER_REJECT
DETOUR_WASTE
CONTEXT_OVERFLOW
GIT_CONFLICT
```

- `trace_inspect` 只读、脱敏、单任务最多 2 次，用于返工/排障。
- Verifier 返工与 Watchdog nudge 最多注入 800 Token 前情简报。
- Distiller 仅处理 prod 中“先踩坑、最终成功”的任务，严格 JSON、确定性去重；成功判定兼容 `verifier:*` 与 `deliver=ok`。
- 技能疗效按 `recurred / avoided / not_exercised` 三态判定：同坑复发记 failure，成功且暴露于风险但未复发记 success，未暴露不计数。
- 疗效 observation 以 `(task_id, skill_id)` 幂等；连续 3 次复发或失败率达到阈值时降级，成功清零连续失败。

## 4. 人工确认的进化

- 所有非 Dry-Run、非取消的终态任务，只要命中 pitfall 都会检查提案阈值；失败任务不再被 Distiller 成功路径阻断。
- 提案写入真实 `evidence_trace_ids_json`，触发 trace 优先，最多保留 50 条。
- 系统只生成结构化 `worker_proposals`，不自动改写 Worker 配置。
- 应用前校验 pending 状态、Worker slug、base commit 与目标 YAML。
- 使用路径限定 Git 提交；Git 成功后才标记 applied。
- 应用时冻结前 7 天基线；应用后按 `[applied_at, min(now, applied_at+7d, reverted_at)]` 动态汇总并物化 after metrics。
- 后窗口无样本时返回空指标，不伪装成零效果；不足 7 天标记 `window_complete=false`。
- 回滚冲突返回 409，并记录 revert commit 与时间。
- 前后指标只统计 prod，不把 Dry-Run 混入健康统计。

## 5. 性能与降级

- 单工具 Span p95 < 1ms；单轮模型边界 p95 < 2ms。
- 确定性 20 工具基准延迟差 < 1%；真实模型 E2E 只做功能与因果链验收。
- 队列条数与字节数双有界；满时先丢预览和辅助 Span。
- Trace writer、WS、Distiller 失败不得改变任务结果或阻塞交付。
