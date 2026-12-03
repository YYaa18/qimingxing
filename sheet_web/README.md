# Qimingxing AI Smart Table (`sheet_web`)

Offline single-file web bundle for the `live_sheet` surface. It is loaded by
`WKWebView.loadFileURL` (and future Windows `WebView2`) and builds into:

```
shell_macos/Sources/QimingxingUI/Resources/LiveSheetTable/index.html
```

The built `index.html` is committed; CI does not require Node. The Python test
`tests/test_sheet_web_bundle.py` enforces the 250 KB **raw** budget.

## Development

```bash
cd sheet_web
npm install
npm run dev          # default 1k rows × 30 columns
npm run dev -- --host 127.0.0.1
```

Local previews accept query parameters:

- `?rows=10000&cols=30` — performance fixture (max 100k rows / 60 columns)
- `?rows=50000` — large-table path (the notice starts above 50k)
- Theme follows the system appearance; hosts override it with `sheet.set_theme`

## Build & verify

```bash
npm run typecheck
npm test
npm run build
cd ..
.venv/bin/python -m pytest -q tests/test_sheet_web_bundle.py
```

`npm run build` uses Vite + `vite-plugin-singlefile` and writes one
self-contained `index.html` to the SPM resource directory. `Package.swift`
copies `Resources/LiveSheetTable` into the app bundle.

## Bridge contract (v1)

Swift → JS (`window.QMXSheet.receive(message)`):

- `sheet.load`: `{sheet_path, title, revision, schema: {columns}, views, rows, relation_targets?, active_view?, theme?, read_only?}`
- `sheet.set_theme`: `{theme: "light" | "dark"}`
- `sheet.mark_saved`: `{revision}`
- `sheet.focus_row`: `{row_id}`
- `sheet.set_view`: `{view_id}`
- `sheet.set_read_only`: `{read_only}`
- `sheet.proposals`: `{proposals: [{proposal_id, sheet_path, base_revision, summary, ops, created_at, expires_at, status}]}`
- `sheet.proposal_result`: `{proposal_id, ok, message}`
- `sheet.scripts`: `{scripts: [...], recipes: [...]}`
- `sheet.script_result`: `{ok, message, metadata}` (`metadata` may include `summary_text`, `chart_count`, `charts`)
- `sheet.ai_meta`: `{request_id, facts_count, memories_count, wiki_count, tools_enabled}`
- `sheet.ai_status`: `{request_id, status, tool, label}`
- `sheet.ai_chunk`: `{request_id, text}`
- `sheet.ai_done`: `{request_id, text, diff_staged}`
- `sheet.ai_error`: `{request_id, message}`
- `sheet.save_result`: `{ok, message, revision}`
- `sheet.ai_fill_result`: `{ok, message, proposal_id, filled}`
- `sheet.attachment_picked`: `{ok, message, row_id, column_id, asset}`
- `sheet.attachment_result`: `{ok, message}`

JS → Swift (`window.webkit.messageHandlers.qmxSheet.postMessage(message)`):

- `sheet.ready`: `{}`
- `sheet.context_changed`: `{sheet_path, sheet_title, sheet_revision, active_view, dirty, sheet_schema, sheet_selection: {row_ids, column_ids, cell_range, selected_text}, sample_rows (≤ 8), bound_scripts}`
- `sheet.ask_ai`: `{request_id, sheet_path, base_revision, prompt, selection, sample_rows, active_view, history}`
- `sheet.refresh_proposals`: `{sheet_path}`
- `sheet.apply_proposal`: `{proposal_id}`
- `sheet.reject_proposal`: `{proposal_id}`
- `sheet.refresh_scripts`: `{sheet_path}`
- `sheet.run_script`: `{sheet_path, base_revision, script_id?, recipe_slug?, timeout_sec?, parameters?}`
- `sheet.promote_script`: `{sheet_path, script_id, recipe_slug, expected_columns}`
- `sheet.save_ops`: `{sheet_path, base_revision, ops}`
- `sheet.ai_fill`: `{sheet_path, base_revision, column_id, row_ids, limit}`
- `sheet.approve_script`: `{sheet_path, script_id?, recipe_slug?}`
- `sheet.save_script`: `{sheet_path, script_id, name, code, description, expected_columns}`
- `sheet.delete_script`: `{sheet_path, script_id?, recipe_slug?}`
- `sheet.pick_attachment`: `{sheet_path, row_id, column_id}`
- `sheet.open_attachment`: `{asset_id, name}`

`sheet.context_changed` is debounced (260 ms) and is the payload the Swift
`LiveSheetSurfaceBridge` will forward as Protocol `surface.context_changed`
with `surface_type: "live_sheet"`.

## Multi-view renderers (Phase 3)

The web surface renders four additional views over the same in-memory
`.qtable.json` payload. Switching views never writes the table and never
changes the canonical model:

- **Kanban swimlanes** — groups by the first `select` / `multi_select` /
  `checkbox` column (or `view.group_by`), shows option lanes, per-lane measure
  totals and up to 40 cards per lane.
- **Gantt timeline** — uses `view.start_column` / `view.end_column`, falling
  back to date columns with 开始/start and 结束/截止/end hints; renders a
  month grid, grouped bars, today marker and an 18-month cap.
- **Summary dashboard** — 4 KPI cards (record count + numeric totals/averages
  + group count), a group distribution and a top-6 ranking by the first
  currency/number measure.
- **Gallery & lineage** — cards for the first 120 rows plus a lineage rail
  showing document/relation/formula/AI upstreams, current values and
  downstream views/doc links.

Views may persist optional fields in `views[]`: `group_by`, `title_column`,
`description_column`, `start_column`, `end_column`, `measure_column`,
`card_fields`. All renderers degrade to an explicit empty state when the
required column type is missing. Rendering uses the grid's current filtered and
searched row set, so switching views preserves the active view filters and
search.

## Budgets & measured baseline

- Code bundle: ≤ **250 KB raw** (`wc -c`); current build is **~156 KB raw /
  ~41 KB gzip**.
- Interactive editing: 10k rows × 30 columns, open < 1.5 s, scroll 60 fps,
  filter < 300 ms.
- Read/query: 50k rows; above 50k, use filters/views/scripts/export.
- Grid must remain virtualized: only the visible viewport plus overscan is in
  the DOM. Alternative views cap rendered cards/bars (Kanban 40/lane, Gantt
  300 rows, Gallery 120 cards) and always show a truncation notice.

Headless Chrome, 1280×800, 30 columns:

| Fixture | Load (first row) | Search | Sort | DOM rows |
| :--- | :--- | :--- | :--- | :--- |
| 10k | ~0.10 s | ~0.19 s (incl. 160 ms debounce) | ~0.07 s | 26 |
| 50k | ~0.13 s | — | — | 26 |
| 60k | ~0.12 s | — | — | 25 + large-table notice |

Alternative-view switch time (Chromium, 1440×1024, 30 columns):

| Fixture | Kanban | Gantt | Dashboard | Gallery |
| :--- | ---: | ---: | ---: | ---: |
| 10k | 18 ms | 5 ms | 18 ms | 6 ms |
| 50k | 51 ms | 5 ms | 125 ms | 5 ms |

These are fixture-level numbers (generation + render), not yet `WKWebView`
measurements.

## Scope notes

The grid supports local search/sort/selection, in-place cell editing, add/delete
rows, field add/edit/delete, row detail, the four Phase 3 presentation views, an
in-sheet `⌘J` AI panel backed by the `/api/sheet/assist` SSE endpoint, an AI
proposal drawer with per-proposal Accept/Reject, and a Script Runner drawer for
persisted table scripts/recipes. Manual edits and field changes are sent as
`sheet.save_ops` to the host, which calls `PUT /api/sheet` with the current
`base_revision`; successful writes reload the authoritative payload. The Brain
owns the write/sandbox path (`PUT /api/sheet`, proposal APIs, `sheet_run_script`),
and the AI panel creates proposals through `sheet_propose_diff` rather than
writing directly. Formula columns are evaluated server-side and returned as
read-only values. AI columns can be batch-generated from the field drawer; the
result is staged as a proposal rather than written directly. Relation cells
render target display labels and edit through a target picker; lookup/rollup
columns are computed server-side and remain read-only. Saved views can be
created, edited, and deleted through the view bar; configuration is written via
`sheet.save_ops` (`set_view` / `delete_view`). Script/recipe content is
hash-approved; externally edited scripts are blocked until the Approve action
runs, and the drawer shows the latest run status/duration and run count.
Annotated cells show a warm dot; the row detail drawer adds, lists, and deletes
per-field notes through `annotate_cells` / `delete_annotation`. Attachment cells
store local asset metadata; the native bridge uploads through
`POST /api/sheet/asset`, lists chips with size/open/remove actions, and exports
filenames instead of asset ids. Editable Kanban cards can be dragged across
lanes, and Gantt bars can be dragged horizontally to shift their ISO date range;
both commit through `update_cells` and refresh from the host. The grid supports
range selection, TSV copy/cut/paste, Delete clearing, and a bounded undo/redo
stack for cell-level operations. Saved views persist filters and one sort rule;
table scripts can be created, edited, and deleted from the Script Runner.
