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
- UI 设计基准：`.stitch/designs/*.html`（32 份 DESIGN_V2 导出；编号、Stitch ID、本地路径见 `.stitch/DESIGN.md` 与 `.stitch/metadata.json`）。这些 HTML 依赖 Tailwind Play CDN 与 Google Fonts，联网可渲染；离线时作为源码级数值参考。
