from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

_ALLOWED_HUNK_MODES = {"replace", "insert_after", "append"}
_MAX_HUNKS = 20


class DocProposeDiffTool(Tool):
    """Propose a non-destructive Inline Diff on the currently open Live Document."""

    name = "doc_propose_diff"
    description = (
        "向用户当前打开的活文档（Live Document）推送非破坏性 Inline Diff 改写建议，由用户在文档内逐块接受或拒绝（绝不直接写盘）。"
        "调用前应使用上下文中的 `doc_path` 与最新 `base_revision`；"
        "每个 hunk 支持 mode=replace（替换精确锚点 old_text）、insert_after（在 old_text 后插入）或 append（文末追加）。"
    )
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "doc_path": {
                "type": "string",
                "description": "目标 Wiki 相对路径，例如 topics/architecture.md。",
            },
            "base_revision": {
                "type": "string",
                "description": "当前文档 12 位修订号（来自活文档上下文或 wiki_read）。",
            },
            "summary": {
                "type": "string",
                "description": "一句话说明本次修改意图，展示在审阅栏。",
            },
            "hunks": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_HUNKS,
                "description": "要挂起审阅的修改块列表。",
                "items": {
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": ["replace", "insert_after", "append"],
                            "description": "修改方式：replace / insert_after / append。",
                        },
                        "old_text": {
                            "type": "string",
                            "description": "原文精确锚点（mode 为 replace 或 insert_after 时必填，且须在文档或选区内唯一匹配；优先使用不含 Markdown 标记的纯文本行，文末补充请直接用 mode=append）。",
                        },
                        "new_text": {
                            "type": "string",
                            "description": "建议替换或新增的 Markdown 文本。",
                        },
                        "reason": {
                            "type": "string",
                            "description": "可选，该块修改理由。",
                        },
                    },
                    "required": ["mode", "new_text"],
                },
            },
        },
        "required": ["doc_path", "base_revision", "hunks"],
    }

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        return None

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        path = str(arguments.get("doc_path") or "").strip()
        return f"正在向 {path or '活文档'} 推送改写建议…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        return "推送文档 Inline Diff 审阅建议"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        doc_path = str(arguments.get("doc_path") or "").strip()
        base_revision = str(arguments.get("base_revision") or "").strip()
        summary = str(arguments.get("summary") or "").strip()
        raw_hunks = arguments.get("hunks")

        if not doc_path:
            return ToolResult(
                ok=False,
                output="doc_path 不能为空。",
                summary="缺少文档路径",
                status="error",
            )
        if not base_revision:
            return ToolResult(
                ok=False,
                output="base_revision 不能为空，请使用当前活文档上下文或 wiki_read 返回的修订号。",
                summary="缺少修订号",
                status="error",
            )
        if not isinstance(raw_hunks, list) or not raw_hunks:
            return ToolResult(
                ok=False,
                output="hunks 必须为非空数组。",
                summary="缺少修改块",
                status="error",
            )
        if len(raw_hunks) > _MAX_HUNKS:
            return ToolResult(
                ok=False,
                output=f"单次提案最多包含 {_MAX_HUNKS} 个 hunk。",
                summary="修改块过多",
                status="error",
            )

        normalized_hunks: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_hunks, start=1):
            if not isinstance(item, dict):
                return ToolResult(
                    ok=False,
                    output=f"第 {idx} 个 hunk 必须是对象。",
                    summary="hunk 格式非法",
                    status="error",
                )
            mode = str(item.get("mode") or "replace").strip().lower()
            if mode not in _ALLOWED_HUNK_MODES:
                return ToolResult(
                    ok=False,
                    output=f"第 {idx} 个 hunk 的 mode 非法：{mode}（仅支持 replace/insert_after/append）。",
                    summary="hunk mode 非法",
                    status="error",
                )
            old_text = str(item.get("old_text") or "")
            if mode in {"replace", "insert_after"} and not old_text.strip():
                return ToolResult(
                    ok=False,
                    output=f"第 {idx} 个 hunk 为 {mode} 模式，必须提供非空 old_text 精确锚点。",
                    summary="缺少原文锚点",
                    status="error",
                )
            if "new_text" not in item or not isinstance(item.get("new_text"), str):
                return ToolResult(
                    ok=False,
                    output=f"第 {idx} 个 hunk 必须提供字符串类型 new_text。",
                    summary="缺少新文本",
                    status="error",
                )
            normalized_hunks.append(
                {
                    "hunk_id": str(item.get("hunk_id") or f"h{idx}"),
                    "mode": mode,
                    "old_text": old_text,
                    "new_text": item["new_text"],
                    "reason": str(item.get("reason") or "").strip(),
                }
            )

        proposal_id = f"prop_{uuid.uuid4().hex[:10]}"
        res = await ctx.invoke_surface_action(
            "live_doc",
            "doc.propose_diff",
            {
                "proposal_id": proposal_id,
                "doc_path": doc_path,
                "base_revision": base_revision,
                "summary": summary or f"建议修改 {doc_path}",
                "hunks": normalized_hunks,
            },
        )

        if res.ok:
            staged = int(res.data.get("staged_hunks") or len(normalized_hunks))
            return ToolResult(
                ok=True,
                output=(
                    f"已向活文档 `{doc_path}` 推送 {staged} 处 Inline Diff 审阅建议（proposal_id={proposal_id}）。"
                    "用户可在编辑器内逐块点击「接受」或「拒绝」。"
                ),
                summary=f"已推送 {staged} 处文档审阅建议",
                metadata={
                    "proposal_id": proposal_id,
                    "doc_path": doc_path,
                    "status": res.status or "staged",
                    "staged_hunks": staged,
                },
            )

        err_msg = ctx.config.redact_secrets(
            res.error_message or f"推送文档改写失败（{res.error_code or 'execution_failed'}）"
        )
        hint = ""
        if res.error_code == "conflict":
            cur_rev = str(res.data.get("current_revision") or "").strip()
            hint = (
                f" 文档已被用户并发修改（最新修订号: {cur_rev}），请先获取最新内容后再重新提案。"
                if cur_rev
                else " 文档已被用户并发修改，请重新读取后再提案。"
            )
        elif res.error_code == "not_open":
            hint = " 该文档当前未在活文档工作台打开；可先调用 open_qimingxing_ui(action='open_workspace', doc_path=...) 打开它，或直接以文本给出修改建议。"
        elif res.error_code == "not_supported":
            hint = " 当前没有在线活文档工作台连接，请直接以 Markdown 文本向用户展示修改建议。"
        elif res.error_code in {"anchor_not_found", "anchor_ambiguous"}:
            hint = " 请提供更精确且唯一的 old_text 原文锚点，或先调用 wiki_read 核对原文。"

        return ToolResult(
            ok=False,
            output=f"{err_msg}{hint}",
            summary=f"文档提案失败 ({res.error_code or 'error'})",
            status="error",
            metadata={
                "proposal_id": proposal_id,
                "doc_path": doc_path,
                "error_code": res.error_code,
                "data": res.data,
            },
        )
