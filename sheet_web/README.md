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

## Bridge contract (v1, Phase 1b-1)

Swift → JS (`window.QMXSheet.receive(message)`):

- `sheet.load`: `{sheet_path, title, revision, schema: {columns}, views, rows, active_view?, theme?, read_only?}`
- `sheet.set_theme`: `{theme: "light" | "dark"}`
- `sheet.mark_saved`: `{revision}`
- `sheet.focus_row`: `{row_id}`
- `sheet.set_view`: `{view_id}`
- `sheet.set_read_only`: `{read_only}`
- `sheet.proposals`: `{proposals: [{proposal_id, sheet_path, base_revision, summary, ops, created_at, expires_at, status}]}`
- `sheet.proposal_result`: `{proposal_id, ok, message}`
- `sheet.scripts`: `{scripts: [...], recipes: [...]}`
- `sheet.script_result`: `{ok, message, metadata}`

JS → Swift (`window.webkit.messageHandlers.qmxSheet.postMessage(message)`):

- `sheet.ready`: `{}`
- `sheet.context_changed`: `{sheet_path, sheet_title, sheet_revision, active_view, dirty, sheet_schema, sheet_selection: {row_ids, column_ids, cell_range, selected_text}, sample_rows (≤ 8), bound_scripts}`
- `sheet.ask_ai`: `{prompt, selection, sample_rows}`
- `sheet.refresh_proposals`: `{sheet_path}`
- `sheet.apply_proposal`: `{proposal_id}`
- `sheet.reject_proposal`: `{proposal_id}`
- `sheet.refresh_scripts`: `{sheet_path}`
- `sheet.run_script`: `{sheet_path, base_revision, script_id?, recipe_slug?, timeout_sec?}`

`sheet.context_changed` is debounced (260 ms) and is the payload the Swift
`LiveSheetSurfaceBridge` will forward as Protocol `surface.context_changed`
with `surface_type: "live_sheet"`.

## Budgets & measured baseline

- Code bundle: ≤ **250 KB raw** (`wc -c`); current build is **~40.4 KB raw /
  ~13 KB gzip**.
- Interactive editing: 10k rows × 30 columns, open < 1.5 s, scroll 60 fps,
  filter < 300 ms.
- Read/query: 50k rows; above 50k, use filters/views/scripts/export.
- Grid must remain virtualized: only the visible viewport plus overscan is in
  the DOM.

Headless Chrome, 1280×800, 30 columns:

| Fixture | Load (first row) | Search | Sort | DOM rows |
| :--- | :--- | :--- | :--- | :--- |
| 10k | ~0.10 s | ~0.19 s (incl. 160 ms debounce) | ~0.07 s | 26 |
| 50k | ~0.13 s | — | — | 26 |
| 60k | ~0.12 s | — | — | 25 + large-table notice |

These are fixture-level numbers (generation + virtual render), not yet
`WKWebView` measurements; Phase 1b-2 should repeat them in the app shell.

## Scope notes

The grid supports local search/sort/selection, row detail, field list, an AI
proposal drawer with per-proposal Accept/Reject, and a Script Runner drawer for
persisted table scripts/recipes. The Brain owns the write/sandbox path
(`PUT /api/sheet`, proposal APIs, `sheet_run_script`); direct cell editing is
still future work.
