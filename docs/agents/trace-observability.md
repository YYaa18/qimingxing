# Trace 可观测与进化消费指南

Trace 是轻量专用 SDK，SQLite 是完整事实源；`events.jsonl` 仅保留 Ticket 生命周期与审计事件。

## 配置

```yaml
tools:
  telemetry:
    enabled: true
    max_queue_items: 10000
    max_queue_bytes: 8388608
    flush_interval_ms: 100
    flush_batch_size: 100
    ws_dispatch_interval_ms: 100
    retention_days: 30
```

关闭后使用 `NullEmitter`，不创建队列、writer 或 WS dispatcher。

## 开发约束

- 主链只调用 `start_span()` / `finish()` / `emit_span()`，禁止 `await` Trace 存储或网络。
- 禁止逐 Token 埋点；只记录模型轮次、工具调用和关键状态切换。
- 所有摘要与预览必须经 `config.redact_secrets()`，summary ≤160、preview ≤400。
- 后台执行保留 `ctx.turn_id=task_id`，新增 `origin_turn_id` 记录来源轮次。
- GitEngine 不得保存“当前 trace”实例状态，必须显式传参，避免并发串线。
- Verifier 失败不能被任务 `completed` 状态掩盖；analytics 以 Verifier Span 为准。
- Trace 不进入备份 snapshot，默认保留 30 天。

## API

- `GET /api/traces/{trace_id}?limit=50..200&cursor=...`
- `GET /api/traces/by-task/{task_id}`
- `GET /api/traces/{trace_id}/pitfalls`
- `GET /api/traces/analytics?window=7d&worker_slug=...`
- Worker proposals：`/api/workers/{slug}/proposals...`

全部路由仅 loopback。Trace WS 使用独立有界 dispatcher，慢客户端不得阻塞任务。

## 性能门禁

- 单工具 Span p95 <1ms；单轮模型边界 p95 <2ms。
- 长任务总延迟增加 <1%；短任务 p95 <20ms。
- 队列条数与字节数双有界；满时先丢预览和辅助 Span。
- 发布前必须通过微基准、确定性 20 工具对比、真实模型 E2E 和故障注入。
