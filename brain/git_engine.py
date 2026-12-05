from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("qimingxing.git_engine")

DEFAULT_WORKSPACE_GITIGNORE_LINES: Tuple[str, ...] = (
    "# Qimingxing managed ignores (secrets, runtime DBs, caches, worktrees)",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite",
    "*.sqlite3",
    "*.sqlite-wal",
    "*.sqlite-shm",
    "config.yaml",
    "secrets.yaml",
    ".env",
    ".env.*",
    ".qmx_worktrees/",
    ".qmx_tickets/",
    "media_cache/",
    "artifacts/",
    "__pycache__/",
    "*.pyc",
    ".DS_Store",
)

_SAFE_BRANCH_RE = re.compile(r"[^a-zA-Z0-9._/-]+")


class GitEngineError(RuntimeError):
    """Raised when an underlying git command fails unexpectedly."""


@dataclass
class WorktreeHandle:
    repo_root: Path
    worktree_path: Path
    branch_name: str
    base_commit: str
    is_git_backed: bool = True


@dataclass
class GitFileChange:
    status: str  # A, M, D, R, etc.
    path: str
    insertions: int = 0
    deletions: int = 0


@dataclass
class GitDiffSummary:
    base_commit: str
    target_ref: str
    files: List[GitFileChange] = field(default_factory=list)
    total_insertions: int = 0
    total_deletions: int = 0

    @property
    def has_changes(self) -> bool:
        return bool(self.files)


@dataclass
class GitMergeResult:
    ok: bool
    merged_commit: str = ""
    has_conflict: bool = False
    conflict_files: List[str] = field(default_factory=list)
    message: str = ""


class GitEngine:
    """Embedded, non-interactive Git engine for workspace versioning and Ticket worktrees.

    All git invocations run with:
    - `-c core.hooksPath=/dev/null` (never blocked by global user hooks)
    - fixed local author/committer identity (never fails on unconfigured machines)
    - `-c commit.gpgsign=false` & `GIT_TERMINAL_PROMPT=0` (strictly non-interactive)
    """

    def __init__(
        self,
        *,
        git_bin: str = "git",
        author_name: str = "Qimingxing",
        author_email: str = "local@qimingxing.app",
    ) -> None:
        self.git_bin = git_bin
        self.author_name = author_name
        self.author_email = author_email

    @staticmethod
    def _trace_kwargs(trace_context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        context = trace_context or {}
        return {
            "trace_id": str(context.get("trace_id", "")),
            "parent_span_id": str(context.get("parent_span_id", "")),
            "ticket_id": str(context.get("ticket_id", "")),
            "turn_id": str(context.get("turn_id", "")),
            "origin_turn_id": str(context.get("origin_turn_id", "")),
            "session_id": str(context.get("session_id", "")),
            "branch": str(context.get("branch", "main")),
            "run_mode": str(context.get("run_mode", "prod")),
            "worker_slug": str(context.get("worker_slug", "")),
        }

    def _start_trace(self, trace_context: Optional[Dict[str, Any]], **kwargs: Any) -> Any:
        if not trace_context or trace_context.get("trace_emitter") is None:
            return None
        from brain.tools.base import start_trace_span

        context = trace_context
        return start_trace_span(
            context.get("trace_emitter"), context.get("config"),
            **self._trace_kwargs(context), **kwargs,
        )

    @staticmethod
    def _finish_trace(trace_context: Optional[Dict[str, Any]], handle: Any, **kwargs: Any) -> None:
        if handle is None:
            return
        from brain.tools.base import finish_trace_span

        finish_trace_span((trace_context or {}).get("config"), handle, **kwargs)

    def _base_cmd(self) -> List[str]:
        return [
            self.git_bin,
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            f"user.name={self.author_name}",
            "-c",
            f"user.email={self.author_email}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.quotepath=false",
        ]

    def _base_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_AUTHOR_NAME"] = self.author_name
        env["GIT_AUTHOR_EMAIL"] = self.author_email
        env["GIT_COMMITTER_NAME"] = self.author_name
        env["GIT_COMMITTER_EMAIL"] = self.author_email
        return env

    async def _run(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        check: bool = True,
    ) -> Tuple[int, str, str]:
        cmd = [*self._base_cmd(), *args]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            env=self._base_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        stdout = stdout_b.decode("utf-8", errors="replace").strip()
        stderr = stderr_b.decode("utf-8", errors="replace").strip()
        rc = int(proc.returncode or 0)
        if check and rc != 0:
            raise GitEngineError(f"git {' '.join(args)} failed (rc={rc}): {stderr or stdout}")
        return rc, stdout, stderr

    async def is_git_repo(self, path: Path) -> bool:
        target = Path(path).expanduser().resolve()
        if not target.exists():
            return False
        rc, out, _ = await self._run(
            target, ["rev-parse", "--is-inside-work-tree"], check=False
        )
        return rc == 0 and out.lower() == "true"

    async def current_head(self, repo_root: Path) -> str:
        rc, out, _ = await self._run(repo_root, ["rev-parse", "HEAD"], check=False)
        return out if rc == 0 else ""

    async def current_branch(self, repo_root: Path) -> str:
        rc, out, _ = await self._run(
            repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
        )
        return out if rc == 0 else "main"

    def _ensure_gitignore(self, repo_root: Path) -> None:
        gitignore = repo_root / ".gitignore"
        existing_lines: List[str] = []
        if gitignore.exists():
            existing_lines = gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
        existing_set = {line.strip() for line in existing_lines}
        missing = [
            line
            for line in DEFAULT_WORKSPACE_GITIGNORE_LINES
            if line.strip() not in existing_set
        ]
        if missing:
            prefix = "\n" if existing_lines and existing_lines[-1].strip() != "" else ""
            new_text = "\n".join(existing_lines) + prefix + "\n".join(missing) + "\n"
            gitignore.write_text(new_text, encoding="utf-8")

    async def ensure_workspace_repo(self, repo_root: Path) -> str:
        """Ensure Qimingxing's managed workspace is an initialized Git repo with safe ignores."""
        root = Path(repo_root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        if not await self.is_git_repo(root):
            rc, _, _ = await self._run(root, ["init", "-b", "main"], check=False)
            if rc != 0:
                # Fallback for older git versions without `-b`.
                await self._run(root, ["init"])
                await self._run(root, ["symbolic-ref", "HEAD", "refs/heads/main"], check=False)
        self._ensure_gitignore(root)
        head = await self.current_head(root)
        if not head:
            await self._run(root, ["add", "-A"])
            await self._run(
                root,
                ["commit", "--allow-empty", "-m", "chore: initialize qimingxing workspace"],
            )
            head = await self.current_head(root)
        return head

    def _sanitize_branch_name(self, ticket_id: str, prefix: str = "qmx/ticket-") -> str:
        safe = _SAFE_BRANCH_RE.sub("-", str(ticket_id or "").strip()).strip("-/.")
        if not safe:
            safe = "unnamed"
        return f"{prefix}{safe}"

    async def create_worktree(
        self,
        repo_root: Path,
        ticket_id: str,
        *,
        worktree_root: Optional[Path] = None,
        branch_prefix: str = "qmx/ticket-",
        trace_context: Optional[Dict[str, Any]] = None,
    ) -> WorktreeHandle:
        """Create an isolated worktree for a Ticket.

        If `repo_root` is NOT a Git repository (e.g. an unversioned external
        user folder), never run `git init` inside it; return an isolated
        sandbox directory with `is_git_backed=False`.
        """
        root = Path(repo_root).expanduser().resolve()
        worktree_handle = self._start_trace(
            trace_context, phase="dispatch", component="git_engine",
            summary=f"分配 Worktree {ticket_id}",
        )
        started = time.perf_counter()
        wt_parent = (
            Path(worktree_root).expanduser().resolve()
            if worktree_root is not None
            else (root / ".qmx_worktrees")
        )
        wt_parent.mkdir(parents=True, exist_ok=True)
        safe_dir_name = _SAFE_BRANCH_RE.sub("-", str(ticket_id or "").strip()).strip("-/.") or "ticket"
        wt_path = wt_parent / safe_dir_name

        if not await self.is_git_repo(root):
            wt_path.mkdir(parents=True, exist_ok=True)
            self._finish_trace(
                trace_context, worktree_handle, outcome="ok",
                summary=f"分配非 Git 沙盒 {ticket_id}",
                artifact_ref=str(wt_path),
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            return WorktreeHandle(
                repo_root=root,
                worktree_path=wt_path,
                branch_name="",
                base_commit="",
                is_git_backed=False,
            )

        base_commit = await self.current_head(root)
        if not base_commit:
            base_commit = await self.ensure_workspace_repo(root)

        branch_name = self._sanitize_branch_name(ticket_id, prefix=branch_prefix)
        if wt_path.exists():
            await self.cleanup_worktree(root, wt_path, branch_name, delete_branch=False)

        # Check if branch already exists (e.g. resuming a ticket).
        rc_ref, _, _ = await self._run(
            root, ["show-ref", "--verify", f"refs/heads/{branch_name}"], check=False
        )
        if rc_ref == 0:
            await self._run(root, ["worktree", "add", str(wt_path), branch_name])
        else:
            await self._run(
                root, ["worktree", "add", "-b", branch_name, str(wt_path), base_commit]
            )

        self._finish_trace(
            trace_context, worktree_handle, outcome="ok",
            summary=f"分配 Worktree {ticket_id}", artifact_ref=branch_name,
            metrics={
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "base_commit": base_commit,
            },
        )
        return WorktreeHandle(
            repo_root=root,
            worktree_path=wt_path,
            branch_name=branch_name,
            base_commit=base_commit,
            is_git_backed=True,
        )

    async def checkpoint_commit(
        self,
        worktree_path: Path,
        message: str,
        *,
        paths: Optional[List[str]] = None,
        trace_context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Commit changes, optionally restricted to repository-relative paths."""
        wt = Path(worktree_path).expanduser().resolve()
        checkpoint_handle = self._start_trace(
            trace_context, phase="execute", component="git_engine:checkpoint",
            summary="Worker Checkpoint 提交",
        )
        started = time.perf_counter()
        try:
            return await self._checkpoint_commit_inner(
                wt, message, paths=paths, trace_context=trace_context,
                handle=checkpoint_handle, started=started,
            )
        except BaseException as exc:
            self._finish_trace(
                trace_context, checkpoint_handle, outcome="error",
                summary="Worker Checkpoint 提交失败", output_preview=f"{type(exc).__name__}: {exc}",
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            raise

    async def _checkpoint_commit_inner(
        self,
        wt: Path,
        message: str,
        *,
        paths: Optional[List[str]],
        trace_context: Optional[Dict[str, Any]],
        handle: Any,
        started: float,
    ) -> str:
        if not await self.is_git_repo(wt):
            self._finish_trace(
                trace_context, handle, outcome="ok", summary="非 Git 工作区跳过 Checkpoint",
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            return ""
        if paths is None:
            await self._run(wt, ["add", "-A"])
        else:
            clean_paths: List[str] = []
            for raw in paths:
                candidate = Path(str(raw))
                if candidate.is_absolute() or ".." in candidate.parts:
                    raise ValueError("checkpoint paths must be repository-relative")
                text = candidate.as_posix().strip("./")
                if text and text not in clean_paths:
                    clean_paths.append(text)
            if not clean_paths:
                head = await self.current_head(wt)
                self._finish_trace(
                    trace_context, handle, outcome="ok", summary="Checkpoint 无待提交路径",
                    artifact_ref=head, metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
                )
                return head
            await self._run(wt, ["add", "-A", "--", *clean_paths])
        rc_diff, _, _ = await self._run(wt, ["diff", "--cached", "--quiet"], check=False)
        if rc_diff == 0:
            head = await self.current_head(wt)
            self._finish_trace(
                trace_context, handle, outcome="ok", summary="Checkpoint 无文件变更",
                artifact_ref=head, metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            return head
        commit_msg = (message or "chore: worker checkpoint").strip()
        await self._run(wt, ["commit", "-m", commit_msg])
        head = await self.current_head(wt)
        self._finish_trace(
            trace_context, handle, outcome="ok", summary="Worker Checkpoint 提交完成",
            artifact_ref=head, metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
        )
        return head

    async def diff_summary(
        self,
        repo_root: Path,
        base_commit: str,
        target_ref: str,
    ) -> GitDiffSummary:
        """Return structured file-level diff stats between `base_commit` and `target_ref`."""
        root = Path(repo_root).expanduser().resolve()
        if not base_commit or not target_ref or not await self.is_git_repo(root):
            return GitDiffSummary(base_commit=base_commit, target_ref=target_ref)

        _, status_out, _ = await self._run(
            root, ["diff", "--name-status", f"{base_commit}..{target_ref}"]
        )
        _, numstat_out, _ = await self._run(
            root, ["diff", "--numstat", f"{base_commit}..{target_ref}"]
        )

        status_by_path: dict[str, str] = {}
        for line in status_out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                code = parts[0].strip()
                file_path = parts[-1].strip()
                status_by_path[file_path] = code[0] if code else "M"

        files: List[GitFileChange] = []
        total_ins = 0
        total_del = 0
        for line in numstat_out.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            ins_raw, del_raw, file_path = parts[0].strip(), parts[1].strip(), parts[-1].strip()
            ins = int(ins_raw) if ins_raw.isdigit() else 0
            dels = int(del_raw) if del_raw.isdigit() else 0
            total_ins += ins
            total_del += dels
            files.append(
                GitFileChange(
                    status=status_by_path.get(file_path, "M"),
                    path=file_path,
                    insertions=ins,
                    deletions=dels,
                )
            )

        return GitDiffSummary(
            base_commit=base_commit,
            target_ref=target_ref,
            files=files,
            total_insertions=total_ins,
            total_deletions=total_del,
        )

    async def merge_ticket(
        self,
        repo_root: Path,
        branch_name: str,
        *,
        message: str = "",
        trace_context: Optional[Dict[str, Any]] = None,
    ) -> GitMergeResult:
        """Merge a Ticket branch into the current main branch with --no-ff.

        If a conflict is detected, aborts the merge immediately so the main
        working tree stays clean and untouched, returning the conflict paths.
        """
        root = Path(repo_root).expanduser().resolve()
        merge_handle = self._start_trace(
            trace_context, phase="deliver", component="git_engine:merge",
            summary=f"合并 Ticket 分支 {branch_name}",
        )
        started = time.perf_counter()
        if not await self.is_git_repo(root):
            self._finish_trace(
                trace_context, merge_handle, outcome="error", summary="合并非 Git 仓库被拒绝",
                pitfall_code="GIT_CONFLICT", metrics={"duration_ms": 0},
            )
            return GitMergeResult(ok=False, message="目标目录不是 Git 仓库")

        merge_msg = (message or f"merge: apply ticket branch {branch_name}").strip()
        try:
            rc, out, err = await self._run(
                root,
                ["merge", "--no-ff", "-m", merge_msg, branch_name],
                check=False,
            )
        except BaseException as exc:
            self._finish_trace(
                trace_context, merge_handle, outcome="error", summary="Ticket 分支合并异常",
                output_preview=f"{type(exc).__name__}: {exc}", pitfall_code="GIT_CONFLICT",
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            raise
        if rc == 0:
            merged_sha = await self.current_head(root)
            self._finish_trace(
                trace_context, merge_handle, outcome="ok", summary="Ticket 分支合并完成",
                artifact_ref=merged_sha,
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            return GitMergeResult(
                ok=True,
                merged_commit=merged_sha,
                has_conflict=False,
                message=out or "合并成功",
            )

        _, conflict_out, _ = await self._run(
            root, ["diff", "--name-only", "--diff-filter=U"], check=False
        )
        conflict_files = [line.strip() for line in conflict_out.splitlines() if line.strip()]
        await self._run(root, ["merge", "--abort"], check=False)
        self._finish_trace(
            trace_context, merge_handle, outcome="error", summary="Ticket 分支合并失败",
            output_preview=err or out, pitfall_code="GIT_CONFLICT",
            metrics={
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "conflict_files": conflict_files,
            },
        )
        return GitMergeResult(
            ok=False,
            has_conflict=bool(conflict_files) or ("CONFLICT" in out or "CONFLICT" in err),
            conflict_files=conflict_files,
            message=err or out or "合并冲突，已自动中止以保护主分支",
        )

    async def revert_ticket(
        self,
        repo_root: Path,
        merged_commit: str,
        *,
        trace_context: Optional[Dict[str, Any]] = None,
    ) -> GitMergeResult:
        """One-click rollback of a merged Ticket commit while preserving history."""
        root = Path(repo_root).expanduser().resolve()
        revert_handle = self._start_trace(
            trace_context, phase="deliver", component="git_engine:revert",
            summary=f"回滚 Ticket {merged_commit[:12]}",
        )
        started = time.perf_counter()
        if not merged_commit or not await self.is_git_repo(root):
            self._finish_trace(
                trace_context, revert_handle, outcome="error", summary="回滚目标无效",
                pitfall_code="GIT_CONFLICT", metrics={"duration_ms": 0},
            )
            return GitMergeResult(ok=False, message="无效的 commit 或非 Git 仓库")

        # Determine whether `merged_commit` is a merge commit (2+ parents).
        _, parents_out, _ = await self._run(
            root, ["rev-list", "--parents", "-n", "1", merged_commit], check=False
        )
        parents = parents_out.split()
        is_merge_commit = len(parents) >= 3

        revert_args = ["revert", "--no-edit"]
        if is_merge_commit:
            revert_args.extend(["-m", "1"])
        revert_args.append(merged_commit)

        try:
            rc, out, err = await self._run(root, revert_args, check=False)
        except BaseException as exc:
            self._finish_trace(
                trace_context, revert_handle, outcome="error", summary="Ticket 回滚异常",
                output_preview=f"{type(exc).__name__}: {exc}", pitfall_code="GIT_CONFLICT",
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            raise
        if rc == 0:
            reverted_sha = await self.current_head(root)
            self._finish_trace(
                trace_context, revert_handle, outcome="ok", summary="Ticket 回滚完成",
                artifact_ref=reverted_sha,
                metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
            )
            return GitMergeResult(
                ok=True,
                merged_commit=reverted_sha,
                message=out or "已回滚该任务改动",
            )

        _, conflict_out, _ = await self._run(
            root, ["diff", "--name-only", "--diff-filter=U"], check=False
        )
        conflict_files = [line.strip() for line in conflict_out.splitlines() if line.strip()]
        await self._run(root, ["revert", "--abort"], check=False)
        self._finish_trace(
            trace_context, revert_handle, outcome="error", summary="Ticket 回滚失败",
            output_preview=err or out, pitfall_code="GIT_CONFLICT",
            metrics={
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "conflict_files": conflict_files,
            },
        )
        return GitMergeResult(
            ok=False,
            has_conflict=bool(conflict_files),
            conflict_files=conflict_files,
            message=err or out or "回滚遇到冲突，已自动中止",
        )

    async def cleanup_worktree(
        self,
        repo_root: Path,
        worktree_path: Path,
        branch_name: str = "",
        *,
        delete_branch: bool = True,
    ) -> None:
        """Remove a Ticket's worktree directory and optionally its local branch."""
        root = Path(repo_root).expanduser().resolve()
        wt = Path(worktree_path).expanduser().resolve()
        if not await self.is_git_repo(root):
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
            return

        if wt.exists():
            rc, _, _ = await self._run(
                root, ["worktree", "remove", "--force", str(wt)], check=False
            )
            if rc != 0 and wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
        await self._run(root, ["worktree", "prune"], check=False)

        if delete_branch and branch_name:
            await self._run(root, ["branch", "-D", branch_name], check=False)
