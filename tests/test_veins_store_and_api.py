from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.veins import build_veins_router
from brain.config import load_config
from brain.sheet.store import SheetStore
from brain.tools import build_default_tool_registry
from brain.tools.base import ToolExecutionContext
from brain.tools.vein_tools import (
    VeinMutateNodeTool,
    VeinResourceContextTool,
    VeinSearchTool,
)
from brain.veins.store import VeinStore, resolve_veins_db_path
from brain.worker import build_router_registry, select_router_bucket
from brain.workspace_context import WorkspaceContextAssembler
from protocol.models import WorkspaceContextRef


def _make_config(tmp_path: Path):
    cfg = load_config()
    cfg.wiki.root_dir = str(tmp_path / "workspace")
    cfg.wiki.enabled = True
    return cfg


def test_vein_store_crud_search_and_1hop(tmp_path: Path) -> None:
    store = VeinStore(tmp_path / "veins.db")

    # Create map with initial branches
    created = store.create_map(
        title="Q4 业务收官与预算定盘",
        desc="统筹 Q4 财务核销与次年预算定盘",
        note="12月15日前必须锁定最终口径",
        accent="cyan",
        initial_branches=[
            {"title": "差旅报销与核销", "tag": "财务", "accent": "amber"},
            {"title": "Q1 预算约束", "tag": "规划", "accent": "blue"},
        ],
    )
    map_id = created["id"]
    assert len(created["nodes"]) == 2
    branch_fin, branch_plan = created["nodes"]

    # Batch mount folder + sheet resources into branch_fin
    mounted = store.batch_mount_resources(
        map_id,
        parent_id=branch_fin["id"],
        resources=[
            {
                "kind": "folder",
                "title": "11月差旅原始票据",
                "sub": "文档文件夹 · 12 项",
                "resource_ref": {
                    "type": "folder",
                    "id": "folder:trip-nov",
                    "path": "工作区/文档/11月差旅原始票据",
                },
            },
            {
                "kind": "sheet",
                "title": "11月报销台账",
                "sub": "智能表 · 28 行",
                "resource_ref": {
                    "type": "live_sheet",
                    "id": "nov_reimburse.qtable.json",
                    "path": "nov_reimburse.qtable.json",
                },
            },
        ],
    )
    assert len(mounted) == 2
    sheet_node = mounted[1]
    store.update_node(
        map_id,
        sheet_node["id"],
        note="有 2 笔机票改签费需补发票抬头",
        content="汇总 11 月团队差旅报销明细",
    )

    # Create non-file requirement leaf under branch_plan
    req_node = store.create_node(
        map_id,
        node_role="leaf",
        parent_id=branch_plan["id"],
        kind="req",
        title="Q1 差旅预算红线",
        content="单人单次国内出差住宿上限 600 元，需提前审批。",
        note="财务总监口头确认，待写入正式制度",
    )

    # Create cross-branch synth node combining sheet_node + req_node
    synth = store.create_node(
        map_id,
        node_role="synth",
        title="报销与预算联合收口方案",
        content="先补齐 2 笔改签发票，再按 600 元红线做 Q1 预提。",
        source_node_ids=[sheet_node["id"], req_node["id"]],
    )
    assert synth["node_role"] == "synth"

    # Create floating blank node & link edge
    flt = store.create_node(
        map_id,
        node_role="float",
        title="临时风险提示",
        content="注意跨年发票不可顺延报销",
        pos_x=520.0,
        pos_y=180.0,
    )
    edge = store.create_edge(
        map_id,
        edge_type="float_link",
        source_node_id=sheet_node["id"],
        target_node_id=flt["id"],
    )
    assert edge["edge_type"] == "float_link"

    # Search Chinese phrase in note & content
    hits = store.search_veins("改签费")
    assert any(h["node_id"] == sheet_node["id"] for h in hits)
    assert any("Q4 业务收官与预算定盘" in h["path"] for h in hits)

    req_hits = store.search_veins("住宿上限 600")
    assert any(h["node_id"] == req_node["id"] for h in req_hits)

    # 1-hop context diffusion from referenced sheet path
    ctxs = store.get_resource_vein_context("nov_reimburse.qtable.json")
    assert len(ctxs) == 1
    ctx0 = ctxs[0]
    assert "11月报销台账" in ctx0["path"]
    assert "改签费" in ctx0["node"]["note"]
    assert any(s["title"] == "11月差旅原始票据" for s in ctx0["siblings"])
    connected_titles = {c["title"] for c in ctx0["connected"]}
    assert "报销与预算联合收口方案" in connected_titles
    assert "临时风险提示" in connected_titles

    # Stats & preview in list_maps
    maps = store.list_maps(status="active", q="报销")
    assert len(maps) == 1
    assert maps[0]["stats"]["folder_count"] == 1
    assert maps[0]["stats"]["synth_count"] == 1
    assert maps[0]["stats"]["float_count"] == 1

    # Collapse/expand all branches
    collapsed_map = store.set_all_branches_collapsed(map_id, True)
    assert all(
        n["collapsed"] for n in collapsed_map["nodes"] if n["node_role"] == "branch"
    )

    # Delete branch cascades child leaves & edges
    deleted_ids = store.delete_node(map_id, branch_fin["id"])
    assert branch_fin["id"] in deleted_ids
    assert sheet_node["id"] in deleted_ids


def test_veins_rest_api_and_library(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    sheets_root = Path(cfg.wiki.root_dir) / "sheets"
    sheets_root.mkdir(parents=True, exist_ok=True)
    SheetStore(sheets_root).save_table(
        "budget.qtable.json",
        {
            "title": "预算汇总表",
            "columns": [{"column_id": "item", "name": "项目", "type": "text"}],
            "rows": [{"row_id": "r1", "item": "差旅"}],
        },
    )

    store = VeinStore(resolve_veins_db_path(cfg))
    deps = RouteDeps(
        hub=SimpleNamespace(),
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient", "127.0.0.1", "localhost"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        wiki_store=None,
        vein_store=store,
    )
    app = FastAPI()
    app.include_router(build_veins_router(deps=deps))
    client = TestClient(app)

    res = client.post(
        "/api/veins",
        json={"title": "新品发布会筹备", "desc": "Q2 发布会", "initial_branches": ["核心物料"]},
    )
    assert res.status_code == 201
    vein = res.json()
    map_id = vein["id"]
    branch_id = vein["nodes"][0]["id"]

    lib = client.get(f"/api/veins/library?map_id={map_id}&kind=sheet")
    assert lib.status_code == 200
    sheet_items = lib.json()["items"]
    assert len(sheet_items) == 1
    assert sheet_items[0]["title"] == "预算汇总表"
    assert sheet_items[0]["mounted_branch"] is None

    # Mount the sheet into the branch
    mount_res = client.post(
        f"/api/veins/{map_id}/nodes/mount",
        json={"parent_id": branch_id, "resources": sheet_items},
    )
    assert mount_res.status_code == 201
    assert len(mount_res.json()["created"]) == 1

    # Re-querying library marks it as mounted
    lib2 = client.get(f"/api/veins/library?map_id={map_id}&kind=sheet")
    assert lib2.json()["items"][0]["mounted_branch"] == "核心物料"


@pytest.mark.asyncio
async def test_vein_tools_and_workspace_context_1hop(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    sheets_root = Path(cfg.wiki.root_dir) / "sheets"
    sheets_root.mkdir(parents=True, exist_ok=True)
    created_table = SheetStore(sheets_root).save_table(
        "q4_reimburse.qtable.json",
        {
            "title": "Q4 报销台账",
            "columns": [{"column_id": "fee", "name": "费用项", "type": "text"}],
            "rows": [{"row_id": "r1", "fee": "机票改签"}],
        },
    )

    store = VeinStore(resolve_veins_db_path(cfg))
    vein = store.create_map(title="财务关账脉络", initial_branches=["报销核对"])
    map_id = vein["id"]
    branch_id = vein["nodes"][0]["id"]

    ctx = ToolExecutionContext(turn_id="t1", session_id="s1", config=cfg)

    # Mutate tool creates leaf & note
    mutate_tool = VeinMutateNodeTool()
    r1 = await mutate_tool.execute(
        {
            "map_id": map_id,
            "action": "create_leaf",
            "payload": {
                "parent_id": branch_id,
                "title": "Q4 报销台账",
                "kind": "sheet",
                "note": "必须先核对发票税号",
                "resource_ref": {
                    "type": "live_sheet",
                    "id": created_table.path,
                    "path": created_table.path,
                },
            },
        },
        ctx,
    )
    assert r1.ok and r1.metadata.get("mutated") is True

    # Search tool finds the note
    search_res = await VeinSearchTool().execute({"query": "发票税号"}, ctx)
    assert search_res.ok
    assert "财务关账脉络" in search_res.output

    # Resource context tool returns 1-hop context
    res_ctx = await VeinResourceContextTool().execute(
        {"resource_id": created_table.path}, ctx
    )
    assert res_ctx.ok
    assert "必须先核对发票税号" in res_ctx.output

    # WorkspaceContextAssembler: @live_sheet auto-appends 1-hop vein note AND @vein renders skeleton
    assembler = WorkspaceContextAssembler(cfg)
    rendered_sheet = await assembler.build(
        [WorkspaceContextRef(kind="live_sheet", ref=created_table.path)]
    )
    assert "脉络 1-Hop 关联上下文" in rendered_sheet
    assert "必须先核对发票税号" in rendered_sheet

    rendered_vein = await assembler.build(
        [WorkspaceContextRef(kind="vein", ref=map_id)]
    )
    assert "财务关账脉络" in rendered_vein
    assert "报销核对" in rendered_vein

    # Router tool registry includes vein tools in quick & veins buckets
    full_reg = build_default_tool_registry(cfg)
    quick_reg = build_router_registry(full_reg, bucket="quick")
    assert quick_reg.get("search_veins") is not None
    assert quick_reg.get("get_resource_vein_context") is not None

    bucket = select_router_bucket(
        "帮我在这个脉络里加一个需求节点",
        context_refs=[WorkspaceContextRef(kind="vein", ref=map_id)],
    )
    assert bucket == "veins"
    veins_reg = build_router_registry(full_reg, bucket=bucket)
    assert veins_reg.get("mutate_vein_node") is not None
