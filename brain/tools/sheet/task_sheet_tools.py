from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from brain.sheet.indexer import SheetIndexer
from brain.sheet.store import SheetStore, SheetStoreError
from brain.sheet.task_executor import SheetTaskExecutor, sanitize_public_error
from brain.sheet.task_schedule_sync import sync_sheet_schedules
from brain.sheet.task_template import build_autonomous_task_table_payload
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


def _wiki_root(ctx: ToolExecutionContext) -> Path:
    return Path(str(ctx.config.wiki.root_dir)).expanduser()


def _redact_fn(ctx: ToolExecutionContext):
    fn = getattr(ctx.config, "redact_secrets", None)
    return fn if callable(fn) else None


class SheetCreateTaskBoardTool(Tool):
    """Create a ready-to-use Autonomous Task Smart Table with schedule & AI execution columns."""

    name = "sheet_create_task_board"
    description = (
        "一键创建一张「AI 自主任务总控表」（.qtable.json），内置任务名称、执行方式、状态、"
        "执行指令、定时规则、启用定时、交付策略、产出文档与执行摘要列，支持看板泳道与定时自主执行。"
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "任务表标题，默认「AI 自主任务总控表」",
            },
            "include_samples": {
                "type": "boolean",
                "description": "是否预置 2 条示例任务行，默认 true",
            },
        },
    }
    default_risk: RiskLevel = "safe"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        title = str(arguments.get("title") or "AI 自主任务总控表").strip()
        return f"正在创建自主任务表：{title[:28]}…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        title = str(arguments.get("title") or "AI 自主任务总控表").strip()
        include_samples = arguments.get("include_samples", True)
        store = SheetStore(_wiki_root(ctx) / "sheets")
        try:
            empty = store.create_empty_table(title)
            payload = build_autonomous_task_table_payload(
                title=title, include_samples=bool(include_samples)
            )
            table = store.save_table(empty.path, payload, base_revision=empty.revision)
        except SheetStoreError as exc:
            safe = sanitize_public_error(exc, fallback="创建任务表失败。", redact=_redact_fn(ctx))
            return ToolResult(ok=False, output=safe, summary="创建失败", status="error")

        if ctx.memory_backend is not None:
            await SheetIndexer.index_table(ctx.memory_backend, table)
            await sync_sheet_schedules(ctx.memory_backend, table, table.path)

        return ToolResult(
            ok=True,
            output=(
                f"已创建自主任务表《{table.title}》（`{table.path}`），共 {table.row_count} 条示例任务、"
                f"{len(table.columns)} 列。勾选「启用定时」并填写定时规则（如 `工作日 09:00` / `每 30 分钟`）即可自动调度执行。"
            ),
            summary=f"已创建自主任务表 {table.path}",
            status="ok",
            metadata={"sheet_path": table.path, "title": table.title, "revision": table.revision},
        )


class SheetRunRowTaskTool(Tool):
    """Trigger autonomous background execution for a specific row in an Autonomous Task Table."""

    name = "sheet_run_row_task"
    description = (
        "立即触发自主任务智能表中指定行（row_id）的 AI 自主后台执行，执行完成后自动生成活文档并回写状态与产出芯片。"
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {
                "type": "string",
                "description": "任务表路径（如 ai-tasks.qtable.json）",
            },
            "row_id": {
                "type": "string",
                "description": "要执行的任务行 ID（如 row_1）",
            },
        },
        "required": ["sheet_path", "row_id"],
    }
    default_risk: RiskLevel = "safe"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在触发任务行 {arguments.get('row_id', '')} 自主执行…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        row_id = str(arguments.get("row_id") or "").strip()
        if not sheet_path or not row_id:
            return ToolResult(
                ok=False,
                output="请提供 sheet_path 和 row_id。",
                summary="参数缺失",
                status="error",
            )
        executor = getattr(ctx.task_runner, "sheet_task_executor", None) if ctx.task_runner is not None else None
        if executor is None:
            return ToolResult(
                ok=False,
                output="自主任务执行引擎当前未挂载，无法触发行任务。",
                summary="执行引擎未就绪",
                status="error",
            )
        res = await executor.trigger_row(
            sheet_path,
            row_id,
            trigger="tool",
            source_session_id=ctx.session_id,
        )
        if not res.get("ok"):
            safe = sanitize_public_error(res.get("error"), fallback="触发自主任务失败。", redact=_redact_fn(ctx))
            return ToolResult(
                ok=False,
                output=safe,
                summary="触发失败",
                status="error",
                metadata={"ok": False, "already_running": bool(res.get("already_running"))},
            )
        return ToolResult(
            ok=True,
            output=str(res.get("message") or f"已启动任务行 {row_id}"),
            summary=f"已启动 {row_id} ({res.get('bg_task_id', '')})",
            status="ok",
            metadata=res,
        )


__all__ = ["SheetCreateTaskBoardTool", "SheetRunRowTaskTool"]
