from __future__ import annotations

from pathlib import Path

BUNDLE_DIR = (
    Path(__file__).resolve().parent.parent
    / "shell_macos"
    / "Sources"
    / "QimingxingUI"
    / "Resources"
    / "LiveSheetTable"
)
BUNDLE = BUNDLE_DIR / "index.html"
# v2.4 Smart Sheet + Workbook single-file bundle. Keep a raw-byte ceiling so
# generated assets cannot silently balloon; 368 KiB leaves headroom for E4 presentation UI.
MAX_RAW_BYTES = 368 * 1024


def test_sheet_web_bundle_is_committed_and_under_raw_budget() -> None:
    assert BUNDLE.is_file(), "Run `npm run build` in sheet_web before committing."
    assert BUNDLE.stat().st_size <= MAX_RAW_BYTES


def test_sheet_web_bundle_is_a_single_self_contained_html() -> None:
    files = sorted(path.name for path in BUNDLE_DIR.iterdir() if path.is_file())
    assert files == ["index.html"]

    html = BUNDLE.read_text(encoding="utf-8")
    assert html.lstrip().startswith("<!doctype html>")
    assert "Qimingxing AI Smart Table" in html
    assert "QMXSheet" in html
    assert "sheet.ready" in html
    assert "sheet.load" in html
    assert "sheet.context_changed" in html
    assert "sheet.ask_ai" in html

    # The bundle must not depend on network assets; it is loaded via loadFileURL.
    assert "<script src=" not in html
    assert '<link rel="stylesheet"' not in html


def test_dashboard_model_aggregates_all_filtered_rows_and_edge_cases() -> None:
    import json
    import subprocess

    sheet_web_dir = Path(__file__).resolve().parent.parent / "sheet_web"
    js = r"""
    const { buildSync } = require("esbuild");
    const built = buildSync({
      entryPoints: ["src/views.ts"],
      bundle: true,
      platform: "node",
      format: "cjs",
      write: false,
    });
    const mod = { exports: {} };
    new Function("module", "exports", "require", built.outputFiles[0].text)(mod, mod.exports, require);
    const v = mod.exports;

    const catCols = [{ column_id: "cat", name: "分类", type: "text" }];
    const mkRows = (arr) => arr.map((cat, i) => ({ row_id: "r" + i, cat }));
    const run = (arr) => {
      const rows = mkRows(arr);
      return v.buildDashboardModel({ schema: { columns: catCols }, rows, views: [] }, rows);
    };

    const aFirst = run([...Array(300).fill("A"), ...Array(300).fill("B")]);
    const bFirst = run([...Array(300).fill("B"), ...Array(300).fill("A")]);
    const interleaved = run([...Array(600)].map((_, i) => (i % 2 ? "B" : "A")));
    const filtered = run([...Array(100).fill("A"), ...Array(300).fill("B")]);
    const groups12 = run([...Array(12).keys()].map(String));
    const groups15 = run([...Array(15).keys()].map(String));
    const empty = run([]);

    const curCols = [
      { column_id: "cat", name: "分类", type: "text" },
      { column_id: "amount", name: "金额", type: "currency" },
    ];
    const zeroRows = [
      { row_id: "r1", cat: "A", amount: 0 },
      { row_id: "r2", cat: "B", amount: 0 },
    ];
    const zeroDenom = v.buildDashboardModel({ schema: { columns: curCols }, rows: zeroRows, views: [] }, zeroRows);

    const curRows = [
      { row_id: "r1", cat: "A", amount: 10000 },
      { row_id: "r2", cat: "B", amount: 30000 },
    ];
    const curModel = v.buildDashboardModel({ schema: { columns: curCols }, rows: curRows, views: [] }, curRows);

    const cancelCentsRows = [
      { row_id: "r1", cat: "A", amount: 0.1 },
      { row_id: "r2", cat: "B", amount: 0.2 },
      { row_id: "r3", cat: "C", amount: -0.3 },
    ];
    const cancelCents = v.buildDashboardModel({ schema: { columns: curCols }, rows: cancelCentsRows, views: [] }, cancelCentsRows);

    const cancelLargeRows = [
      { row_id: "r1", cat: "A", amount: 1.1 },
      { row_id: "r2", cat: "B", amount: 2.2 },
      { row_id: "r3", cat: "C", amount: -3.3 },
    ];
    const cancelLarge = v.buildDashboardModel({ schema: { columns: curCols }, rows: cancelLargeRows, views: [] }, cancelLargeRows);

    const pennyRows = [
      { row_id: "r1", cat: "A", amount: 0.01 },
    ];
    const pennyModel = v.buildDashboardModel({ schema: { columns: curCols }, rows: pennyRows, views: [] }, pennyRows);

    console.log(JSON.stringify({
      aFirst: aFirst.distribution.map(d => [d.label, d.count, d.sharePct]),
      bFirst: bFirst.distribution.map(d => [d.label, d.count, d.sharePct]),
      interleaved: interleaved.distribution.map(d => [d.label, d.count, d.sharePct]),
      filtered: filtered.distribution.map(d => [d.label, d.count, d.sharePct]),
      groups12: { count: groups12.distribution.reduce((s, d) => s + d.count, 0), firstPct: groups12.distribution[0].sharePct, len: groups12.distribution.length },
      groups15: { count: groups15.distribution.reduce((s, d) => s + d.count, 0), firstPct: groups15.distribution[0].sharePct, len: groups15.distribution.length, allLen: groups15.allDistribution.length, lastOther: groups15.distribution[groups15.distribution.length - 1].isOther },
      empty: { len: empty.distribution.length, hasValidShare: empty.hasValidShare },
      zeroDenom: { hasValidShare: zeroDenom.hasValidShare, shareLabels: zeroDenom.distribution.map(d => d.shareLabel), percents: zeroDenom.distribution.map(d => d.percent) },
      curModel: { bars: curModel.distribution.map(d => [d.label, d.sharePct]), denom: curModel.denominatorLabel },
      cancelCents: { totalMeasure: cancelCents.totalMeasure, hasValidShare: cancelCents.hasValidShare, shareLabels: cancelCents.distribution.map(d => d.shareLabel), topRowHasShare: cancelCents.topRows.some(r => r.secondary.includes("占比")) },
      cancelLarge: { totalMeasure: cancelLarge.totalMeasure, hasValidShare: cancelLarge.hasValidShare, topRowHasShare: cancelLarge.topRows.some(r => r.secondary.includes("占比")) },
      pennyModel: { totalMeasure: pennyModel.totalMeasure, hasValidShare: pennyModel.hasValidShare, firstPct: pennyModel.distribution[0].sharePct },
      limits: { MAX_ALT_ROWS: v.MAX_ALT_ROWS, MAX_LANES: v.MAX_LANES, MAX_KANBAN_CARDS_PER_LANE: v.MAX_KANBAN_CARDS_PER_LANE },
    }));
    """
    out = json.loads(subprocess.check_output(["node", "-e", js], cwd=str(sheet_web_dir), text=True, timeout=20))
    assert out["aFirst"] == [["A", 300, 50], ["B", 300, 50]]
    assert out["bFirst"] == [["A", 300, 50], ["B", 300, 50]]
    assert out["interleaved"] == [["A", 300, 50], ["B", 300, 50]]
    assert sorted(out["filtered"]) == [["A", 100, 25], ["B", 300, 75]]
    assert out["groups12"] == {"count": 12, "firstPct": 8, "len": 12}
    assert out["groups15"] == {"count": 15, "firstPct": 7, "len": 12, "allLen": 15, "lastOther": True}
    assert out["empty"] == {"len": 0, "hasValidShare": False}
    assert out["zeroDenom"] == {"hasValidShare": False, "shareLabels": ["—", "—"], "percents": [0, 0]}
    assert sorted(out["curModel"]["bars"]) == [["A", 25], ["B", 75]]
    assert "金额" in out["curModel"]["denom"] and "¥40,000" in out["curModel"]["denom"]
    assert out["cancelCents"] == {"totalMeasure": 0, "hasValidShare": False, "shareLabels": ["—", "—", "—"], "topRowHasShare": False}
    assert out["cancelLarge"] == {"totalMeasure": 0, "hasValidShare": False, "topRowHasShare": False}
    assert out["pennyModel"] == {"totalMeasure": 0.01, "hasValidShare": True, "firstPct": 100}
    assert out["limits"] == {"MAX_ALT_ROWS": 300, "MAX_LANES": 12, "MAX_KANBAN_CARDS_PER_LANE": 40}
