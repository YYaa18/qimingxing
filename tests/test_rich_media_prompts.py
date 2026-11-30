from __future__ import annotations

from brain.prompts import (
    BASE_SYSTEM_PROMPT,
    EXPLAIN_CONTRACT,
    INSERT_CONTRACT,
    REWRITE_CONTRACT,
    SUMMARIZE_CONTRACT,
    build_turn_system_prompt,
)
from brain.rich.tables import extract_table_media


def test_base_prompt_includes_table_restraint_and_rich_visuals():
    assert "克制使用表格" in BASE_SYSTEM_PROMPT
    assert "禁止" in BASE_SYSTEM_PROMPT
    assert "至少 2 个比较维度" in BASE_SYSTEM_PROMPT
    assert "web_image_search" in BASE_SYSTEM_PROMPT
    assert "generate_image" in BASE_SYSTEM_PROMPT
    assert "```chart" in BASE_SYSTEM_PROMPT
    assert "```mermaid" in BASE_SYSTEM_PROMPT
    assert 'type="metrics"' in BASE_SYSTEM_PROMPT
    assert 'type="timeline"' in BASE_SYSTEM_PROMPT
    assert 'type="comparison"' in BASE_SYSTEM_PROMPT


def test_selection_turn_contracts_stay_pure_text():
    for mode, contract in (
        ("rewrite", REWRITE_CONTRACT),
        ("explain", EXPLAIN_CONTRACT),
        ("summarize", SUMMARIZE_CONTRACT),
        ("insert", INSERT_CONTRACT),
    ):
        assert "```chart" not in contract
        assert "```mermaid" not in contract
        prompt = build_turn_system_prompt(mode)
        assert prompt.endswith(contract)


def test_single_column_pipe_block_not_extracted_as_table():
    md = "\n".join([
        "普通说明：",
        "| 单独一列 |",
        "| --- |",
        "| 内容 A |",
        "| 内容 B |",
    ])
    assert extract_table_media(md, turn_id="t1") == []


def test_two_column_table_still_extracted():
    md = "\n".join([
        "**端口对照**",
        "| 服务 | 端口 |",
        "| --- | --- |",
        "| Brain | 18790 |",
        "| CDP | 9222 |",
    ])
    tables = extract_table_media(md, turn_id="t2")
    assert len(tables) == 1
    assert tables[0]["file_ext"] == "md-table"
    assert tables[0]["preview_columns"] == ["服务", "端口"]
