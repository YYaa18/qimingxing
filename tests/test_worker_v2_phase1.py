from __future__ import annotations

from pathlib import Path

import pytest

from brain.git_engine import GitEngine
from brain.tickets import (
    MandateImmutableError,
    SubscriptionRef,
    TicketMandate,
    TicketStore,
)
from brain.worker import WorkerMandate


@pytest.mark.asyncio
async def test_git_engine_init_and_gitignore_blocks_secrets_and_sqlite(tmp_path: Path) -> None:
    engine = GitEngine()
    workspace = tmp_path / "workspace"
    head = await engine.ensure_workspace_repo(workspace)
    assert head
    assert await engine.is_git_repo(workspace)

    # Secrets and runtime SQLite DBs must be ignored even after checkpoint_commit.
    (workspace / "config.yaml").write_text("api_key: secret\n", encoding="utf-8")
    (workspace / "memory.db").write_text("sqlite-binary", encoding="utf-8")
    (workspace / "wiki").mkdir(parents=True, exist_ok=True)
    (workspace / "wiki" / "note.md").write_text("# 启明星\n", encoding="utf-8")

    new_head = await engine.checkpoint_commit(workspace, "add note")
    assert new_head != head

    _, tracked_out, _ = await engine._run(workspace, ["ls-files"])
    tracked = set(tracked_out.splitlines())
    assert "wiki/note.md" in tracked
    assert "config.yaml" not in tracked
    assert "memory.db" not in tracked


@pytest.mark.asyncio
async def test_git_engine_parallel_worktrees_and_clean_merge(tmp_path: Path) -> None:
    engine = GitEngine()
    workspace = tmp_path / "workspace"
    base_sha = await engine.ensure_workspace_repo(workspace)
    (workspace / "docs").mkdir(parents=True, exist_ok=True)
    (workspace / "docs" / "a.md").write_text("base a\n", encoding="utf-8")
    (workspace / "docs" / "b.md").write_text("base b\n", encoding="utf-8")
    base_sha = await engine.checkpoint_commit(workspace, "seed docs")

    wt_a = await engine.create_worktree(workspace, "tkt_a")
    wt_b = await engine.create_worktree(workspace, "tkt_b")
    assert wt_a.is_git_backed and wt_b.is_git_backed
    assert wt_a.worktree_path != wt_b.worktree_path

    # Modify separate files concurrently in isolated worktrees.
    (wt_a.worktree_path / "docs" / "a.md").write_text("updated by worker A\n", encoding="utf-8")
    (wt_b.worktree_path / "docs" / "b.md").write_text("updated by worker B\n", encoding="utf-8")

    sha_a = await engine.checkpoint_commit(wt_a.worktree_path, "worker A edit")
    sha_b = await engine.checkpoint_commit(wt_b.worktree_path, "worker B edit")
    assert sha_a != base_sha and sha_b != base_sha

    diff_a = await engine.diff_summary(workspace, wt_a.base_commit, wt_a.branch_name)
    assert diff_a.has_changes
    assert [f.path for f in diff_a.files] == ["docs/a.md"]

    res_a = await engine.merge_ticket(workspace, wt_a.branch_name, message="merge ticket A")
    res_b = await engine.merge_ticket(workspace, wt_b.branch_name, message="merge ticket B")
    assert res_a.ok and res_b.ok
    assert (workspace / "docs" / "a.md").read_text(encoding="utf-8") == "updated by worker A\n"
    assert (workspace / "docs" / "b.md").read_text(encoding="utf-8") == "updated by worker B\n"

    await engine.cleanup_worktree(workspace, wt_a.worktree_path, wt_a.branch_name)
    await engine.cleanup_worktree(workspace, wt_b.worktree_path, wt_b.branch_name)
    assert not wt_a.worktree_path.exists()
    assert not wt_b.worktree_path.exists()


@pytest.mark.asyncio
async def test_git_engine_merge_conflict_aborts_cleanly_without_corrupting_main(tmp_path: Path) -> None:
    engine = GitEngine()
    workspace = tmp_path / "workspace"
    await engine.ensure_workspace_repo(workspace)
    doc = workspace / "shared.md"
    doc.write_text("line1: original\n", encoding="utf-8")
    await engine.checkpoint_commit(workspace, "seed shared")

    wt = await engine.create_worktree(workspace, "tkt_conflict")
    (wt.worktree_path / "shared.md").write_text("line1: worker edit\n", encoding="utf-8")
    await engine.checkpoint_commit(wt.worktree_path, "worker edit")

    # User edits the exact same line on main while Worker is running.
    doc.write_text("line1: human edit\n", encoding="utf-8")
    await engine.checkpoint_commit(workspace, "human edit")

    res = await engine.merge_ticket(workspace, wt.branch_name)
    assert res.ok is False
    assert res.has_conflict is True
    assert "shared.md" in res.conflict_files
    # Main working tree must remain cleanly at the human version (no conflict markers).
    assert doc.read_text(encoding="utf-8") == "line1: human edit\n"


@pytest.mark.asyncio
async def test_git_engine_revert_ticket_restores_exact_previous_state(tmp_path: Path) -> None:
    engine = GitEngine()
    workspace = tmp_path / "workspace"
    await engine.ensure_workspace_repo(workspace)
    doc = workspace / "report.md"
    doc.write_text("v1 content\n", encoding="utf-8")
    await engine.checkpoint_commit(workspace, "v1")

    wt = await engine.create_worktree(workspace, "tkt_revert")
    (wt.worktree_path / "report.md").write_text("v2 worker content\n", encoding="utf-8")
    await engine.checkpoint_commit(wt.worktree_path, "v2")

    merged = await engine.merge_ticket(workspace, wt.branch_name, message="apply tkt_revert")
    assert merged.ok is True
    assert doc.read_text(encoding="utf-8") == "v2 worker content\n"

    reverted = await engine.revert_ticket(workspace, merged.merged_commit)
    assert reverted.ok is True
    assert doc.read_text(encoding="utf-8") == "v1 content\n"


@pytest.mark.asyncio
async def test_git_engine_non_git_external_dir_uses_isolated_sandbox(tmp_path: Path) -> None:
    engine = GitEngine()
    external_folder = tmp_path / "user_downloads"
    external_folder.mkdir()
    (external_folder / "raw.txt").write_text("hello", encoding="utf-8")

    sandbox_root = tmp_path / "sandboxes"
    handle = await engine.create_worktree(
        external_folder,
        "tkt_ext",
        worktree_root=sandbox_root,
    )
    assert handle.is_git_backed is False
    assert handle.worktree_path.exists()
    # Must NOT pollute user's non-git folder with .git
    assert not (external_folder / ".git").exists()


def test_ticket_store_immutable_mandate_and_subscription_owner_boundary(tmp_path: Path) -> None:
    store = TicketStore(tmp_path / "tickets")
    mandate = TicketMandate(
        worker_slug="weekly_report",
        goal="生成本周竞品周报",
        allowed_paths=["wiki/reports"],
        shell_policy="deny",
        thinking_effort="high",
    )
    rec = store.create_ticket(
        title="竞品周报",
        mandate=mandate,
        subscriptions=[
            SubscriptionRef(kind="live_doc", ref="docs/weekly.md", mode="owner"),
            SubscriptionRef(kind="live_sheet", ref="sheets/ref.qtable.json", mode="context"),
        ],
    )

    # Mandate is immutable once frozen.
    with pytest.raises(MandateImmutableError):
        store.save_mandate(rec.ticket_id, mandate)

    loaded_mandate = store.get_mandate(rec.ticket_id)
    assert loaded_mandate is not None
    assert loaded_mandate.mandate_id == mandate.mandate_id
    assert loaded_mandate.shell_policy == "deny"

    # Owner subscription routes follow-up directly; context-only subscription does NOT.
    owner = store.find_owner_ticket("live_doc", "docs/weekly.md")
    assert owner is not None and owner.ticket_id == rec.ticket_id
    assert store.find_owner_ticket("live_sheet", "sheets/ref.qtable.json") is None

    # Terminal tickets stop owning subscriptions.
    store.update_ticket_status(rec.ticket_id, "merged", merged_commit="abc123")
    assert store.find_owner_ticket("live_doc", "docs/weekly.md") is None


def test_ticket_store_tree_events_branch_reconstruction_excludes_failed_branch(tmp_path: Path) -> None:
    store = TicketStore(tmp_path / "tickets")
    mandate = TicketMandate(worker_slug="dev", goal="修复导出脚本")
    rec = store.create_ticket(title="修复脚本", mandate=mandate)

    # Linear healthy progress: created -> step1
    ev_step1 = store.append_event(rec.ticket_id, "tool_result", {"step": "read_ok"})
    # Dead-end attempt on main branch
    store.append_event(rec.ticket_id, "tool_result", {"step": "bad_patch_error"})
    store.append_event(rec.ticket_id, "verifier_result", {"ok": False, "reason": "syntax error"})

    # Fork from healthy ev_step1 onto retry-1 branch
    store.fork_from(rec.ticket_id, ev_step1.event_id, branch="retry-1", reason="clean retry")
    store.append_event(rec.ticket_id, "tool_result", {"step": "good_patch_ok"}, branch="retry-1")
    store.append_event(rec.ticket_id, "verifier_result", {"ok": True}, branch="retry-1")

    active_chain = store.load_active_branch(rec.ticket_id)
    payloads = [ev.payload for ev in active_chain]
    assert any(p.get("step") == "read_ok" for p in payloads)
    assert any(p.get("step") == "good_patch_ok" for p in payloads)
    # Abandoned dead-end error must NOT appear in active branch context.
    assert not any(p.get("step") == "bad_patch_error" for p in payloads)
    assert not any(p.get("reason") == "syntax error" for p in payloads)
    # All events are still preserved in events.jsonl for auditing.
    all_events = store.load_events(rec.ticket_id)
    assert len(all_events) > len(active_chain)


def test_ticket_mandate_bridges_legacy_worker_mandate() -> None:
    legacy = WorkerMandate(
        origin="explicit_user",
        allowed_packs=["doc_office", "web_research"],
        writable_paths=["/tmp/demo"],
        max_steps=16,
    )
    tm = TicketMandate.from_worker_mandate(legacy, worker_slug="doc_bot", goal="整理表格")
    assert tm.allowed_packs == ["doc_office", "web_research"]
    assert tm.allowed_paths == ["/tmp/demo"]
    assert tm.max_steps == 16

    back = tm.to_worker_mandate(extra_writable_paths=["/tmp/worktree"])
    assert "/tmp/demo" in back.writable_paths
    assert "/tmp/worktree" in back.writable_paths
