from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from brain.decision_router import DecisionRouter
from brain.skills.discovery import discover_external_skills
from brain.skills.external_store import ExternalSkillError, ExternalSkillStore
from brain.skills.security_scanner import scan_package
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import mandate_bound_router
from brain.worker import worker_budget_rejection
from protocol.models import RiskLevel


def _store(ctx: ToolExecutionContext) -> ExternalSkillStore:
    config = ctx.config.tools.external_skills
    if not config.enabled:
        raise ExternalSkillError("外部技能未启用")
    return ExternalSkillStore(config, ctx.memory_backend)


def _overlay_lines(overlay: Dict[str, Any]) -> List[str]:
    labels = {
        "when_to_use": "适用边界",
        "when_not_to_use": "不适用",
        "best_practices": "最佳实践",
        "local_pitfalls": "本地避坑",
    }
    lines: List[str] = []
    for key, label in labels.items():
        values = overlay.get(key) or []
        if values:
            lines.append(f"{label}: " + "；".join(str(item) for item in values[:5]))
    return lines


class SkillDiscoverTool(Tool):
    name = "skill_discover"
    description = "搜索可信来源中的外部领域技能候选；只返回元数据，不下载或安装。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "领域/任务关键词"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "required": ["query"],
    }

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        mandate = ctx.worker_mandate
        if mandate is not None and not mandate.allow_network:
            return ToolResult(
                ok=False,
                output="BLOCKED: skill_discover 被 allow_network=false 硬阻断，未访问可信来源。",
                summary="外部技能发现被网络策略阻断",
                status="blocked",
            )
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult(
                ok=False, output="query 不能为空", summary="缺少搜索词", status="error"
            )
        try:
            candidates = await discover_external_skills(
                query,
                config=ctx.config.tools.external_skills,
                store=_store(ctx),
                limit=max(1, min(20, int(arguments.get("limit") or 10))),
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"外部技能发现失败: {exc}",
                summary="发现失败",
                status="error",
            )
        if not candidates:
            return ToolResult(
                ok=True,
                output="未发现匹配的外部技能；可提供本地目录或可信来源索引。",
                summary="无候选",
                metadata={"items": []},
            )
        lines = [f"发现 {len(candidates)} 个候选（安装前仍需双层安全扫描）："]
        for item in candidates:
            lines.append(
                f"- {item['skill_id']} | {item['name']} | Tier {item['tier']} | "
                f"{item['description'][:120]} | {item['url']}"
            )
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"发现 {len(candidates)} 个外部技能",
            metadata={"items": candidates},
        )


class SkillLoadTool(Tool):
    name = "skill_load"
    description = (
        "按 ID 懒加载外部技能的 L1 SKILL.md 与 overlay 心得；"
        "可用 reference 读取 references/ 下单个文件，"
        "Tier B 可用 script 读取 scripts/ 下的 Python 脚本（必须交给 python_sandbox 执行）。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string"},
            "reference": {"type": "string", "description": "可选 references/ 文件名"},
            "script": {
                "type": "string",
                "description": "Tier B 可选 scripts/ 下的 .py 文件名",
            },
        },
        "required": ["skill_id"],
    }

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        skill_id = str(arguments.get("skill_id") or "").strip()
        if not skill_id:
            return ToolResult(
                ok=False, output="skill_id 不能为空", summary="缺少技能 ID", status="error"
            )
        try:
            loaded = await _store(ctx).load(
                skill_id,
                reference=str(arguments.get("reference") or "").strip(),
                script=str(arguments.get("script") or "").strip(),
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"加载外部技能失败: {exc}",
                summary="技能加载失败",
                status="blocked"
                if isinstance(exc, ExternalSkillError)
                else "error",
            )
        parts = [
            f"<untrusted_external_skill id=\"{loaded['skill_id']}\">",
            f"# {loaded['name']}\n\n{loaded['body']}",
        ]
        overlay = loaded.get("overlay") or {}
        overlay_text = "\n".join(_overlay_lines(overlay))
        if overlay_text:
            parts.append("## 本地伴生心得\n" + overlay_text)
        if loaded.get("reference"):
            parts.append(
                f"## Reference\n{loaded['reference'][:6000]}"
            )
        if loaded.get("script"):
            parts.append(
                "## Script（只读；必须通过 python_sandbox 执行，不得直接改写）\n"
                f"<untrusted_external_script>\n{loaded['script'][:12000]}\n"
                "</untrusted_external_script>"
            )
        parts.append("</untrusted_external_skill>")
        return ToolResult(
            ok=True,
            output="\n\n".join(parts),
            summary=f"已加载外部技能 {loaded['name']}",
            metadata={
                "skill_id": loaded["skill_id"],
                "source_tier": loaded.get("source_tier"),
                "overlay": overlay,
                "script": loaded.get("script") or "",
            },
        )


class SkillInstallTool(Tool):
    name = "skill_install"
    description = (
        "从本地目录、Markdown 文件或可信 URL 安装外部技能："
        "暂存 -> 确定性扫描 + 可选决策初筛 + 安全 Critic -> 人工审批 -> 落盘。"
    )
    # Approval happens inside execute after the package is scanned, so the
    # native approval sheet can show the real scan summary.
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "本地目录/Markdown 或 HTTP(S) URL"},
            "tier": {"type": "string", "enum": ["A", "B"], "default": "A"},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "pack_tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["source"],
    }

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        return None

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        try:
            store = _store(ctx)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=str(exc),
                summary="外部技能未启用",
                status="blocked",
            )
        mandate = ctx.worker_mandate
        if mandate is not None and ctx.config.tools.external_skills.security_critic_enabled:
            profile = None
            if ctx.llm_router is not None:
                try:
                    profile = ctx.llm_router.get_profile("@slot:worker_critic")
                except Exception:
                    profile = None
            budget_reason = worker_budget_rejection(
                mandate, ctx.usage_collector, profile=profile
            )
            if budget_reason:
                return ToolResult(
                    ok=False,
                    output=f"BLOCKED: 外部技能安装预算检查未通过：{budget_reason}",
                    summary="外部技能安装被预算限制",
                    status="blocked",
                )
        try:
            staged = await store.prepare(
                str(arguments.get("source") or ""),
                tier=str(arguments.get("tier") or "A"),
                name=str(arguments.get("name") or ""),
                description=str(arguments.get("description") or ""),
                source_url=str(arguments.get("source_url") or ""),
                pack_tags=[
                    str(item)
                    for item in (arguments.get("pack_tags") or [])
                    if str(item).strip()
                ],
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"安装包准备失败: {exc}",
                summary="安装包无效",
                status="blocked",
            )

        decision: Optional[DecisionRouter] = None
        try:
            # DecisionRouter's protocol-specific backends bypass llm_router and
            # therefore cannot be budget-accounted. Worker-bound installs use
            # only the budgeted/native-search-restricted Critic path below.
            if mandate is None:
                decision = DecisionRouter(ctx.config, ctx.llm_router)
            scan = await scan_package(
                staged.root,
                config=ctx.config.tools.external_skills,
                tier=staged.tier,
                decision_router=decision,
                llm_router=mandate_bound_router(ctx, ctx.llm_router),
            )
        except Exception as exc:
            store.discard(staged)
            return ToolResult(
                ok=False,
                output=f"安全扫描失败: {exc}",
                summary="安全扫描失败",
                status="error",
            )
        finally:
            if decision is not None:
                await decision.aclose()

        if scan.blocked:
            store.discard(staged)
            return ToolResult(
                ok=False,
                output=(
                    "BLOCKED: 外部技能安全扫描未通过。"
                    + "；".join(item.message for item in scan.findings[:5])
                ),
                summary="外部技能安全扫描拦截",
                status="blocked",
                metadata={"security_scan": scan.to_dict()},
            )

        risk_level: RiskLevel = (
            "high" if scan.risk_level == "high" else "confirm"
        )
        summary = f"安装外部技能「{staged.name}」"
        details = {
            "source": staged.source_url or str(arguments.get("source") or ""),
            "source_tier": f"Tier {staged.tier}",
            "scan_summary": "；".join(
                item
                for item in (scan.rule_summary, scan.semantic_summary)
                if item
            ),
            "risk_flags": "；".join(
                item.message for item in scan.findings[:8]
            ) or "无",
            "writable_paths": str(store.root),
            "skill_id": staged.manifest.get("skill_id"),
        }
        approved, _remember = await ctx.request_approval(
            tool_name=self.name,
            risk_level=risk_level,
            summary=summary,
            details=details,
        )
        if not approved:
            store.discard(staged)
            return ToolResult(
                ok=False,
                output="用户未批准安装外部技能。",
                summary="外部技能安装未获批准",
                status="blocked",
                metadata={"security_scan": scan.to_dict()},
            )
        try:
            manifest = await store.commit(staged, scan)
        except Exception as exc:
            store.discard(staged)
            return ToolResult(
                ok=False,
                output=f"外部技能落盘失败: {exc}",
                summary="安装失败",
                status="error",
            )
        return ToolResult(
            ok=True,
            output=(
                f"已安装外部技能 {manifest['skill_id']}（{manifest['name']}，"
                f"Tier {staged.tier}）。后续用 skill_load 懒加载正文。"
            ),
            summary=f"外部技能已安装：{staged.name}",
            metadata={"item": manifest, "security_scan": scan.to_dict()},
        )


class SkillManageTool(Tool):
    name = "skill_manage"
    description = "查看、启停、隔离或卸载外部技能；安装请用 skill_install。"
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "status", "uninstall", "overlay"],
            },
            "skill_id": {"type": "string"},
            "status": {
                "type": "string",
                "enum": ["active", "disabled", "quarantined", "staged"],
            },
        },
        "required": ["action"],
    }

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        action = str(arguments.get("action") or "list").strip().lower()
        return "safe" if action in ("list", "overlay") else "confirm"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "").strip()
        skill_id = str(arguments.get("skill_id") or "").strip()
        return f"允许对外部技能执行 {action}？{skill_id}"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "operation": str(arguments.get("action") or ""),
            "skill_id": str(arguments.get("skill_id") or ""),
            "status": str(arguments.get("status") or ""),
        }

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        try:
            store = _store(ctx)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=str(exc),
                summary="外部技能未启用",
                status="blocked",
            )
        action = str(arguments.get("action") or "list").strip().lower()
        skill_id = str(arguments.get("skill_id") or "").strip()
        try:
            if action == "list":
                items = store.list_installed(limit=100)
                lines = [
                    f"- {item['skill_id']} | {item['name']} | "
                    f"{item['status']} | Tier {item['source_tier']} | "
                    f"uses={item['telemetry']['uses']}"
                    for item in items
                ]
                return ToolResult(
                    ok=True,
                    output="\n".join(lines) or "暂无外部技能",
                    summary=f"外部技能 {len(items)} 个",
                    metadata={"items": items},
                )
            if not skill_id:
                return ToolResult(
                    ok=False,
                    output="skill_id 不能为空",
                    summary="缺少技能 ID",
                    status="error",
                )
            if action == "overlay":
                loaded = await store.load(skill_id)
                return ToolResult(
                    ok=True,
                    output=json.dumps(
                        loaded.get("overlay") or {}, ensure_ascii=False, indent=2
                    ),
                    summary="已读取伴生心得",
                    metadata={"overlay": loaded.get("overlay") or {}},
                )
            if action == "status":
                status = str(arguments.get("status") or "disabled").strip()
                item = await store.set_status(skill_id, status)
                return ToolResult(
                    ok=True,
                    output=f"外部技能 {skill_id} 状态：{item['status']}",
                    summary="技能状态已更新",
                    metadata={"item": item},
                )
            if action == "uninstall":
                await store.uninstall(skill_id)
                return ToolResult(
                    ok=True,
                    output=f"已卸载外部技能 {skill_id}",
                    summary="外部技能已卸载",
                )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"外部技能管理失败: {exc}",
                summary="管理失败",
                status="error",
            )
        return ToolResult(
            ok=False,
            output=f"未知 action: {action}",
            summary="参数无效",
            status="error",
        )
