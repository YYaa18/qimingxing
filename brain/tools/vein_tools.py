from __future__ import annotations

from typing import Any, Dict, List

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.veins.store import (
    VeinNotFoundError,
    VeinStore,
    VeinValidationError,
    resolve_veins_db_path,
)
from protocol.models import RiskLevel


def _store(ctx: ToolExecutionContext) -> VeinStore:
    return VeinStore(resolve_veins_db_path(ctx.config))


class VeinSearchTool(Tool):
    name = "search_veins"
    description = "检索脉络（Veins）根节点、分支、需求正文与备注，返回完整脉络路径。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "关键词"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30},
        },
        "required": ["query"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult(ok=False, output="query 不能为空", status="error")
        limit = max(1, min(30, int(arguments.get("limit") or 10)))
        items = _store(ctx).search_veins(query, limit=limit)
        if not items:
            return ToolResult(
                ok=True,
                output="未在脉络中找到匹配节点或备注。",
                summary="脉络无命中",
                metadata={"items": []},
            )
        lines: List[str] = [f"脉络检索命中 {len(items)} 条："]
        for item in items:
            line = f"- [{item['node_role']}/{item['kind']}] {item['path']} (map_id={item['map_id']}"
            if item.get("node_id"):
                line += f", node_id={item['node_id']}"
            line += ")"
            if item.get("content"):
                line += f"\n  正文/需求：{item['content']}"
            if item.get("note"):
                line += f"\n  备注：{item['note']}"
            lines.append(line)
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"脉络命中 {len(items)} 条",
            metadata={"items": items},
        )


class VeinResourceContextTool(Tool):
    name = "get_resource_vein_context"
    description = "按文件/文件夹 ID 或路径反查所属脉络，返回备注与 1-hop 关联节点。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    parameters_schema = {
        "type": "object",
        "properties": {
            "resource_id": {"type": "string", "description": "资源 ID 或相对路径"},
        },
        "required": ["resource_id"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        resource_id = str(arguments.get("resource_id") or "").strip()
        if not resource_id:
            return ToolResult(ok=False, output="resource_id 不能为空", status="error")
        contexts = _store(ctx).get_resource_vein_context(resource_id)
        if not contexts:
            return ToolResult(
                ok=True,
                output=f"资源 `{resource_id}` 当前未挂载到任何脉络中。",
                summary="未关联脉络",
                metadata={"resource_id": resource_id, "contexts": []},
            )
        lines: List[str] = [f"资源 `{resource_id}` 关联 {len(contexts)} 条脉络上下文："]
        for c in contexts:
            lines.append(f"\n### 脉络路径：{c['path']} (map_id={c['map_id']})")
            node = c.get("node") or {}
            if node.get("content_summary"):
                lines.append(f"- 节点摘要：{node['content_summary']}")
            if node.get("note"):
                lines.append(f"- 节点备注：{node['note']}")
            branch = c.get("branch")
            if branch and branch.get("note"):
                lines.append(f"- 所属分支备注：{branch['note']}")
            siblings = c.get("siblings") or []
            if siblings:
                lines.append("- 同分支其他节点：")
                for sib in siblings:
                    s_line = f"  • [{sib['kind']}] {sib['title']}"
                    if sib.get("note"):
                        s_line += f"（备注：{sib['note'][:100]}）"
                    elif sib.get("content_summary"):
                        s_line += f"（内容：{sib['content_summary'][:100]}）"
                    lines.append(s_line)
            connected = c.get("connected") or []
            if connected:
                lines.append("- 1-hop 跨分支/自由连线节点：")
                for cn in connected:
                    c_line = f"  • [{cn['node_role']}/{cn['edge_type']}] {cn['title']}"
                    if cn.get("note"):
                        c_line += f"（备注：{cn['note'][:100]}）"
                    if cn.get("content_summary"):
                        c_line += f"（内容：{cn['content_summary'][:120]}）"
                    lines.append(c_line)
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"命中 {len(contexts)} 条脉络上下文",
            metadata={"resource_id": resource_id, "contexts": contexts},
        )


class VeinMutateNodeTool(Tool):
    name = "mutate_vein_node"
    description = "增删改指定脉络的分支、需求/资源节点、组合/自由节点、备注或连线。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = False

    parameters_schema = {
        "type": "object",
        "properties": {
            "map_id": {"type": "string"},
            "action": {
                "type": "string",
                "enum": [
                    "create_branch",
                    "create_leaf",
                    "create_synth",
                    "create_float",
                    "update_node",
                    "update_note",
                    "update_map",
                    "delete_node",
                    "link_nodes",
                    "unlink_edge",
                    "clear_node_edges",
                ],
            },
            "payload": {
                "type": "object",
                "description": "操作参数（如 title/parent_id/node_id/kind/content/note/source_node_ids/edge_id）",
            },
        },
        "required": ["map_id", "action", "payload"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        map_id = str(arguments.get("map_id") or "").strip()
        action = str(arguments.get("action") or "").strip().lower()
        payload = arguments.get("payload")
        if not map_id:
            return ToolResult(ok=False, output="map_id 不能为空", status="error")
        if not isinstance(payload, dict):
            return ToolResult(ok=False, output="payload 必须是 JSON 对象", status="error")

        store = _store(ctx)
        try:
            if action == "create_branch":
                node = store.create_node(
                    map_id,
                    node_role="branch",
                    title=str(payload.get("title") or ""),
                    tag=str(payload.get("tag") or ""),
                    accent=str(payload.get("accent") or "cyan"),
                    content=str(payload.get("content") or ""),
                    note=str(payload.get("note") or ""),
                )
                return ToolResult(
                    ok=True,
                    output=f"已新建分支「{node['title']}」(node_id={node['id']})。",
                    summary=f"新建分支 {node['title']}",
                    metadata={"map_id": map_id, "action": action, "node": node, "mutated": True},
                )

            if action == "create_leaf":
                node = store.create_node(
                    map_id,
                    node_role="leaf",
                    parent_id=payload.get("parent_id"),
                    title=str(payload.get("title") or ""),
                    kind=str(payload.get("kind") or "req"),
                    sub=str(payload.get("sub") or ""),
                    content=str(payload.get("content") or ""),
                    note=str(payload.get("note") or ""),
                    resource_ref=payload.get("resource_ref"),
                )
                return ToolResult(
                    ok=True,
                    output=f"已在分支下新建节点「{node['title']}」(node_id={node['id']}, kind={node['kind']})。",
                    summary=f"新建节点 {node['title']}",
                    metadata={"map_id": map_id, "action": action, "node": node, "mutated": True},
                )

            if action == "create_synth":
                node = store.create_node(
                    map_id,
                    node_role="synth",
                    title=str(payload.get("title") or ""),
                    kind="custom",
                    sub=str(payload.get("sub") or "跨分支组合结论"),
                    content=str(payload.get("content") or ""),
                    note=str(payload.get("note") or ""),
                    source_node_ids=payload.get("source_node_ids") or [],
                )
                return ToolResult(
                    ok=True,
                    output=f"已生成跨分支组合节点「{node['title']}」(node_id={node['id']})。",
                    summary=f"生成组合节点 {node['title']}",
                    metadata={"map_id": map_id, "action": action, "node": node, "mutated": True},
                )

            if action == "create_float":
                node = store.create_node(
                    map_id,
                    node_role="float",
                    title=str(payload.get("title") or "空白节点"),
                    kind="custom",
                    sub=str(payload.get("sub") or ""),
                    content=str(payload.get("content") or ""),
                    note=str(payload.get("note") or ""),
                    pos_x=payload.get("pos_x"),
                    pos_y=payload.get("pos_y"),
                    source_node_ids=payload.get("source_node_ids") or [],
                )
                return ToolResult(
                    ok=True,
                    output=f"已创建自由空白节点「{node['title']}」(node_id={node['id']})。",
                    summary=f"新建空白节点 {node['title']}",
                    metadata={"map_id": map_id, "action": action, "node": node, "mutated": True},
                )

            if action in ("update_node", "update_note"):
                node_id = str(payload.get("node_id") or "").strip()
                if not node_id:
                    return ToolResult(ok=False, output="node_id 不能为空", status="error")
                fields = {k: v for k, v in payload.items() if k != "node_id"}
                node = store.update_node(map_id, node_id, **fields)
                return ToolResult(
                    ok=True,
                    output=f"已更新节点「{node['title']}」(node_id={node['id']})。",
                    summary=f"更新节点 {node['title']}",
                    metadata={"map_id": map_id, "action": action, "node": node, "mutated": True},
                )

            if action == "update_map":
                updated = store.update_map(map_id, **payload)
                return ToolResult(
                    ok=True,
                    output=f"已更新脉络根节点「{updated['title']}」。",
                    summary=f"更新脉络 {updated['title']}",
                    metadata={"map_id": map_id, "action": action, "mutated": True},
                )

            if action == "delete_node":
                node_id = str(payload.get("node_id") or "").strip()
                if not node_id:
                    return ToolResult(ok=False, output="node_id 不能为空", status="error")
                deleted_ids = store.delete_node(map_id, node_id)
                return ToolResult(
                    ok=True,
                    output=f"已从脉络移除 {len(deleted_ids)} 个节点。",
                    summary=f"移除 {len(deleted_ids)} 个节点",
                    metadata={
                        "map_id": map_id,
                        "action": action,
                        "deleted_ids": deleted_ids,
                        "mutated": True,
                    },
                )

            if action == "link_nodes":
                edge = store.create_edge(
                    map_id,
                    edge_type=str(payload.get("edge_type") or "float_link"),
                    source_node_id=str(payload.get("source_node_id") or ""),
                    target_node_id=str(payload.get("target_node_id") or ""),
                    label=payload.get("label"),
                )
                return ToolResult(
                    ok=True,
                    output=f"已建立连线 (edge_id={edge['id']}, type={edge['edge_type']})。",
                    summary="已建立节点连线",
                    metadata={"map_id": map_id, "action": action, "edge": edge, "mutated": True},
                )

            if action == "unlink_edge":
                edge_id = str(payload.get("edge_id") or "").strip()
                ok = store.delete_edge(map_id, edge_id)
                return ToolResult(
                    ok=ok,
                    output="已解除连线。" if ok else f"未找到连线 {edge_id}",
                    summary="已解除连线" if ok else "连线不存在",
                    metadata={"map_id": map_id, "action": action, "mutated": ok},
                )

            if action == "clear_node_edges":
                node_id = str(payload.get("node_id") or "").strip()
                cnt = store.clear_node_edges(map_id, node_id)
                return ToolResult(
                    ok=True,
                    output=f"已清空该节点的 {cnt} 条连线。",
                    summary=f"清空 {cnt} 条连线",
                    metadata={"map_id": map_id, "action": action, "cleared": cnt, "mutated": cnt > 0},
                )

            return ToolResult(ok=False, output=f"不支持的 action: {action}", status="error")

        except (VeinNotFoundError, VeinValidationError) as exc:
            return ToolResult(ok=False, output=str(exc), summary="脉络操作失败", status="error")
