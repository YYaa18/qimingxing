"""The semantic Critic must see a text-only deliverable in full.

The PCIe 5.0 research worker delivered a ~2.8k-char chat answer with no files;
the critic only received the first 2500 chars, which cut the final source URL
("…/rog-crosshair/rog-cros") in half and hid the closing "price not verified"
note — so it rejected a complete delivery for truncated links.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, LLMRouter
from brain.worker_verifier import verify_semantic

_OK = LLMCompletionResult(content='{"passed":true,"issues":[],"rework_hint":""}')


@pytest.mark.asyncio
async def test_critic_sees_full_chat_delivery_beyond_2500_chars() -> None:
    model = LLMRouter(AppConfig())
    model.complete_with_tools = AsyncMock(return_value=_OK)
    summary = (
        "## 结论\n"
        + "说明" * 1400
        + "\n来源：https://rog.asus.com/motherboards/rog-crosshair/rog-crosshair-x870e-hero/spec/\n"
        + "价格与库存仍未核实。"
    )
    assert len(summary) > 2500

    verdict = await verify_semantic(
        goal_prompt="调研支持 PCIe 5.0 的主板",
        acceptance_criteria=["附完整来源链接"],
        summary=summary,
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
    )
    assert verdict.passed
    prompt = str(model.complete_with_tools.await_args)
    assert "价格与库存仍未核实" in prompt
    assert "rog-crosshair-x870e-hero/spec/" in prompt


@pytest.mark.asyncio
async def test_oversized_chat_delivery_is_trimmed_to_leave_room_for_goal() -> None:
    model = LLMRouter(AppConfig())
    model.complete_with_tools = AsyncMock(return_value=_OK)
    summary = "长文" * 60_000  # 120k chars — far past the critic budget

    verdict = await verify_semantic(
        goal_prompt="调研支持 PCIe 5.0 的主板",
        acceptance_criteria=["附完整来源链接"],
        summary=summary,
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
    )
    assert verdict.passed
    prompt = str(model.complete_with_tools.await_args)
    assert len(prompt) < 60_000  # trimmed, did not blow up the critic context


@pytest.mark.asyncio
async def test_decision_prescreen_also_gets_the_full_chat_delivery() -> None:
    class _Prescreen:
        available = True
        profile = None

        def __init__(self) -> None:
            self.state = None

        async def decide(self, *, state, questions, timeout_sec):
            self.state = state
            return {}, None, "fast_utility"

    model = LLMRouter(AppConfig())
    model.complete_with_tools = AsyncMock(return_value=_OK)
    summary = "结论" + "说明" * 1500 + "\n价格与库存仍未核实。"
    prescreen = _Prescreen()

    await verify_semantic(
        goal_prompt="调研支持 PCIe 5.0 的主板",
        acceptance_criteria=["附完整来源链接"],
        summary=summary,
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=prescreen,
    )
    assert prescreen.state is not None
    assert "价格与库存仍未核实" in prescreen.state["summary"]


def test_evidence_builder_without_max_chars_returns_full_evidence() -> None:
    from brain.tools.base import ToolTraceStep
    from brain.worker_stages.progress import WorkerProgressTracker

    steps = [
        ToolTraceStep(
            step=i,
            tool_name="web_fetch",
            arguments={},
            risk_level="safe",
            status="ok",
            summary="ok",
            output_preview=("长内容" * 60) + str(i),
            sources=[{"url": f"https://example.com/spec/{i}/" + "x" * 60}],
        )
        for i in range(1, 13)
    ]
    tracker = WorkerProgressTracker(original_goal="调研")
    full = tracker.build_verification_evidence(
        [], trace_steps=steps, max_items=18, max_chars=None
    )
    capped = tracker.build_verification_evidence(
        [], trace_steps=steps, max_items=18, max_chars=1450
    )
    full_text = "\n".join(f"- {ln}" for ln in full)
    capped_text = "\n".join(f"- {ln}" for ln in capped)
    assert len(full_text) > 1450
    assert len(full_text) > len(capped_text)
    assert len(full) > len(capped)
