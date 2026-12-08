from __future__ import annotations

from typing import Any, Dict, List

from brain.connectors import ConnectorRegistry
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


class TriggerManageTool(Tool):
    name = "trigger_manage"
    description = (
        "管理启明星连接器目录与事件驱动自动化规则（支持查看连接器、创建/暂停/恢复/删除规则及查看触发审计历史）。"
        "创建邮件类 worker_task 规则时必须提供 allow_senders 发件人白名单（fail-closed）。"
    )
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "list_connectors",
                    "list",
                    "create",
                    "pause",
                    "resume",
                    "delete",
                    "events",
                ],
                "description": "操作类型",
            },
            "trigger_id": {
                "type": "string",
                "description": "目标规则 ID（pause/resume/delete/events 必填）",
            },
            "connector_id": {
                "type": "string",
                "description": "连接器 ID（如 local_fs / macos_native / webhook / email_gmail / github）",
            },
            "event_type": {
                "type": "string",
                "description": "事件类型（如 file.created / calendar.upcoming / webhook.received / email.received）",
            },
            "name": {
                "type": "string",
                "description": "规则名称（create 必填）",
            },
            "action_kind": {
                "type": "string",
                "enum": ["proactive_notice", "sheet_row", "worker_task"],
                "description": "触发后执行动作，默认 proactive_notice",
            },
            "source_config": {
                "type": "object",
                "description": "事件源配置（如 paths / extract_fields，禁止写入明文密钥）",
            },
            "filter_config": {
                "type": "object",
                "description": "0-Token 确定性过滤条件（如 allow_senders / path_globs / contains_any）",
            },
            "action_config": {
                "type": "object",
                "description": "动作配置（如 goal_template / worker_slug / packs / sheet_path）",
            },
            "cooldown_sec": {
                "type": "integer",
                "description": "冷却秒数，默认 30",
            },
            "limit": {
                "type": "integer",
                "description": "events 查询条数上限，默认 20",
            },
        },
        "required": ["action"],
    }

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        action = str(arguments.get("action") or "").strip().lower()
        if action == "delete":
            return "confirm"
        if action == "create" and str(arguments.get("action_kind") or "") == "worker_task":
            return "confirm"
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "list").strip().lower()
        labels = {
            "list_connectors": "正在查看连接器目录…",
            "list": "正在查询自动化规则…",
            "create": f"正在创建自动化规则：{str(arguments.get('name') or '')[:20]}",
            "pause": "正在暂停自动化规则…",
            "resume": "正在恢复自动化规则…",
            "delete": "正在删除自动化规则…",
            "events": "正在查询事件触发历史…",
        }
        return labels.get(action, "正在管理自动化规则…")

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        backend = ctx.memory_backend
        if backend is None:
            return ToolResult(
                ok=False,
                output="未启用 SQLite 记忆库，无法管理连接器与事件触发器。",
                summary="无记忆库",
                status="error",
            )

        action = str(arguments.get("action") or "").strip().lower()
        registry = ConnectorRegistry(backend=backend)

        if action == "list_connectors":
            views = await registry.list_views()
            lines: List[str] = []
            for v in views:
                ev_list = ", ".join(e.event_type for e in v.manifest.event_sources) or "无事件源"
                state = "已启用" if v.enabled else "未启用"
                lines.append(
                    f"- {v.manifest.connector_id}（{v.manifest.display_name}）| {state} | 认证: {v.manifest.auth.kind} | 事件: {ev_list}"
                )
            return ToolResult(
                ok=True,
                output="\n".join(lines),
                summary=f"共 {len(views)} 个内置连接器",
            )

        if action == "list":
            connector_id = str(arguments.get("connector_id") or "").strip().lower() or None
            rules = await backend.list_trigger_rules(connector_id=connector_id)
            if not rules:
                return ToolResult(ok=True, output="当前没有已配置的事件触发规则。", summary="无触发规则")
            lines = [
                f"- {r.trigger_id} | {r.status} | {r.connector_id}/{r.event_type} -> {r.action_kind} | {r.name}"
                for r in rules
            ]
            return ToolResult(
                ok=True,
                output="\n".join(lines),
                summary=f"共找到 {len(rules)} 条自动化规则",
            )

        if action == "create":
            connector_id = str(arguments.get("connector_id") or "").strip().lower()
            event_type = str(arguments.get("event_type") or "").strip().lower()
            name = str(arguments.get("name") or "").strip()
            action_kind = str(arguments.get("action_kind") or "proactive_notice").strip()
            if not connector_id or not event_type or not name:
                return ToolResult(
                    ok=False,
                    output="创建规则必须提供 connector_id、event_type 与 name。",
                    summary="参数缺失",
                    status="error",
                )
            if action_kind not in ("proactive_notice", "sheet_row", "worker_task"):
                return ToolResult(
                    ok=False,
                    output=f"不支持的 action_kind: {action_kind}",
                    summary="动作类型无效",
                    status="error",
                )
            ev_spec = registry.get_event_source(connector_id, event_type)
            if ev_spec is None:
                return ToolResult(
                    ok=False,
                    output=f"连接器 '{connector_id}' 不支持事件类型 '{event_type}'。",
                    summary="事件源无效",
                    status="error",
                )
            source_cfg = arguments.get("source_config") if isinstance(arguments.get("source_config"), dict) else {}
            filter_cfg = arguments.get("filter_config") if isinstance(arguments.get("filter_config"), dict) else {}
            action_cfg = arguments.get("action_config") if isinstance(arguments.get("action_config"), dict) else {}

            # Enforce ADR-0005 fail-closed allowlist for email worker rules
            if event_type == "email.received" and action_kind == "worker_task":
                allow_senders = filter_cfg.get("allow_senders") or source_cfg.get("allow_senders")
                if not isinstance(allow_senders, list) or not any(
                    str(s).strip() for s in allow_senders
                ):
                    return ToolResult(
                        ok=False,
                        output="安全限制（fail-closed）：创建邮件触发 Worker 规则时必须在 filter_config.allow_senders 中指定发件人或域名白名单。",
                        summary="缺少发件人白名单",
                        status="blocked",
                    )

            rule = TriggerRuleRecord(
                trigger_id=new_trigger_id(),
                connector_id=connector_id,
                event_type=event_type,
                name=name[:120],
                action_kind=action_kind,  # type: ignore[arg-type]
                source_config=source_cfg,
                filter_config=filter_cfg,
                action_config=action_cfg,
                trust_tier=ev_spec.default_trust_tier,
                cooldown_sec=int(arguments.get("cooldown_sec", 30)),
                status="active",
            )
            try:
                saved = await backend.upsert_trigger_rule(rule)
            except ValueError as exc:
                return ToolResult(
                    ok=False,
                    output=f"规则配置被安全门禁拒绝：{exc}",
                    summary="配置不合法",
                    status="blocked",
                )
            return ToolResult(
                ok=True,
                output=(
                    f"已创建自动化规则 {saved.trigger_id}：\n"
                    f"- 名称：{saved.name}\n"
                    f"- 事件源：{saved.connector_id}/{saved.event_type}（信任等级 {saved.trust_tier}）\n"
                    f"- 动作：{saved.action_kind}"
                ),
                summary=f"已创建规则「{saved.name[:20]}」",
                metadata={"trigger_id": saved.trigger_id},
            )

        trigger_id = str(arguments.get("trigger_id") or "").strip()
        if not trigger_id:
            return ToolResult(
                ok=False,
                output=f"操作 '{action}' 必须提供 trigger_id。",
                summary="缺少 trigger_id",
                status="error",
            )

        if action in ("pause", "resume"):
            new_status = "paused" if action == "pause" else "active"
            updated = await backend.update_trigger_rule_status(
                trigger_id,
                status=new_status,
                consecutive_rejections=0 if new_status == "active" else None,
            )
            if updated is None:
                return ToolResult(
                    ok=False,
                    output=f"未找到规则 {trigger_id}。",
                    summary="规则不存在",
                    status="error",
                )
            verb = "暂停" if new_status == "paused" else "恢复"
            return ToolResult(
                ok=True,
                output=f"已{verb}自动化规则 {updated.trigger_id}（{updated.name}）。",
                summary=f"已{verb}「{updated.name[:20]}」",
            )

        if action == "delete":
            deleted = await backend.delete_trigger_rule(trigger_id)
            if not deleted:
                return ToolResult(
                    ok=False,
                    output=f"未找到规则 {trigger_id}。",
                    summary="规则不存在",
                    status="error",
                )
            return ToolResult(
                ok=True,
                output=f"已删除自动化规则 {trigger_id}。",
                summary="已删除规则",
            )

        if action == "events":
            limit = max(1, min(50, int(arguments.get("limit") or 20)))
            events = await backend.list_trigger_events(trigger_id, limit=limit)
            if not events:
                return ToolResult(ok=True, output=f"规则 {trigger_id} 暂无触发记录。", summary="无触发记录")
            lines = [
                f"- {ev.event_id} | {ev.decision} | {ev.trust_tier} | task={ev.linked_task_id or '-'} | {ev.reason}"
                for ev in events
            ]
            return ToolResult(
                ok=True,
                output="\n".join(lines),
                summary=f"共 {len(events)} 条触发记录",
            )

        return ToolResult(
            ok=False,
            output=f"不支持的操作类型: {action}",
            summary="操作无效",
            status="error",
        )
