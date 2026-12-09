from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.config import AppConfig, WebSearchToolConfig
from brain.context_compactor import _extractive_compaction, fold_referenced_tool_outputs
from brain.tools.executor import ToolExecutor
from brain.tools.observation_store import ObservationStore
from brain.tools.web_search import FetchPageResult, WebFetchTool
from brain.worker import WorkerMandate


def test_observation_store_structural_toc_and_inline_ref(tmp_path: Path) -> None:
    store = ObservationStore(root_dir=tmp_path / "obs")
    pricing_md = (
        "# Model Pricing\n"
        "URL: https://api.example.com/pricing\n\n"
        "## Overview\n"
        + ("Intro paragraph text. " * 60)
        + "\n\n## API Pricing Table\n"
        "| Model | Input | Output |\n"
        "| --- | --- | --- |\n"
        "| model-a | 2.0 | 8.0 |\n"
        + ("More notes. " * 150)
    )
    assert len(pricing_md) > 3000
    assert not store.should_externalize("web_fetch", pricing_md)
    assert store.should_archive_inline_reference("web_fetch", pricing_md)

    ref = store.store("web_fetch", pricing_md, summary="pricing")
    inline_text = store.format_inline_with_ref(ref, pricing_md)
    assert f"[引用归档: {ref.obs_id}" in inline_text
    assert "| model-a | 2.0 | 8.0 |" in inline_text

    stub = store.format_stub(ref, pricing_md)
    assert "结构索引" in stub
    assert "URL: https://api.example.com/pricing" in stub
    assert "[表格]: | Model | Input | Output |" in stub
    assert f'observation_read(obs_id="{ref.obs_id}"' in stub


def test_stage0_fold_referenced_tool_outputs_collapses_old_turns_losslessly(tmp_path: Path) -> None:
    store = ObservationStore(root_dir=tmp_path / "obs")
    long_doc = (
        "# Official Docs\n"
        "URL: https://docs.example.com/api\n\n"
        "## Pricing\n"
        "| Tier | Price |\n"
        "| --- | --- |\n"
        "| Pro | 10 |\n\n"
        + ("Detailed specification line.\n" * 160)
    )
    ref = store.store("web_fetch", long_doc, summary="docs")
    inline_body = store.format_inline_with_ref(ref, long_doc)

    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "audit pricing"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "web_fetch", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": inline_body},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "web_search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "recent turn 1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "function": {"name": "web_search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c3", "content": "recent turn 2"},
    ]
    folded, count = fold_referenced_tool_outputs(messages, store, keep_recent_turns=2)
    assert count == 1
    assert len(folded[3]["content"]) < len(inline_body) * 0.5
    assert ref.obs_id in folded[3]["content"]
    assert "结构索引" in folded[3]["content"]
    assert folded[5]["content"] == "recent turn 1"
    assert folded[7]["content"] == "recent turn 2"


def test_extractive_compaction_preserves_obs_id_and_urls() -> None:
    middle = [
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": "[大输出已无损归档 | obs_id: obs_004]\nURL: https://api-docs.deepseek.com/zh-cn/quick_start/pricing/\n",
        }
    ]
    summary = _extractive_compaction(middle)
    assert "## 引用索引（obs_id 与一手来源）" in summary
    assert "obs_004" in summary
    assert "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/" in summary


def test_executor_fold_old_tool_outputs_archives_to_obs_id_instead_of_recalling(tmp_path: Path) -> None:
    store = ObservationStore(root_dir=tmp_path / "obs")
    executor = ToolExecutor(llm_router=SimpleNamespace(), observation_store=store)
    big_content = "important pricing row " * 200
    messages = [
        {"role": "user", "content": "goal"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "shell_exec", "arguments": '{"command":"cat data.txt"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": big_content},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "shell_exec", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "latest"},
    ]
    folded = executor._fold_old_tool_outputs(messages, max_tokens=200, keep_last=1)
    folded_msg = folded[2]["content"]
    assert "obs_001" in folded_msg
    assert "observation_read" in folded_msg
    assert "按相同参数重调" not in folded_msg
    assert store.get_ref("obs_001").file_path.read_text(encoding="utf-8") == big_content


@pytest.mark.asyncio
async def test_web_fetch_avoids_6k_truncation_inside_worker_mode() -> None:
    big_page = ("## Section\n" + "pricing row data 12345\n" * 600)
    assert len(big_page) > 12000

    class _Provider:
        async def fetch(self, url: str) -> FetchPageResult:
            return FetchPageResult(url=url, title="Big Pricing", content=big_page)

    tool = WebFetchTool(WebSearchToolConfig(max_fetch_chars=6000), provider=_Provider())
    worker_ctx = SimpleNamespace(config=AppConfig(), worker_mandate=WorkerMandate())
    fg_ctx = SimpleNamespace(config=AppConfig(), worker_mandate=None)

    worker_res = await tool.execute({"url": "https://example.com/pricing"}, worker_ctx)
    fg_res = await tool.execute({"url": "https://example.com/pricing"}, fg_ctx)
    assert worker_res.ok and fg_res.ok
    assert len(worker_res.output) > 12000
    assert len(fg_res.output) <= 6200


def test_context_token_tracker_anchors_on_api_usage_and_calibrates() -> None:
    from brain.context_compactor import ContextTokenTracker
    from brain.llm.models import LLMUsage

    tracker = ContextTokenTracker()
    base_msgs = [
        {"role": "system", "content": "You are an assistant."},
        {"role": "user", "content": "Analyze the numbers."},
    ]
    # Before first API response -> heuristic
    est0 = tracker.estimate(base_msgs, tools_tokens=500)
    assert est0.source == "heuristic"
    assert est0.tokens > 500

    # API reports exact prompt_tokens (e.g., 1.5x heuristic due to JSON/template)
    reported = int(est0.tokens * 1.5)
    tracker.observe_turn_usage(
        base_msgs,
        tools_tokens=500,
        usage=LLMUsage(prompt_tokens=reported, prompt_cache_hit_tokens=300),
    )

    # Append new assistant + tool turn without modifying prefix -> api_usage_anchor
    next_msgs = [
        *base_msgs,
        {"role": "assistant", "content": "checking"},
        {"role": "tool", "tool_call_id": "c1", "content": "result " * 100},
    ]
    est1 = tracker.estimate(next_msgs, tools_tokens=500)
    assert est1.source == "api_usage_anchor"
    assert est1.anchored_prompt_tokens == reported
    assert est1.delta_tokens > 0
    assert est1.tokens == reported + est1.delta_tokens
    assert est1.last_cache_hit_tokens == 300
    assert 1.4 <= est1.calibration_scale <= 1.6

    # Mutating an earlier message automatically falls back to calibrated_heuristic
    mutated = [dict(m) for m in next_msgs]
    mutated[0]["content"] = "mutated system prompt"
    est2 = tracker.estimate(mutated, tools_tokens=500)
    assert est2.source == "calibrated_heuristic"
    assert est2.calibration_scale == est1.calibration_scale

    # Explicit invalidation keeps calibration_scale
    tracker.invalidate_anchor()
    est3 = tracker.estimate(next_msgs, tools_tokens=500)
    assert est3.source == "calibrated_heuristic"
    assert est3.calibration_scale == est1.calibration_scale


def test_resolve_worker_context_budget_three_layer_formula() -> None:
    from brain.config import ContextBudgetConfig, ProfileConfig
    from brain.context_budget import resolve_worker_context_budget

    cfg = AppConfig(context_budget=ContextBudgetConfig(fallback_context_window=80_000))

    # step-router-v1 (slow router model) with DB context_window=0 resolves 256K from catalog
    # and applies latency-safe 64K quality_cap to prevent TTFT timeout failovers.
    step_profile = ProfileConfig(
        name="routed_chat",
        label="Step",
        provider="openai_compatible",
        provider_id="stepfun",
        model="step-router-v1",
        context_window=0,
    )
    step_budget = resolve_worker_context_budget(profile=step_profile, config=cfg)
    assert step_budget.window == 256_000
    assert step_budget.effective_limit == 64_000
    assert step_budget.soft_fold_tokens == int(64_000 * 0.72)
    assert step_budget.hard_compact_tokens == int(64_000 * 0.88)
    assert step_budget.source == "catalog"

    # Fast 1M Gemini 4 model keeps the full 160K anti-context-rot cap
    gem_profile = ProfileConfig(
        name="gem",
        label="Gem",
        provider="gemini",
        provider_id="gemini",
        model="gemini-4-flash",
        context_window=1_048_576,
    )
    gem_budget = resolve_worker_context_budget(profile=gem_profile, config=cfg)
    assert gem_budget.effective_limit == 160_000
    assert gem_budget.soft_fold_tokens < gem_budget.hard_compact_tokens < gem_budget.emergency_tokens

    # Unknown model falls back to config.context_budget.fallback_context_window (80K)
    unknown = ProfileConfig(
        name="u",
        label="U",
        provider="openai_compatible",
        provider_id="custom",
        model="my-custom-llm",
        context_window=0,
    )
    u_budget = resolve_worker_context_budget(profile=unknown, config=cfg)
    assert u_budget.window == 80_000
    assert 50_000 <= u_budget.effective_limit <= 70_000


@pytest.mark.asyncio
async def test_executor_triggers_stage0_and_stage1_from_api_usage_anchor(tmp_path: Path) -> None:
    from brain.llm_router import LLMCompletionResult, LLMUsage, ToolCallRequest
    from brain.tools.base import Tool, ToolExecutionContext, ToolResult
    from brain.tools.registry import ToolRegistry

    class _LargeFetchTool(Tool):
        name = "web_fetch"
        description = "fetch"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"id": {"type": "string"}}}
        concurrency_safe = True

        async def execute(self, arguments: dict, ctx: ToolExecutionContext) -> ToolResult:
            tag = arguments.get("id", "0")
            body = (
                f"# Doc {tag}\nURL: https://example.com/{tag}\n\n## Table\n"
                "| K | V |\n| --- | --- |\n| a | 1 |\n\n" + (f"detail line {tag} " * 260)
            )
            return ToolResult(ok=True, output=body, summary=f"doc {tag}")

    class _AnchoredRouter:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_messages: list[list[dict]] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            self.seen_messages.append([dict(m) for m in messages])
            if self.calls <= 3:
                return LLMCompletionResult(
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c{self.calls}",
                            name="web_fetch",
                            arguments_json=f'{{"id":"{self.calls}"}}',
                        )
                    ],
                    # Turn 3 reports high exact API prompt_tokens (8200 > soft_limit 8000, < hard 10000)
                    usage=LLMUsage(
                        prompt_tokens=2000 if self.calls < 3 else 8200,
                        prompt_cache_hit_tokens=1500,
                        completion_tokens=80,
                    ),
                )
            if self.calls == 4:
                # Report 10500 > hard_limit 10000 to trigger Stage-1 compaction before turn 5
                return LLMCompletionResult(
                    tool_calls=[
                        ToolCallRequest(
                            id="c4",
                            name="web_fetch",
                            arguments_json='{"id":"4"}',
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10500, completion_tokens=80),
                )
            return LLMCompletionResult(content="done", usage=LLMUsage(prompt_tokens=3000, completion_tokens=20))

    store = ObservationStore(root_dir=tmp_path / "obs")
    router = _AnchoredRouter()
    executor = ToolExecutor(router, observation_store=store)
    ctx = ToolExecutionContext(
        turn_id="t-anchor",
        session_id="s-anchor",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "collect docs"},
        ],
        registry=ToolRegistry([_LargeFetchTool()]),
        ctx=ctx,
        max_steps=6,
        max_context_tokens=10_000,
        soft_compact_tokens=8_000,
    )
    assert res.final_text == "done"
    # Before turn 4 (after turn 3 reported 8200 > soft 8000): Stage-0 folded c1 to obs_id stub
    turn4_tools = [m["content"] for m in router.seen_messages[3] if m.get("role") == "tool"]
    assert any("结构索引" in c and "observation_read" in c for c in turn4_tools)
    # Before turn 5 (after turn 4 reported 10500 > hard 10000): Stage-1 compacted into checkpoint
    turn5_contents = [str(m.get("content", "")) for m in router.seen_messages[4]]
    assert any("[上下文压缩检查点" in c for c in turn5_contents)
