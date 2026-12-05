## Agent skills

### Issue tracker

Issue 与 spec 以 GitHub issues 形式存放在 `YYaa18/qimingxing`，统一用 `gh` CLI 操作。见 `docs/agents/issue-tracker.md`。

### Triage labels

沿用五个默认标签：`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`。见 `docs/agents/triage-labels.md`。

### Domain docs

单上下文（single-context）：根目录 `GLOSSARY.md` + `docs/adr/`。见 `docs/agents/domain.md`。

## Navigation pointers

- 搜索源码时排除 `shell_macos/.build` 与 `.venv`（macOS 壳源码位于 `shell_macos/Sources/`）。
- 修改工具执行上下文（`ToolExecutionContext`）或运行时能力派发时，需同步核对前台 Turn（`brain/hub/turns.py`）与后台 Worker（`brain/worker_runner.py` + `brain/main.py` 回调注入）两条独立入口。
- Review 阶段同步核对 `CODING_STANDARDS.md`。
- Trace 可观测：修改执行链、Ticket、Verifier、Git 或 Trace API 前先读 `docs/agents/trace-observability.md`；主链禁止同步落盘/逐 Token 埋点，SQLite 是完整事实源。
- UI 组件资产：修改或新增 UI 前先查 `ui-catalog/AI_INDEX.md`（简明索引）或运行 `python3 scripts/ui_catalog.py show <id>`；可视化目录为 `ui-catalog/catalog.html`。登记契约与预览可信度见 `docs/agents/ui-catalog.md`。
- UI 设计基准：当前产品实现以 `ui-catalog/catalog.json` 登记的源码和 `design-tokens.json` 为准；`.stitch/designs/*.html`（32 份 DESIGN_V2 导出）是 v2.1 历史设计参考，不是 v3 当前组件规范。编号、Stitch ID、本地路径见 `.stitch/DESIGN.md` 与 `.stitch/metadata.json`。这些 HTML 依赖 Tailwind Play CDN 与 Google Fonts，联网可渲染；离线时作为源码级数值参考。
