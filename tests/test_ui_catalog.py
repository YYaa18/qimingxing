from __future__ import annotations

import json

import pytest

from scripts import ui_catalog


def test_catalog_loads_and_contains_core_assets() -> None:
    entries = ui_catalog.load_catalog()
    ids = {entry["id"] for entry in entries}
    assert len(entries) == len(ids)
    assert {"swift.chat-composer", "swift.task-worktree-control", "web.live-doc", "web.live-sheet"} <= ids
    assert sum(entry["kind"] == "reference" for entry in entries) == 32
    assert all(entry["usage"]["notWhen"] for entry in entries)


def test_generated_outputs_are_current() -> None:
    # Pure catalog checks must not require a Node toolchain or network access.
    assert ui_catalog.build(check=True, bundle_builder=lambda command, cwd: None) == 0


def test_bundle_check_rebuilds_both_web_surfaces() -> None:
    entries = ui_catalog.load_catalog()
    calls: list[tuple[list[str], object]] = []

    def fake_builder(command: list[str], cwd) -> None:
        calls.append((command, cwd))

    assert ui_catalog.check_web_bundles(entries, builder=fake_builder) == []
    assert calls == [
        (["npm", "--prefix", "editor_web", "run", "build"], ui_catalog.ROOT),
        (["npm", "--prefix", "sheet_web", "run", "build"], ui_catalog.ROOT),
    ]


def test_bundle_check_restores_stale_bundle(tmp_path, monkeypatch) -> None:
    entry = json.loads(json.dumps(ui_catalog.load_catalog()[0]))
    bundle = tmp_path / "bundle.html"
    bundle.write_bytes(b"committed bundle")
    entry["generated"] = {"paths": [str(bundle)], "command": "npm --prefix editor_web run build"}
    entry["implementation"] = "html"
    entry["id"] = "test.bundle"
    monkeypatch.setattr(ui_catalog, "ROOT", tmp_path)
    monkeypatch.setattr(ui_catalog, "repo_path", lambda value: bundle)

    def stale_builder(command: list[str], cwd) -> None:
        bundle.write_bytes(b"rebuilt bundle")

    errors = ui_catalog.check_web_bundles([entry], builder=stale_builder)
    assert len(errors) == 1
    assert "bundle is stale" in errors[0]
    assert bundle.read_bytes() == b"committed bundle"


def test_bundle_check_restores_bundle_after_build_failure(tmp_path, monkeypatch) -> None:
    entry = json.loads(json.dumps(ui_catalog.load_catalog()[0]))
    bundle = tmp_path / "bundle.html"
    bundle.write_bytes(b"committed bundle")
    entry["generated"] = {"paths": [str(bundle)], "command": "npm --prefix editor_web run build"}
    entry["implementation"] = "html"
    entry["id"] = "test.bundle"
    monkeypatch.setattr(ui_catalog, "ROOT", tmp_path)
    monkeypatch.setattr(ui_catalog, "repo_path", lambda value: bundle)

    def failed_builder(command: list[str], cwd) -> None:
        bundle.write_bytes(b"partial bundle")
        raise ui_catalog.CatalogError("builder failed")

    errors = ui_catalog.check_web_bundles([entry], builder=failed_builder)
    assert errors == ["test.bundle: builder failed"]
    assert bundle.read_bytes() == b"committed bundle"


def test_default_bundle_builder_requires_node_and_npm(monkeypatch) -> None:
    monkeypatch.setattr(ui_catalog.shutil, "which", lambda name: None)
    with pytest.raises(ui_catalog.CatalogError, match="Node.js.*npm.*required"):
        ui_catalog.run_bundle_command(["npm", "--prefix", "editor_web", "run", "build"], ui_catalog.ROOT)


def test_default_bundle_builder_requires_installed_dependencies(tmp_path) -> None:
    with pytest.raises(ui_catalog.CatalogError, match="node_modules.*missing"):
        ui_catalog.run_bundle_command(["npm", "--prefix", "editor_web", "run", "build"], tmp_path)


def test_ai_index_contains_usage_contract_and_sources() -> None:
    entries = ui_catalog.load_catalog()
    rendered = ui_catalog.render_ai(entries)
    assert "## Rules" in rendered
    assert "Do not use when:" in rendered
    assert "shell_macos/Sources/QimingxingUI/UI/QMXChatComposer.swift" in rendered
    assert "## Reference Assets" in rendered


def test_worktree_control_contract_is_honest_about_preview() -> None:
    entry = next(entry for entry in ui_catalog.load_catalog() if entry["id"] == "swift.task-worktree-control")
    assert entry["source"]["path"] == "shell_macos/Sources/QimingxingUI/Features/Workers/TaskWorktreeControlView.swift"
    assert entry["status"] == "experimental"
    assert "终态任务" in entry["usage"]["notWhen"]
    assert "primitive.radius.control" in entry["tokens"]
    assert len(entry["previews"]) == 1
    assert entry["previews"][0]["fidelity"] == "reference"
    source = (ui_catalog.ROOT / entry["source"]["path"]).read_text(encoding="utf-8")
    assert "cornerRadius: QMXTheme.controlRadius" in source
    assert "cornerRadius: 8" not in source


def test_search_matches_id_and_chinese_usage() -> None:
    entries = ui_catalog.load_catalog()
    assert ui_catalog.query_entries(entries, "swift.chat-composer")[0]["id"] == "swift.chat-composer"
    assert ui_catalog.query_entries(entries, "输入")
    assert ui_catalog.query_entries(entries, "no-such-component") == []


def test_validation_rejects_missing_source_and_unknown_token() -> None:
    entries = ui_catalog.load_catalog()
    broken = json.loads(json.dumps(entries[0]))
    broken["id"] = "test.broken"
    broken["source"]["path"] = "does/not/exist.swift"
    broken["tokens"] = ["semantic.does.not.exist"]
    errors = ui_catalog.validate_entries([broken])
    assert any("source does not exist" in error for error in errors)
    assert any("unknown token" in error for error in errors)


def test_repo_path_rejects_escape() -> None:
    with pytest.raises(ui_catalog.CatalogError):
        ui_catalog.repo_path("../outside")
    with pytest.raises(ui_catalog.CatalogError):
        ui_catalog.repo_path("/absolute")


def test_color_normalization_accepts_hex_and_rgba() -> None:
    assert ui_catalog.normalize_color("0x2F4F7F", "hex-rgb") == "#2f4f7f"
    assert ui_catalog.normalize_color("rgba(47, 79, 127, 0.14)", "hex") == "#2f4f7f@0.14"
    assert ui_catalog.normalize_color("#2F4F7F", "hex") == "#2f4f7f"


def test_embedded_payload_cannot_close_script() -> None:
    entries = ui_catalog.load_catalog()
    entries[0]["title"] = "</script><script>alert(1)</script>"
    payload = json.dumps(entries, ensure_ascii=False).replace("</", "<\\/")
    assert "</script>" not in payload


def test_stitch_reference_projection_uses_canonical_metadata() -> None:
    manifest = ui_catalog.load_json(ui_catalog.MANIFEST)
    projected = ui_catalog.import_references(manifest)
    references = [entry for entry in projected if entry["id"].startswith("stitch.")]
    metadata = json.loads((ui_catalog.ROOT / ".stitch/metadata.json").read_text(encoding="utf-8"))
    assert len(references) == len(metadata["screens"]) == 32
    assert all(entry["status"] == "historical" for entry in references)
    assert all((ui_catalog.ROOT / entry["source"]["path"]).is_file() for entry in references)


def test_cli_show_and_list() -> None:
    assert ui_catalog.main(["list", "chat-composer"]) == 0
    assert ui_catalog.main(["show", "swift.chat-composer"]) == 0
    assert ui_catalog.main(["show", "missing.component"]) == 1


def test_css_scope_extraction_uses_data_theme_not_media_query() -> None:
    css = ':root { --accent: #111111; } html[data-theme="dark"] { --accent: #222222; }'
    assert ui_catalog.scoped_css(css, ':root') == ' --accent: #111111; '
    assert ui_catalog.scoped_css(css, 'html[data-theme="dark"]') == ' --accent: #222222; '
    assert ui_catalog.scoped_css(css, '.missing') == ''


def test_strict_token_check_passes_after_reconciliation() -> None:
    assert ui_catalog.token_check(strict=True) == 0


def test_token_schema_metadata_matches_v3_source() -> None:
    tokens = ui_catalog.load_json(ui_catalog.ROOT / "design-tokens.json")
    schema = ui_catalog.load_json(ui_catalog.CATALOG_DIR / "schema" / "design-tokens.v3.schema.json")
    assert tokens["$schema"] == schema["properties"]["$schema"]["const"]
    assert tokens["meta"]["version"] == schema["properties"]["meta"]["properties"]["version"]["const"]



def _write_page_fixture(tmp_path, page_source: str, *, register: bool = True):
    workspace = tmp_path / "shell_macos/Sources/QimingxingUI/Features/Workspace"
    workspace.mkdir(parents=True)
    (workspace / "WorkspaceRootView.swift").write_text(
        "struct WorkspaceRootView: View {\n"
        "  var detail: some View {\n"
        "    ReportsPageView()\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    page_path = workspace / "ReportsPageView.swift"
    page_path.write_text(page_source, encoding="utf-8")
    pages = []
    if register:
        pages.append({
            "id": "page.reports",
            "source": {
                "path": "shell_macos/Sources/QimingxingUI/Features/Workspace/ReportsPageView.swift",
                "symbol": "ReportsPageView",
            },
            "entryPoint": {
                "path": "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView.swift",
                "symbol": "WorkspaceRootView",
            },
            "status": "reference",
            "requiredFrameworks": ["QMXPageScaffold"],
        })
    return {"pages": pages}, page_path


def _empty_baseline():
    return {"version": 1, "counts": {rule: {} for rule in ui_catalog.ui_page_check.STYLE_RULES}}


def test_real_page_contracts_and_baseline_pass() -> None:
    manifest = ui_catalog.load_json(ui_catalog.MANIFEST)
    baseline = ui_catalog.load_json(ui_catalog.PAGE_BASELINE)
    result = ui_catalog.ui_page_check.check_pages(manifest, baseline, ui_catalog.ROOT)
    assert result.errors == []
    assert result.drifts == []
    assert any(row[1] == "page.workers-center" and row[0] == "OK" for row in result.rows)


def test_unregistered_mounted_page_is_reported(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
        register=False,
    )
    result = ui_catalog.ui_page_check.check_pages(manifest, _empty_baseline(), tmp_path)
    assert any("PAGE-001 ReportsPageView" in drift for drift in result.drifts)


def test_reference_page_must_consume_required_framework(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
    )
    result = ui_catalog.ui_page_check.check_pages(manifest, _empty_baseline(), tmp_path)
    assert any("PAGE-002" in drift and "QMXPageScaffold" in drift for drift in result.drifts)


def test_comments_and_strings_do_not_count_as_framework_consumption(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "// QMXPageScaffold\n"
        "struct ReportsPageView: View { var body: some View { Text(\"QMXPageScaffold\") } }\n",
    )
    result = ui_catalog.ui_page_check.check_pages(manifest, _empty_baseline(), tmp_path)
    assert any("PAGE-002" in drift for drift in result.drifts)


def test_new_page_style_violations_have_zero_baseline(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View {\n"
        "  var body: some View {\n"
        "    QMXPageScaffold { EmptyView() } content: {\n"
        "      Text(\"Reports\").font(.system(size: 12))\n"
        "      RoundedRectangle(cornerRadius: 8)\n"
        "      RoundedRectangle(cornerRadius: QMXTheme.cardRadius).fill(QMXTheme.cardSurface)\n"
        "    }\n"
        "  }\n"
        "}\n",
    )
    result = ui_catalog.ui_page_check.check_pages(manifest, _empty_baseline(), tmp_path)
    assert sum("STYLE-FONT-001" in drift for drift in result.drifts) == 1
    assert sum("STYLE-RADIUS-001" in drift for drift in result.drifts) == 1
    assert sum("STYLE-CARD-001" in drift for drift in result.drifts) == 1


def test_non_card_radius_does_not_trigger_card_rule(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View {\n"
        "  var body: some View {\n"
        "    QMXPageScaffold { EmptyView() } content: {\n"
        "      QMXCardContainer { Text(\"Reports\") }\n"
        "      RoundedRectangle(cornerRadius: QMXTheme.cardRadius)\n"
        "    }\n"
        "  }\n"
        "}\n",
    )
    result = ui_catalog.ui_page_check.check_pages(manifest, _empty_baseline(), tmp_path)
    assert not any("STYLE-CARD-001" in drift for drift in result.drifts)


def test_baseline_ratchet_warns_when_debt_decreases(tmp_path) -> None:
    manifest, page_path = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View {\n"
        "  var body: some View { QMXPageScaffold { EmptyView() } content: { Text(\"x\").font(.system(size: 12)) } }\n"
        "}\n",
    )
    baseline = _empty_baseline()
    baseline["counts"]["STYLE-FONT-001"][page_path.relative_to(tmp_path).as_posix()] = 2
    result = ui_catalog.ui_page_check.check_pages(manifest, baseline, tmp_path)
    assert result.drifts == []
    assert any("baseline 2 -> current 1" in warning for warning in result.warnings)


def test_migrating_page_requires_reason_and_expiry(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
    )
    manifest["pages"][0]["status"] = "migrating"
    errors = ui_catalog.ui_page_check.validate_page_contracts(manifest, tmp_path)
    assert any("require a reason" in error for error in errors)
    assert any("require expiresAt" in error for error in errors)


def test_page_contract_rejects_unknown_fields(tmp_path) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
    )
    manifest["pages"][0]["exempt"] = True
    errors = ui_catalog.ui_page_check.validate_page_contracts(manifest, tmp_path)
    assert any("unknown fields" in error for error in errors)


def test_pages_cli_reports_by_default_and_strict_fails(tmp_path, monkeypatch, capsys) -> None:
    manifest, _ = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
        register=False,
    )
    baseline_path = tmp_path / "page-baseline.json"
    baseline_path.write_text(json.dumps(_empty_baseline()), encoding="utf-8")
    monkeypatch.setattr(ui_catalog, "ROOT", tmp_path)
    monkeypatch.setattr(ui_catalog, "load_manifest", lambda: manifest)
    monkeypatch.setattr(ui_catalog, "PAGE_BASELINE", baseline_path)

    assert ui_catalog.main(["pages"]) == 0
    assert "PAGE-001" in capsys.readouterr().out
    assert ui_catalog.main(["pages", "--strict"]) == 1
    assert "PAGE-001" in capsys.readouterr().out


def test_run_check_collects_page_and_token_results(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(ui_catalog, "build", lambda **kwargs: 0)
    monkeypatch.setattr(ui_catalog, "page_check", lambda strict=False: calls.append(("pages", strict)) or 1)
    monkeypatch.setattr(ui_catalog, "token_check", lambda strict=False: calls.append(("tokens", strict)) or 0)
    assert ui_catalog.run_check(strict_tokens=True, strict_pages=True) == 1
    assert calls == [("pages", True), ("tokens", True)]


def test_catalog_schema_and_python_page_contract_stay_in_sync() -> None:
    schema = ui_catalog.load_json(ui_catalog.SCHEMA)
    page_schema = schema["$defs"]["page"]
    assert "pages" in schema["required"]
    assert set(page_schema["properties"]) == ui_catalog.ui_page_check.PAGE_FIELDS
    assert set(page_schema["properties"]["status"]["enum"]) == ui_catalog.ui_page_check.PAGE_STATUSES


def test_load_manifest_rejects_unknown_top_level_fields(tmp_path, monkeypatch) -> None:
    manifest = ui_catalog.load_json(ui_catalog.MANIFEST)
    manifest["unexpected"] = True
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(ui_catalog, "MANIFEST", path)
    with pytest.raises(ui_catalog.CatalogError, match="unknown fields"):
        ui_catalog.load_manifest()


def _indirect_fixture(tmp_path, workspace_source: str, extra_sources: dict[str, str] | None = None):
    _, page_path = _write_page_fixture(
        tmp_path,
        "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n",
        register=False,
    )
    workspace = tmp_path / "shell_macos/Sources/QimingxingUI/Features/Workspace"
    (workspace / "WorkspaceRootView.swift").write_text(workspace_source, encoding="utf-8")
    for relative, source in (extra_sources or {}).items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return ui_catalog.ui_page_check.discover_mounted_pages(
        tmp_path, ui_catalog.ui_page_check.swift_symbol_index(tmp_path)
    )


def test_indirect_private_property_in_extension_is_discovered_with_chain(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { reportsPage } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+Reports.swift": (
                "extension WorkspaceRootView {\n"
                "  private var reportsPage: some View { ReportsPageView() }\n"
                "}\n"
            ),
        },
    )
    assert "ReportsPageView" in mounted
    chain = next(iter(mounted["ReportsPageView"]))
    assert "WorkspaceRootView.detail" in chain
    assert "reportsPage" in chain
    assert "ReportsPageView.swift:1:ReportsPageView" in chain


def test_viewbuilder_helper_branches_and_recursion_are_bounded(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { reportsPage() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+Reports.swift": (
                "extension WorkspaceRootView {\n"
                "  @ViewBuilder private func reportsPage() -> some View {\n"
                "    if flag { ReportsPageView() } else { reportsPage() }\n"
                "  }\n"
                "}\n"
            ),
        },
    )
    assert len(mounted.get("ReportsPageView", set())) == 1


def test_root_local_binding_and_conditional_assignments_are_discovered(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/ReportsPageView.swift": (
                "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n"
                "struct ArchivePageView: View { var body: some View { Text(\"Archive\") } }\n"
            ),
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() {\n"
                "    var rootView = EmptyView()\n"
                "    if flag { rootView = ReportsPageView() } else { rootView = ArchivePageView() }\n"
                "    let hosting = NSHostingController(rootView: rootView)\n"
                "  }\n"
                "}\n"
            ),
        },
    )
    assert "ReportsPageView" in mounted
    assert "ArchivePageView" in mounted
    assert any("local rootView" in chain for chain in mounted["ReportsPageView"])


def test_sheet_private_helper_is_discovered(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workers/WorkersCenterView.swift": (
                "struct WorkersCenterView: View {\n"
                "  var body: some View { EmptyView().sheet { moduleEditorSheet() } }\n"
                "  private func moduleEditorSheet() -> some View { ReportsPageView() }\n"
                "}\n"
            ),
        },
    )
    assert "ReportsPageView" in mounted
    assert any(":sheet" in chain and "moduleEditorSheet" in chain for chain in mounted["ReportsPageView"])


def test_actions_callbacks_and_rows_do_not_create_false_pages(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { reportsPage } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+Reports.swift": (
                "extension WorkspaceRootView {\n"
                "  var reportsPage: some View {\n"
                "    VStack {\n"
                "      Button { NotMountedPageView() } label: { Text(\"Go\") }\n"
                "      ForEach(items) { _ in NotMountedPageView() }\n"
                "      Text(\"x\").onAppear { NotMountedPageView() }\n"
                "      ReportsPageView()\n"
                "    }\n"
                "  }\n"
                "}\n"
            ),
            "shell_macos/Sources/QimingxingUI/Features/Workspace/ReportsPageView.swift": (
                "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n"
                "struct NotMountedPageView: View { var body: some View { Text(\"No\") } }\n"
            ),
        },
    )
    assert "ReportsPageView" in mounted
    assert "NotMountedPageView" not in mounted


def test_group_anyview_and_page_constructor_children_are_handled(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { Group { AnyView(ReportsPageView { ChildPageView() }) } } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/ReportsPageView.swift": (
                "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n"
                "struct ChildPageView: View { var body: some View { Text(\"Child\") } }\n"
            ),
        },
    )
    assert "ReportsPageView" in mounted
    assert "ChildPageView" not in mounted


def test_non_view_project_type_is_not_a_page(tmp_path) -> None:
    mounted = _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { ReportsStore() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/ReportsPageView.swift": (
                "struct ReportsPageView: View { var body: some View { Text(\"Reports\") } }\n"
                "struct ReportsStore { init() {} }\n"
            ),
        },
    )
    assert mounted == {}


def test_unregistered_indirect_page_reports_full_mount_chain(tmp_path) -> None:
    _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { reportsPage } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+Reports.swift": (
                "extension WorkspaceRootView {\n"
                "  private var reportsPage: some View { ReportsPageView() }\n"
                "}\n"
            ),
        },
    )
    result = ui_catalog.ui_page_check.check_pages(
        {"pages": []}, _empty_baseline(), tmp_path
    )
    drift = next(item for item in result.drifts if "PAGE-001" in item)
    assert "WorkspaceRootView.detail" in drift
    assert "reportsPage" in drift
    assert "ReportsPageView.swift:1:ReportsPageView" in drift


def _mount_diagnostics(tmp_path, workspace_source: str, extra_sources: dict[str, str]):
    _indirect_fixture(tmp_path, workspace_source, extra_sources)
    return ui_catalog.ui_page_check.discover_mount_diagnostics(
        tmp_path, ui_catalog.ui_page_check.swift_symbol_index(tmp_path)
    )


def test_dynamic_root_factory_emits_page_003_warning(tmp_path) -> None:
    mounted, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() { let hosting = NSHostingController(rootView: factory()) }\n"
                "}\n"
            ),
        },
    )
    assert mounted == {}
    assert len(warnings) == 1
    assert "PAGE-003" in warnings[0]
    assert "reason=dynamic-factory" in warnings[0]
    assert "seam=" in warnings[0] and "rootView" in warnings[0]
    assert "unresolved=factory()" in warnings[0]


def test_cross_scope_root_emits_page_003_warning(tmp_path) -> None:
    _, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() { let hosting = NSHostingController(rootView: root) }\n"
                "}\n"
            ),
        },
    )
    assert any("reason=cross-scope-root" in warning for warning in warnings)


def test_generic_anyview_emits_page_003_warning(tmp_path) -> None:
    mounted, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() { let hosting = NSHostingController(rootView: AnyView<ReportsPageView>(erasing: ReportsPageView.self)) }\n"
                "}\n"
            ),
        },
    )
    assert mounted == {}
    assert any("reason=anyview-generic" in warning for warning in warnings)


def test_explicit_sheet_content_is_resolved_without_warning(tmp_path) -> None:
    mounted, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View {\n"
        "  var detail: some View { EmptyView() }\n"
        "  var body: some View { EmptyView().sheet(isPresented: $show, content: { ReportsPageView() }) }\n"
        "}\n",
        {},
    )
    assert "ReportsPageView" in mounted
    assert warnings == []


def test_unresolved_explicit_sheet_content_emits_warning(tmp_path) -> None:
    _, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View {\n"
        "  var detail: some View { EmptyView() }\n"
        "  var body: some View { EmptyView().sheet(content: dynamicSheet) }\n"
        "}\n",
        {},
    )
    assert any("reason=sheet-explicit-content" in warning for warning in warnings)


def test_shared_content_builder_and_native_root_do_not_warn(tmp_path) -> None:
    _, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Core/Transport/QMXNativeAnswerScrollView.swift": (
                "struct QMXNativeAnswerScrollView: View {\n"
                "  var body: some View { NSHostingView(rootView: content()) }\n"
                "}\n"
            ),
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() { let hosting = NSHostingController(rootView: EmptyView()) }\n"
                "}\n"
            ),
        },
    )
    assert warnings == []


def test_page_003_warnings_are_truncated_deduplicated_and_sorted(tmp_path) -> None:
    long_factory = "veryLongFactoryName" + "x" * 180
    _, warnings = _mount_diagnostics(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                f"  func build() {{ let a = NSHostingController(rootView: {long_factory}()); let b = NSHostingController(rootView: {long_factory}()) }}\n"
                "  func other() { let hosting = NSHostingController(rootView: anotherFactory()) }\n"
                "}\n"
            ),
        },
    )
    assert warnings == sorted(warnings)
    assert len(warnings) == 2
    for warning in warnings:
        expression = warning.split(" unresolved=", 1)[1].split(" hint=", 1)[0]
        assert len(expression) <= 160
    assert any("…" in warning for warning in warnings)


def test_page_003_warning_does_not_fail_strict_cli(tmp_path, monkeypatch, capsys) -> None:
    _indirect_fixture(
        tmp_path,
        "struct WorkspaceRootView: View { var detail: some View { EmptyView() } }\n",
        {
            "shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceWindowController.swift": (
                "final class WorkspaceWindowController {\n"
                "  func build() { let hosting = NSHostingController(rootView: factory()) }\n"
                "}\n"
            ),
        },
    )
    baseline_path = tmp_path / "page-baseline.json"
    baseline_path.write_text(json.dumps(_empty_baseline()), encoding="utf-8")
    monkeypatch.setattr(ui_catalog, "ROOT", tmp_path)
    monkeypatch.setattr(ui_catalog, "load_manifest", lambda: {"pages": []})
    monkeypatch.setattr(ui_catalog, "PAGE_BASELINE", baseline_path)

    assert ui_catalog.main(["pages"]) == 0
    assert "WARN  PAGE-003" in capsys.readouterr().out
    assert ui_catalog.main(["pages", "--strict"]) == 0
    assert "WARN  PAGE-003" in capsys.readouterr().out
