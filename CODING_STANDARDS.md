# Coding Standards

Review-time engineering invariants for Qimingxing. Mechanical checks (schema drift, frozen `ROUTER_TOOL_NAMES`, `brain/tools/` macOS command isolation) are enforced by tests and CI; this document covers judgement-call invariants that automated linters cannot enforce.

## Connection & RPC Lifecycle

- **Never replay one-shot RPCs via reconnect outbox**: `ClientConnection.outbox` is reserved for passive state/output events during short approval-grace reconnects. Outbound RPC requests (such as `host.capability_invoke`, especially write operations) must never be queued on send failure or disconnect; fail them immediately with `host_disconnected`.
- **Flip connection state before yielding**: In `Hub.unregister()` or any disconnect cleanup path, mark `conn.disconnected = True` and settle in-flight RPC futures *before* the first `await`, so concurrent Worker or HTTP callers cannot dispatch to a dying transport.

## Brain-Side Security & Privacy Boundaries

- **Enforce redaction on every error path**: Any error message returned by a tool or HTTP route—whether from an online **Host**, a **Local Platform Adapter**, or an external provider—must pass through `config.redact_secrets()` before entering LLM tool output or HTTP error bodies.
- **Keep privacy and path guards inside `brain/`**: Foreground privacy-window blocking, sensitive browser-tab filtering, sensitive file-path filtering, and action allowlists run in `brain/` before/after **Host** invocation. Never trust a **Host** client to self-filter.

## Testing Conventions

- **Avoid implicit `ScreenIntentDetector` triggers in headless `/ws` tests**: When testing WebSocket turns without a connected `senses` client, avoid user prompts containing screen-capture keywords (e.g., `"看下"`, `"看看屏幕"`), which short-circuit the turn before the LLM runs.
- **Bound WebSocket receive loops**: Any test reading from a live `/ws` stream must terminate on a clear terminal event or a bounded frame cap (backed by `pyproject.toml`'s default `pytest-timeout`).
