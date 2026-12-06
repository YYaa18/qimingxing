from __future__ import annotations

import asyncio
import difflib
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import yaml

from brain.workers.spec import WorkerSpec
from brain.workers.store import WorkerSpecError, WorkerSpecStore

logger = logging.getLogger("qimingxing.telemetry.proposals")

_PROPOSAL_INSTRUCTIONS = {
    "PATH_MANDATE_VIOLATION": (
        "写入前必须确认目标路径位于当前任务 mandate.writable_paths 内；"
        "shell_exec 使用系统提供的隔离工作目录，不得覆盖 cwd 或访问越界路径。"
    ),
    "TOOL_SCHEMA_ERROR": (
        "调用工具前严格校验参数 JSON、必填字段和枚举值；不确定时先读取工具 schema，"
        "不要猜测参数或输出 DSML/自由格式工具调用。"
    ),
    "LOOP_REPEAT": (
        "同一工具或同一参数连续失败时立即停止重试，改为检查输入、读取错误原因或更换方案；"
        "禁止无变化地重复相同调用。"
    ),
    "VERIFIER_REJECT": (
        "交付前逐条自检验收标准，确认文件存在、测试通过、来源完整；"
        "Verifier 打回后先修复具体问题，再重新提交验证。"
    ),
}

_WINDOW_SECONDS = 7 * 86400
_QUEUE_SIZE = 128
_SEEN_LIMIT = 4096
_TRACE_ATTEMPTS = 3
_TRACE_RETRY_SECONDS = 0.1
_EVIDENCE_LIMIT = 50


class ProposalService:
    """Deterministic, human-confirmed Worker optimization proposals."""

    def __init__(
        self,
        *,
        backend: Any,
        spec_store: WorkerSpecStore,
        query_service: Any,
    ) -> None:
        self.backend = backend
        self.spec_store = spec_store
        self.query_service = query_service
        self._locks: Dict[str, asyncio.Lock] = {}
        self._worker_locks: Dict[str, asyncio.Lock] = {}
        self._queue: asyncio.Queue[Tuple[str, str, str]] = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._seen: Dict[Tuple[str, str], None] = {}
        self._task: Optional[asyncio.Task[None]] = None

    def _lock(self, proposal_id: str) -> asyncio.Lock:
        return self._locks.setdefault(proposal_id, asyncio.Lock())

    def _worker_lock(self, worker_slug: str) -> asyncio.Lock:
        return self._worker_locks.setdefault(worker_slug, asyncio.Lock())

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="proposal-service")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()

    async def enqueue_trace(
        self,
        trace_id: str,
        ticket_id: str,
        worker_slug: str,
        run_mode: str,
    ) -> None:
        """Admit a completed trace without waiting for persistence or generation."""
        trace_id = str(trace_id or "").strip()
        worker_slug = str(worker_slug or "").strip()
        if not trace_id or not worker_slug or run_mode != "prod":
            return
        key = (trace_id, str(ticket_id or "").strip())
        if key in self._seen:
            return
        try:
            self._queue.put_nowait((trace_id, key[1], worker_slug))
        except asyncio.QueueFull:
            return
        self._seen[key] = None
        if len(self._seen) > _SEEN_LIMIT:
            self._seen.pop(next(iter(self._seen)))

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                await self._process_trace(*item)
            except Exception:
                logger.debug("Proposal trigger failed", exc_info=True)
            finally:
                self._queue.task_done()

    async def _process_trace(self, trace_id: str, ticket_id: str, worker_slug: str) -> None:
        for attempt in range(_TRACE_ATTEMPTS):
            if attempt:
                await asyncio.sleep(_TRACE_RETRY_SECONDS)
            trace = await self.query_service.get_trace(trace_id, include_abandoned=True)
            spans = trace.get("spans") or []
            if not spans:
                continue
            has_pitfall = any(
                str(span.get("run_mode") or "prod") == "prod"
                and str(span.get("worker_slug") or worker_slug) == worker_slug
                and (not ticket_id or not span.get("ticket_id") or span.get("ticket_id") == ticket_id)
                and span.get("pitfall_code")
                for span in spans
            )
            if has_pitfall:
                await self.generate_for_worker(worker_slug, trigger_trace_id=trace_id)
            return

    async def generate_for_worker(
        self, worker_slug: str, trigger_trace_id: str = ""
    ) -> List[Dict[str, Any]]:
        async with self._worker_lock(worker_slug):
            analytics = await self.query_service.analytics(
                window_days=7,
                worker_slug=worker_slug,
            )
            pitfalls = analytics.get("top_pitfalls") or analytics.get("pitfalls") or []
            existing = await self.backend.list_worker_proposals(worker_slug, status="pending")
            existing_codes = {
                str(item.get("pitfall_code") or "") for item in existing
            }
            spec = self.spec_store.get(worker_slug)
            before_yaml = yaml.safe_dump(
                spec.to_yaml_dict(), allow_unicode=True, sort_keys=False
            )
            end_at = time.time()
            start_at = end_at - _WINDOW_SECONDS
            trigger_codes: set[str] = set()
            if trigger_trace_id:
                trigger_trace = await self.query_service.get_trace(trigger_trace_id, include_abandoned=True)
                trigger_codes = {
                    str(span.get("pitfall_code") or "")
                    for span in trigger_trace.get("spans") or []
                    if span.get("pitfall_code")
                }
            created: List[Dict[str, Any]] = []
            for item in pitfalls:
                code = str(item.get("pitfall_code") or item.get("code") or "")
                count = int(item.get("count") or 0)
                instruction = _PROPOSAL_INSTRUCTIONS.get(code)
                if not instruction or count < 3 or code in existing_codes:
                    continue
                candidate = spec.model_copy(deep=True)
                if instruction in candidate.output.system_instructions:
                    continue
                candidate.output.system_instructions = (
                    candidate.output.system_instructions + "\n" + instruction
                ).strip()
                after_yaml = yaml.safe_dump(
                    candidate.to_yaml_dict(), allow_unicode=True, sort_keys=False
                )
                diff = "".join(
                    difflib.unified_diff(
                        before_yaml.splitlines(keepends=True),
                        after_yaml.splitlines(keepends=True),
                        fromfile=f"workers/{worker_slug}/worker.yaml (before)",
                        tofile=f"workers/{worker_slug}/worker.yaml (after)",
                    )
                )
                evidence = await self.query_service.worker_pitfall_trace_ids(
                    worker_slug=worker_slug,
                    pitfall_code=code,
                    start_at=start_at,
                    end_at=end_at,
                    limit=_EVIDENCE_LIMIT,
                )
                evidence_ids: List[str] = []
                if trigger_trace_id and code in trigger_codes:
                    evidence_ids.append(trigger_trace_id)
                for trace_id in evidence:
                    trace_id = str(trace_id or "").strip()
                    if trace_id and trace_id not in evidence_ids:
                        evidence_ids.append(trace_id)
                    if len(evidence_ids) >= _EVIDENCE_LIMIT:
                        break
                proposal_id = f"prp_{uuid.uuid4().hex[:12]}"
                proposal = {
                    "proposal_id": proposal_id,
                    "worker_slug": worker_slug,
                    "pitfall_code": code,
                    "title": f"降低 {code} 复发率",
                    "rationale": f"近 7 天正式任务中该踩坑出现 {count} 次，建议补充可执行约束。",
                    "patch_json": json.dumps(
                        {
                            "after_yaml": after_yaml,
                            "before_yaml": before_yaml,
                            "unified_diff": diff,
                            "instruction": instruction,
                        },
                        ensure_ascii=False,
                    ),
                    "evidence_trace_ids_json": json.dumps(evidence_ids, ensure_ascii=False),
                    "status": "pending",
                    "before_metrics_json": "{}",
                    "after_metrics_json": "{}",
                    "base_git_commit": "",
                    "applied_git_commit": "",
                    "reverted_git_commit": "",
                    "created_at": end_at,
                    "applied_at": None,
                    "reverted_at": None,
                    "updated_at": end_at,
                }
                if self.spec_store.repo_root is not None and self.spec_store.git_engine is not None:
                    proposal["base_git_commit"] = await self.spec_store.git_engine.current_head(
                        self.spec_store.repo_root
                    )
                await self.backend.create_worker_proposal(proposal)
                existing_codes.add(code)
                created.append(proposal)
            return created

    async def list_for_worker(self, worker_slug: str) -> List[Dict[str, Any]]:
        proposals = await self.backend.list_worker_proposals(worker_slug, limit=50)
        return [await self._present_proposal(proposal) for proposal in proposals]

    @staticmethod
    def _decode_patch(proposal: Dict[str, Any]) -> Dict[str, Any]:
        raw = proposal.get("patch_json") or "{}"
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _decode_metrics(proposal: Dict[str, Any], field: str) -> Dict[str, Any]:
        raw = proposal.get(field) or "{}"
        if isinstance(raw, dict):
            return dict(raw)
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    async def _metrics_between(
        self,
        worker_slug: str,
        start_at: float,
        end_at: float,
        pitfall_code: str = "",
    ) -> Dict[str, Any]:
        if end_at <= start_at:
            return {}
        try:
            metrics = await self.query_service.analytics_between(
                start_at=start_at,
                end_at=end_at,
                worker_slug=worker_slug,
                pitfall_code=pitfall_code or None,
            )
        except Exception:
            logger.debug("Proposal metrics query failed", exc_info=True)
            return {}
        if not isinstance(metrics, dict) or int(metrics.get("trace_count") or 0) <= 0:
            return {}
        return metrics

    async def _present_proposal(self, proposal: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(proposal)
        if payload.get("status") not in {"applied", "reverted"}:
            return payload
        applied_at = float(payload.get("applied_at") or 0.0)
        if applied_at <= 0:
            return payload
        now = time.time()
        worker_slug = str(payload.get("worker_slug") or "")
        before = self._decode_metrics(payload, "before_metrics_json")
        payload["before_metrics_json"] = json.dumps(before, ensure_ascii=False)
        payload["before_window_complete"] = True
        payload["before_observed_until"] = applied_at
        reverted_at = float(payload.get("reverted_at") or 0.0)
        observed_until = min(now, applied_at + _WINDOW_SECONDS)
        if payload.get("status") == "reverted" and reverted_at > 0:
            observed_until = min(observed_until, reverted_at)
        after = await self._metrics_between(
            worker_slug,
            applied_at,
            observed_until,
            str(payload.get("pitfall_code") or ""),
        )
        payload["after_metrics_json"] = json.dumps(after, ensure_ascii=False)
        payload["after_window_complete"] = (
            observed_until >= applied_at + _WINDOW_SECONDS
        )
        payload["after_observed_until"] = observed_until
        if after:
            update = getattr(self.backend, "update_worker_proposal_metrics", None)
            if callable(update):
                try:
                    await update(
                        str(payload.get("proposal_id") or ""),
                        after_metrics_json=after,
                    )
                except Exception:
                    logger.debug("Proposal metrics persistence failed", exc_info=True)
        return payload

    async def run_regression_gate(
        self,
        proposal_id: str,
        *,
        expected_slug: str = "",
        window_days: int = 30,
        max_cases: int = 5,
        min_pass_rate: float = 0.8,
        llm_router: Any = None,
        full_registry: Any = None,
        config: Any = None,
        dry_run_runner: Any = None,
    ) -> Dict[str, Any]:
        """Run Dry-Run regression replay on a pending proposal's candidate YAML."""
        from brain.telemetry.eval_export import evaluate_candidate_regression_gate

        proposal = await self.backend.get_worker_proposal(proposal_id)
        if proposal is None:
            raise WorkerSpecError("优化提案不存在")
        if expected_slug and str(proposal.get("worker_slug") or "") != expected_slug:
            raise WorkerSpecError("优化提案与 Worker 不匹配")
        patch = self._decode_patch(proposal)
        after_yaml = str(patch.get("after_yaml") or "")
        if not after_yaml:
            raise WorkerSpecError("优化提案缺少目标 YAML")
        candidate_spec = WorkerSpec.model_validate(yaml.safe_load(after_yaml))
        gate = await evaluate_candidate_regression_gate(
            candidate_spec=candidate_spec,
            query_service=self.query_service,
            pitfall_code=str(proposal.get("pitfall_code") or ""),
            window_days=window_days,
            max_cases=max_cases,
            min_pass_rate=min_pass_rate,
            llm_router=llm_router,
            full_registry=full_registry,
            config=config,
            repo_root=self.spec_store.repo_root,
            dry_run_runner=dry_run_runner,
        )
        return gate.to_dict()

    async def apply(
        self,
        proposal_id: str,
        *,
        expected_slug: str = "",
        run_regression_gate: bool = False,
        min_pass_rate: float = 0.8,
        window_days: int = 30,
        max_cases: int = 5,
        llm_router: Any = None,
        full_registry: Any = None,
        config: Any = None,
        dry_run_runner: Any = None,
    ) -> Dict[str, Any]:
        async with self._lock(proposal_id):
            proposal = await self.backend.get_worker_proposal(proposal_id)
            if proposal is None:
                raise WorkerSpecError("优化提案不存在")
            if expected_slug and str(proposal.get("worker_slug") or "") != expected_slug:
                raise WorkerSpecError("优化提案与 Worker 不匹配")
            if proposal.get("status") != "pending":
                raise WorkerSpecError("优化提案当前状态不可应用")
            patch = self._decode_patch(proposal)
            after_yaml = str(patch.get("after_yaml") or "")
            if not after_yaml:
                raise WorkerSpecError("优化提案缺少目标 YAML")
            spec = WorkerSpec.model_validate(yaml.safe_load(after_yaml))
            gate_payload: Optional[Dict[str, Any]] = None
            if run_regression_gate:
                from brain.telemetry.eval_export import evaluate_candidate_regression_gate

                gate = await evaluate_candidate_regression_gate(
                    candidate_spec=spec,
                    query_service=self.query_service,
                    pitfall_code=str(proposal.get("pitfall_code") or ""),
                    window_days=window_days,
                    max_cases=max_cases,
                    min_pass_rate=min_pass_rate,
                    llm_router=llm_router,
                    full_registry=full_registry,
                    config=config,
                    repo_root=self.spec_store.repo_root,
                    dry_run_runner=dry_run_runner,
                )
                gate_payload = gate.to_dict()
                if not gate.passed:
                    raise WorkerSpecError(
                        f"Dry-Run 回归门禁未通过：{gate.reason}"
                    )
            now = time.time()
            before = await self._metrics_between(
                str(proposal.get("worker_slug") or ""),
                now - _WINDOW_SECONDS,
                now,
                str(proposal.get("pitfall_code") or ""),
            )
            before_yaml = str(patch.get("before_yaml") or "")
            if isinstance(self.spec_store, WorkerSpecStore):
                _, commit = await self.spec_store.save_committed(
                    spec,
                    expected_base_commit=str(proposal.get("base_git_commit") or ""),
                    expected_before_yaml=before_yaml,
                )
            else:
                _, commit = await self.spec_store.save_committed(
                    spec,
                    expected_base_commit=str(proposal.get("base_git_commit") or ""),
                )
            changed = await self.backend.update_worker_proposal_status(
                proposal_id,
                "pending",
                "applied",
                applied_git_commit=commit,
                applied_at=now,
                updated_at=now,
                before_metrics_json=before,
            )
            if not changed:
                if commit and self.spec_store.git_engine is not None and self.spec_store.repo_root is not None:
                    await self.spec_store.git_engine.revert_ticket(
                        self.spec_store.repo_root, commit
                    )
                elif before_yaml and isinstance(self.spec_store, WorkerSpecStore):
                    await self.spec_store.revert_committed(
                        str(proposal.get("worker_slug") or ""),
                        "",
                        restore_yaml=before_yaml,
                    )
                raise WorkerSpecError("优化提案已被并发处理，请刷新")
            applied = await self.backend.get_worker_proposal(proposal_id)
            presented = await self._present_proposal(applied)
            if gate_payload is not None:
                presented["regression_gate"] = gate_payload
            return presented

    async def dismiss(self, proposal_id: str, *, expected_slug: str = "") -> Dict[str, Any]:
        proposal = await self.backend.get_worker_proposal(proposal_id)
        if proposal is None:
            raise WorkerSpecError("优化提案不存在")
        if expected_slug and str(proposal.get("worker_slug") or "") != expected_slug:
            raise WorkerSpecError("优化提案与 Worker 不匹配")
        changed = await self.backend.update_worker_proposal_status(
            proposal_id,
            "pending",
            "dismissed",
            updated_at=time.time(),
        )
        if not changed:
            raise WorkerSpecError("优化提案已被处理或状态不允许忽略")
        return await self._present_proposal(await self.backend.get_worker_proposal(proposal_id))

    async def revert(self, proposal_id: str, *, expected_slug: str = "") -> Dict[str, Any]:
        async with self._lock(proposal_id):
            proposal = await self.backend.get_worker_proposal(proposal_id)
            if proposal is None:
                raise WorkerSpecError("优化提案不存在")
            if expected_slug and str(proposal.get("worker_slug") or "") != expected_slug:
                raise WorkerSpecError("优化提案与 Worker 不匹配")
            if proposal.get("status") != "applied":
                raise WorkerSpecError("优化提案当前状态不可回滚")
            patch = self._decode_patch(proposal)
            before_yaml = str(patch.get("before_yaml") or "")
            if isinstance(self.spec_store, WorkerSpecStore):
                _, revert_commit = await self.spec_store.revert_committed(
                    str(proposal.get("worker_slug") or ""),
                    str(proposal.get("applied_git_commit") or ""),
                    restore_yaml=before_yaml,
                )
            else:
                _, revert_commit = await self.spec_store.revert_committed(
                    str(proposal.get("worker_slug") or ""),
                    str(proposal.get("applied_git_commit") or ""),
                )
            now = time.time()
            changed = await self.backend.update_worker_proposal_status(
                proposal_id,
                "applied",
                "reverted",
                reverted_git_commit=revert_commit,
                reverted_at=now,
                updated_at=now,
            )
            if not changed:
                raise WorkerSpecError("优化提案回滚后状态更新失败，请刷新")
            reverted = await self.backend.get_worker_proposal(proposal_id)
            return await self._present_proposal(reverted)
