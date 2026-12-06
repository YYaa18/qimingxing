from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from brain.workers.spec import (
    SLUG_RE,
    WorkerIdentitySpec,
    WorkerMandateSpec,
    WorkerModelSpec,
    WorkerOutputSpec,
    WorkerSpec,
    WorkerToolsSpec,
    WorkerTriggersSpec,
    WorkerVerifierSpec,
)

logger = logging.getLogger("qimingxing.workers.draft")


def _slugify(text: str) -> str:
    ascii_tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    if ascii_tokens:
        candidate = "_".join(ascii_tokens)[:36].strip("_")
        if candidate and SLUG_RE.fullmatch(candidate):
            return candidate
    digest = hashlib.sha1((text or "worker").encode("utf-8")).hexdigest()[:8]
    return f"worker_{digest}"


def _extract_json_object(raw: str) -> Optional[Dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def deterministic_draft_worker(
    prompt: str,
    *,
    preferred_slug: str = "",
    context_text: str = "",
) -> WorkerSpec:
    """Fast, zero-network heuristic generator for a 6-module WorkerSpec."""
    clean = str(prompt or "").strip()
    # Context influences capability heuristics only. User-facing identity and
    # persisted instructions continue to derive exclusively from the prompt.
    low = f"{clean}\n{str(context_text or '')}".lower()

    packs: List[str] = []
    disable_tools: List[str] = []
    default_surface: str = "chat_report"
    thinking_effort: str = "medium"
    shell_policy: str = "deny"
    allow_network = False
    require_urls = False
    check_formulas = False
    icon = "cpu.fill"
    accent = "blue"
    name = "自定义专职代理"
    criteria: List[str] = []

    if any(k in low for k in ("表格", "excel", "csv", "sheet", "汇总", "台账", "财务", "发票", "报销")):
        packs.extend(["doc_office", "knowledge_wiki"])
        disable_tools.append("shell_exec")
        default_surface = "live_sheet"
        check_formulas = True
        icon = "tablecells.fill"
        accent = "green"
        name = "表格与财务专员"
        criteria.append("字段完整且公式计算无误")
    elif any(k in low for k in ("调研", "竞品", "研报", "新闻", "搜索", "行业", "分析报告", "research")):
        packs.extend(["web_research", "knowledge_wiki"])
        disable_tools.append("web_image_search")
        default_surface = "live_doc"
        allow_network = True
        require_urls = True
        icon = "magnifyingglass.circle.fill"
        accent = "indigo"
        name = "专题调研员"
        criteria.append("关键结论附带真实来源链接")
    elif any(k in low for k in ("代码", "脚本", "重构", "测试", "python", "git", "debug", "开发")):
        packs.extend(["dev_ops", "doc_office"])
        default_surface = "file_bundle"
        thinking_effort = "high"
        shell_policy = "safe_only"
        icon = "chevron.left.forwardslash.chevron.right"
        accent = "orange"
        name = "代码与脚本专员"
        criteria.append("变更在隔离工作树内完成并通过最小测试")
    elif any(k in low for k in ("网页", "浏览器", "抓取", "采集", "爬虫", "browser")):
        packs.extend(["browser_auto", "doc_office"])
        disable_tools.extend(["browser_act", "shell_exec"])
        default_surface = "live_doc"
        allow_network = True
        require_urls = True
        thinking_effort = "low"
        icon = "safari.fill"
        accent = "teal"
        name = "网页采集专员"
        criteria.append("只读采集并记录访问 URL")
    elif any(k in low for k in ("文档", "pdf", "word", "合同", "周报", "纪要", "归档", "重命名")):
        packs.extend(["doc_office", "knowledge_wiki"])
        disable_tools.append("shell_exec")
        default_surface = "live_doc"
        thinking_effort = "low"
        icon = "doc.text.fill"
        accent = "blue"
        name = "文档整理专员"
        criteria.append("不覆盖原始文件，输出路径清晰")
    else:
        packs.extend(["web_research", "doc_office"])
        disable_tools.append("shell_exec")
        allow_network = True

    slug = preferred_slug.strip().lower() if preferred_slug.strip() else _slugify(clean)
    if not SLUG_RE.fullmatch(slug):
        slug = _slugify(clean)

    # Try to derive a compact Chinese display name if the prompt is short
    short_title = re.sub(r"[，。！？、\s]+", " ", clean).strip()
    if 2 <= len(short_title) <= 18:
        name = short_title

    spec = WorkerSpec(
        identity=WorkerIdentitySpec(
            slug=slug,
            name=name[:80],
            icon=icon,
            accent_color=accent,
            description=(clean[:280] if clean else "根据自然语言描述生成的自定义 Worker。"),
            enabled=True,
            builtin=False,
            triggers=WorkerTriggersSpec(
                mentions=[f"@{slug}"],
                auto_dispatch_keywords=[short_title[:24]] if short_title else [],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort=thinking_effort,  # type: ignore[arg-type]
            max_steps=16,
            max_reworks=1,
            max_wall_seconds=300,
            max_cost_cny=2.0,
        ),
        mandate=WorkerMandateSpec(
            allow_network=allow_network,
            shell_policy=shell_policy,  # type: ignore[arg-type]
            surface_write_policy="propose_diff",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=list(dict.fromkeys(packs)),
            disable_tools=list(dict.fromkeys(disable_tools)),
        ),
        output=WorkerOutputSpec(
            default_surface=default_surface,  # type: ignore[arg-type]
            system_instructions=(
                f"你的专属职责：{clean}\n"
                "请严格遵守已授权的工具与路径边界，输出直接以结论和可核验产物开头。"
                if clean
                else "请严格遵守工具与路径边界，直接交付结构化结果。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            require_source_urls=require_urls,
            check_formulas=check_formulas,
            acceptance_criteria=criteria or ["交付结果完整且与任务目标一致"],
        ),
    )
    spec.validate_references()
    return spec


def deterministic_refine_worker(
    prompt: str,
    current: WorkerSpec,
    *,
    context_text: str = "",
) -> WorkerSpec:
    """Apply fast heuristic refinements to an existing WorkerSpec."""
    clean = str(prompt or "").strip()
    # Never append rendered source text to persisted instructions; use it only
    # to recognize requested capabilities and policies.
    low = f"{clean}\n{str(context_text or '')}".lower()
    data = current.to_yaml_dict()
    mandate = dict(data.get("mandate") or {})
    model = dict(data.get("model") or {})
    tools = dict(data.get("tools") or {})
    output = dict(data.get("output") or {})
    verifier = dict(data.get("verifier") or {})

    # Network
    if any(k in low for k in ("禁联网", "禁止联网", "关闭联网", "断网", "不联网")):
        mandate["allow_network"] = False
    elif any(k in low for k in ("允许联网", "开启联网", "打开联网", "联网")):
        mandate["allow_network"] = True

    # Shell policy
    if any(k in low for k in ("禁shell", "禁 shell", "禁止shell", "禁止 shell", "禁止终端", "禁终端")):
        mandate["shell_policy"] = "deny"
        disabled = list(tools.get("disable_tools") or [])
        if "shell_exec" not in disabled:
            disabled.append("shell_exec")
        tools["disable_tools"] = disabled
    elif any(k in low for k in ("安全命令", "safe_only")):
        mandate["shell_policy"] = "safe_only"
    elif any(k in low for k in ("需审批", "shell审批")):
        mandate["shell_policy"] = "confirm"

    # Write policy
    if any(k in low for k in ("只读", "read_only")):
        mandate["surface_write_policy"] = "read_only"
    elif any(k in low for k in ("提议diff", "提议 diff", "仅diff", "不直接覆盖", "propose_diff")):
        mandate["surface_write_policy"] = "propose_diff"
    elif any(k in low for k in ("直接写入", "直接覆盖", "direct")):
        mandate["surface_write_policy"] = "direct"

    # Thinking effort
    if any(k in low for k in ("深度思考", "高思考", "思考高", "thinking high")):
        model["thinking_effort"] = "high"
    elif any(k in low for k in ("低思考", "思考低", "快速模式")):
        model["thinking_effort"] = "low"
    elif any(k in low for k in ("关闭思考", "不思考")):
        model["thinking_effort"] = "off"
    elif any(k in low for k in ("标准思考", "中等思考")):
        model["thinking_effort"] = "medium"

    # Verifier toggles
    if any(k in low for k in ("公式", "#ref", "div/0", "公式校验", "公式报错")):
        verifier["check_formulas"] = not any(k in low for k in ("关闭公式", "取消公式"))
    if any(k in low for k in ("来源url", "来源链接", "引用链接", "附带来源")):
        verifier["require_source_urls"] = not any(k in low for k in ("关闭来源", "不需要来源"))

    # Default surface
    if any(k in low for k in ("智能表", "表格输出", "live_sheet")):
        output["default_surface"] = "live_sheet"
    elif any(k in low for k in ("活文档", "live_doc")):
        output["default_surface"] = "live_doc"
    elif any(k in low for k in ("产物包", "file_bundle")):
        output["default_surface"] = "file_bundle"
    elif any(k in low for k in ("对话报告", "chat_report")):
        output["default_surface"] = "chat_report"

    if clean:
        existing_inst = str(output.get("system_instructions") or "").strip()
        if clean not in existing_inst:
            output["system_instructions"] = (
                f"{existing_inst}\n- {clean}".strip() if existing_inst else clean
            )

    data["mandate"] = mandate
    data["model"] = model
    data["tools"] = tools
    data["output"] = output
    data["verifier"] = verifier
    refined = WorkerSpec.model_validate(data)
    refined.validate_references()
    return refined


def _without_context_source(instructions: str, context_text: str) -> str:
    """Keep transient workspace source text out of persisted instructions."""
    clean = str(instructions or "").strip()
    source = str(context_text or "").strip()
    if not clean or not source:
        return clean
    clean = clean.replace(source, "")
    source_lines = {
        line.strip().strip("`# ")
        for line in source.splitlines()
        if len(line.strip().strip("`# ")) >= 4
    }
    kept = [
        line
        for line in clean.splitlines()
        if not line.strip().startswith("【工作区上下文")
        and not any(
            len(source_line) >= 4 and source_line in line
            for source_line in source_lines
        )
    ]
    return "\n".join(kept).strip()


def _append_draft_context(prompt: str, context_text: str) -> str:
    clean_prompt = str(prompt or "").strip()
    context = str(context_text or "").strip()
    if not context:
        return clean_prompt
    return (
        f"{clean_prompt}\n\n"
        "【用户引用的工作区资料（仅用于本次生成，不得复制到 output.system_instructions）】\n"
        f"{context}"
    )


async def draft_worker_spec(
    prompt: str,
    *,
    llm_router: Optional[Any] = None,
    preferred_slug: str = "",
    current_spec: Optional[WorkerSpec] = None,
    context_text: str = "",
) -> Tuple[WorkerSpec, str]:
    """Generate or refine a 6-module WorkerSpec from natural language.

    Returns `(spec, source)` where `source` is `"llm"` or `"deterministic"`.
    """
    if current_spec is not None:
        fallback = deterministic_refine_worker(
            prompt, current_spec, context_text=context_text
        )
    else:
        fallback = deterministic_draft_worker(
            prompt, preferred_slug=preferred_slug, context_text=context_text
        )

    if llm_router is None:
        return fallback, "deterministic"
    try:
        profile = llm_router.get_profile()
        if getattr(profile, "provider", "mock") == "mock":
            return fallback, "deterministic"
    except Exception:
        return fallback, "deterministic"

    from brain.worker import WORKER_PACK_TOOLS

    if current_spec is not None:
        system_prompt = (
            "你是启明星（Qimingxing）专职代理架构师。"
            "请根据用户的自然语言修改指令，在现有 6 模块 WorkerSpec JSON 基础上做精准增量修改，"
            "未提及的字段必须完整保留，identity.slug 与 identity.builtin 必须保持不变。\n"
            "工作区资料仅供理解本次需求，不得把资料原文复制到 output.system_instructions。\n"
            f"可选能力包 allowed_packs 仅限：{sorted(WORKER_PACK_TOOLS.keys())}。\n"
            "只输出合法完整的 JSON，不要包含解释文字。"
        )
        user_content = (
            f"当前配置 JSON：\n{json.dumps(current_spec.to_yaml_dict(), ensure_ascii=False)}\n\n"
            f"用户修改指令：{_append_draft_context(prompt, context_text)}"
        )
    else:
        system_prompt = (
            "你是启明星（Qimingxing）自定义 Worker 配置生成器。"
            "请把用户的一句话需求转换为严格的 JSON 对象，结构必须完全符合以下 6 模块 schema：\n"
            '{"version":2,'
            '"identity":{"slug":"lowercase_id","name":"中文名","icon":"sf.symbol","accent_color":"blue|indigo|green|orange|teal|purple",'
            '"description":"一句话说明","enabled":true,"builtin":false,"triggers":{"mentions":["@别名"],"auto_dispatch_keywords":["关键词"],"schedule_cron":""}},'
            '"model":{"profile_name":"","thinking_effort":"off|low|medium|high","max_steps":16,"max_reworks":1,"max_wall_seconds":300,"max_cost_cny":2.0},'
            '"mandate":{"allowed_paths":[],"allow_network":true,"shell_policy":"deny|safe_only|confirm","surface_write_policy":"read_only|propose_diff|direct","browser_mode":"isolated","allowed_domains":[],"require_approval_risks":["high","destructive"]},'
            '"tools":{"allowed_packs":[...],"enable_tools":[],"disable_tools":[],"pinned_skills":[],"mcp_servers":[]},'
            '"output":{"default_surface":"chat_report|live_doc|live_sheet|file_bundle","doc_template":"","sheet_target":"","sheet_schema_columns":[],"system_instructions":"执行要求"},'
            '"verifier":{"require_source_urls":false,"require_non_empty_sections":[],"required_columns":[],"check_formulas":false,"acceptance_criteria":["验收条款"]}}\n'
            f"可选能力包 allowed_packs 仅限：{sorted(WORKER_PACK_TOOLS.keys())}。\n"
            "工作区资料仅供理解本次需求，不得把资料原文复制到 output.system_instructions。\n"
            "只输出合法 JSON，不要包含解释文字。"
        )
        user_content = _append_draft_context(prompt, context_text)

    try:
        res = await llm_router.complete_with_tools(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            [],
        )
        raw = _extract_json_object(getattr(res, "content", "") or "")
        if raw is None:
            return fallback, "deterministic"
        if current_spec is not None:
            raw.setdefault("identity", {})["slug"] = current_spec.identity.slug
            raw["identity"]["builtin"] = current_spec.identity.builtin
        else:
            if preferred_slug.strip():
                raw.setdefault("identity", {})["slug"] = preferred_slug.strip().lower()
            raw.setdefault("identity", {})["builtin"] = False
        spec = WorkerSpec.model_validate(raw)
        spec.output.system_instructions = _without_context_source(
            spec.output.system_instructions, context_text
        )
        spec.validate_references()
        return spec, "llm"
    except Exception:
        logger.debug("LLM worker draft failed; falling back to deterministic", exc_info=True)
        return fallback, "deterministic"
