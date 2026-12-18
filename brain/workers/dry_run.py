from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.git_engine import GitEngine
from brain.config import ShellToolConfig
from brain.tools.base import ToolExecutionContext, finish_trace_span, resolve_trace_emitter, start_trace_span, trace_span_id
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.tools.shell_tool import ShellTool
from brain.worker import build_worker_registry
from brain.workers.spec import WorkerSpec

logger = logging.getLogger("qimingxing.workers.dry_run")

_ADVISOR_CONSULTATION_RE = re.compile(
    r"\[Advisor consultation #\d+\].*?\[End of advisor consultation #\d+\]",
    re.DOTALL,
)
_ADVISOR_REVIEW_RE = re.compile(r"(?m)^\[Advisor review\].*$")


def sanitize_dry_run_summary(text: str) -> str:
    """Remove internal advisor orchestration blocks from user-visible output."""
    cleaned = _ADVISOR_CONSULTATION_RE.sub("", text or "")
    cleaned = _ADVISOR_REVIEW_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


@dataclass
class DryRunReport:
    ok: bool
    worker_slug: str
    dry_run_id: str
    summary: str
    resolved_tools: List[str] = field(default_factory=list)
    tool_trace: List[Dict[str, Any]] = field(default_factory=list)
    verifier_passed: bool = True
    verifier_issues: List[str] = field(default_factory=list)
    git_diff: Optional[Dict[str, Any]] = None
    isolated_dir: str = ""
    is_git_backed: bool = False
    elapsed_ms: int = 0
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "worker_slug": self.worker_slug,
            "dry_run_id": self.dry_run_id,
            "summary": self.summary,
            "resolved_tools": list(self.resolved_tools),
            "tool_trace": list(self.tool_trace),
            "verifier_passed": self.verifier_passed,
            "verifier_issues": list(self.verifier_issues),
            "git_diff": self.git_diff,
            "is_git_backed": self.is_git_backed,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }


def apply_worker_spec_tool_policy(
    registry: ToolRegistry,
    spec: WorkerSpec,
    source_registry: ToolRegistry,
) -> None:
    """Apply enable/disable/shell policy without growing beyond source_registry."""
    for name in spec.tools.enable_tools:
        if registry.get(name) is None:
            tool = source_registry.get(name)
            if tool is not None:
                registry.register(tool)
    for name in spec.tools.disable_tools:
        registry.unregister(name)
    for plugin_id in spec.tools.disable_plugins:
        for tool in list(registry.list_tools()):
            if getattr(tool, "plugin_id", None) == plugin_id or tool.name.startswith(f"{plugin_id}__"):
                registry.unregister(tool.name)
    if spec.mandate.shell_policy == "deny":
        registry.unregister("shell_exec")


def build_spec_tool_registry(
    full_registry: ToolRegistry,
    spec: WorkerSpec,
) -> ToolRegistry:
    """Build a strictly narrowed ToolRegistry from a WorkerSpec via unified capability resolution."""
    from brain.worker_stages.capabilities import resolve_task_capabilities

    mandate = spec.to_worker_mandate(origin="dry_run")
    cap = resolve_task_capabilities(
        full_registry=full_registry,
        mandate=mandate,
        worker_spec=spec,
        mode="dry_run",
        strict_packs=True,
    )
    return cap.registry


def _bind_dry_run_shell(
    registry: ToolRegistry,
    *,
    config: Any,
    isolated_path: Path,
) -> Optional[ShellTool]:
    """Bind shell execution to the sandbox cwd instead of the user's home."""
    if registry.get("shell_exec") is None:
        return None
    shell_config = getattr(getattr(config, "tools", None), "shell", None)
    if shell_config is None:
        shell_config = ShellToolConfig()
    else:
        shell_config = replace(shell_config, default_cwd=str(isolated_path))
    shell_tool = ShellTool(shell_config)
    registry.register(shell_tool)
    return shell_tool


def _dry_run_shell_approval(
    *,
    shell_tool: Optional[ShellTool],
    isolated_path: Path,
) -> Any:
    async def approve(
        tool_name: str,
        risk_level: str,
        summary: str,
        details: Dict[str, Any],
        timeout_sec: float,
    ) -> tuple[bool, bool]:
        if tool_name != "shell_exec" or shell_tool is None:
            return False, False
        command = str(details.get("command") or "")
        cwd = os.path.realpath(str(details.get("cwd") or isolated_path))
        root = os.path.realpath(str(isolated_path))
        if cwd != root and not cwd.startswith(root + os.sep):
            return False, False
        if shell_tool.classify_risk({"command": command, "cwd": cwd}) != "safe":
            return False, False
        if shell_tool._paths_escape_root(command, root):
            return False, False
        return True, False

    return approve


async def run_worker_dry_run(
    *,
    spec: WorkerSpec,
    test_prompt: str,
    llm_router: Any,
    full_registry: ToolRegistry,
    config: Any,
    repo_root: Optional[Path | str] = None,
    git_engine: Optional[GitEngine] = None,
    max_steps: int = 6,
    timeout_sec: float = 45.0,
    trace_emitter: Any = None,
) -> DryRunReport:
    """Execute a WorkerSpec inside a temporary isolated Git Worktree sandbox.

    Any files written during the dry run stay inside the temporary worktree /
    sandbox directory, are summarized into `git_diff`, and are deleted in
    `finally` so the main workspace is never modified.
    """
    t0 = time.monotonic()
    dry_run_id = f"dryrun_{uuid.uuid4().hex[:10]}"
    engine = git_engine or GitEngine()
    worktree_handle = None
    temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
    isolated_path: Path
    trace_id = f"trc_{dry_run_id}"
    trace_emitter = trace_emitter or resolve_trace_emitter(config)
    root_handle = start_trace_span(
        trace_emitter, config, trace_id=trace_id, ticket_id="", turn_id=dry_run_id,
        origin_turn_id=dry_run_id, session_id=f"dryrun_{spec.slug}",
        branch="main", run_mode="dry_run", phase="execute", component="worker:dry_run",
        worker_slug=spec.slug, summary=f"Dry-Run {spec.slug}", input_preview=test_prompt,
    )
    root_span_id = trace_span_id(root_handle)
    dry_run_outcome = "error"

    def _trace_context() -> Dict[str, Any]:
        return {
            "trace_emitter": trace_emitter, "config": config, "trace_id": trace_id,
            "parent_span_id": root_span_id, "ticket_id": "", "turn_id": dry_run_id,
            "origin_turn_id": dry_run_id, "session_id": f"dryrun_{spec.slug}",
            "branch": "main", "run_mode": "dry_run", "worker_slug": spec.slug,
        }

    try:
        if repo_root is not None and Path(repo_root).expanduser().exists():
            worktree_handle = await engine.create_worktree(
                Path(repo_root).expanduser().resolve(),
                dry_run_id,
                trace_context=_trace_context(),
            )
            isolated_path = worktree_handle.worktree_path
        else:
            temp_dir = tempfile.TemporaryDirectory(prefix=f"qmx_{dry_run_id}_")
            isolated_path = Path(temp_dir.name)

        from brain.worker_stages.capabilities import (
            format_capability_notice,
            resolve_task_capabilities,
        )

        mandate = spec.to_worker_mandate(
            origin="dry_run",
            extra_writable_paths=[str(isolated_path)],
        )
        # P0-1: Dry-Run write authorization MUST be strictly confined to this
        # isolated sandbox directory; never inherit production allowed_paths!
        mandate.writable_paths = [str(isolated_path.resolve())]
        mandate.max_steps = min(mandate.max_steps, max(1, int(max_steps)))
        cap_res = resolve_task_capabilities(
            full_registry=full_registry,
            mandate=mandate,
            worker_spec=spec,
            mode="dry_run",
            strict_packs=True,
            has_host_callback=False,
            has_surface_callback=False,
            has_approval_callback=(spec.mandate.shell_policy == "safe_only"),
            has_ask_user_callback=False,
            client_skill_catalog=None,
        )
        sub_registry = cap_res.registry
        shell_tool = _bind_dry_run_shell(
            sub_registry,
            config=config,
            isolated_path=isolated_path,
        )
        resolved_tools = sorted(t.name for t in sub_registry.list_tools())

        ctx = ToolExecutionContext(
            turn_id=dry_run_id,
            session_id=f"dryrun_{spec.slug}",
            config=config,
            llm_router=llm_router,
            allowed_tools=set(resolved_tools),
            worker_mandate=mandate,
            trace_emitter=trace_emitter,
            trace_id=trace_id,
            origin_turn_id=dry_run_id,
            branch="main",
            run_mode="dry_run",
            parent_span_id=root_span_id,
            on_approval=(
                _dry_run_shell_approval(
                    shell_tool=shell_tool,
                    isolated_path=isolated_path,
                )
                if spec.mandate.shell_policy == "safe_only"
                else None
            ),
        )

        system_lines = [
            f"你是专职代理「{spec.identity.name}」({spec.slug})，当前处于隔离沙盒试运行（Dry-Run）模式。",
            f"隔离工作目录：{isolated_path}。仅可在此目录内写入测试文件，严禁修改主工作区。",
        ]
        if spec.output.system_instructions:
            system_lines.append(spec.output.system_instructions)
        if spec.output.doc_template:
            system_lines.append(f"输出模板要求：\n{spec.output.doc_template}")
        cap_notice = format_capability_notice(cap_res, has_ask_user=False)
        if cap_notice:
            system_lines.append(cap_notice)

        messages = [
            {"role": "system", "content": "\n\n".join(system_lines)},
            {"role": "user", "content": str(test_prompt or "").strip()},
        ]

        executor = ToolExecutor(llm_router)
        loop_res = await asyncio.wait_for(
            executor.run(
                messages=messages,
                registry=sub_registry,
                ctx=ctx,
                profile_name=(spec.model.profile_name or None),
                max_steps=mandate.max_steps,
                thinking_effort=spec.model.thinking_effort,
            ),
            timeout=timeout_sec,
        )

        summary = sanitize_dry_run_summary(loop_res.final_text or "")
        trace = [
            {
                "step": s.step,
                "tool": s.tool_name,
                "args": s.arguments,
                "status": s.status,
                "summary": s.summary[:200],
                "elapsed_ms": s.elapsed_ms,
            }
            for s in loop_res.trace_steps
        ]

        verifier_passed, verifier_issues = spec.verify_output(summary)

        git_diff_payload: Optional[Dict[str, Any]] = None
        if worktree_handle is not None and worktree_handle.is_git_backed:
            await engine.checkpoint_commit(
                worktree_handle.worktree_path,
                f"dryrun({dry_run_id}): {spec.slug}",
                trace_context=_trace_context(),
            )
            diff = await engine.diff_summary(
                worktree_handle.repo_root,
                worktree_handle.base_commit,
                worktree_handle.branch_name,
            )
            git_diff_payload = {
                "has_changes": diff.has_changes,
                "total_insertions": diff.total_insertions,
                "total_deletions": diff.total_deletions,
                "files": [
                    {
                        "status": f.status,
                        "path": f.path,
                        "insertions": f.insertions,
                        "deletions": f.deletions,
                    }
                    for f in diff.files
                ],
            }

        dry_run_outcome = "ok"
        return DryRunReport(
            ok=True,
            worker_slug=spec.slug,
            dry_run_id=dry_run_id,
            summary=summary,
            resolved_tools=resolved_tools,
            tool_trace=trace,
            verifier_passed=verifier_passed,
            verifier_issues=verifier_issues,
            git_diff=git_diff_payload,
            isolated_dir=str(isolated_path),
            is_git_backed=bool(worktree_handle and worktree_handle.is_git_backed),
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
    except Exception as exc:
        safe_err = config.redact_secrets(f"{type(exc).__name__}: {exc}")
        logger.warning("Worker dry-run failed for %s: %s", spec.slug, safe_err)
        return DryRunReport(
            ok=False,
            worker_slug=spec.slug,
            dry_run_id=dry_run_id,
            summary="",
            verifier_passed=False,
            verifier_issues=[f"试运行异常: {safe_err}"],
            is_git_backed=bool(worktree_handle and worktree_handle.is_git_backed),
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            error=safe_err,
        )
    finally:
        finish_trace_span(
            config, root_handle, outcome=dry_run_outcome,
            summary=f"Dry-Run {spec.slug} 结束（{dry_run_outcome}）",
            metrics={"elapsed_ms": int((time.monotonic() - t0) * 1000)},
        )
        if worktree_handle is not None:
            try:
                await engine.cleanup_worktree(
                    worktree_handle.repo_root,
                    worktree_handle.worktree_path,
                    worktree_handle.branch_name,
                    delete_branch=True,
                )
            except Exception:
                logger.debug("Dry-run worktree cleanup failed", exc_info=True)
        if temp_dir is not None:
            temp_dir.cleanup()
