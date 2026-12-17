from __future__ import annotations

from brain.prompts import (
    AUTONOMOUS_SYSTEM_PROMPT,
    BASE_SYSTEM_PROMPT,
    EXPLAIN_CONTRACT,
    INSERT_CONTRACT,
    REWRITE_CONTRACT,
    SUMMARIZE_CONTRACT,
    build_turn_system_prompt,
)


def test_default_mode_uses_base_prompt(monkeypatch) -> None:
    assert build_turn_system_prompt("default") == AUTONOMOUS_SYSTEM_PROMPT
    assert build_turn_system_prompt("") == AUTONOMOUS_SYSTEM_PROMPT
    monkeypatch.setenv("QMX_E_PROMPT_MODE", "legacy")
    assert build_turn_system_prompt("default") == BASE_SYSTEM_PROMPT
    assert build_turn_system_prompt("") == BASE_SYSTEM_PROMPT


def test_base_prompt_contains_execution_rhythm() -> None:
    assert "执行节奏准则" in BASE_SYSTEM_PROMPT
    assert "task_dispatch" in BASE_SYSTEM_PROMPT
    assert "同步直出" in BASE_SYSTEM_PROMPT


def test_rewrite_contract_is_clean_output_only() -> None:
    prompt = build_turn_system_prompt("rewrite", "原始选中文本")

    assert REWRITE_CONTRACT in prompt
    assert "只输出改写后的文本本体" in prompt
    assert "不要开场白" in prompt
    assert "原始选中文本" in prompt


def test_explain_and_summarize_are_not_rewrite() -> None:
    explain = build_turn_system_prompt("explain", "原文")
    summarize = build_turn_system_prompt("summarize", "原文")

    assert EXPLAIN_CONTRACT in explain
    assert SUMMARIZE_CONTRACT in summarize
    assert REWRITE_CONTRACT not in explain
    assert REWRITE_CONTRACT not in summarize


def test_insert_contract_is_clean_output_with_cursor_context() -> None:
    prompt = build_turn_system_prompt("insert", "光标前后的上下文")

    assert INSERT_CONTRACT in prompt
    assert "只输出要插入到目标应用光标处的文本本体" in prompt
    assert "【光标处上下文】" in prompt
    assert "【待处理选中文本】" not in prompt
    assert "不要复述或改写它" in prompt


def test_insert_without_context_still_uses_contract() -> None:
    prompt = build_turn_system_prompt("insert", "")

    assert INSERT_CONTRACT in prompt
    assert "【光标处上下文】" not in prompt


def test_source_text_is_capped() -> None:
    prompt = build_turn_system_prompt("rewrite", "x" * 20_000)
    source_section = prompt.split("【待处理选中文本】", 1)[1]

    assert len(source_section.strip()) <= 16_000
