from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from brain.sheet.store import SheetStore, SheetStoreError
from brain.sheet.task_template import resolve_task_columns

logger = logging.getLogger("qimingxing.sheet.task_executor")

_ACTIVE_BG_STATUSES = frozenset(
    {"queued", "planning", "running", "waiting_approval", "waiting_input", "verifying"}
)
_TERMINAL_BG_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "stalled"}
)
_SLUG_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
_ABS_PATH_RE = re.compile(r"(?:/Users/[^\s'\",;]+|/private/[^\s'\",;]+|/var/[^\s'\",;]+|/etc/[^\s'\",;]+|[A-Za-z]:\\[^\s'\",;]+)")
_MAX_HISTORY = 10


def sanitize_public_error(
    raw: Any,
    *,
    fallback: str = "操作未能完成，请稍后重试。",
    redact: Optional[Callable[[str], str]] = None,
) -> str:
    """Strip filesystem paths, tracebacks, and secrets before returning errors to UI/HTTP."""
    text = str(raw or "").strip()
    if not text:
        return fallback
    first_line = text.splitlines()[0].strip()
    if callable(redact):
        try:
            first_line = redact(first_line)
        except Exception:
            return fallback
    first_line = _ABS_PATH_RE.sub("[path]", first_line)
    lower = first_line.lower()
    if any(tok in lower for tok in ("traceback", "sqlite3.", "errno", "permissionerror", "filenotfounderror")):
        return fallback
    return first_line[:160] or fallback


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_task_meta(row: Dict[str, Any]) -> Dict[str, Any]:
    raw = row.get("_task_meta")
    if not isinstance(raw, dict):
        return {}
    meta = dict(raw)
    raw_hist = meta.get("history")
    if isinstance(raw_hist, list):
        meta["history"] = [item for item in raw_hist if isinstance(item, dict)][:_MAX_HISTORY]
    else:
        meta["history"] = []
    meta["run_count"] = max(0, _safe_int(meta.get("run_count"), 0))
    return meta


def _slugify_title(title: str) -> str:
    clean = _SLUG_CLEAN_RE.sub("-", (title or "task").strip()).strip("-")
    return (clean or "task")[:40]


def _format_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _is_path_within(target: Path, allowed_root: Path) -> bool:
    try:
        resolved_target = target.resolve(strict=True)
        resolved_root = allowed_root.resolve(strict=False)
        return resolved_target == resolved_root or resolved_root in resolved_target.parents
    except OSError:
        return False


def _is_sensitive_artifact(path: Path) -> bool:
    try:
        from brain.tools.desktop_io import is_sensitive_path

        return bool(is_sensitive_path(path))
    except Exception:
        lowered = str(path).lower()
        return any(tok in lowered for tok in (".ssh", ".env", ".gnupg", "keychain", "id_rsa"))


class SheetTaskExecutor:
    """Orchestrates atomic row-level autonomous execution and safe writeback."""

    def __init__(
        self,
        *,
        wiki_root: Path,
        task_runner: Any,
        redact: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.wiki_root = Path(wiki_root).expanduser()
        self.sheets_root = self.wiki_root / "sheets"
        self.task_runner = task_runner
        self.redact = redact
        self._watchers: Dict[str, asyncio.Task[None]] = {}
        self._row_locks: Dict[str, asyncio.Lock] = {}
        self._active_runs: Dict[str, str] = {}
        self._write_lock = asyncio.Lock()

    def _store(self) -> SheetStore:
        return SheetStore(self.sheets_root)

    def _lock_for(self, row_key: str) -> asyncio.Lock:
        lock = self._row_locks.get(row_key)
        if lock is None:
            lock = asyncio.Lock()
            self._row_locks[row_key] = lock
        return lock

    async def shutdown(self) -> None:
        """Cancel and await all in-flight row watchers cleanly during app shutdown."""
        tasks = [t for t in self._watchers.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._watchers.clear()
        self._active_runs.clear()

    async def _reconcile_terminal_run(self, sheet_path: str, row_id: str) -> None:
        """Recover a row whose watcher exited before persisting a terminal task."""
        try:
            table = self._store().read_table(sheet_path)
        except SheetStoreError:
            return
        col_map = resolve_task_columns(table.columns)
        row = next(
            (item for item in table.rows if isinstance(item, dict) and str(item.get("row_id") or "") == row_id),
            None,
        )
        if row is None:
            return
        meta = _safe_task_meta(row)
        bg_task_id = str(meta.get("active_bg_task_id") or "").strip()
        if not bg_task_id or self.task_runner is None:
            return
        rec = await self.task_runner.get_task(bg_task_id)
        if rec is None or rec.status not in _TERMINAL_BG_STATUSES:
            return
        title_col = col_map.get("title", "")
        row_title = (str(row.get(title_col) or "").strip() if title_col else "") or f"任务 {row_id}"
        await self._finalize_row(
            sheet_path=sheet_path,
            row_id=row_id,
            row_title=row_title,
            rec=rec,
            trigger=str(meta.get("last_trigger") or "manual"),
            started_at=float(meta.get("last_started_at") or getattr(rec, "created_at", time.time())),
        )

    async def trigger_row(
        self,
        sheet_path: str,
        row_id: str,
        *,
        trigger: str = "manual",
        source_session_id: str = "",
    ) -> Dict[str, Any]:
        """Atomically claim and trigger an autonomous background task for a row."""
        if self.task_runner is None:
            return {"ok": False, "error": "后台任务引擎未就绪，无法执行自主任务。"}

        await self._reconcile_terminal_run(sheet_path, row_id)
        row_key = f"{sheet_path}::{row_id}"
        async with self._lock_for(row_key):
            try:
                table = self._store().read_table(sheet_path)
            except SheetStoreError as exc:
                return {
                    "ok": False,
                    "error": sanitize_public_error(exc, fallback="无法读取目标智能表。", redact=self.redact),
                }

            col_map = resolve_task_columns(table.columns)
            row = next(
                (r for r in table.rows if isinstance(r, dict) and str(r.get("row_id") or "") == row_id),
                None,
            )
            if row is None:
                return {"ok": False, "error": f"未找到任务行: {row_id}"}

            prompt_col = col_map.get("prompt", "")
            title_col = col_map.get("title", "")
            prompt_text = str(row.get(prompt_col) or "").strip() if prompt_col else ""
            row_title = (str(row.get(title_col) or "").strip() if title_col else "") or f"任务 {row_id}"
            if not prompt_text:
                return {"ok": False, "error": f"任务「{row_title}」的执行指令为空，请先填写执行指令。"}

            from brain.sheet.task_state import RUNNABLE_TASK_STATUSES, RUNNING_TASK_STATUSES

            status_col = col_map.get("status", "")
            current_status = str(row.get(status_col) or "待办").strip() if status_col else "待办"
            if current_status in RUNNING_TASK_STATUSES:
                return {
                    "ok": False,
                    "already_running": True,
                    "error": f"任务「{row_title}」正在执行中，请先停止再运行。",
                }
            if current_status not in RUNNABLE_TASK_STATUSES:
                return {
                    "ok": False,
                    "error": f"任务当前状态为「{current_status}」，不能直接运行；已完成任务请新建任务行。",
                }

            # Atomic re-entry guard: check both in-memory claim and persisted active_bg_task_id
            meta = _safe_task_meta(row)
            claimed_id = self._active_runs.get(row_key) or str(meta.get("active_bg_task_id") or "").strip()
            if claimed_id:
                existing = await self.task_runner.get_task(claimed_id)
                if existing is not None and existing.status in _ACTIVE_BG_STATUSES:
                    return {
                        "ok": False,
                        "already_running": True,
                        "bg_task_id": claimed_id,
                        "error": f"任务「{row_title}」正在执行中（{claimed_id}），已跳过重复触发。",
                    }
                self._active_runs.pop(row_key, None)

            goal_prompt = self._build_goal_prompt(table, row, col_map, row_title, prompt_text)
            started_at = time.time()
            try:
                record = await self.task_runner.submit(
                    title=row_title,
                    goal_prompt=goal_prompt,
                    source_session_id=source_session_id or f"sheet_task:{sheet_path}:{row_id}",
                    origin="sheet_task_schedule" if trigger == "schedule" else "sheet_task_manual",
                )
            except Exception as exc:
                return {
                    "ok": False,
                    "error": sanitize_public_error(exc, fallback="派发后台任务失败，请稍后重试。", redact=self.redact),
                }

            bg_task_id = record.task_id
            self._active_runs[row_key] = bg_task_id

            persisted = await self._update_row_fields(
                sheet_path,
                row_id,
                cell_updates={col_map["status"]: "排队中"} if "status" in col_map else {},
                meta_patch={
                    "active_bg_task_id": bg_task_id,
                    "last_trigger": trigger,
                    "last_started_at": started_at,
                },
            )
            if not persisted:
                self._active_runs.pop(row_key, None)
                try:
                    await self.task_runner.cancel(bg_task_id)
                except Exception as exc:
                    logger.warning("Failed to compensate unpersisted task %s: %s", bg_task_id, exc)
                return {
                    "ok": False,
                    "bg_task_id": bg_task_id,
                    "error": "任务已派发，但智能表状态保存失败，已尝试停止后台任务。请稍后重试。",
                }

            old_watcher = self._watchers.get(row_key)
            if old_watcher is not None and not old_watcher.done():
                old_watcher.cancel()
            self._watchers[row_key] = asyncio.create_task(
                self._watch_and_writeback(
                    sheet_path=sheet_path,
                    row_id=row_id,
                    row_title=row_title,
                    bg_task_id=bg_task_id,
                    trigger=trigger,
                    started_at=started_at,
                )
            )
            return {
                "ok": True,
                "sheet_path": sheet_path,
                "row_id": row_id,
                "bg_task_id": bg_task_id,
                "status": "排队中",
                "message": f"已启动自主任务「{row_title}」（{bg_task_id}）",
            }

    async def cancel_row(self, sheet_path: str, row_id: str) -> Dict[str, Any]:
        """Atomically cancel only an active task owned by this row; never clobber completed results."""
        await self._reconcile_terminal_run(sheet_path, row_id)
        row_key = f"{sheet_path}::{row_id}"
        async with self._lock_for(row_key):
            try:
                table = self._store().read_table(sheet_path)
            except SheetStoreError as exc:
                return {
                    "ok": False,
                    "error": sanitize_public_error(exc, fallback="无法读取目标智能表。", redact=self.redact),
                }
            col_map = resolve_task_columns(table.columns)
            row = next(
                (r for r in table.rows if isinstance(r, dict) and str(r.get("row_id") or "") == row_id),
                None,
            )
            if row is None:
                return {"ok": False, "error": f"未找到任务行: {row_id}"}

            meta = _safe_task_meta(row)
            bg_task_id = self._active_runs.get(row_key) or str(meta.get("active_bg_task_id") or "").strip()
            if not bg_task_id:
                return {"ok": False, "error": "当前行没有正在执行的自主任务。"}
            if self.task_runner is None:
                return {"ok": False, "error": "后台任务引擎未就绪。"}

            rec = await self.task_runner.get_task(bg_task_id)
            if rec is not None and rec.status in _TERMINAL_BG_STATUSES:
                return {
                    "ok": False,
                    "error": f"任务已处于终态（{rec.status}），无法取消且不会覆盖已完成结果。",
                }

            ok, raw_msg = await self.task_runner.cancel(bg_task_id)
            if not ok:
                return {
                    "ok": False,
                    "error": sanitize_public_error(raw_msg, fallback="取消后台任务失败。", redact=self.redact),
                }

            self._active_runs.pop(row_key, None)
            watcher = self._watchers.pop(row_key, None)
            if watcher is not None and not watcher.done():
                watcher.cancel()

            updates: Dict[str, Any] = {}
            if "status" in col_map:
                updates[col_map["status"]] = "待办"
            if "last_summary" in col_map:
                updates[col_map["last_summary"]] = "已手动停止执行"
            await self._update_row_fields(
                sheet_path,
                row_id,
                expected_bg_task_id=bg_task_id,
                cell_updates=updates,
                meta_patch={"active_bg_task_id": ""},
            )
            return {"ok": True, "sheet_path": sheet_path, "row_id": row_id, "message": "已停止任务执行"}

    async def get_row_history(self, sheet_path: str, row_id: str) -> Dict[str, Any]:
        await self._reconcile_terminal_run(sheet_path, row_id)
        table = self._store().read_table(sheet_path)
        row = next(
            (r for r in table.rows if isinstance(r, dict) and str(r.get("row_id") or "") == row_id),
            None,
        )
        if row is None:
            return {"ok": False, "error": f"未找到任务行: {row_id}", "history": []}
        meta = _safe_task_meta(row)
        active_id = str(meta.get("active_bg_task_id") or "").strip()
        active_status = ""
        if active_id and self.task_runner is not None:
            rec = await self.task_runner.get_task(active_id)
            if rec is not None:
                active_status = rec.status
        return {
            "ok": True,
            "sheet_path": sheet_path,
            "row_id": row_id,
            "active_bg_task_id": active_id,
            "active_status": active_status,
            "run_count": meta["run_count"],
            "history": meta["history"],
        }

    def _build_goal_prompt(
        self,
        table: Any,
        row: Dict[str, Any],
        col_map: Dict[str, str],
        row_title: str,
        prompt_text: str,
    ) -> str:
        context_lines: List[str] = []
        skip_ids = {
            col_map.get("prompt", ""),
            col_map.get("output_doc", ""),
            col_map.get("last_summary", ""),
            col_map.get("last_run_at", ""),
        }
        for col in table.columns:
            cid = str(col.get("column_id") or "")
            if not cid or cid in skip_ids:
                continue
            val = row.get(cid)
            if val not in (None, "", []):
                context_lines.append(f"- {col.get('name') or cid}: {val}")
        ctx_block = "\n".join(context_lines) if context_lines else "（无额外上下文列）"
        return (
            f"你正在执行来自智能任务表《{table.title}》（{table.path}，行 {row.get('row_id')}）的自主任务。\n"
            f"【任务名称】{row_title}\n"
            f"【任务上下文】\n{ctx_block}\n\n"
            f"【执行指令】\n{prompt_text}\n\n"
            "【交付要求】请将最终结果整理为清晰、结构化的 Markdown 报告，开头用 1–2 句话给出核心结论。"
        )

    async def _watch_and_writeback(
        self,
        *,
        sheet_path: str,
        row_id: str,
        row_title: str,
        bg_task_id: str,
        trigger: str,
        started_at: float,
    ) -> None:
        marked_running = False
        row_key = f"{sheet_path}::{row_id}"
        try:
            while True:
                rec = await self.task_runner.get_task(bg_task_id)
                if rec is None:
                    return
                if not marked_running and rec.status in ("planning", "running", "verifying"):
                    marked_running = True
                    await self._mark_running(sheet_path, row_id, bg_task_id)
                if rec.status in _TERMINAL_BG_STATUSES:
                    await self._finalize_row(
                        sheet_path=sheet_path,
                        row_id=row_id,
                        row_title=row_title,
                        rec=rec,
                        trigger=trigger,
                        started_at=started_at,
                    )
                    return
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Watcher failed for %s#%s: %s", sheet_path, row_id, exc)
        finally:
            if self._active_runs.get(row_key) == bg_task_id:
                self._active_runs.pop(row_key, None)

    async def _mark_running(self, sheet_path: str, row_id: str, bg_task_id: str) -> None:
        row_key = f"{sheet_path}::{row_id}"
        async with self._lock_for(row_key):
            try:
                table = self._store().read_table(sheet_path)
                col_map = resolve_task_columns(table.columns)
                if "status" in col_map:
                    await self._update_row_fields(
                        sheet_path,
                        row_id,
                        expected_bg_task_id=bg_task_id,
                        cell_updates={col_map["status"]: "执行中"},
                    )
            except Exception:
                pass

    async def _finalize_row(
        self,
        *,
        sheet_path: str,
        row_id: str,
        row_title: str,
        rec: Any,
        trigger: str,
        started_at: float,
    ) -> None:
        row_key = f"{sheet_path}::{row_id}"
        async with self._lock_for(row_key):
            finished_at = time.time()
            try:
                table = self._store().read_table(sheet_path)
            except SheetStoreError:
                return
            col_map = resolve_task_columns(table.columns)
            row = next(
                (r for r in table.rows if isinstance(r, dict) and str(r.get("row_id") or "") == row_id),
                None,
            )
            if row is None:
                return

            # Ownership CAS check: stale watcher must never overwrite a newer run or cancelled state
            meta = _safe_task_meta(row)
            current_owner = str(meta.get("active_bg_task_id") or "").strip()
            if current_owner != rec.task_id:
                logger.info(
                    "Skipping stale writeback for %s#%s (owner=%r, finished=%r)",
                    sheet_path,
                    row_id,
                    current_owner,
                    rec.task_id,
                )
                return

            policy_col = col_map.get("approval_policy", "")
            policy = str(row.get(policy_col) or "审阅后完成").strip() if policy_col else "审阅后完成"

            output_doc_link = ""
            output_doc_rel = ""
            raw_summary = (rec.result_summary or rec.error_message or "").strip()
            summary_text = (
                sanitize_public_error(raw_summary, fallback="任务执行失败，请重试。", redact=self.redact)
                if rec.status not in ("completed", "cancelled")
                else raw_summary
            )

            if rec.status == "completed":
                next_status = "已完成" if policy == "自主完成" else "待审阅"
                body_md = self._load_report_body(rec, summary_text)
                if body_md:
                    output_doc_rel, output_doc_link = self._write_output_livedoc(
                        row_title=row_title,
                        sheet_path=sheet_path,
                        row_id=row_id,
                        body_md=body_md,
                        finished_at=finished_at,
                    )
                if not summary_text:
                    summary_text = "执行完成并已生成交付文档" if output_doc_rel else "执行完成"
            elif rec.status == "cancelled":
                next_status = "待办"
                summary_text = summary_text or "任务已取消"
            else:
                next_status = "失败"
                summary_text = summary_text or f"任务执行异常（{rec.status}）"

            cell_updates: Dict[str, Any] = {}
            if "status" in col_map:
                cell_updates[col_map["status"]] = next_status
            if "last_run_at" in col_map:
                cell_updates[col_map["last_run_at"]] = _format_ts(finished_at)
            if "last_summary" in col_map:
                cell_updates[col_map["last_summary"]] = summary_text[:280]
            if output_doc_link and "output_doc" in col_map:
                cell_updates[col_map["output_doc"]] = output_doc_link

            history_entry = {
                "bg_task_id": rec.task_id,
                "trigger": trigger,
                "started_at": round(started_at, 3),
                "finished_at": round(finished_at, 3),
                "status": rec.status,
                "output_doc": output_doc_rel,
                "summary": summary_text[:240],
            }
            await self._update_row_fields(
                sheet_path,
                row_id,
                expected_bg_task_id=rec.task_id,
                cell_updates=cell_updates,
                meta_patch={
                    "active_bg_task_id": "",
                    "last_status": rec.status,
                    "append_history": history_entry,
                },
            )
            if self._active_runs.get(row_key) == rec.task_id:
                self._active_runs.pop(row_key, None)

    def _allowed_artifact_roots(self) -> List[Path]:
        roots: List[Path] = [self.wiki_root]
        runner_dir = getattr(self.task_runner, "artifact_dir", None)
        if runner_dir:
            roots.append(Path(runner_dir).expanduser())
        return roots

    def _load_report_body(self, rec: Any, fallback_summary: str) -> str:
        artifact = str(getattr(rec, "artifact_path", "") or "").strip()
        if artifact:
            try:
                p = Path(artifact).expanduser().resolve(strict=True)
            except OSError:
                return fallback_summary
            if (
                p.is_file()
                and p.suffix.lower() in {".md", ".txt"}
                and not _is_sensitive_artifact(p)
                and any(_is_path_within(p, root) for root in self._allowed_artifact_roots())
            ):
                try:
                    content = p.read_text(encoding="utf-8", errors="replace").strip()
                    if content:
                        return content
                except OSError:
                    pass
        return fallback_summary

    def _write_output_livedoc(
        self,
        *,
        row_title: str,
        sheet_path: str,
        row_id: str,
        body_md: str,
        finished_at: float,
    ) -> tuple[str, str]:
        docs_dir = self.wiki_root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(finished_at).strftime("%Y%m%d-%H%M%S")
        slug = _slugify_title(row_title)
        filename = f"{slug}-{stamp}.md"
        rel_path = f"docs/{filename}"
        full_path = docs_dir / filename
        header = (
            f"# {row_title}\n\n"
            f"> 由自主任务表 `{sheet_path}`（`{row_id}`）于 {_format_ts(finished_at)} 自动生成。\n\n"
        )
        content = body_md if body_md.lstrip().startswith("# ") else header + body_md
        full_path.write_text(content, encoding="utf-8")
        short_label = f"{row_title[:24]}（{datetime.fromtimestamp(finished_at).strftime('%m-%d %H:%M')}）"
        return rel_path, f"[[{rel_path}|{short_label}]]"

    async def _update_row_fields(
        self,
        sheet_path: str,
        row_id: str,
        *,
        expected_bg_task_id: Optional[str] = None,
        cell_updates: Dict[str, Any],
        meta_patch: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Re-read latest revision and apply targeted updates only if ownership matches."""
        async with self._write_lock:
            store = self._store()
            try:
                table = store.read_table(sheet_path)
            except SheetStoreError:
                return False
            raw = dict(table.raw)
            rows = [dict(r) if isinstance(r, dict) else r for r in (raw.get("rows") or [])]
            target_idx = next(
                (i for i, r in enumerate(rows) if isinstance(r, dict) and str(r.get("row_id") or "") == row_id),
                -1,
            )
            if target_idx < 0:
                return False
            row = rows[target_idx]
            meta = _safe_task_meta(row)
            if expected_bg_task_id is not None:
                if str(meta.get("active_bg_task_id") or "").strip() != expected_bg_task_id:
                    return False

            for cid, val in cell_updates.items():
                if cid:
                    row[cid] = val
            if meta_patch:
                patch = dict(meta_patch)
                history_entry = patch.pop("append_history", None)
                meta.update(patch)
                if history_entry is not None:
                    hist = list(meta.get("history") or [])
                    hist.insert(0, history_entry)
                    meta["history"] = hist[:_MAX_HISTORY]
                    meta["run_count"] = _safe_int(meta.get("run_count"), 0) + 1
                row["_task_meta"] = meta
            rows[target_idx] = row
            raw["rows"] = rows
            try:
                store.save_table(
                    sheet_path,
                    raw,
                    base_revision=table.revision,
                    allow_task_status_transition=True,
                )
                return True
            except SheetStoreError as exc:
                logger.warning("Writeback save failed for %s#%s: %s", sheet_path, row_id, exc)
                return False
