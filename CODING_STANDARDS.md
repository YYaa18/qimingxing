# Coding Standards

Review-time engineering invariants for Qimingxing. Mechanical checks (schema drift, frozen `ROUTER_TOOL_NAMES`, `brain/tools/` macOS command isolation) are enforced by tests and CI; this document covers judgement-call invariants that automated linters cannot enforce.

## Connection & RPC Lifecycle

- **Never replay one-shot RPCs via reconnect outbox**: `ClientConnection.outbox` is reserved for passive state/output events during short approval-grace reconnects. Outbound RPC requests (such as `host.capability_invoke`, especially write operations) must never be queued on send failure or disconnect; fail them immediately with `host_disconnected`.
- **Flip connection state before yielding**: In `Hub.unregister()` or any disconnect cleanup path, mark `conn.disconnected = True` and settle in-flight RPC futures *before* the first `await`, so concurrent Worker or HTTP callers cannot dispatch to a dying transport.

## Brain-Side Security & Privacy Boundaries

- **Enforce redaction on every error path**: Any error message returned by a tool or HTTP route—whether from an online **Host**, a **Local Platform Adapter**, or an external provider—must pass through `config.redact_secrets()` before entering LLM tool output or HTTP error bodies.
- **Keep privacy and path guards inside `brain/`**: Foreground privacy-window blocking, sensitive browser-tab filtering, sensitive file-path filtering, and action allowlists run in `brain/` before/after **Host** invocation. Never trust a **Host** client to self-filter.

## Design Assets & UI Consistency

- **Consult the UI catalog before building UI**: Reuse registered components and honor their `usage.notWhen` contract. New reusable components must be registered in `ui-catalog/catalog.json`; run `python3 scripts/ui_catalog.py build && python3 scripts/ui_catalog.py check`.
- **Keep token authority explicit**: `design-tokens.json` is the canonical token source. Swift and CSS mappings must be checked with the catalog tooling; product-derived layout values must not be represented as canonical tokens without reconciliation.
- **Do not treat historical designs as current implementation**: Stitch exports are v2.1 references, not the v3 product specification. Preview fidelity (`actual`, `headless`, `online-source`, etc.) must be labeled accurately.
- **Build generated Web bundles from source**: Never hand-edit `Resources/LiveDocEditor/index.html` or `Resources/LiveSheetTable/index.html`; update `editor_web` / `sheet_web` and rebuild.

## Trace & Evolution Invariants

- **Keep Trace off the critical path**: Execution code may only create in-memory spans and perform bounded `put_nowait()` admission. Never await SQLite, JSONL, WebSocket, or model calls from a Trace hook.
- **No per-token tracing**: Record model-turn, tool-call, and lifecycle boundaries only. Trace queues must be bounded by both item count and bytes.
- **SQLite is authoritative**: Full spans live in `trace_spans`; Ticket `events.jsonl` remains lifecycle/audit data. Trace is runtime data and must not enter backup snapshots.
- **Preserve runtime IDs**: Background `ctx.turn_id=task_id` semantics remain unchanged; use `origin_turn_id` for the foreground cause.
- **Do not mask verifier failures**: Analytics and evolution must use Verifier span outcomes, not only task `completed` status.
- **Human-confirmed evolution only**: Proposal apply/revert must use path-scoped Git commits, compare-and-set status transitions, and concurrency guards.

## Testing Conventions

- **Avoid implicit `ScreenIntentDetector` triggers in headless `/ws` tests**: When testing WebSocket turns without a connected `senses` client, avoid user prompts containing screen-capture keywords (e.g., `"看下"`, `"看看屏幕"`), which short-circuit the turn before the LLM runs.
- **Bound WebSocket receive loops**: Any test reading from a live `/ws` stream must terminate on a clear terminal event or a bounded frame cap (backed by `pyproject.toml`'s default `pytest-timeout`).
