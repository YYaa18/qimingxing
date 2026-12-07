from __future__ import annotations

import base64
import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict

from brain.sheet.scripts import SheetScriptError
from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStoreError,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.python_sandbox import PythonSandboxTool, scan_python_code
from brain.tools.sheet.common import get_script_store, get_sheet_store
from protocol.models import RiskLevel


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
            "summary": {"type": "string", "description": "给用户看的一句话提案摘要"},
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

        store = get_sheet_store(ctx)
        try:
            new_raw, summaries = store.apply_ops(sheet_path, ops, base_revision=base_revision)
        except SheetRevisionConflict as exc:
            return ToolResult(
                ok=False,
                output=f"智能表修订号冲突：当前为 {exc.current_revision}，请先重新读取表格再生成提案。",
                summary="智能表修订号冲突",
                status="error",
                metadata={"error_code": "conflict", "current_revision": exc.current_revision},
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
                "new_revision": str(new_raw.get("revision") or ""),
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
            "script_id": {"type": "string", "description": "脚本 ID；保存配方时作为 recipe_slug 使用"},
            "scope": {"type": "string", "enum": ["script", "recipe"]},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "code": {"type": "string"},
            "expected_columns": {"type": "array", "items": {"type": "string"}},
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
            return ToolResult(ok=False, output="sheet_path、script_id 与 code 不能为空", status="error")
        issues = scan_python_code(code)
        if issues:
            return ToolResult(
                ok=False,
                output="脚本静态安全预检拒绝：" + "；".join(issues[:5]),
                summary="脚本预检拒绝",
                status="blocked",
            )
        store = get_script_store(ctx)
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
            metadata={"script_id": saved.script_id, "kind": saved.kind, "path": saved.path, "name": saved.name},
        )


def _collect_script_charts(output_files: list[Path]) -> tuple[int, list[Dict[str, Any]]]:
    image_paths = [
        path for path in output_files if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg"}
    ]
    charts: list[Dict[str, Any]] = []
    chart_bytes = 0
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
    }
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
        mime = mime_map.get(path.suffix.lower(), "application/octet-stream")
        charts.append({"name": path.name, "data_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"})
    return len(image_paths), charts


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
            "parameters": {"type": "object", "description": "覆盖脚本/配方默认参数的键值对象"},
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
            return ToolResult(ok=False, output="需要 script_id 或 recipe_slug", status="error")

        store = get_sheet_store(ctx)
        scripts = get_script_store(ctx)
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
            script = scripts.read_recipe(recipe_slug) if recipe_slug else scripts.read_script(sheet_path, script_id)
        except SheetScriptError as exc:
            return ToolResult(ok=False, output=str(exc), status="error")

        if script.expected_columns:
            available = {str(c.get("name") or c.get("column_id") or "").casefold() for c in table.columns}
            missing = [n for n in script.expected_columns if n.casefold() not in available]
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
                metadata={"error_code": "needs_approval", "script_id": script.script_id, "script_kind": script.kind},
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
            return ToolResult(ok=False, output=message, summary=summary, status=status, metadata=metadata or {})

        work_dir = Path(tempfile.mkdtemp(prefix="qmx_sheet_script_"))
        snapshot_path = work_dir / "snapshot.json"
        parameters = dict(script.parameters)
        if isinstance(arguments.get("parameters"), dict):
            parameters.update(arguments["parameters"])
        snapshot_path.write_text(
            json.dumps(
                {
                    "sheet_path": table.path,
                    "title": table.title,
                    "revision": table.revision,
                    "columns": table.columns,
                    "rows": table.rows,
                    "parameters": parameters,
                },
                ensure_ascii=False,
            ),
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
                return fail(f"脚本执行失败：{result.output}", summary="表格脚本执行失败", status=result.status, metadata=result.metadata)
            output_files = [Path(str(item)) for item in (result.metadata.get("output_files") or [])]
            diff_path = next((p for p in output_files if p.name == "output_diff.json"), None)
            if diff_path is None and output_dir:
                candidate = Path(output_dir) / "output_diff.json"
                if candidate.is_file():
                    diff_path = candidate
            if diff_path is None or not diff_path.is_file():
                return fail("脚本没有生成 output_diff.json。", summary="缺少脚本结果")
            try:
                diff = json.loads(diff_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                return fail(f"output_diff.json 无法解析: {exc}")
            ops = diff.get("ops") if isinstance(diff, dict) else None
            if not isinstance(ops, list) or not ops:
                return fail("output_diff.json 缺少非空 ops 数组。")
            try:
                new_raw, summaries = store.apply_ops(sheet_path, ops, base_revision=table.revision)
            except SheetRevisionConflict as exc:
                return fail(
                    f"脚本运行期间表格已被修改（当前 {exc.current_revision}）。",
                    metadata={"error_code": "conflict", "current_revision": exc.current_revision},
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
            chart_count, charts = _collect_script_charts(output_files)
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
                output=f"脚本「{script.name}」完成，已生成 {len(ops)} 项修改提案（proposal_id={proposal_id}）。",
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


__all__ = ["SheetProposeDiffTool", "SheetRunScriptTool", "SheetScriptSaveTool"]
