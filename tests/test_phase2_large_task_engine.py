from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProviderConfig, SlotRouteConfig
from brain.llm.models import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.memory import create_memory_backend
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.wiki.store import WikiStore
from brain.worker import (
    ROUTER_BUCKET_LIVE_DOC,
    ROUTER_TOOL_NAMES,
    WORKER_PACK_TOOLS,
    WorkerMandate,
    validate_tool_allowed,
)
from brain.worker_stages.execute import assemble_worker_registry


def _base_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.wiki.root_dir = str(tmp_path / "wiki")
    cfg.wiki.enabled = True
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.watchdog_enabled = False
    return cfg


# ---------------------------------------------------------------------------
# 1. Observation Externalization Middleware + observation_read
# ---------------------------------------------------------------------------


def test_observation_store_externalizes_losslessly_and_supports_search_and_slice(tmp_path: Path) -> None:
    from brain.tools.observation_store import ObservationStore, ReadObservationTool

    store = ObservationStore(root_dir=tmp_path / "obs", threshold_chars=300)
    lines = [f"LINE-{i:03d}: ordinary log entry payload" for i in range(1, 81)]
    lines[41] = "LINE-042: CRITICAL_NEEDLE invoice_id=INV-99881 amount=12345.67"
    full_text = "\n".join(lines)

    ref = store.store("doc_inspect", full_text, summary="读取 80 行")
    assert ref.obs_id.startswith("obs_")
    assert ref.total_lines == 80
    assert ref.total_chars == len(full_text)
    assert ref.file_path.is_file()
    assert ref.file_path.read_text(encoding="utf-8") == full_text

    stub = store.format_stub(ref, full_text)
    assert len(stub) < len(full_text) * 0.5
    assert ref.obs_id in stub
    assert "observation_read" in stub
    # Needle in middle is NOT blindly stuffed into the stub, yet fully recoverable via observation_read
    assert "INV-99881" not in stub

    # Search mode retrieves the exact middle needle with surrounding context
    search_hits = store.read(ref.obs_id, query="INV-99881", max_lines=20)
    assert "LINE-042" in search_hits
    assert "INV-99881" in search_hits

    # Line slice mode retrieves exact range
    sliced = store.read(ref.obs_id, start_line=41, max_lines=3)
    assert "42 | LINE-042" in sliced

    # Path traversal / unknown obs_id rejected safely
    with pytest.raises(KeyError):
        store.read("../etc/passwd")

    tool = ReadObservationTool(store)
    assert tool.name == "observation_read"
    assert tool.concurrency_safe is True


@pytest.mark.asyncio
async def test_executor_externalizes_large_output_and_model_reads_middle_via_observation_read(
    tmp_path: Path,
) -> None:
    from brain.tools.observation_store import ObservationStore, ReadObservationTool

    cfg = _base_cfg(tmp_path)
    obs_store = ObservationStore(root_dir=tmp_path / "obs_exec", threshold_chars=400)

    class _HugeDocTool(Tool):
        name = "doc_inspect"
        description = "huge doc"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {"type": "object", "properties": {"path": {"type": "string"}}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            rows = [f"row {i}: filler text for testing externalization" for i in range(1, 121)]
            rows[65] = "row 66: SECRET_TOTAL_AMOUNT=88420.50"
            return ToolResult(ok=True, output="\n".join(rows), summary="读取 120 行")

    class _TwoStepReaderLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0
            self.tool_msgs_seen: List[str] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            for m in messages:
                if m.get("role") == "tool":
                    self.tool_msgs_seen.append(str(m.get("content") or ""))
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="c1", name="doc_inspect", arguments_json='{"path":"big.txt"}')],
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
                )
            if self.calls == 2:
                # Step 1 output must be compact externalized stub referencing obs_001
                last_tool = str(messages[-1].get("content") or "")
                assert "obs_001" in last_tool
                assert len(last_tool) < 1800
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="c2",
                            name="observation_read",
                            arguments_json='{"obs_id":"obs_001","query":"SECRET_TOTAL_AMOUNT"}',
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=120, completion_tokens=20),
                )
            # Step 2 observation_read returned the exact middle row without re-externalizing
            last_tool = str(messages[-1].get("content") or "")
            assert "88420.50" in last_tool
            return LLMCompletionResult(
                content="金额为 88420.50。",
                usage=LLMUsage(prompt_tokens=140, completion_tokens=20),
            )

    llm = _TwoStepReaderLLM(cfg)
    reg = ToolRegistry([_HugeDocTool(), ReadObservationTool(obs_store)])
    ctx = ToolExecutionContext(turn_id="t_obs", session_id="s", config=cfg, llm_router=llm)
    res = await ToolExecutor(llm, observation_store=obs_store).run(
        messages=[{"role": "user", "content": "查总金额"}],
        registry=reg,
        ctx=ctx,
        max_steps=5,
    )
    assert "88420.50" in res.final_text
    assert llm.calls == 3


# ---------------------------------------------------------------------------
# 2. batch_map Parallel Fan-Out / Map-Reduce Engine
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch_map_parallel_fanout_isolates_failures_and_enforces_readonly_mandate(
    tmp_path: Path,
) -> None:
    from brain.tools.batch_map_tool import BatchMapTool

    cfg = _base_cfg(tmp_path)
    cfg.has_explicit_routing = True
    cfg.providers = {
        "stepfun": ProviderConfig(
            name="stepfun",
            label="StepFun",
            protocol="openai_compatible",
            base_url="https://api.stepfun.com/v1",
            api_key="sk-step-test",
        )
    }
    cfg.model_routing.chat = SlotRouteConfig(provider="stepfun", model="step-router-v1")
    cfg.model_routing.fast_utility = SlotRouteConfig(provider="stepfun", model="step-3.7-flash")
    cfg.model_routing.worker = SlotRouteConfig(provider="", model="")

    active_now = 0
    peak_concurrency = 0
    seen_profiles: List[str] = []

    class _ItemReadTool(Tool):
        name = "doc_inspect"
        description = "read one item"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {"type": "object", "properties": {"item": {"type": "string"}}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            nonlocal active_now, peak_concurrency
            active_now += 1
            peak_concurrency = max(peak_concurrency, active_now)
            try:
                await asyncio.sleep(0.06)
                item = str(arguments.get("item") or "")
                return ToolResult(ok=True, output=f"DATA({item})", summary="ok")
            finally:
                active_now -= 1

    class _WriteTool(Tool):
        name = "doc_generate"
        description = "mutating write"
        default_risk = "confirm"
        concurrency_safe = False
        parameters_schema = {"type": "object", "properties": {}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="written", summary="ok")

    class _MapSubLLM(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            seen_profiles.append(str(kwargs.get("profile_name") or ""))
            # Mutating tool MUST be physically absent from sub-worker tools!
            tool_names = {t["function"]["name"] for t in tools}
            assert "doc_generate" not in tool_names
            assert "batch_map" not in tool_names
            user_msg = str(messages[-1].get("content") or "")
            if "BAD_ITEM" in user_msg:
                raise RuntimeError("simulated single-item failure")
            has_tool_reply = any(m.get("role") == "tool" for m in messages)
            if not has_tool_reply:
                # Extract item token from user prompt
                token = next((w for w in user_msg.split() if w.startswith("FILE_")), "FILE_0")
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c_{token}",
                            name="doc_inspect",
                            arguments_json=json.dumps({"item": token}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=50, completion_tokens=15, estimated_cost_cny=0.001),
                )
            tool_out = next(str(m.get("content")) for m in reversed(messages) if m.get("role") == "tool")
            return LLMCompletionResult(
                content=f"SUMMARY:{tool_out}",
                usage=LLMUsage(prompt_tokens=60, completion_tokens=15, estimated_cost_cny=0.001),
            )

    llm = _MapSubLLM(cfg)
    parent_reg = ToolRegistry([_ItemReadTool(), _WriteTool()])
    assembled = assemble_worker_registry(
        sub_registry=parent_reg,
        full_registry=parent_reg,
        mandate=WorkerMandate(allowed_packs=["doc_office"]),
        config=cfg,
        profile_name="@slot:worker",
        plan_enabled=False,
    )
    batch_tool = assembled.get("batch_map")
    assert isinstance(batch_tool, BatchMapTool)

    usages: List[LLMUsage] = []
    status_updates: List[str] = []

    async def _on_status(status: str, tool: str, label: str, step: Any, limit: Any) -> None:
        status_updates.append(label)

    ctx = ToolExecutionContext(
        turn_id="bg_map_1",
        session_id="s1",
        config=cfg,
        llm_router=llm,
        usage_collector=usages,
        worker_mandate=WorkerMandate(max_cost_cny=1.0),
        on_status=_on_status,
    )
    items = ["FILE_1", "FILE_2", "BAD_ITEM", "FILE_3", "FILE_4", "FILE_5"]
    res = await batch_tool.execute(
        {
            "instruction": "读取该条目并提取摘要",
            "items": items,
            "max_concurrency": 4,
            "max_steps_per_item": 3,
        },
        ctx,
    )
    assert res.ok
    assert peak_concurrency >= 2, f"Expected parallel fan-out, peak_concurrency={peak_concurrency}"
    assert res.metadata["succeeded"] == 5
    assert res.metadata["failed"] == 1
    assert "SUMMARY:DATA(FILE_1)" in res.output
    assert "SUMMARY:DATA(FILE_5)" in res.output
    assert "BAD_ITEM" in res.output
    # Sub-worker usages folded back into parent usage_collector!
    assert len(usages) >= 10
    # Automatically picked fast_utility slot!
    assert all(p == "@slot:fast_utility" for p in seen_profiles)
    # Emitted progress updates
    assert any("并行扇出" in s for s in status_updates)

    # Depth guard & Router guard
    router_ctx = ToolExecutionContext(turn_id="t_router", session_id="s1", config=cfg, llm_router=llm)
    blocked_router = await batch_tool.execute({"instruction": "x", "items": ["a"]}, router_ctx)
    assert not blocked_router.ok

    nested_ctx = ToolExecutionContext(
        turn_id="t_nested",
        session_id="s1",
        config=cfg,
        llm_router=llm,
        worker_mandate=WorkerMandate(),
        subagent_depth=1,
    )
    blocked_nested = await batch_tool.execute({"instruction": "x", "items": ["a"]}, nested_ctx)
    assert not blocked_nested.ok


# ---------------------------------------------------------------------------
# 3. Progressive Smart Document Updates (wiki_update_doc)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_progressive_wiki_update_doc_sections_private_guard_and_mandate(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    full_reg = build_default_tool_registry(cfg)

    # Surface registration invariants
    assert full_reg.get("wiki_update_doc") is not None
    assert "wiki_update_doc" in ROUTER_TOOL_NAMES
    assert "wiki_update_doc" in ROUTER_BUCKET_LIVE_DOC
    assert "wiki_update_doc" in WORKER_PACK_TOOLS["knowledge_wiki"]
    assert "wiki_update_doc" in WORKER_PACK_TOOLS["doc_office"]
    assert "wiki_update_doc" in WORKER_PACK_TOOLS["dev_ops"]

    ctx = ToolExecutionContext(
        turn_id="bg_prog_doc",
        session_id="s1",
        config=cfg,
        memory_backend=backend,
    )

    # 1. Create skeleton Smart Document with fenced code block containing `#` comments
    create_tool = full_reg.get("wiki_create_doc")
    update_tool = full_reg.get("wiki_update_doc")
    assert create_tool is not None and update_tool is not None

    skeleton = (
        "# 长任务复盘报告\n\n"
        "> 状态：进行中…\n\n"
        "## 一、数据概览\n\n"
        "```python\n"
        "# 这是代码注释，不能误判为标题\n"
        "x = 1\n"
        "```\n\n"
        "待填充\n\n"
        "## 二、失败分类\n\n"
        "待填充\n"
    )
    created = await create_tool.execute({"title": "长任务复盘报告", "markdown": skeleton}, ctx)
    assert created.ok
    doc_path = str(created.metadata["path"])

    # 2. Progressively upsert section "## 一、数据概览" (must not corrupt "## 二、失败分类"!)
    up1 = await update_tool.execute(
        {
            "path": doc_path,
            "mode": "upsert_section",
            "heading": "## 一、数据概览",
            "markdown": "共分析 12 条任务，成功 9 条，失败 3 条。",
        },
        ctx,
    )
    assert up1.ok, up1.output
    assert up1.metadata["action"] == "updated"

    # 3. Upsert a brand-new section "## 三、优化建议" (appends cleanly!)
    up2 = await update_tool.execute(
        {
            "path": doc_path,
            "mode": "upsert_section",
            "heading": "## 三、优化建议",
            "markdown": "- 开启并行扇出\n- 开启大输出外部化",
        },
        ctx,
    )
    assert up2.ok, up2.output
    assert up2.metadata["action"] == "inserted"

    # 4. Append mode
    up3 = await update_tool.execute(
        {
            "path": doc_path,
            "mode": "append",
            "markdown": "\n---\n*全部章节已更新完成*",
        },
        ctx,
    )
    assert up3.ok, up3.output

    store = WikiStore(cfg.wiki, backend)
    final_page = await store.read_page(doc_path)
    body = final_page["markdown"]
    assert "共分析 12 条任务" in body
    assert "## 二、失败分类" in body
    assert "## 三、优化建议" in body
    assert "全部章节已更新完成" in body
    # Old placeholder in section 1 was replaced!
    assert "这是代码注释" not in body

    # 5. Private user doc protection
    await store.write_page(
        "docs/my-private-diary.md",
        "# 私密日记\n\n原始内容",
        frontmatter={"origin": "user", "private": True},
    )
    priv_res = await update_tool.execute(
        {
            "path": "docs/my-private-diary.md",
            "mode": "replace",
            "markdown": "试图覆盖",
        },
        ctx,
    )
    assert not priv_res.ok
    assert "private" in priv_res.output.lower()

    # 6. Non-docs/ path rejected
    bad_path_res = await update_tool.execute(
        {
            "path": "topics/other.md",
            "mode": "append",
            "markdown": "x",
        },
        ctx,
    )
    assert not bad_path_res.ok

    # 7. Mandate read_only & propose_diff block wiki_update_doc
    assert validate_tool_allowed(
        tool_name="wiki_update_doc",
        arguments={"path": doc_path, "mode": "append", "markdown": "x"},
        mandate=WorkerMandate(surface_write_policy="read_only"),
        tool=update_tool,
    ) is not None
    assert validate_tool_allowed(
        tool_name="wiki_update_doc",
        arguments={"path": doc_path, "mode": "append", "markdown": "x"},
        mandate=WorkerMandate(surface_write_policy="propose_diff"),
        tool=update_tool,
    ) is not None
    await backend.close()


@pytest.mark.asyncio
async def test_phase2_integrated_worker_skeleton_batch_map_obs_read_and_progressive_update(
    tmp_path: Path,
) -> None:
    """End-to-end Worker test exercising all 3 Phase 2 pillars together."""
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    # Seed 4 Wiki docs that batch_map will inspect in parallel
    store = WikiStore(cfg.wiki, backend)
    for i in range(1, 5):
        await store.create_page(
            title=f"批次文档-{i}",
            kind="doc",
            markdown=f"# 批次文档-{i}\n\n指标值：METRIC_{i}={i * 100}\n" + ("背景说明数据 " * 30),
        )

    full_reg = build_default_tool_registry(cfg)

    class _Phase2OrchestratorLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.parent_step = 0
            self.created_doc_path = ""
            self.saw_obs_stub = False

        async def complete_with_tools(self, messages, tools, **kwargs):
            tool_names = {t["function"]["name"] for t in tools}
            # Sub-workers inside batch_map do NOT have batch_map or wiki_create_doc!
            if "batch_map" not in tool_names and "wiki_create_doc" not in tool_names:
                user_text = str(messages[-1].get("content") or "")
                idx_token = next((w for w in user_text.split() if w.startswith("ITEM_")), "ITEM_1")
                # Produce ~900 chars per item so 4 items combined (~3600+ chars) trigger Observation Externalization!
                return LLMCompletionResult(
                    content=(
                        f"已提取 {idx_token}: NEEDLE_{idx_token}=OK_999\n"
                        + ("详细分析条目内容摘要 " * 70)
                    ),
                    usage=LLMUsage(prompt_tokens=40, completion_tokens=30),
                )

            self.parent_step += 1
            if self.parent_step == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="s1",
                            name="wiki_create_doc",
                            arguments_json=json.dumps(
                                {
                                    "title": "二期联动验收总报",
                                    "markdown": "# 二期联动验收总报\n\n## 一、并行汇总\n\n待填充\n\n## 二、结论\n\n待填充\n",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=30),
                )

            if self.parent_step == 2:
                # Capture created doc path from step 1 tool reply
                last_tool = str(messages[-1].get("content") or "")
                for tok in last_tool.split("："):
                    if tok.startswith("docs/"):
                        self.created_doc_path = tok.split("（", 1)[0].strip()
                        break
                assert self.created_doc_path.startswith("docs/")
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="s2",
                            name="batch_map",
                            arguments_json=json.dumps(
                                {
                                    "instruction": "提取每个条目的指标值",
                                    "items": ["ITEM_1", "ITEM_2", "ITEM_3", "ITEM_4"],
                                    "max_concurrency": 4,
                                    "max_steps_per_item": 2,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=120, completion_tokens=30),
                )

            if self.parent_step == 3:
                # batch_map output > 2800 chars -> must be externalized into obs_001!
                last_tool = str(messages[-1].get("content") or "")
                assert "obs_001" in last_tool
                self.saw_obs_stub = True
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="s3",
                            name="observation_read",
                            arguments_json='{"obs_id":"obs_001","query":"NEEDLE_ITEM_3"}',
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=140, completion_tokens=20),
                )

            if self.parent_step == 4:
                last_tool = str(messages[-1].get("content") or "")
                assert "NEEDLE_ITEM_3=OK_999" in last_tool
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="s4",
                            name="wiki_update_doc",
                            arguments_json=json.dumps(
                                {
                                    "path": self.created_doc_path,
                                    "mode": "upsert_section",
                                    "heading": "## 一、并行汇总",
                                    "markdown": "4 项并行提取全部完成，关键校验值 NEEDLE_ITEM_3=OK_999。",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=160, completion_tokens=30),
                )

            return LLMCompletionResult(
                content=f"已通过并行扇出与渐进写入完成《二期联动验收总报》（{self.created_doc_path}）。",
                usage=LLMUsage(prompt_tokens=180, completion_tokens=30),
            )

    llm = _Phase2OrchestratorLLM(cfg)
    runner = BackgroundTaskRunner(
        backend, llm, cfg, full_reg, artifact_dir=tmp_path / "artifacts"
    )
    try:
        rec = await runner.submit(
            title="二期全链路验收",
            goal_prompt="先建智能文档骨架，再并行扇出提取 4 项指标并回填章节。",
            source_session_id="s_p2",
            packs=["knowledge_wiki", "doc_office"],
        )
        for _ in range(100):
            cur = await runner.get_task(rec.task_id)
            if cur and cur.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await runner.get_task(rec.task_id)
        assert final is not None
        assert final.status == "completed", f"Failed: {final.error_message}"
        assert llm.saw_obs_stub is True
        # Verify Smart Document was progressively updated!
        page = await store.read_page(llm.created_doc_path)
        assert "NEEDLE_ITEM_3=OK_999" in page["markdown"]
        assert "## 二、结论" in page["markdown"]
        # Verify lossless observation file exists under task artifact dir
        obs_files = list((tmp_path / "artifacts" / rec.task_id / "observations").glob("obs_001_*.txt"))
        assert len(obs_files) == 1
        assert "NEEDLE_ITEM_3=OK_999" in obs_files[0].read_text(encoding="utf-8")
        # Verify Smart Document was collected as a real task deliverable (for Semantic Critic & UI)
        assert any("二期联动验收总报" in p for p in (final.result_files or []))
    finally:
        await runner.shutdown()
        await backend.close()
