---
status: accepted
---

# Host Capability Bridge on Protocol v1.0

We are decoupling `brain/` from macOS-specific subprocess calls (`osascript`, `pbpaste`, `qlmanage`, `open`) by introducing a **Host Capability Broker** and two additive WebSocket RPC events (`host.capability_invoke` and `host.capability_result`), while keeping `PROTOCOL_VERSION = "1.0"`, deferring `surface.*` events, forbidding silent local fallback when a declared **Host** fails, and keeping all privacy and security guards inside `brain/`.

## Considered Options

- **Bump `PROTOCOL_VERSION` to `"2.0"` and add `surface.*` events now**: Rejected because `ProtocolModel` already ignores unknown fields and all new fields/events are strictly additive; bumping the protocol version would create needless churn across existing tests and v1.8.0 Swift clients. `surface.action` / `surface.context_changed` have no real consumer yet and would lock in a hypothetical seam.
- **Fall back to Local Platform Adapter when a declared Host RPC fails or times out**: Rejected because falling back after a timeout on write capabilities (`notes.create`, `calendar.create`, `reminders.mutate`, `mail.draft`) risks duplicate writes, and falling back after a Host permission denial (e.g., EventKit denied) would silently bypass user consent and surface JXA `-1743` errors.
- **Delegate privacy/path filtering to each Host**: Rejected because macOS, Windows, and future clients would have to re-implement security invariants (`is_current_window_privacy_masked`, `filter_browser_tabs`, `is_sensitive_path`) identically; keeping them in `brain/` guarantees one enforcement point regardless of which Host executes the operation.

## Consequences

- Existing v1.8.0 Swift clients keep connecting with legacy list-form `capabilities` and zero Swift changes; all OS operations seamlessly use the **Local Platform Adapter** until a client declares specific `host_capabilities` in object-form `ClientCapabilities`.
- Both foreground Router turns and background Workers (`WorkerRunner`) invoke OS operations through the same **Host Capability Broker**, so migrating a capability (e.g., `calendar.list` to Swift EventKit) covers both execution paths at once.
- Once an online **Host** declares a **Host Capability**, any RPC error, timeout, or mid-flight disconnect (`unregister`) returns a structured error immediately rather than retrying locally.
- Frozen `ROUTER_TOOL_NAMES` (`macos_*`) remain unchanged in this phase; non-macOS hosts without a declaring client receive a structured `not_supported` result instead of subprocess exceptions.
