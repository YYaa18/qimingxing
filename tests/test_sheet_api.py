from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.sheet import build_sheet_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.sheet.task_template import build_autonomous_task_table_payload


def _table() -> dict:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "amount", "name": "金额", "type": "currency"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [
            {"row_id": "r1", "name": "甲", "amount": "1200.50"},
            {"row_id": "r2", "name": "乙", "amount": "800"},
        ],
    }


def _client(tmp_path: Path, *, loopback_hosts: set[str] | None = None) -> TestClient:
    sheets = tmp_path / "wiki" / "sheets"
    sheets.mkdir(parents=True, exist_ok=True)
    (sheets / "projects.qtable.json").write_text(
        json.dumps(_table(), ensure_ascii=False), encoding="utf-8"
    )
    (sheets / "broken.qtable.json").write_text("{not-json", encoding="utf-8")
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
        loopback_hosts=loopback_hosts or {"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_sheet_router(deps=deps))
    return TestClient(app)


def test_sheet_index_lists_tables(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/api/sheet/index")
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["path"] == "projects.qtable.json"
    assert items[0]["title"] == "项目跟踪"
    assert items[0]["row_count"] == 2
    assert items[0]["column_count"] == 2


def test_sheet_detail_returns_web_payload(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/api/sheet", params={"path": "projects.qtable.json"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["sheet_path"] == "projects.qtable.json"
    assert payload["title"] == "项目跟踪"
    assert len(payload["revision"]) == 12
    assert payload["schema"]["columns"][0]["column_id"] == "name"
    assert payload["views"][0]["view_id"] == "all"
    assert payload["rows"][0]["row_id"] == "r1"
    assert payload["read_only"] is False
    assert payload["active_view"] == "all"


def test_sheet_detail_rejects_missing_traversal_and_bad_json(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/api/sheet", params={"path": ""}).status_code == 400
    assert client.get("/api/sheet", params={"path": "../secret.qtable.json"}).status_code == 400
    assert client.get("/api/sheet", params={"path": "missing.qtable.json"}).status_code == 404
    assert client.get("/api/sheet", params={"path": "broken.qtable.json"}).status_code == 400


def test_sheet_put_supports_full_table_and_ops_with_optimistic_lock(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    detail = client.get("/api/sheet", params={"path": "projects.qtable.json"}).json()
    rev1 = detail["revision"]

    table = {
        "schema_version": 1,
        "title": "项目跟踪 v2",
        "schema": detail["schema"],
        "views": detail["views"],
        "rows": detail["rows"],
    }
    put_table = client.put(
        "/api/sheet",
        json={"path": "projects.qtable.json", "table": table, "base_revision": rev1},
    )
    assert put_table.status_code == 200
    rev2 = put_table.json()["revision"]
    assert rev2 != rev1
    assert client.get("/api/sheet", params={"path": "projects.qtable.json"}).json()["title"] == "项目跟踪 v2"

    put_ops = client.put(
        "/api/sheet",
        json={
            "path": "projects.qtable.json",
            "base_revision": rev2,
            "ops": [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "value": "甲-修改"}],
                }
            ],
        },
    )
    assert put_ops.status_code == 200
    rev3 = put_ops.json()["revision"]
    updated = client.get("/api/sheet", params={"path": "projects.qtable.json"}).json()
    assert updated["rows"][0]["name"] == "甲-修改"

    stale = client.put(
        "/api/sheet",
        json={"path": "projects.qtable.json", "table": table, "base_revision": rev1},
    )
    assert stale.status_code == 409
    assert stale.json()["current_revision"] == rev3

    invalid = client.put(
        "/api/sheet",
        json={
            "path": "projects.qtable.json",
            "base_revision": rev3,
            "ops": [{"op": "drop_table"}],
        },
    )
    assert invalid.status_code == 400


def test_sheet_put_enforces_autonomous_task_status_machine(tmp_path: Path) -> None:
    client = _client(tmp_path)
    sheets = tmp_path / "wiki" / "sheets"
    active = build_autonomous_task_table_payload("运行中任务")
    active["rows"][0]["status"] = "执行中"
    active["rows"][0]["_task_meta"] = {"active_bg_task_id": "bg_active"}
    (sheets / "active.qtable.json").write_text(json.dumps(active, ensure_ascii=False), encoding="utf-8")

    detail = client.get("/api/sheet", params={"path": "active.qtable.json"}).json()
    blocked = client.put(
        "/api/sheet",
        json={
            "path": "active.qtable.json",
            "base_revision": detail["revision"],
            "ops": [{"op": "update_cells", "cells": [{"row_id": "row_1", "column_id": "status", "value": "待办"}]}],
        },
    )
    assert blocked.status_code == 400
    assert "请先停止" in blocked.json()["detail"]

    review = build_autonomous_task_table_payload("待审阅任务")
    review["rows"][0]["status"] = "待审阅"
    (sheets / "review.qtable.json").write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    detail = client.get("/api/sheet", params={"path": "review.qtable.json"}).json()
    approved = client.put(
        "/api/sheet",
        json={
            "path": "review.qtable.json",
            "base_revision": detail["revision"],
            "ops": [{"op": "update_cells", "cells": [{"row_id": "row_1", "column_id": "status", "value": "已完成"}]}],
        },
    )
    assert approved.status_code == 200
    assert client.get("/api/sheet", params={"path": "review.qtable.json"}).json()["rows"][0]["status"] == "已完成"


def test_sheet_import_and_export_endpoints(tmp_path: Path) -> None:
    client = _client(tmp_path)
    imported = client.post(
        "/api/sheet/import",
        files={
            "file": (
                "new-projects.csv",
                "名称,金额\n甲,1200.50\n乙,800\n".encode("utf-8"),
                "text/csv",
            )
        },
        data={"title": "导入项目"},
    )
    assert imported.status_code == 201
    payload = imported.json()
    assert payload["title"] == "导入项目"
    assert payload["row_count"] == 2

    csv_export = client.get(
        "/api/sheet/export",
        params={"path": payload["sheet_path"], "format": "csv"},
    )
    assert csv_export.status_code == 200
    assert csv_export.content.startswith(b"\xef\xbb\xbf")
    assert "名称,金额" in csv_export.content.decode("utf-8-sig")

    xlsx_export = client.get(
        "/api/sheet/export",
        params={"path": payload["sheet_path"], "format": "xlsx"},
    )
    assert xlsx_export.status_code == 200
    assert xlsx_export.content.startswith(b"PK")

    bad_export = client.get(
        "/api/sheet/export",
        params={"path": payload["sheet_path"], "format": "pdf"},
    )
    assert bad_export.status_code == 400


def test_sheet_create_and_delete_http(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post("/api/sheet/create", json={"title": "新建 台账"})
    assert created.status_code == 201, created.text
    path = created.json()["sheet_path"]
    assert path == "新建-台账.qtable.json"

    listed = client.get("/api/sheet/index")
    assert any(item["path"] == path for item in listed.json()["items"])

    deleted = client.delete("/api/sheet", params={"path": path})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["trashed_to"].startswith(".trash/")
    assert all(
        item["path"] != path for item in client.get("/api/sheet/index").json()["items"]
    )
    missing = client.delete("/api/sheet", params={"path": path})
    assert missing.status_code == 404


def test_sheet_routes_are_loopback_only(tmp_path: Path) -> None:
    client = _client(tmp_path, loopback_hosts={"127.0.0.1"})
    assert client.get("/api/sheet/index").status_code == 403
    assert client.get("/api/sheet", params={"path": "projects.qtable.json"}).status_code == 403
