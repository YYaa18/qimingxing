---
status: accepted
---

# AI Smart Table Workbench (`live_sheet`), Persisted Sandbox Recipes & QuickEntry Cross-Workspace Context on Protocol v1.0

We are introducing Qimingxing's second collaborative desktop surface—**AI Smart Table (`live_sheet`)**—under `用户工作区 · 表格`, backed by a lightweight offline single-file web bundle (`sheet_web/`), a structured local-first JSON table store (`sheets/<slug>.qtable.json`) with value-level lossless CSV/XLSX import & export, **persisted reusable Python sandbox scripts & recipes** executed inside Seatbelt `python_sandbox`, full v1 AI action parity for schema/row/cell/view operations via additive Protocol v1.0 `surface.*` events, and **QuickEntry cross-workspace context (`context_refs`)** for zero-open multi-table/doc Q&A and one-click Workspace navigation. The design reuses ADR-0002's non-destructive Inline Diff review model: AI proposals never write table data directly; the web editor applies accepted proposals through an optimistic-locked `PUT /api/sheet`.

## Context & Product Positioning

1. **Comprehensive Daily Information, Not an Excel Clone**: Daily desktop tables hold mixed operational information (project tracking, client/vendor ledgers, research comparisons, long-form notes, status tags, local attachments, `[[wikilink]]` references, and numeric metrics), not just coordinate-based financial grids.
2. **AI Action Parity for v1 Surfaces**: Every v1 operation available to a human in the Smart Table UI (column add/update/delete, row insert/delete, cell update, view switching, AI-column batch fill, cell annotation, and Python sandbox script runs) must be invocable by AI through deterministic, reviewable protocols. Table lifecycle (`create`/`delete`) and view CRUD are explicit follow-up ops, not silently implied by "full parity".
3. **Persisted Reusable Python Recipes**: One-off LLM scripts in chat drift across runs and waste tokens on recurring table schemas (weekly campaign exports, monthly invoice ledgers). Table scripts persist as versioned local `.py` assets bound to a table or promoted to a workspace-wide reusable recipe library with column-signature matching.
4. **Clear Boundary Between In-Surface Collaboration and QuickEntry**:
   - **Smart Table (`live_sheet`)** owns its own in-table `⌘J` AI collaboration panel, field config, record inspector, script batch runner, and non-destructive Inline Diff review (mirroring `live_doc`).
   - **QuickEntry** remains the global fast entry point (`⌥Space`): users can ask questions across one or more Smart Tables / Live Documents *without opening Workspace* (via automatic recall or explicit `@` `context_refs`), preview promoting/appending answers into tables or docs, and jump directly into the target Workspace surface when deeper editing is needed.

## Considered Options

- **Embed a full Excel-compatible spreadsheet kernel (e.g., Univer / Handsontable) vs. a lightweight AI Smart Table bundle (`sheet_web/`)**:
  - Chosen: **`sheet_web/`** (Vite + `vite-plugin-singlefile` offline bundle, target `< 250 KB` raw, sharing `design-tokens.json` v2.1.0 Warm Morning Paper variables, portable across macOS `WKWebView` and future Windows `WebView2`).
  - Rejected: Heavy Excel kernels introduce multi-megabyte bundles, rigid ribbon chrome, and awkward customization for AI columns, record drawers, and warm editorial Inline Diff overlays.
- **Use `.csv` / `.xlsx` directly as the primary working store vs. `.qtable.json` with value-level lossless CSV/XLSX import & export**:
  - Chosen: **`sheets/<slug>.qtable.json`** as the workspace source of truth, paired with CSV/XLSX import & export and SQLite FTS metadata indexing.
  - Rejected: Plain `.csv` cannot preserve column types, AI column rules, view filters, cell traceability, or `[[wikilink]]` references; raw `.xlsx` complicates deterministic revision hashing and cell-level diff staging.
- **Run ad-hoc Python snippets per turn vs. persisted table scripts & workspace recipes**:
  - Chosen: Two-tier persistence (`sheets/<slug>.scripts/` for table-bound scripts and `sheets/_recipes/<recipe_slug>/` with `script.py` + `recipe.json` metadata including `expected_columns` signature and parameter schema). All executions run fail-closed inside Seatbelt `python_sandbox` and emit structured diff proposals rather than mutating the table directly.
- **One `sheet_read` tool with a mode argument vs. separate `sheet_read` / `sheet_query` tools**:
  - Chosen: **two static tools** (`sheet_read` for schema/rows/summary; `sheet_query` for filtered/sorted/paginated queries), matching the mental model of "peek at a table" vs. "ask a question of it". Both are registered in `ROUTER_TOOL_NAMES` and the relevant Worker packs so the static tool surface remains deterministic.
- **Store unopened-surface Pending Proposals as files vs. SQLite rows**:
  - Chosen: **SQLite `sheet_proposals`** in `qimingxing_memory.db`, with TTL, max-count, and revision revalidation. This reuses the existing disposable-index/cleanup lifecycle and avoids scanning `sheets/` for transient review state.
- **Treat pandas/numpy/matplotlib as opportunistic sandbox modules vs. declared recipe runtime dependencies**:
  - Chosen: **declare `pandas` and `numpy`** in `pyproject.toml` so persisted recipes have a stable runtime; `matplotlib` remains optional and chart generation must degrade gracefully. `openpyxl` is already a declared dependency.

## Architecture & Protocol Decisions (Protocol v1.0 Additive)

### 1. Local Storage Layout (Under `WikiStore` Root)

- `sheets/<slug>.qtable.json`: canonical table document. Required top-level fields: `schema_version`, `title`, `schema` (columns with stable `column_id`, `type`, `name`, `options`, optional `ai` rules and `formula`), `views`, `rows` (each row carries a stable `row_id`), `ai_columns`, `origin`, `linked_docs`, `revision`.
- `sheets/<slug>.scripts/<script_id>.py` (+ `.meta.json`): table-bound persisted Python scripts with last-run metrics and parameter defaults.
- `sheets/_recipes/<recipe_slug>/{script.py, recipe.json}`: cross-table reusable Python recipes with `expected_columns` signature for schema matching on newly imported tables.
- `sheets/.snapshots/<slug>/<revision>.qtable.json`: destructive-operation snapshots, retained N versions or 7 days.
- `sheet_proposals` (SQLite, `qimingxing_memory.db`): `proposal_id`, `sheet_path`, `base_revision`, `ops_json`, `summary`, `created_at`, `expires_at`, `status`.
- `SheetStore` root is `WikiConfig.root_dir / "sheets"`. It is **not** a `WikiStore` page root: `sheets/` never joins `docs/topics/Journal/sources` FTS scans, and `SheetStore` owns its own path guard (`resolve()` containment, symlink refusal, sensitive-path rejection).
- Optimistic lock: `sheet_revision = sha256(canonical_json_bytes_without_revision)[:12]`. Canonicalization is UTF-8, sorted keys, compact separators (`(",", ":")`), `ensure_ascii=False`, LF; the top-level `revision` field is excluded to avoid self-reference. Money/decimal values are stored as decimal strings so Python, Swift, and JS hash the same bytes. `PUT /api/sheet` returns `409 Conflict` with `{detail, current_revision}` on mismatch.
- `sheet_web` build artifact is committed as a single `shell_macos/Sources/QimingxingUI/Resources/LiveSheetTable/index.html` and packaged with `Package.swift` `.copy(...)`, mirroring `LiveDocEditor`; CI must not require Node.

### 2. `live_sheet` Surface Protocol (`PROTOCOL_VERSION = "1.0"`)

- **Handshake**: `ClientCapabilities.surfaces` extends additively to `["live_doc", "live_sheet"]`. The macOS shell only declares `live_sheet` when `LiveSheetSurfaceBridge` is installed and `sheet_web` can accept `sheet.propose_diff`.
- **`surface.context_changed` (L3 Bounded Injection)**: the existing flat payload gains optional `sheet_path`, `sheet_title`, `sheet_revision`, `active_view`, `sheet_schema`, `sheet_selection` (`{row_ids, column_ids, range, selected_text}`), `sample_rows` (≤ 8 rows, redacted, per-cell character cap), and `bound_scripts`. Never touches L0/L1 system prompt.
- **Broker generalization**: `SurfaceBroker.update_context` accepts an active payload when `doc_path` **or** `sheet_path` is present; `ActiveSurfaceSnapshot` stores generic `resource_path/resource_title/resource_revision` plus type-specific fields. `format_l3_context` branches on `surface_type` and renders a sheet-specific block that instructs the model to call `sheet_propose_diff` with the current `sheet_path` and `base_revision`. `brain/hub/turns.py` injects both active surfaces (doc + sheet) into the same L3 tail; `brain/worker_runner.py` keeps the same `on_surface_action` injection seam already used for background tasks.
- **`surface.action` vocabulary**: `sheet.open` (`{sheet_path, view_id?, focus_row_id?}`) and `sheet.propose_diff` (`{proposal_id, sheet_path, base_revision, summary, ops}`). Error codes additively extend the existing literal with `stale_revision`, `proposal_expired`, and `not_found`.
- **Cold-start jump**: `surface.action` requires an online Host declaring the surface, so QuickEntry "jump into Workspace" cannot use `sheet.open` when Workspace is closed. Mirror the existing `open_qimingxing_ui` behavior: try `sheet.open`; on `not_supported`, request `ui.command("open_workspace", {"sheet_path": ...})`. `open_qimingxing_ui` gains a `sheet_path` argument for this fallback.

### 3. Static Router/Worker Tools (KV-Cache Safe)

- `sheet_read` (**safe, concurrency-safe**): `path`, `mode` (`schema` / `rows` / `summary`), `limit`, `offset`, `columns`, `include_views`. Reads disk only (never the editor's unsaved buffer), redacts secrets, caps columns/rows/cell characters, and returns a bounded text rendering plus structured metadata.
- `sheet_query` (**safe, concurrency-safe**): `path`, `filters` (`eq`, `ne`, `contains`, `not_contains`, `in`, `not_in`, `gt`, `gte`, `lt`, `lte`, `is_empty`, `is_not_empty`), `sort`, `limit`, `offset`, `columns`, `search`. Returns `matched`, `returned`, `truncated`, and rows; caps `limit` and total scanned rows.
- `sheet_propose_diff` (**confirm**): stages atomic ops (`add_column`, `update_column`, `delete_column`, `update_cells`, `insert_rows`, `delete_rows`, `set_view`, `delete_view`, `annotate_cells`, `delete_annotation`) with `base_revision` verification. `update_cells`/`delete_rows` address rows by stable `row_id`, never by array index. Destructive actions (`delete_column`, bulk `delete_rows`) require explicit diff confirmation and a snapshot backup before any disk write. When a `live_sheet` surface is open, the proposal is dispatched via `sheet.propose_diff`; when no surface is open, it is persisted to SQLite `sheet_proposals` and offered on next open.
- `sheet_run_script` (**confirm**): loads a persisted `.py`, writes a read-only table snapshot into the sandbox `input_paths`, runs `python_sandbox` with a scratch `output_dir`, validates `output_diff.json` against the same op schema (never trusts script output), and converts the validated diff into a proposal. Honors `timeout_sec ≤ 60`, memory 1024 MB, output 50 MB, and stdout 6000-character caps.
- Tool registration: Phase 1a adds `sheet_read` / `sheet_query` to `ROUTER_TOOL_NAMES` in sorted order and to the `knowledge_wiki` and `doc_office` Worker packs. `sheet_propose_diff` and `sheet_run_script` join the same static lists in Phase 1c/2 and are never injected/removed dynamically at runtime. Adding a static tool changes the prompt prefix once on upgrade.
- `sheet_transform` remains the ad-hoc deterministic CSV/XLSX tool (`merge`/`filter`/`dedupe`/`rename`/`group_aggregate`/`convert`); it never reads or writes `.qtable.json`.

### 4. QuickEntry Cross-Workspace Context (`context_refs`)

- `input.text` gains an optional additive field `context_refs: List[WorkspaceContextRef]` with `{kind, ref, revision?, view_id?, mode}`. `kind` covers `live_sheet`, `live_doc`, `recipe`, `topic`, `journal`, `source`, `artifact`, `thread`; `mode` is `explicit` / `auto` / `pinned`. `input.action` (`ask_with_screen`) carries the same field so screen + refs do not lose context.
- Caps: at most 8 refs; per-ref summary tokens bounded by `l3_context_refs_tokens` (default 2000, reusing the existing L3 attachment cap when unset); refs are sorted deterministically by `(kind, ref)` before injection to preserve KV prefix stability.
- Server-side validation is mandatory: `SheetStore`/`WikiStore` containment checks, symlink refusal, sensitive-path rejection, and `redact_secrets` on all rendered cell/text snippets.
- `context_refs` replaces the ad-hoc `LinkedLiveDocContext` prompt prefix currently assembled in Swift; `attachments` remains the artifact-ID channel. `WorkspaceContextAssembler` hooks into `ContextBuilder`'s `extra_l3_sections` path and participates in `_fit_l3_blocks` priority (after capability catalog/intent hints, before desktop OCR).

### 5. Scripts, Recipes & Sandbox Contract

- `python_sandbox` provides the isolation primitives: AST pre-check (`scan_python_code`), Seatbelt `(deny default)` with `(deny network*)`, read-only `input_paths`, write-only `work_dir`/`output_dir`, RLIMIT memory/CPU/file-size, process-group kill on timeout, and output-extension allowlist.
- Persisted scripts must be re-approved when their content changes. Approval is keyed by script hash (`script_id` + SHA-256 of source), not by tool name alone, so editing a recipe cannot inherit a prior approval.
- Runtime guarantee: `pandas` and `numpy` become declared dependencies; `openpyxl` is already declared; `matplotlib` stays optional (`MPLBACKEND=Agg` when available). Recipes that need optional modules must degrade with an explicit message rather than crash.
- `output_diff.json` is validated against the `sheet_propose_diff` op vocabulary before staging; arbitrary script output cannot bypass revision checks, row-ID validation, destructive-op confirmation, or size caps.
- A script run captures the table revision at snapshot time. If the live table revision changes before the proposal is accepted, the proposal is marked `stale_revision` and must be regenerated.

### 6. CSV / XLSX Import & Export

- "Lossless" is scoped to supported cell values and column types. XLSX styling, formulas, merged cells, hidden sheets, and data validation are not round-tripped; qtable-only features (views, AI columns, relations, annotations) are never exported into CSV/XLSX.
- Import: first named sheet by default (explicit `sheet_name` optional), header row, deterministic type inference, duplicate-header disambiguation, blank-row handling, and formula cells mapped to cached values (with the formula string preserved in an `origin` sidecar when available).
- Export: CSV uses `utf-8-sig` for Excel/CJK compatibility and standard quoting/newline rules; XLSX uses minimal styling (bold header, frozen header row). A sidecar JSON or explicit warning documents dropped qtable-only fields.

### 7. Indexing

- `memory_fts` indexes table-level search tokens with `item_type="sheet"` (title, column names, bounded cell text), not one FTS row per cell.
- `[[wikilink]]` references inside cells reuse `wiki_links` with `relation="sheet_wikilink"` and `src_path="sheets/<slug>.qtable.json"`, updated incrementally on `PUT /api/sheet`.
- FTS/link rows are disposable; `.qtable.json` remains the source of truth and can rebuild indexes on demand.

### 8. Size & Performance Budgets

- **Frontend code bundle**: `sheet_web/index.html` ≤ **250 KB raw** (`wc -c`), enforced in CI once `sheet_web/` lands. Gzip size is tracked only as a trend, not a gate: the bundle is loaded via `WKWebView.loadFileURL`, so gzip does not reduce install size or parse cost. Reference: `LiveDocEditor/index.html` is ~750 KB raw / ~243 KB `gzip -9`.
- **Table data scale** (not part of the bundle budget):
  - Interactive editing: **10k rows × 30 columns**, open < 1.5 s, scroll at 60 fps, filter < 300 ms.
  - Read-only / query: **50k rows**, paged queries and filters remain usable.
  - Above 50k rows: use filter/view/script/export paths; the UI shows a large-table notice instead of attempting full DOM rendering.
- **Read tool budgets**: 200 rows per page, 50k scanned rows, 32 MB per `.qtable.json`; exceeding returns an explicit error rather than silently truncating.
- **Virtualization is mandatory**: render only the visible viewport plus a small buffer; never one DOM node per cell for large tables.

### 9. Multi-View Renderers (Phase 3)

- All four presentation modes read the same in-memory payload and the grid's current filtered/searched rows; they never mutate the canonical table or write a new document shape.
- Optional view fields are additive and persisted inside the existing `views[]` entries: `group_by`, `title_column`, `description_column`, `start_column`, `end_column`, `measure_column`, `card_fields`. When absent, the frontend auto-detects: first select/checkbox column for grouping, first text column for titles, first currency/number for measures, and date columns with 开始/start + 结束/截止/end name hints for Gantt ranges.
- Rendering caps protect the DOM: Kanban renders at most 40 cards per lane (up to 12 lanes), Gantt at most 300 rows and 18 months, and Gallery at most 120 cards. Every truncated view shows an explicit notice. Dashboard aggregation may scan all filtered rows but renders a bounded number of KPI/bar elements.
- Measured in Chromium at 1440×1024 with 30 columns: 50k-row switch times are Kanban 51 ms, Gantt 5 ms, Dashboard 125 ms, Gallery 5 ms; switching back to the table re-renders only the virtual viewport.

### 10. In-Sheet AI Assist

- The `⌘J` panel is no longer a local placeholder. `sheet_web` sends `sheet.ask_ai` (request id, sheet path, base revision, prompt, selection, active view, bounded history) to the Swift bridge; `BrainClient.streamSheetAssist` calls `POST /api/sheet/assist` and streams `meta` / `status` / `delta` / `done` / `error` SSE events back as `sheet.ai_meta` / `sheet.ai_status` / `sheet.ai_chunk` / `sheet.ai_done` / `sheet.ai_error`.
- The endpoint reads the canonical table from `SheetStore` rather than trusting client rows, injects a bounded L3 anchor (`path`, `title`, current `revision`, columns, sample rows, selection), applies `redact_secrets`, and reuses the shared inline-assist memory/skill/tool loop with `surface_kind="sheet"` and forced tool availability.
- The sheet system prompt requires modifications to go through `sheet_propose_diff` with stable `row_id` / `column_id` and the current `base_revision`; completed proposal tools set `diff_staged`, and the web panel then refreshes the existing proposal drawer. The AI never writes the table directly.
- Current boundary: there is no cancel button or per-turn cancellation for the sheet panel yet; `sheet_propose_diff` may trigger the existing tool-approval flow depending on risk policy.

### 11. Direct Editing & Field Configuration

- Manual edits use a single write bridge: `sheet.save_ops` → Swift `BrainClient.writeSheet` → `PUT /api/sheet` with the payload's current `base_revision`. Successful writes reload the authoritative table; 409 conflicts reload the latest revision and surface a retry message.
- The grid supports in-place editing for text, long text, select, multi-select, date, number, currency, and checkbox cells. Formula and AI columns stay read-only because no evaluator/generator is attached. Currency edits preserve decimal strings rather than converting to floating point.
- Row creation inserts an empty row (kanban lane creation pre-fills the group field); row deletion is confirmed and relies on the server snapshot before the destructive op. Field configuration supports add/edit/delete, type changes, select options, and formula text, all through the same `save_ops` path.
- Boundary: deleting a column does not sanitize saved view filters that referenced it; formula text is stored but not evaluated; AI-column batch fill is still absent.

### 12. CSV / XLSX User Entry

- The Workspace sheet list exposes a native data menu: import CSV/TXT/XLSX/XLSM through `NSOpenPanel`, and export the selected sheet as CSV or XLSX through `NSSavePanel`.
- Import sends multipart form data to `POST /api/sheet/import` with the original filename and title; the 32 MB client cap mirrors the server cap. On success the sheet index refreshes, the new path is selected, and the authoritative payload loads.
- Export calls `GET /api/sheet/export?path=...&format=csv|xlsx`, then writes the returned bytes to the chosen destination with an atomic write. Errors and successes appear as a dismissible inline notice in the sheet list.
- Boundary: the menu exports the full table, not the current filtered view; import uses the server's first-sheet/header/type-inference behavior and does not expose `sheet_name` selection yet.

### 13. Formula Columns

- Formula columns are derived, not canonical data. `evaluate_formulas` uses a restricted Python AST allowlist and never executes arbitrary code; supported expressions include `{列名}` / column-id references, arithmetic/comparison/boolean operators, `IF`, `IFERROR`, `COALESCE`, `SUM`, `AVG`, `MIN`, `MAX`, `ROUND`, `ABS`, `CONCAT`, `LEN`, `UPPER`, `LOWER`, `CONTAINS`, and `ISEMPTY`.
- Formula values are recomputed on every `read_table` for API, `sheet_read`/`sheet_query`, exports, and indexing. Canonical writes strip formula cell values, and `update_cells` rejects direct writes to formula columns. Formula errors render as `#ERROR`.
- Empty formula columns remove stale stored values. Formula-to-formula dependencies are evaluated in bounded passes; independent formulas take one pass. Measured at 50k rows: ~141 ms for two independent formulas, ~451 ms for a two-step dependency chain.
- Boundary: no column-range aggregates (e.g. `SUM({金额})` across rows), date functions, lookup/rollup, or AI-column generation yet; formula text is authored through the field drawer but not evaluated in the browser.

### 14. AI Column Batch Fill

- `POST /api/sheet/ai_fill` fills an `ai` column through the active LLM (preferring the `fast_utility` slot when configured, with JSON mode). The column-level rule comes from `column.ai.prompt` / `instruction` / `rule`, with a generic fallback.
- The server selects empty AI cells by default (or the explicitly selected row IDs), caps the batch at 20 rows by default / 50 maximum, sends a bounded schema + row JSON prompt, parses a strict `{row_id, value}` JSON array (also tolerates fenced JSON and row-id maps), and validates every row ID against the server snapshot.
- Generated values are staged as a revision-checked `update_cells` proposal; nothing is written directly. The web field drawer has an AI prompt field and a per-column “生成” action; completion refreshes the existing proposal drawer.
- Boundaries: one non-streaming LLM call per batch, no row-by-row retry/concurrency control, no cost preview, and no overwrite switch in the UI yet (the API supports `overwrite` for selected/non-empty rows).

### 15. Relation Columns, Lookup & Rollup

- `relation` columns store target `row_id` values and a `relation: {table_path, display_column}` config. `lookup` / `rollup` columns are derived from a relation: lookup projects a target field, rollup aggregates `sum` / `avg` / `min` / `max` / `count`.
- Relation resolution is server-side and cycle-safe. Missing/cyclic target tables degrade to empty targets/lookup values rather than crashing. Relation targets are returned in `/api/sheet` as `relation_targets[column_id]`, prioritized for referenced rows and capped at 1000 entries to bound the web payload.
- Relation cells render target display labels and edit through a target-row picker in the grid. Lookup/rollup values are recomputed on read like formulas, stripped from canonical writes, and rejected for direct cell writes. CSV/XLSX export replaces relation row IDs with display labels; lookup/rollup export computed values.
- The field drawer configures relation target table/display column, lookup relation/target columns, and rollup aggregate. Target-table paths are currently free-text (not a cross-sheet picker), the grid picker is single-select, and cross-table dashboard aggregation is not yet included.

### 16. Saved View CRUD & Configuration

- Saved views remain additive records inside `.qtable.json` `views[]`. `set_view` upserts by `view_id`; `delete_view` removes by id and rejects unknown ids. Deleting the last view is blocked in the UI.
- The view bar now exposes `+` (new view) and `⋯` (manage views). The view drawer edits name, presentation type (table/kanban/gantt/dashboard/gallery), group column, title column, Gantt start/end, measure, and card fields. Existing filters are preserved when editing.
- Saving writes through `sheet.save_ops` → `PUT /api/sheet` with optimistic locking; the active view and render mode switch to the saved view after reload. Repository/path locking is unchanged.
- Boundary: no view duplication or drag-reordering; hidden-column persistence is still absent, and target columns are selected from the current table only.

### 17. Script Approval & Run History

- Script/recipe content is hashed with SHA-256. Saving through `save_script` / `save_recipe` is an explicit approval event and records `approved_hash = content_hash`; an external edit changes the content hash without changing the approved hash, so the script becomes `needs_approval`.
- `sheet_run_script` rejects unapproved content with `status="blocked"` and `error_code="needs_approval"`; `POST /api/sheet/scripts/approve` re-approves by hash. The Script Runner shows a warning, disables Run, and exposes an Approve action.
- Each run records `last_run_at`, `last_status`, `last_duration_ms`, `last_summary`, `run_count`, and the last 10 run summaries (including proposal id/error) in the script/recipe metadata. The drawer shows the latest status and duration.
- Boundary: there are still no scheduled runs or concurrent batch cancellation. Approval is per local hash, not a cryptographic signature.

### 18. Cell Annotations

- Annotations live on each row as `annotations: [{column_id, kind, note}]`; `annotate_cells` appends a note (empty notes rejected, 2000-character cap, 200 annotations per row), and `delete_annotation` removes by index or by column.
- The grid shows a warm dot on annotated cells; the row detail drawer lists notes under their field, adds notes through a column select + textarea, and deletes individual notes. All changes use `sheet.save_ops` with optimistic locking and the authoritative reload.
- Boundary: annotations are free text only (no mentions/threads/attachments), and deleting a column does not remove its historical annotations until the row is normalized by the next canonical write.

### 19. Attachment Cells & Local Assets

- Attachment cells store an array of `{asset_id, name, size, mime}` objects. Files live under `sheets/.assets/<asset_id>/<safe-name>` with a metadata sidecar, a 50 MB cap, UUID ids and filename sanitization.
- `POST /api/sheet/asset` uploads multipart bytes (loopback-only); the HTTP security gate explicitly allowlists multipart for `/api/sheet/asset` and `/api/sheet/import` in addition to `/api/artifacts`. `GET /api/sheet/asset/{asset_id}` serves the bytes with the stored MIME/name. The macOS bridge opens the native picker, uploads through `BrainClient`, and sends the asset metadata back to the web; opening downloads to a temp file and hands it to `NSWorkspace`.
- The grid renders attachment names, the row drawer lists chips with size/open/remove actions, and adding/removing uses `update_cells` with the current row value. CSV/XLSX export writes attachment names rather than asset ids.
- Boundary: assets are local-only, are not virus-scanned or content-previewed, and opening copies to a temp directory. There is no orphan-asset garbage collector yet; removal only detaches the asset from the cell.

### 20. Kanban & Gantt Drag Interactions

- Kanban cards are draggable when the surface is editable. Dropping a card on another lane writes the lane value to the view's group column through `update_cells`; select values stay strings, checkboxes become booleans, and multi-select lanes write a single-element array. Dropping onto the current lane/value is a no-op.
- Gantt bars support horizontal pointer dragging. The pointer delta is mapped to days across the rendered month range, clamped to the range, and committed as ISO date values for the start/end columns through `update_cells`. If only one date column is configured, only that column is written. A short suppression window prevents the subsequent click from opening the row drawer.
- Both interactions require an editable surface, reuse optimistic locking and the authoritative host reload, and never mutate in-memory rows directly. Visual drag state is local until save.
- Boundary: no card multi-select/reorder, no lane reordering, no Gantt resize handles, dependency links, or undo grouping. Moving a bar shifts both dates but does not change duration.

### 21. Multi-Cell Editing, Undo & View Filters

- The grid supports an anchor/focus range selection via drag, Shift-click and Shift+arrow keys. Copy/cut emit TSV; paste maps a clipboard matrix from the active cell, coerces values per column type, skips derived columns, and writes one `update_cells` op. Delete/Backspace clears editable cells in the range.
- Cell edits, bulk paste/cut/clear, Kanban moves, Gantt shifts, and attachment add/remove record inverse `update_cells` ops in a bounded undo/redo stack. Save success pushes the entry; failure restores the stack; `⌘Z` / `⇧⌘Z` and toolbar buttons replay the inverse/forward ops through the normal optimistic-lock path. Structural ops (row/field/view/annotation/script) are not yet in the undo stack.
- Saved views now persist a `sort` object and a filter list. The view drawer edits column/operator/value rows and one sort column/direction; applying a view restores both filters and grid sort.

### 22. Table Lifecycle

- `POST /api/sheet/create` creates a titled empty table with a `名称` text column and a unique Unicode-safe path; `DELETE /api/sheet?path=...` moves the table into `sheets/.trash/` and removes its FTS/link index. The Workspace sheet menu exposes create/delete with native dialogs and refreshes the list.
- Deletion is recoverable only by manually restoring the trashed file; there is no undo, trash UI, or cascade cleanup for bound scripts/assets yet.

### 23. Script Code Editor

- Script list responses include source code. The Script Runner can create/edit table-bound scripts in a code textarea, save through `sheet.save_script`, and delete through `sheet.delete_script`; recipes remain run/approve/promote/delete only.
- Saving goes through the existing AST precheck and records a fresh approved hash. The editor does not provide autocomplete, linting, version history, or a recipe code editor.

### 24. Real-App Acceptance (2026-12-03)

- Installed `/Applications/Qimingxing.app` was rebuilt from this branch and exercised through the real `WKWebView` with a three-row, nine-column table. Verified: field add/edit (select/currency/date/long_text/formula), row add, cell editing, undo/redo, TSV range copy/paste plus undo, saved filtered/sorted view, Kanban/Gantt/Dashboard/Gallery rendering, Gantt bar drag shifting both ISO dates, script create/run/proposal accept, attachment chip/open via `NSWorkspace`, table create/delete, and CSV export.
- Finding 1 (fixed): the HTTP security gate only allowed multipart bodies for `/api/artifacts`, so real attachment uploads and CSV/XLSX imports returned 415 even though the route unit tests passed. `/api/sheet/asset` and `/api/sheet/import` are now allowlisted, with a `create_app`-level regression test.
- Finding 2 (fixed): a native `<select>` cell editor in `WKWebView` could close its popup without blurring the editor first, so the value was not committed until another host reload. The editor now commits on `change` as well as `blur`, covered by a Vitest DOM regression.
- Kanban HTML5 drag events could not be synthesized by the accessibility automation harness; the lane math and `update_cells` path remain covered by web logic and the Gantt pointer-drag acceptance. The native attachment picker opened correctly, but the background accessory app's panel could not be driven by the harness to select a file; the upload endpoint itself was verified with HTTP 201 after the security-gate fix.
- Test status after fixes: 571 pytest passed, 1 skipped; 174 XCTest passed; 38 Vitest passed; bundle 156.12 KB raw / 41.28 KB gzip.

## Phased Implementation Plan (Aligned with 32-Screen Stitch v2.1 Suite)

- **Phase 0 (Completed, b9ea465)**: `WorkspaceRootView.swift` was split into `WorkspaceRootView.swift` plus six cohesive extension files (`+SidebarAndQuickJump`, `+Timeline`, `+ThreadDetail`, `+TodayAndEmptyStates`, `+TaskAndArtifactDetail`, `+WikiLiveDoc`). No further split is required.
- **Phase 1a (Brain Foundation, this iteration)**: additive `surface.context_changed` sheet fields; `SurfaceBroker` / `format_l3_context` / `turns.py` generalization; read-only `SheetStore` with canonical revision and path guards; `sheet_read` + `sheet_query`; `ROUTER_TOOL_NAMES` / Worker pack registration; `protocol.schema.json` regeneration; regression tests. No Swift or Web changes yet.
- **Phase 1b-1 (Completed, this iteration)**: `sheet_web/` Vite single-file scaffold, virtual scrolling grid, sticky header/first column, search/sort/view filters, row-detail/field/AI drawers, `QMXSheet` bridge contract, 1k/10k/50k fixtures, committed `Resources/LiveSheetTable/index.html`, and the 250 KB raw gate. Measured in headless Chrome at 1280×800: 40.3 KB raw / 12.9 KB gzip; 10k search ~0.19 s (including 160 ms debounce), sort ~0.07 s; 50k load ~0.13 s; 26 DOM rows.
- **Phase 1b-2 (Implemented, this iteration)**: read-only `GET /api/sheet` + `GET /api/sheet/index` (loopback-only, `SheetStore` path guards), `LiveSheetSurfaceBridge`, macOS handshake adds `live_sheet`, Workspace sheet list + `WorkspaceSmartTablePane`, loading real `.qtable.json`, `sheet.open` / `sheet.focus_row`, and `sheet.context_changed` forwarding. `WKWebView` performance re-measurement is still pending.
- **Phase 1b-3 (Implemented, this iteration)**: `WorkspaceContextRef` + `context_refs` on `input.text` / `input.action`; `WorkspaceContextAssembler` with bounded L3 injection and server-side path validation; QuickEntry `@` picker, context strip and ref removal; promote/append preview drawer (live doc, new sheet, append to existing sheet). Actual table write and column mapping are implemented in Phase 3b.
- **Phase 1c-1 (Implemented, this iteration)**: `SheetStore.save_table` / `apply_ops` with optimistic locking, atomic writes and `.snapshots` retention; `PUT /api/sheet` (full table or ops); SQLite `sheet_proposals`; `sheet_propose_diff`; proposal list/apply/reject API.
- **Phase 1c-2a (Implemented, this iteration)**: CSV/XLSX import & export; `POST /api/sheet/import` + `GET /api/sheet/export`; `memory_fts` sheet rows (`item_type='sheet'`) and cell `[[wikilink]]` links (`relation='sheet_wikilink'`).
- **Phase 1c-2b (Implemented, this iteration)**: `sheet_web` AI proposal drawer with per-proposal Accept/Reject; host bridge `sheet.proposals` / `sheet.refresh_proposals` / `sheet.apply_proposal` / `sheet.reject_proposal`; accepting a proposal calls the proposal apply API and reloads the table.
- **Phase 2a (Implemented, this iteration)**: `SheetScriptStore` for `sheets/<slug>.scripts/` + `sheets/_recipes/`; `sheet_script_save` / `sheet_run_script`; Seatbelt execution against a read-only snapshot; `output_diff.json` validation into proposals; script/recipe HTTP list/save/run; `sheet_web` Script Runner drawer with column-signature matching.
- **Phase 2b (Implemented, this iteration)**: multi-select batch queue for scripts/recipes, per-script parameter editors, `sheet.promote_script` host message and `POST /api/sheet/scripts/promote`, and result preview with `summary_text`, `chart_count`, and up to 3 inline chart images (PNG/JPEG/WebP/SVG data URLs, 1 MB total cap) rendered in the Script Runner drawer.
- **Phase 2c (Implemented, this iteration)**: in-sheet `⌘J` AI assist wired end-to-end: `sheet.ask_ai` bridge request, `POST /api/sheet/assist` SSE with server-sourced sheet L3, shared inline-assist tool loop, `sheet.ai_*` streaming messages, proposal refresh on `diff_staged`, and a streaming assistant bubble in the web panel.
- **Phase 3 (Implemented, this iteration)**: pure frontend view renderers over the same canonical table schema: Kanban Swimlane (Screen 11), Gantt Timeline (Screen 12), Summary Dashboard (Screen 13), and Gallery & Lineage (Screen 14). A render-mode bar switches presentation independently of saved views; each renderer uses the active view filters/search and degrades to an explicit empty state when its required columns are absent.
- **Phase 3b (Implemented, this iteration)**: QuickEntry "新建智能表 / 追加至现有表" now writes through `PUT /api/sheet`. New sheets are built from the parsed Markdown table (or a single `内容` text column), with deterministic slug collision handling and type inference; appends map exact column names, add missing columns, insert rows with the target `base_revision`, and refresh the workspace sheet index/active payload. The drawer now shows busy/success/error states instead of the old preview-only note.
- **Phase 3c (Implemented, this iteration)**: direct human editing and field configuration. The grid supports in-place editing for text/select/date/number/currency/checkbox/multi-select cells, add-row, and confirmed delete-row; the field drawer supports add/edit/delete, type/options/formula changes. All writes use `sheet.save_ops` with optimistic locking, host-side `writeSheet`, authoritative reload, and conflict recovery; AI/formula columns remain read-only.
- **Phase 3d (Implemented, this iteration)**: CSV/TXT/XLSX/XLSM import and CSV/XLSX export from the Workspace sheet list. Import uses `NSOpenPanel` + multipart upload, refreshes the index and selects the new table; export uses `NSSavePanel` + atomic write of the backend export bytes; inline success/error notices cover both paths.
- **Phase 4a (Implemented, this iteration)**: safe formula columns. `brain/sheet/formula.py` compiles a restricted AST, supports column references and common scalar functions, recomputes on read for API/tools/exports/indexing, strips derived values from canonical writes, rejects direct formula-cell writes, and renders `#ERROR` for invalid formulas. The field drawer already accepts formula text; formula cells remain read-only in the grid.
- **Phase 4b (Implemented, this iteration)**: AI column batch fill. `POST /api/sheet/ai_fill` sends a bounded table snapshot to the LLM, parses strict row-id/value JSON, and stages an `update_cells` proposal for review. The field drawer exposes an AI prompt and per-column “生成” action; the host bridge returns proposal/fill counts and the web refreshes the proposal queue.
- **Phase 4c (Implemented, this iteration)**: relation columns plus lookup/rollup. Relation targets are resolved server-side with cycle/missing-table degradation, returned as bounded `relation_targets`, rendered/edited by target display label, and exported as labels. Lookup/rollup values are derived on read, stripped from canonical writes, and direct writes are rejected; the field drawer configures relation/lookup/rollup fields.
- **Phase 4d (Implemented, this iteration)**: saved view CRUD and configuration. The web view bar adds new/manage actions; the view drawer edits name, presentation type, grouping/title/Gantt/measure columns and card fields; `set_view` upserts and `delete_view` removes through optimistic-locked `sheet.save_ops`, with the last view protected from deletion.
- **Phase 4e (Implemented, this iteration)**: script hash approval and run history. Saving approves the content hash; external edits require `POST /api/sheet/scripts/approve`; unapproved scripts are blocked from running. Each run records status/duration/summary and the last 10 runs, surfaced in the Script Runner with an Approve action.
- **Phase 4f (Implemented, this iteration)**: cell annotations. `annotate_cells` / `delete_annotation` are validated and optimistic-locked; the grid marks annotated cells and the row detail drawer adds, lists, and deletes notes per field.
- **Phase 4g (Implemented, this iteration)**: attachment cells and local assets. A 50 MB-capped `.assets` store, loopback upload/download API, native file picker/upload/open bridge, attachment chips in the row drawer, and name-only CSV/XLSX export.
- **Phase 4h (Implemented, this iteration)**: Kanban cross-lane drag and Gantt bar drag. Drops write group values and dragged bars write shifted ISO dates through `update_cells`, with range clamping, read-only guards, click suppression, and authoritative reload.
- **Phase 4i (Implemented, this iteration)**: multi-cell range selection, TSV copy/cut/paste, Delete clearing, and a bounded undo/redo stack for cell-level and drag/attachment changes; saved views now persist filters and sort with an editor.
- **Phase 4j (Implemented, this iteration)**: table create/delete APIs plus Workspace menu dialogs; deletion moves files to `sheets/.trash` and clears the index.
- **Phase 4k (Implemented, this iteration)**: Script Runner create/edit/delete for table scripts, with source code in the script payload and save/delete bridge actions.

## Consequences

- Keeps `PROTOCOL_VERSION = "1.0"` with zero breaking changes to existing macOS v1.9.0 clients. Adding static tools changes the prompt prefix once on upgrade, then remains stable.
- Preserves L0/L1 KV prefix cache stability via static tool schemas and bounded L3 context injection; sheet and doc contexts coexist in the same L3 tail.
- Reuses Seatbelt `python_sandbox` fail-closed isolation so persisted table scripts never gain network or out-of-sandbox disk access; declared `pandas`/`numpy` dependencies increase install size and CI time, so they must be covered by sandbox tests.
- Establishes `sheet_web/` alongside `editor_web/` as portable offline WebView bundles reusable on Windows `WebView2`.
- `sheets/` stays outside `WikiStore` page roots, so `.qtable.json` files never pollute Markdown FTS/index/listing behavior.
- Deliverables must include `protocol.schema.json` regeneration, a `docs/current/protocol-sheet.md` (or an extended `docs/current/protocol-surface.md`), and corresponding `GLOSSARY.md` entries for AI Smart Table, Table Recipe, Sheet Proposal, and Context Ref.
