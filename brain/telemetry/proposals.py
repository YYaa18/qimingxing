from __future__ import annotations

import asyncio
import difflib
import json
import time
import uuid
from typing import Any, Dict, List, Optional

import yaml

from brain.workers.spec import WorkerSpec
from brain.workers.store import WorkerSpecError, WorkerSpecStore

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

    def _lock(self, proposal_id: str) -> asyncio.Lock:
        return self._locks.setdefault(proposal_id, asyncio.Lock())

    async def generate_for_worker(self, worker_slug: str) -> List[Dict[str, Any]]:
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
            proposal_id = f"prp_{uuid.uuid4().hex[:12]}"
            now = time.time()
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
                "evidence_trace_ids_json": "[]",
                "status": "pending",
                "before_metrics_json": json.dumps(analytics, ensure_ascii=False),
                "after_metrics_json": "{}",
                "base_git_commit": "",
                "applied_git_commit": "",
                "reverted_git_commit": "",
                "created_at": now,
                "applied_at": None,
                "reverted_at": None,
                "updated_at": now,
            }
            if self.spec_store.repo_root is not None and self.spec_store.git_engine is not None:
                proposal["base_git_commit"] = await self.spec_store.git_engine.current_head(
                    self.spec_store.repo_root
                )
            await self.backend.create_worker_proposal(proposal)
            created.append(proposal)
        return created

    async def list_for_worker(self, worker_slug: str) -> List[Dict[str, Any]]:
        return await self.backend.list_worker_proposals(worker_slug, limit=50)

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

    async def apply(self, proposal_id: str, *, expected_slug: str = "") -> Dict[str, Any]:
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
            _, commit = await self.spec_store.save_committed(
                spec,
                expected_base_commit=str(proposal.get("base_git_commit") or ""),
            )
            changed = await self.backend.update_worker_proposal_status(
                proposal_id,
                "pending",
                "applied",
                applied_git_commit=commit,
                applied_at=time.time(),
                updated_at=time.time(),
            )
            if not changed:
                await self.spec_store.git_engine.revert_ticket(
                    self.spec_store.repo_root, commit
                )
                raise WorkerSpecError("优化提案已被并发处理，请刷新")
            return await self.backend.get_worker_proposal(proposal_id)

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
        return await self.backend.get_worker_proposal(proposal_id)

    async def revert(self, proposal_id: str, *, expected_slug: str = "") -> Dict[str, Any]:
        async with self._lock(proposal_id):
            proposal = await self.backend.get_worker_proposal(proposal_id)
            if proposal is None:
                raise WorkerSpecError("优化提案不存在")
            if expected_slug and str(proposal.get("worker_slug") or "") != expected_slug:
                raise WorkerSpecError("优化提案与 Worker 不匹配")
            if proposal.get("status") != "applied":
                raise WorkerSpecError("优化提案当前状态不可回滚")
            _, revert_commit = await self.spec_store.revert_committed(
                str(proposal.get("worker_slug") or ""),
                str(proposal.get("applied_git_commit") or ""),
            )
            changed = await self.backend.update_worker_proposal_status(
                proposal_id,
                "applied",
                "reverted",
                reverted_git_commit=revert_commit,
                reverted_at=time.time(),
                updated_at=time.time(),
            )
            if not changed:
                raise WorkerSpecError("优化提案回滚后状态更新失败，请刷新")
            return await self.backend.get_worker_proposal(proposal_id)
