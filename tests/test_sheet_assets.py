from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.sheet import build_sheet_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.sheet.assets import SheetAssetError, SheetAssetStore
from brain.sheet.store import SheetStore


def test_asset_store_saves_and_reads(tmp_path: Path) -> None:
    store = SheetAssetStore(tmp_path / "sheets")
    asset = store.save(b"hello", "../../合同.pdf", mime="application/pdf", sheet_path="x.qtable.json")
    assert asset.asset_id
    assert asset.name == "合同.pdf"
    assert asset.size == 5
    assert asset.mime == "application/pdf"
    path, meta = store.read(asset.asset_id)
    assert path.read_bytes() == b"hello"
    assert meta["name"] == "合同.pdf"

    with pytest.raises(SheetAssetError):
        store.read("../")
    with pytest.raises(SheetAssetError):
        store.save(b"", "empty.txt")


def _client(tmp_path: Path) -> TestClient:
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_sheet_router(deps=deps))
    return TestClient(app)


def test_asset_http_upload_and_download(tmp_path: Path) -> None:
    client = _client(tmp_path)
    uploaded = client.post(
        "/api/sheet/asset",
        files={"file": ("plan.txt", b"roadmap", "text/plain")},
        data={"path": "projects.qtable.json"},
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = uploaded.json()
    assert asset["name"] == "plan.txt"
    assert asset["size"] == 7

    downloaded = client.get(f"/api/sheet/asset/{asset['asset_id']}")
    assert downloaded.status_code == 200
    assert downloaded.content == b"roadmap"
    assert downloaded.headers["content-type"].startswith("text/plain")

    missing = client.get("/api/sheet/asset/not-an-id")
    assert missing.status_code in (400, 404)


def test_attachment_export_uses_names(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    raw = {
        "schema_version": 1,
        "title": "附件表",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "files", "name": "附件", "type": "attachment"},
            ]
        },
        "views": [],
        "rows": [
            {
                "row_id": "r1",
                "name": "甲",
                "files": [{"asset_id": "a" * 32, "name": "合同.pdf", "size": 10}],
            }
        ],
    }
    table = store.save_table("files.qtable.json", raw, base_revision="")
    assert table.rows[0]["files"][0]["name"] == "合同.pdf"
    csv_text = store.export_csv("files.qtable.json").decode("utf-8-sig")
    assert "合同.pdf" in csv_text
    assert "asset_id" not in csv_text
