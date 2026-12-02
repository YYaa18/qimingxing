---
status: accepted
---

# Live Document Workbench and `surface.*` Protocol on Protocol v1.0

We are upgrading the workspace wiki detail pane into a Notion-grade **Live Document** workbench powered by an offline bundled TipTap v2 (ProseMirror) editor inside `WKWebView`, and introducing three additive Protocol v1.0 events (`surface.context_changed`, `surface.action`, `surface.action_result`), a single static Router/Worker tool (`doc_propose_diff`), and an optimistic-locked `PUT /api/wiki/page` endpoint—while preserving `PROTOCOL_VERSION = "1.0"`, KV prefix cache stability, YAML frontmatter fidelity, and non-destructive inline review before persistence.

## Considered Options

- **CodeMirror 6 (Markdown-first) or native AppKit `NSTextView` instead of TipTap v2**: Rejected because product priority favors Notion-grade block WYSIWYG UX (slash menu, floating selection bubble menu with AI quick-actions, checklists, callouts, rich tables, clickable `[[wikilink]]` chips) over raw Markdown or pure-native minimalism. Native `NSTextView` also makes inline Accept/Reject diff controls brittle and non-portable to future Windows `WebView2` shells.
- **Dynamic Router tool injection when a `live_doc` surface connects**: Rejected because adding or removing tool schemas at runtime invalidates the LLM's L0/L1 KV prefix cache. Instead, `doc_propose_diff` is statically added to `ROUTER_TOOL_NAMES` (and `knowledge_wiki` Worker pack) and returns a clear structured hint when no `live_doc` **Surface** is active.
- **Line-number or AST-index diff addressing**: Rejected because LLMs miscount lines and ProseMirror block offsets shift across edits. Using `base_revision` (12-char SHA-256 of LF-normalized body Markdown) plus exact text anchors (`old_text` matched against current selection first, then unique document match) guarantees deterministic staging or safe `conflict` / `anchor_not_found` / `anchor_ambiguous` rejection.
- **Direct disk writes from AI diff tool**: Rejected because silently mutating a file the user is actively editing risks clobbering unsaved input and breaks trust. Every **Inline Diff Proposal** stages non-destructively in the editor; disk writes happen only via `PUT /api/wiki/page` with `base_revision` optimistic locking after human acceptance or manual editing.
- **Runtime CDN or Node dependency for the editor bundle**: Rejected because Qimingxing is local-first and `swift test` / CI must run without Node at build time. `editor_web/` compiles via Vite (`vite-plugin-singlefile`) into a single self-contained offline `index.html` committed as an SPM resource under `QimingxingUI/Resources/LiveDocEditor/`.

## Consequences

- `ClientCapabilities` adds an optional `surfaces: List[str]` field (`["live_doc"]`) without breaking v1.8.0 or v1.9.0 clients.
- `surface.context_changed` updates an in-memory per-connection snapshot on `Hub` and injects only a bounded summary into `extra_l3_sections` at turn start, preserving L0/L1 KV prefix cache hits.
- `surface.action` follows the same fail-fast rules as `host.capability_invoke`: excluded from disconnect outbox replay, settled immediately on `Hub.unregister()` as `host_disconnected`, and sender-verified by `client_id` on `surface.action_result`.
- `WikiStore` splits and preserves YAML frontmatter server-side; the editor operates strictly on `body_markdown` (plus a Markdown source toggle escape hatch) and represents `[[wikilink]]` as a custom inline node. Accepting an edit normalizes body Markdown to CommonMark + GFM and refreshes SQLite FTS/link indexes atomically.
- `--dump-ui` headless UI snapshot mode renders a deterministic lightweight fallback view so existing 29-screenshot CI checks remain flake-free.
