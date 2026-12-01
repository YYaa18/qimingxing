from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.config_models import WorkerProfilesConfig
from brain.memory.models import FeedbackRecord, MemorySkill, WorkHistoryRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.skills.macro_forensics import MacroForensics
from brain.skills.profile_store import WorkerProfileStore
from brain.skills.redaction_gate import (
    RedactionError,
    ensure_shareable,
    ensure_shareable_payload,
    redact_text,
    scan_text,
)


async def _backend(tmp_path: Path) -> SQLiteMemoryStore:
    backend = SQLiteMemoryStore(tmp_path / "forensics.db")
    await backend.initialize()
    return backend


def _trace(steps: list[dict]) -> str:
    return json.dumps(steps, ensure_ascii=False)


async def test_macro_forensics_aggregates_and_redacts_evidence(tmp_path: Path) -> None:
    backend = await _backend(tmp_path)
    try:
        steps = [
            {
                "step": 1,
                "tool_name": "shell_exec",
                "status": "error",
                "arguments": {"command": "cat /Users/alice/secret/report.txt"},
                "output_preview": "permission denied for /Users/alice/secret/report.txt",
            },
            {
                "step": 2,
                "tool_name": "shell_exec",
                "status": "error",
                "arguments": {"command": "ls /Users/alice/secret"},
                "output_preview": "not found",
            },
            {
                "step": 3,
                "tool_name": "shell_exec",
                "status": "blocked",
                "arguments": {"command": "rm -rf /Users/alice/secret"},
                "output_preview": "blocked by mandate",
            },
            {
                "step": 4,
                "tool_name": "doc_inspect",
                "status": "ok",
                "arguments": {"path": "/Users/alice/secret/invoice.pdf"},
            },
        ]
        await backend.add_work_history(
            WorkHistoryRecord(
                work_id="w1",
                session_id="s1",
                turn_id="t1",
                goal="核对发票",
                result_summary="失败",
                trace_json=_trace(steps),
                step_count=4,
            )
        )
        for index in range(3):
            await backend.add_feedback(
                FeedbackRecord(
                    feedback_id=0,
                    turn_id=f"t{index}",
                    rating="down",
                    session_id="s1",
                    prompt="把桌面上的发票全部改名",
                    answer="已完成 /Users/alice/secret/output.csv",
                )
            )
        await backend.upsert_skill(
            MemorySkill(
                skill_id="skill_fail",
                name="批量改名",
                trigger_intent="发票改名",
                steps_json=json.dumps(["直接覆盖"]),
                success_count=1,
                failure_count=4,
                pack_tags_json='["doc_office"]',
            )
        )
        await backend.upsert_skill(
            MemorySkill(
                skill_id="skill_dup",
                name="发票批量改名",
                trigger_intent="发票改名",
                steps_json=json.dumps(["先备份"]),
                success_count=3,
                failure_count=0,
                pack_tags_json='["doc_office"]',
            )
        )

        report = await MacroForensics(backend).scan(
            window_days=30, target_profile_id="evolved_office"
        )
        data = report.to_dict()
        assert data["sampled_work"] == 1
        assert data["sampled_feedback"] == 3
        tool = next(item for item in data["tool_stats"] if item["tool_name"] == "shell_exec")
        assert tool["calls"] == 3
        assert tool["failures"] == 3
        assert tool["error_types"]
        kinds = {proposal["kind"] for proposal in data["proposals"]}
        assert "profile_patch" in kinds
        assert "skill_retire" in kinds
        assert "skill_merge" in kinds
        assert any(
            proposal["target_profile_id"] == "evolved_office"
            for proposal in data["proposals"]
            if proposal["kind"] == "profile_patch"
        )
        serialized = json.dumps(data, ensure_ascii=False)
        assert "/Users/alice" not in serialized
        assert "***REDACTED***" in serialized

        package = _async_store(tmp_path)
        patch = next(
            proposal
            for proposal in report.proposals
            if proposal.kind == "profile_patch"
            and proposal.target_profile_id == "evolved_office"
        )
        saved = MacroForensics(backend).apply_profile_proposal(package, patch)
        assert saved.profile_id == "evolved_office"
        assert package.load("evolved_office").components["verifier"][
            "acceptance_criteria"
        ]
    finally:
        await backend.close()


def _async_store(tmp_path: Path) -> WorkerProfileStore:
    return WorkerProfileStore(
        WorkerProfilesConfig(root_dir=str(tmp_path / "profiles"))
    )


def test_redaction_gate_blocks_paths_credentials_and_private_hosts() -> None:
    text = (
        "报告在 /Users/alice/Desktop/secret.md，"
        "api_key=sk-abcdefghijklmnop，"
        "内网 http://192.168.1.20:8080/admin，"
        "机器 build.corp 上。"
    )
    findings = scan_text(text, deny_terms=["启明星内部项目"])
    kinds = {finding.kind for finding in findings}
    assert {"absolute_path", "credential_param", "private_ip", "internal_host"} <= kinds

    report = redact_text(text)
    assert "/Users/alice" not in report.clean_text
    assert "sk-abcdefghijklmnop" not in report.clean_text
    assert "192.168.1.20" not in report.clean_text

    with pytest.raises(RedactionError):
        ensure_shareable(text)
    with pytest.raises(RedactionError):
        ensure_shareable_payload({"note": "联系人 张三"}, deny_terms=["张三"])
    assert ensure_shareable("普通公开说明") == "普通公开说明"


def test_profile_export_and_import_redaction_gate(tmp_path: Path) -> None:
    store = _async_store(tmp_path)
    store.save_profile(
        "local_only",
        {
            "instructions": {
                "append_worker_prompt": "只处理 /Users/alice/Desktop/inbox 下的文件"
            }
        },
        name="本地专用",
    )
    with pytest.raises(RedactionError):
        store.export_profile("local_only")

    shared = {
        "profile_id": "shared_ok",
        "name": "公开配置",
        "components": {
            "instructions": {"append_worker_prompt": "只读核对，不修改源文件。"}
        },
    }
    with pytest.raises(Exception):
        store.import_profile(shared)
    store.config.allow_shared_import = True
    imported = store.import_profile(shared)
    assert imported.profile_id == "shared_ok"

    with pytest.raises(RedactionError):
        store.import_profile(
            {
                "profile_id": "bad_shared",
                "components": {
                    "instructions": {
                        "append_worker_prompt": "读取 /Users/alice/.ssh/id_rsa"
                    }
                },
            }
        )


async def test_macro_forensics_reads_legacy_args_field(tmp_path: Path) -> None:
    backend = await _backend(tmp_path)
    try:
        steps = [
            {
                "step": 1,
                "tool": "shell_exec",
                "status": "blocked",
                "args": {"command": "rm -rf /Users/alice/tmp"},
                "summary": "命中安全红线已拦截",
            },
            {
                "step": 2,
                "tool": "shell_exec",
                "status": "error",
                "args": {"command": "pytest", "output_dir": "/tmp/qmx_reports"},
                "summary": "工作目录无效",
            },
            {
                "step": 3,
                "tool": "shell_exec",
                "status": "error",
                "args": {"command": "pytest", "output_dir": "/tmp/qmx_reports"},
                "summary": "命令失败 (exit=1)",
            },
        ]
        await backend.add_work_history(
            WorkHistoryRecord(
                work_id="w_legacy_args",
                session_id="s1",
                turn_id="t_legacy",
                goal="运行测试",
                result_summary="失败",
                trace_json=_trace(steps),
                step_count=3,
            )
        )

        report = await MacroForensics(backend).scan(
            window_days=30, target_profile_id="evolved_shell"
        )
        data = report.to_dict()
        patch = next(
            proposal
            for proposal in data["proposals"]
            if proposal["kind"] == "profile_patch"
        )
        assert patch["evidence"]
        assert all(item["arguments"] != "{}" for item in patch["evidence"])
        assert "/Users/alice" not in json.dumps(patch["evidence"], ensure_ascii=False)
        assert any(
            entry["directory"] == "/tmp/qmx_reports" and entry["count"] == 2
            for entry in data["frequent_output_dirs"]
        )
    finally:
        await backend.close()
