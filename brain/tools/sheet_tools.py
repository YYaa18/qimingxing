from __future__ import annotations

import base64
import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict

from brain.sheet.scripts import SheetScriptError, SheetScriptStore
from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStore,
    SheetStoreError,
    SheetTable,
)
from brain.tools.python_sandbox import PythonSandboxTool, scan_python_code
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel

_MAX_RENDER_CHARS = 12000
_MAX_SCHEMA_COLUMNS = 80


def _store(ctx: ToolExecutionContext) -> SheetStore:
    return SheetStore(Path(ctx.config.wiki.root_dir).expanduser() / "sheets")


def _script_store(ctx: ToolExecutionContext) -> SheetScriptStore:
    return SheetScriptStore(_store(ctx).root)


def _redact(ctx: ToolExecutionContext, text: str) -> str:
    return ctx.config.redact_secrets(text)


def _error(prefix: str, exc: Exception) -> ToolResult:
    return ToolResult(
        ok=False,
        output=f"{prefix}: {exc}",
        summary="智能表读取失败",
        status="error",
    )


def _column_caption(column: Dict[str, Any]) -> str:
    name = str(column.get("name") or column.get("title") or column.get("column_id") or "").strip()
    column_type = str(column.get("type") or "").strip()
    column_id = str(column.get("column_id") or column.get("id") or "").strip()
    label = name or column_id or "未命名列"
    if column_type:
        label = f"{label} ({column_type})"
    if column_id and name and column_id != name:
        label = f"{label} id={column_id}"
    return label


def _render_schema(table: SheetTable, *, include_views: bool) -> str:
    status = "已保存" if not table.revision_stale else "磁盘修订号不一致，读取时已重新计算"
    lines = [
        f"[path: {table.path} | revision: {table.revision} | state: {status}]",
        f"# {table.title}",
        f"共 {table.row_count} 行，{len(table.columns)} 列。",
    ]
    if table.stored_revision and table.stored_revision != table.revision:
        lines.append(
            f"注意：文件内 revision={table.stored_revision}，按内容重算为 {table.revision}。"
        )
    lines.append("")
    lines.append(f"## 列 ({len(table.columns)})")
    if table.columns:
        for column in table.columns[:_MAX_SCHEMA_COLUMNS]:
            lines.append(f"- {_column_caption(column)}")
        if len(table.columns) > _MAX_SCHEMA_COLUMNS:
            lines.append(
                f"- …（其余 {len(table.columns) - _MAX_SCHEMA_COLUMNS} 列已省略）"
            )
    else:
        lines.append("- （未声明列；行数据以 JSON 键为准）")
    if include_views:
        lines.append("")
        lines.append(f"## 视图 ({len(table.views)})")
        if table.views:
            for view in table.views:
                name = str(view.get("name") or view.get("title") or view.get("view_id") or "").strip()
                view_type = str(view.get("type") or "").strip()
                label = name or "未命名视图"
                if view_type:
                    label = f"{label} ({view_type})"
                lines.append(f"- {label}")
        else:
            lines.append("- （未声明视图）")
    return "\n".join(lines)


def _render_rows(payload: Dict[str, Any]) -> str:
    header = (
        f"[path: {payload['path']} | revision: {payload['revision']} | "
        f"matched: {payload['matched']} | returned: {payload['returned']}]"
    )
    body = json.dumps(payload["rows"], ensure_ascii=False, indent=2, default=str)
    suffix = "\n（结果已按 limit 截断，可用 offset 翻页。）" if payload.get("truncated") else ""
    return truncate_head_tail(
        f"{header}\n{body}{suffix}",
        _MAX_RENDER_CHARS,
        notice="智能表结果已按输出预算截断",
    )


def _render_summary(summary: Dict[str, Any]) -> str:
    header = (
        f"[path: {summary['path']} | revision: {summary['revision']} | "
        f"rows: {summary['row_count']} | columns: {summary['column_count']}]"
    )
    body = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    return truncate_head_tail(
        f"{header}\n{body}",
        _MAX_RENDER_CHARS,
        notice="智能表汇总已按输出预算截断",
    )


class SheetReadTool(Tool):
    name = "sheet_read"
    description = (
        "读取本地 AI 智能表（.qtable.json）的 schema、行预览或汇总统计。"
        "只读磁盘内容，不包含表格编辑器内尚未保存的修改；"
        "需要筛选、排序或分页查询时改用 sheet_query。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "mode": {
                "type": "string",
                "enum": ["schema", "rows", "summary"],
                "description": "schema=列/视图结构；rows=行预览；summary=列统计",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选，仅返回指定列（列名或 column_id）",
            },
            "include_views": {"type": "boolean"},
        },
        "required": ["path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在读取智能表…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", status="error")
        mode = str(arguments.get("mode") or "schema").strip().lower()
        if mode not in {"schema", "rows", "summary"}:
            return ToolResult(
                ok=False,
                output=f"不支持的 mode：{mode}",
                status="error",
            )
        store = _store(ctx)
        try:
            if mode == "schema":
                table = store.read_table(path)
                text = _render_schema(
                    table,
                    include_views=bool(arguments.get("include_views", True)),
                )
                return ToolResult(
                    ok=True,
                    output=_redact(ctx, text),
                    summary=f"已读取智能表结构 {table.path}",
                    metadata={
                        "path": table.path,
                        "title": table.title,
                        "revision": table.revision,
                        "row_count": table.row_count,
                        "column_count": len(table.columns),
                        "view_count": len(table.views),
                        "mode": mode,
                    },
                )

            if mode == "summary":
                summary = store.summary(path)
                return ToolResult(
                    ok=True,
                    output=_redact(ctx, _render_summary(summary)),
                    summary=f"已汇总智能表 {summary['path']}",
                    metadata={
                        "path": summary["path"],
                        "title": summary["title"],
                        "revision": summary["revision"],
                        "row_count": summary["row_count"],
                        "column_count": summary["column_count"],
                        "mode": mode,
                    },
                )

            payload = store.query_rows(
                path,
                limit=int(arguments.get("limit") or 50),
                offset=int(arguments.get("offset") or 0),
                columns=arguments.get("columns") or None,
            )
            return ToolResult(
                ok=True,
                output=_redact(ctx, _render_rows(payload)),
                summary=f"已读取智能表 {payload['path']} 的 {payload['returned']} 行",
                metadata={
                    "path": payload["path"],
                    "title": payload["title"],
                    "revision": payload["revision"],
                    "matched": payload["matched"],
                    "returned": payload["returned"],
                    "truncated": payload["truncated"],
                    "mode": mode,
                },
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return _error("读取智能表失败", exc)


class SheetQueryTool(Tool):
    name = "sheet_query"
    description = (
        "按条件查询本地 AI 智能表（.qtable.json）：支持字段筛选、排序、全文搜索与分页。"
        "只读磁盘内容；需要 schema 或简单预览时用 sheet_read。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string"},
                        "op": {
                            "type": "string",
                            "enum": [
                                "eq",
                                "ne",
                                "contains",
                                "not_contains",
                                "in",
                                "not_in",
                                "gt",
                                "gte",
                                "lt",
                                "lte",
                                "is_empty",
                                "is_not_empty",
                            ],
                        },
                        "value": {},
                    },
                    "required": ["column", "op"],
                },
            },
            "sort": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string"},
                        "direction": {"type": "string", "enum": ["asc", "desc"]},
                    },
                    "required": ["column"],
                },
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选，仅返回指定列（列名或 column_id）",
            },
            "search": {"type": "string", "description": "跨全部单元格的全文搜索"},
        },
        "required": ["path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在查询智能表…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", status="error")
        try:
            payload = _store(ctx).query_rows(
                path,
                filters=arguments.get("filters") or None,
                sort=arguments.get("sort") or None,
                limit=int(arguments.get("limit") or 50),
                offset=int(arguments.get("offset") or 0),
                columns=arguments.get("columns") or None,
                search=str(arguments.get("search") or ""),
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return _error("查询智能表失败", exc)
        return ToolResult(
            ok=True,
            output=_redact(ctx, _render_rows(payload)),
            summary=(
                f"智能表 {payload['path']} 命中 {payload['matched']} 行，"
                f"返回 {payload['returned']} 行"
            ),
            metadata={
                "path": payload["path"],
                "title": payload["title"],
                "revision": payload["revision"],
                "matched": payload["matched"],
                "returned": payload["returned"],
                "truncated": payload["truncated"],
                "columns": payload["columns"],
            },
        )


class SheetProposeDiffTool(Tool):
    name = "sheet_propose_diff"
    description = (
        "为本地 AI 智能表生成非破坏性修改提案：支持列/行/单元格/视图变更。"
        "提案不会直接写盘；会进入待审阅队列，用户确认后再通过 PUT /api/sheet 落盘。"
        "必须携带当前 base_revision，过期会返回 conflict。"
    )
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "base_revision": {
                "type": "string",
                "description": "当前表格修订号（来自 sheet_read / surface context）",
            },
            "summary": {
                "type": "string",
                "description": "给用户看的一句话提案摘要",
            },
            "ops": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "操作数组：add_column / update_column / delete_column / "
                    "update_cells / insert_rows / delete_rows / set_view / delete_view / "
                    "annotate_cells / delete_annotation"
                ),
            },
        },
        "required": ["sheet_path", "base_revision", "ops"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在生成智能表修改提案…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        base_revision = str(arguments.get("base_revision") or "").strip()
        ops = arguments.get("ops")
        summary = str(arguments.get("summary") or "").strip()
        if not sheet_path:
            return ToolResult(ok=False, output="sheet_path 不能为空", status="error")
        if not base_revision:
            return ToolResult(ok=False, output="base_revision 不能为空", status="error")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, output="ops 必须是非空数组", status="error")

        store = _store(ctx)
        try:
            new_raw, summaries = store.apply_ops(
                sheet_path,
                ops,
                base_revision=base_revision,
            )
        except SheetRevisionConflict as exc:
            return ToolResult(
                ok=False,
                output=(
                    f"智能表修订号冲突：当前为 {exc.current_revision}，"
                    "请先重新读取表格再生成提案。"
                ),
                summary="智能表修订号冲突",
                status="error",
                metadata={
                    "error_code": "conflict",
                    "current_revision": exc.current_revision,
                },
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(
                ok=False,
                output=f"生成智能表提案失败: {exc}",
                summary="智能表提案失败",
                status="error",
            )

        proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
        backend = ctx.memory_backend
        if backend is None or not hasattr(backend, "create_sheet_proposal"):
            return ToolResult(
                ok=False,
                output="当前运行环境没有可用的提案存储。",
                summary="提案存储不可用",
                status="error",
            )
        await backend.create_sheet_proposal(
            proposal_id=proposal_id,
            sheet_path=sheet_path,
            base_revision=base_revision,
            ops=ops,
            summary=summary or f"修改 {len(ops)} 处智能表内容",
        )
        new_revision = str(new_raw.get("revision") or "")
        return ToolResult(
            ok=True,
            output=(
                f"已生成智能表修改提案（{len(ops)} 项操作，proposal_id={proposal_id}）。"
                "打开对应表格后可审阅并接受；提案不会自动写盘。"
            ),
            summary=f"已生成智能表提案：{', '.join(summaries[:3])}",
            metadata={
                "proposal_id": proposal_id,
                "sheet_path": sheet_path,
                "base_revision": base_revision,
                "new_revision": new_revision,
                "ops_count": len(ops),
                "summaries": summaries,
                "status": "pending",
            },
        )


class SheetScriptSaveTool(Tool):
    name = "sheet_script_save"
    description = (
        "保存可复用的智能表 Python 脚本或跨表配方。"
        "表内脚本存到 sheets/<slug>.scripts/；配方存到 sheets/_recipes/ 并带 expected_columns 签名。"
        "保存前会做静态 AST 安全预检；执行仍需 sheet_run_script。"
    )
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string"},
            "script_id": {
                "type": "string",
                "description": "脚本 ID；保存配方时作为 recipe_slug 使用",
            },
            "scope": {"type": "string", "enum": ["script", "recipe"]},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "code": {"type": "string"},
            "expected_columns": {
                "type": "array",
                "items": {"type": "string"},
            },
            "parameters": {"type": "object"},
        },
        "required": ["sheet_path", "script_id", "name", "code"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在保存表格脚本…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        script_id = str(arguments.get("script_id") or "").strip()
        scope = str(arguments.get("scope") or "script").strip().lower()
        name = str(arguments.get("name") or "").strip()
        code = str(arguments.get("code") or "")
        if not sheet_path or not script_id or not code.strip():
            return ToolResult(
                ok=False,
                output="sheet_path、script_id 与 code 不能为空",
                status="error",
            )
        issues = scan_python_code(code)
        if issues:
            return ToolResult(
                ok=False,
                output="脚本静态安全预检拒绝：" + "；".join(issues[:5]),
                summary="脚本预检拒绝",
                status="blocked",
            )
        store = _script_store(ctx)
        try:
            saved = (
                store.save_recipe(
                    script_id,
                    name=name or script_id,
                    code=code,
                    expected_columns=arguments.get("expected_columns") or [],
                    parameters=arguments.get("parameters") or {},
                    description=str(arguments.get("description") or ""),
                )
                if scope == "recipe"
                else store.save_script(
                    sheet_path,
                    script_id,
                    name=name or script_id,
                    code=code,
                    expected_columns=arguments.get("expected_columns") or [],
                    parameters=arguments.get("parameters") or {},
                    description=str(arguments.get("description") or ""),
                )
            )
        except SheetScriptError as exc:
            return ToolResult(ok=False, output=str(exc), status="error")
        return ToolResult(
            ok=True,
            output=f"已保存{('配方' if scope == 'recipe' else '表格脚本')}「{saved.name}」。",
            summary=f"已保存脚本 {saved.name}",
            metadata={
                "script_id": saved.script_id,
                "kind": saved.kind,
                "path": saved.path,
                "name": saved.name,
            },
        )


class SheetRunScriptTool(Tool):
    name = "sheet_run_script"
    description = (
        "在 Seatbelt Python 沙箱中运行已保存的智能表脚本或配方，读取只读表格快照，"
        "脚本必须把 op 列表写入 output_diff.json；结果会校验并转为待审阅提案，不直接写盘。"
    )
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string"},
            "base_revision": {"type": "string"},
            "script_id": {"type": "string"},
            "recipe_slug": {"type": "string"},
            "timeout_sec": {"type": "integer", "minimum": 1, "maximum": 60},
            "parameters": {
                "type": "object",
                "description": "覆盖脚本/配方默认参数的键值对象",
            },
        },
        "required": ["sheet_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在沙箱中运行表格脚本…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        script_id = str(arguments.get("script_id") or "").strip()
        recipe_slug = str(arguments.get("recipe_slug") or "").strip()
        base_revision = str(arguments.get("base_revision") or "").strip()
        if not sheet_path:
            return ToolResult(ok=False, output="sheet_path 不能为空", status="error")
        if not script_id and not recipe_slug:
            return ToolResult(
                ok=False,
                output="需要 script_id 或 recipe_slug",
                status="error",
            )
        store = _store(ctx)
        scripts = _script_store(ctx)
        try:
            table = store.read_table(sheet_path)
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(ok=False, output=str(exc), status="error")
        if base_revision and base_revision != table.revision:
            return ToolResult(
                ok=False,
                output=f"表格修订号冲突：当前为 {table.revision}",
                status="error",
                metadata={"error_code": "conflict", "current_revision": table.revision},
            )
        try:
            script = (
                scripts.read_recipe(recipe_slug)
                if recipe_slug
                else scripts.read_script(sheet_path, script_id)
            )
        except SheetScriptError as exc:
            return ToolResult(ok=False, output=str(exc), status="error")
        if script.expected_columns:
            available = {
                str(column.get("name") or column.get("column_id") or "").casefold()
                for column in table.columns
            }
            missing = [
                name
                for name in script.expected_columns
                if name.casefold() not in available
            ]
            if missing:
                return ToolResult(
                    ok=False,
                    output="配方缺少预期列：" + "、".join(missing),
                    summary="配方列签名不匹配",
                    status="error",
                )
        if script.needs_approval:
            return ToolResult(
                ok=False,
                output="脚本内容已变化，需要重新审批后才能运行。",
                summary="脚本需要重新审批",
                status="blocked",
                metadata={
                    "error_code": "needs_approval",
                    "script_id": script.script_id,
                    "script_kind": script.kind,
                },
            )
        started = time.perf_counter()

        def fail(
            message: str,
            *,
            summary: str = "",
            status: str = "error",
            metadata: Dict[str, Any] | None = None,
        ) -> ToolResult:
            scripts.record_run(
                sheet_path=sheet_path,
                script_id=script.script_id,
                kind=script.kind,
                status=status,
                duration_ms=int((time.perf_counter() - started) * 1000),
                summary=summary or message,
                error=message,
            )
            return ToolResult(
                ok=False,
                output=message,
                summary=summary,
                status=status,
                metadata=metadata or {},
            )

        work_dir = Path(tempfile.mkdtemp(prefix="qmx_sheet_script_"))
        snapshot_path = work_dir / "snapshot.json"
        parameters = dict(script.parameters)
        overrides = arguments.get("parameters")
        if isinstance(overrides, dict):
            parameters.update(overrides)
        snapshot = {
            "sheet_path": table.path,
            "title": table.title,
            "revision": table.revision,
            "columns": table.columns,
            "rows": table.rows,
            "parameters": parameters,
        }
        snapshot_path.write_text(
            json.dumps(snapshot, ensure_ascii=False),
            encoding="utf-8",
        )
        output_dir = ""
        try:
            sandbox = PythonSandboxTool(ctx.config.tools.python_sandbox)
            result = await sandbox.execute(
                {
                    "code": script.code,
                    "input_paths": [str(snapshot_path)],
                    "timeout_sec": int(arguments.get("timeout_sec") or 60),
                },
                ctx,
            )
            output_dir = str(result.metadata.get("output_dir") or "")
            if not result.ok:
                return fail(
                    f"脚本执行失败：{result.output}",
                    summary="表格脚本执行失败",
                    status=result.status,
                    metadata=result.metadata,
                )
            output_files = [
                Path(str(item)) for item in (result.metadata.get("output_files") or [])
            ]
            diff_path = next(
                (path for path in output_files if path.name == "output_diff.json"),
                None,
            )
            if diff_path is None and output_dir:
                candidate = Path(output_dir) / "output_diff.json"
                if candidate.is_file():
                    diff_path = candidate
            if diff_path is None or not diff_path.is_file():
                return fail(
                    "脚本没有生成 output_diff.json。",
                    summary="缺少脚本结果",
                )
            try:
                diff = json.loads(diff_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                return fail(
                    f"output_diff.json 无法解析: {exc}",
                )
            ops = diff.get("ops") if isinstance(diff, dict) else None
            if not isinstance(ops, list) or not ops:
                return fail("output_diff.json 缺少非空 ops 数组。")
            try:
                new_raw, summaries = store.apply_ops(
                    sheet_path,
                    ops,
                    base_revision=table.revision,
                )
            except SheetRevisionConflict as exc:
                return fail(
                    f"脚本运行期间表格已被修改（当前 {exc.current_revision}）。",
                    metadata={
                        "error_code": "conflict",
                        "current_revision": exc.current_revision,
                    },
                )
            except SheetStoreError as exc:
                return fail(f"脚本输出校验失败: {exc}")
            proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
            backend = ctx.memory_backend
            if backend is None or not hasattr(backend, "create_sheet_proposal"):
                return fail("当前运行环境没有可用的提案存储。")
            await backend.create_sheet_proposal(
                proposal_id=proposal_id,
                sheet_path=sheet_path,
                base_revision=table.revision,
                ops=ops,
                summary=str(diff.get("summary") or f"脚本 {script.name} 生成的修改"),
            )
            image_paths = [
                path
                for path in output_files
                if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg"}
            ]
            chart_count = len(image_paths)
            charts: list[Dict[str, Any]] = []
            chart_bytes = 0
            for path in image_paths[:3]:
                if chart_bytes >= 1_000_000:
                    break
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if chart_bytes + len(data) > 1_000_000:
                    continue
                chart_bytes += len(data)
                suffix = path.suffix.lower()
                mime = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".svg": "image/svg+xml",
                }.get(suffix, "application/octet-stream")
                charts.append(
                    {
                        "name": path.name,
                        "data_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
                    }
                )
            duration_ms = int((time.perf_counter() - started) * 1000)
            scripts.record_run(
                sheet_path=sheet_path,
                script_id=script.script_id,
                kind=script.kind,
                status="ok",
                duration_ms=duration_ms,
                summary=str(diff.get("summary") or f"脚本 {script.name} 生成的修改"),
                proposal_id=proposal_id,
            )
            return ToolResult(
                ok=True,
                output=(
                    f"脚本「{script.name}」完成，已生成 {len(ops)} 项修改提案"
                    f"（proposal_id={proposal_id}）。"
                ),
                summary=f"脚本提案：{', '.join(summaries[:3])}",
                metadata={
                    "proposal_id": proposal_id,
                    "sheet_path": sheet_path,
                    "base_revision": table.revision,
                    "new_revision": new_raw.get("revision"),
                    "ops_count": len(ops),
                    "script_id": script.script_id,
                    "script_kind": script.kind,
                    "script_name": script.name,
                    "script_hash": script.content_hash,
                    "duration_ms": duration_ms,
                    "parameters": parameters,
                    "summary_text": str(diff.get("summary") or ""),
                    "chart_count": chart_count,
                    "charts": charts,
                    "summaries": summaries,
                },
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            if output_dir:
                shutil.rmtree(output_dir, ignore_errors=True)


__all__ = [
    "SheetProposeDiffTool",
    "SheetQueryTool",
    "SheetReadTool",
    "SheetRunScriptTool",
    "SheetScriptSaveTool",
]
