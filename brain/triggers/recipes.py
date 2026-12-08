from __future__ import annotations

import copy
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from brain.connectors.manifest import TrustTier
from brain.memory.trigger_store import (
    TriggerActionKind,
    TriggerRuleRecord,
)
from brain.triggers.guard import is_blocked_credential_path


@dataclass(frozen=True)
class TriggerRecipe:
    """Out-of-the-box automation recipe template (ADR-0005 M2-C)."""

    recipe_id: str
    title: str
    description: str
    category: str
    connector_id: str
    event_type: str
    action_kind: TriggerActionKind
    default_trust_tier: TrustTier
    default_source_config: Dict[str, Any] = field(default_factory=dict)
    default_filter_config: Dict[str, Any] = field(default_factory=dict)
    default_action_config: Dict[str, Any] = field(default_factory=dict)
    required_params: Tuple[str, ...] = ()
    optional_params: Tuple[str, ...] = ()
    cooldown_sec: int = 30
    max_runs_per_hour: int = 20
    approval_ttl_sec: int = 86_400

    def to_catalog_dict(
        self,
        *,
        existing_rule: Optional[TriggerRuleRecord] = None,
    ) -> Dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "title": self.title,
            "description": self.description,
            "category": self.category,
            "connector_id": self.connector_id,
            "event_type": self.event_type,
            "action_kind": self.action_kind,
            "trust_tier": self.default_trust_tier,
            "required_params": list(self.required_params),
            "optional_params": list(self.optional_params),
            "default_source_config": copy.deepcopy(self.default_source_config),
            "default_filter_config": copy.deepcopy(self.default_filter_config),
            "default_action_config": copy.deepcopy(self.default_action_config),
            "cooldown_sec": self.cooldown_sec,
            "max_runs_per_hour": self.max_runs_per_hour,
            "approval_ttl_sec": self.approval_ttl_sec,
            "installed": existing_rule is not None,
            "enabled": existing_rule is not None and existing_rule.status == "active",
            "existing_trigger_id": existing_rule.trigger_id if existing_rule is not None else None,
            "existing_status": existing_rule.status if existing_rule is not None else None,
        }


@dataclass(frozen=True)
class EnableRecipeResult:
    recipe: TriggerRecipe
    trigger: TriggerRuleRecord
    created: bool
    webhook_secret: Optional[str] = None


def recipe_trigger_id(recipe_id: str) -> str:
    cleaned = str(recipe_id or "").strip().lower()
    return f"rcp_{cleaned}"


def build_builtin_recipes() -> Tuple[TriggerRecipe, ...]:
    """Return the 5 out-of-the-box ADR-0005 M2-C automation recipes."""
    return (
        TriggerRecipe(
            recipe_id="inbox_doc_digest",
            title="桌面收件箱文档自动归档与摘要",
            description="监听 ~/Desktop/给启明星 目录中新增的 PDF/Word/Markdown 文档，自动提炼要点并生成待审阅知识库摘要提案。",
            category="local",
            connector_id="local_fs",
            event_type="file.created",
            action_kind="worker_task",
            default_trust_tier="local_event",
            default_source_config={"paths": ["~/Desktop/给启明星"]},
            default_filter_config={"path_globs": ["*.pdf", "*.docx", "*.md", "*.txt"]},
            default_action_config={
                "title": "收件箱新文档摘要",
                "worker_slug": "general",
                "packs": ["knowledge_wiki"],
                "goal_template": (
                    "读取新落入收件箱的文档，提炼核心结论、关键数据与待办事项，"
                    "在知识库中生成待人工审阅的摘要提案，不直接修改原文件。"
                ),
            },
            required_params=(),
            optional_params=("paths", "path_globs", "worker_slug"),
            cooldown_sec=30,
            max_runs_per_hour=20,
        ),
        TriggerRecipe(
            recipe_id="meeting_prep_brief",
            title="会前 15 分钟日程提醒",
            description="在 macOS 日历会议开始前 15 分钟发送主动提醒，帮助你提前切入会议议程与上下文。",
            category="calendar",
            connector_id="macos_native",
            event_type="calendar.upcoming",
            action_kind="proactive_notice",
            default_trust_tier="local_event",
            default_source_config={"lead_minutes": 15},
            default_filter_config={},
            default_action_config={"title": "会前提醒"},
            required_params=(),
            optional_params=("lead_minutes",),
            cooldown_sec=300,
            max_runs_per_hour=12,
        ),
        TriggerRecipe(
            recipe_id="vip_email_reply_draft",
            title="VIP 邮件自动起草回复",
            description="仅针对白名单发件人的新邮件，结合本地知识库生成待人工审阅的回复草稿（强制 T3 隔离，严禁直接外发）。",
            category="communication",
            connector_id="email_gmail",
            event_type="email.received",
            action_kind="worker_task",
            default_trust_tier="untrusted_external",
            default_source_config={},
            default_filter_config={"allow_senders": []},
            default_action_config={
                "title": "VIP 邮件回复草稿",
                "worker_slug": "general",
                "packs": ["knowledge_wiki"],
                "goal_template": (
                    "阅读来自白名单发件人的邮件，检索相关知识库背景并起草待人工审阅的回复草稿；"
                    "严禁在未经人工批准前直接发送邮件。"
                ),
            },
            required_params=("allow_senders",),
            optional_params=("contains_any", "worker_slug"),
            cooldown_sec=60,
            max_runs_per_hour=15,
        ),
        TriggerRecipe(
            recipe_id="github_pr_review_draft",
            title="GitHub PR 评审请求自动出稿",
            description="收到 PR Review 请求后，在 T2 受限沙箱中整理 PR 标题、变更范围与初步评审清单草稿，不直接对外发表评论。",
            category="engineering",
            connector_id="github",
            event_type="github.pr_review_requested",
            action_kind="worker_task",
            default_trust_tier="verified_webhook",
            default_source_config={
                "extract_fields": [
                    "pull_request.title",
                    "pull_request.html_url",
                    "repository.full_name",
                    "sender.login",
                ]
            },
            default_filter_config={},
            default_action_config={
                "title": "GitHub PR 评审草稿",
                "worker_slug": "general",
                "packs": ["knowledge_wiki"],
                "goal_template": (
                    "根据已验签的 GitHub PR 评审请求事件，梳理核心变更与风险检查点，"
                    "输出结构化评审意见草稿供人工审阅，不直接发表外部评论。"
                ),
            },
            required_params=(),
            optional_params=("repo", "worker_slug"),
            cooldown_sec=60,
            max_runs_per_hour=15,
        ),
        TriggerRecipe(
            recipe_id="webhook_incident_alert",
            title="外部告警 Webhook 实时分诊通知",
            description="接收经 HMAC-SHA256 验签的监控或运维告警 Webhook，按关键词确定性过滤后即时推送主动提醒。",
            category="ops",
            connector_id="webhook",
            event_type="webhook.received",
            action_kind="proactive_notice",
            default_trust_tier="verified_webhook",
            default_source_config={
                "extract_fields": ["service", "severity", "summary", "timestamp"]
            },
            default_filter_config={
                "contains_any": ["critical", "error", "p0", "p1", "告警"]
            },
            default_action_config={"title": "Webhook 告警分诊"},
            required_params=(),
            optional_params=("contains_any",),
            cooldown_sec=30,
            max_runs_per_hour=30,
        ),
    )


BUILTIN_RECIPE_MAP: Dict[str, TriggerRecipe] = {
    r.recipe_id: r for r in build_builtin_recipes()
}


def get_builtin_recipe(recipe_id: str) -> Optional[TriggerRecipe]:
    return BUILTIN_RECIPE_MAP.get(str(recipe_id or "").strip().lower())


def _normalize_string_list(raw: Any, *, field_name: str) -> List[str]:
    if not isinstance(raw, list):
        raise ValueError(f"参数 {field_name} 必须是字符串列表。")
    cleaned = [str(item).strip() for item in raw if str(item).strip()]
    if not cleaned:
        raise ValueError(f"参数 {field_name} 不能为空。")
    return cleaned


def build_rule_from_recipe(
    recipe: TriggerRecipe,
    *,
    params: Optional[Dict[str, Any]] = None,
    connector_registry: Optional[Any] = None,
) -> TriggerRuleRecord:
    """Materialize a TriggerRuleRecord from a recipe + validated user params."""
    supplied = params if isinstance(params, dict) else {}
    allowed_keys = set(recipe.required_params) | set(recipe.optional_params)
    unknown = sorted(set(supplied.keys()) - allowed_keys)
    if unknown:
        raise ValueError(f"模板 '{recipe.recipe_id}' 不支持参数: {', '.join(unknown)}")

    source_cfg = copy.deepcopy(recipe.default_source_config)
    filter_cfg = copy.deepcopy(recipe.default_filter_config)
    action_cfg = copy.deepcopy(recipe.default_action_config)

    if "allow_senders" in supplied:
        # Strictly write allow_senders into filter_config so TriggerGuard enforces it.
        filter_cfg["allow_senders"] = _normalize_string_list(
            supplied["allow_senders"], field_name="allow_senders"
        )

    if "paths" in supplied:
        paths = _normalize_string_list(supplied["paths"], field_name="paths")
        for p in paths:
            if is_blocked_credential_path(p):
                raise ValueError(f"受安全策略禁止监听凭据或敏感路径: {p}")
        source_cfg["paths"] = paths

    if "path_globs" in supplied:
        filter_cfg["path_globs"] = _normalize_string_list(
            supplied["path_globs"], field_name="path_globs"
        )

    if "contains_any" in supplied:
        filter_cfg["contains_any"] = _normalize_string_list(
            supplied["contains_any"], field_name="contains_any"
        )

    if "lead_minutes" in supplied:
        try:
            lead = int(supplied["lead_minutes"])
        except (TypeError, ValueError) as exc:
            raise ValueError("参数 lead_minutes 必须是整数。") from exc
        if lead < 1 or lead > 120:
            raise ValueError("参数 lead_minutes 必须在 1 到 120 分钟之间。")
        source_cfg["lead_minutes"] = lead

    if "repo" in supplied:
        repo = str(supplied["repo"] or "").strip()
        if not repo or "/" not in repo:
            raise ValueError("参数 repo 格式应为 owner/name。")
        eq = filter_cfg.get("equals")
        if not isinstance(eq, dict):
            eq = {}
        eq["repository.full_name"] = repo
        filter_cfg["equals"] = eq

    if "worker_slug" in supplied:
        slug = str(supplied["worker_slug"] or "").strip()
        if not slug:
            raise ValueError("参数 worker_slug 不能为空。")
        action_cfg["worker_slug"] = slug

    # Enforce required params (fail-closed)
    for req in recipe.required_params:
        if req == "allow_senders":
            senders = filter_cfg.get("allow_senders")
            if not isinstance(senders, list) or not any(str(s).strip() for s in senders):
                raise ValueError(
                    "安全限制（fail-closed）：启用邮件 Worker 模板必须提供非空的 allow_senders 发件人白名单。"
                )
        elif req not in supplied:
            raise ValueError(f"启用模板 '{recipe.recipe_id}' 必须提供参数 '{req}'。")

    # Pin trust_tier from ConnectorRegistry (never allow caller escalation)
    trust_tier: TrustTier = recipe.default_trust_tier
    if connector_registry is not None:
        ev_spec = connector_registry.get_event_source(
            recipe.connector_id, recipe.event_type
        )
        if ev_spec is None:
            raise ValueError(
                f"连接器 '{recipe.connector_id}' 不支持事件 '{recipe.event_type}'。"
            )
        trust_tier = ev_spec.default_trust_tier

    return TriggerRuleRecord(
        trigger_id=recipe_trigger_id(recipe.recipe_id),
        connector_id=recipe.connector_id,
        event_type=recipe.event_type,
        name=recipe.title,
        action_kind=recipe.action_kind,
        source_config=source_cfg,
        filter_config=filter_cfg,
        action_config=action_cfg,
        trust_tier=trust_tier,
        cooldown_sec=recipe.cooldown_sec,
        max_runs_per_hour=recipe.max_runs_per_hour,
        approval_ttl_sec=recipe.approval_ttl_sec,
        status="active",
    )


async def list_recipes_with_status(backend: Any) -> List[Dict[str, Any]]:
    """Return all 5 builtin recipes annotated with current installation/active state."""
    existing_rules = await backend.list_trigger_rules()
    by_id = {r.trigger_id: r for r in existing_rules}
    result: List[Dict[str, Any]] = []
    for recipe in build_builtin_recipes():
        existing = by_id.get(recipe_trigger_id(recipe.recipe_id))
        result.append(recipe.to_catalog_dict(existing_rule=existing))
    return result


async def enable_recipe(
    recipe_id: str,
    *,
    backend: Any,
    params: Optional[Dict[str, Any]] = None,
    connector_registry: Optional[Any] = None,
    webhook_secret_store: Optional[Any] = None,
    trigger_engine: Optional[Any] = None,
) -> EnableRecipeResult:
    """Idempotently enable a builtin recipe; resumes if paused, never duplicates."""
    recipe = get_builtin_recipe(recipe_id)
    if recipe is None:
        raise KeyError(f"未找到自动化模板: {recipe_id}")

    tid = recipe_trigger_id(recipe.recipe_id)
    existing = await backend.get_trigger_rule(tid)
    if existing is not None:
        if existing.status != "active":
            resumed = await backend.update_trigger_rule_status(
                tid, status="active", consecutive_rejections=0
            )
            if resumed is not None:
                existing = resumed
            if trigger_engine is not None:
                await trigger_engine.reload_adapters()
        return EnableRecipeResult(
            recipe=recipe,
            trigger=existing,
            created=False,
            webhook_secret=None,
        )

    if recipe.connector_id == "webhook" and webhook_secret_store is None:
        raise ValueError(
            "Webhook 模板必须通过具备 Keychain Secret Store 的 API 启用，"
            "不能创建无 HMAC 密钥的规则。"
        )

    rule = build_rule_from_recipe(
        recipe,
        params=params,
        connector_registry=connector_registry,
    )
    saved = await backend.upsert_trigger_rule(rule)

    created_secret: Optional[str] = None
    if recipe.connector_id == "webhook":
        if webhook_secret_store is None:
            raise ValueError(
                "Webhook 模板必须通过具备 Keychain Secret Store 的 API 启用，"
                "不能创建无 HMAC 密钥的规则。"
            )
        created_secret = secrets.token_hex(32)
        try:
            webhook_secret_store.set_secret(saved.trigger_id, created_secret)
        except Exception:
            # Avoid leaving an enabled rule that can never verify inbound hooks.
            await backend.delete_trigger_rule(saved.trigger_id)
            raise

    if trigger_engine is not None:
        await trigger_engine.reload_adapters()

    return EnableRecipeResult(
        recipe=recipe,
        trigger=saved,
        created=True,
        webhook_secret=created_secret,
    )
