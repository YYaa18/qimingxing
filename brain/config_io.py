from __future__ import annotations

from brain.config_defaults import (
    DEFAULT_BLOCKED_APPS,
    DEFAULT_BLOCKED_SHELL_PATTERNS,
    DEFAULT_BLOCKED_TITLE_KEYWORDS,
    DEFAULT_SAFE_SHELL_COMMANDS,
)
from brain.config_models import (
    DEFAULT_PROVIDER_SPECS,
    _infer_provider_id_from_url,
    ProviderConfig,
    SlotRouteConfig,
    ModelRoutingConfig,
    ProfileConfig,
    ServerConfig,
    OCRConfig,
    PrivacyConfig,
    MemoryExtractionConfig,
    EmbeddingConfig,
    MemoryConfig,
    ContextBudgetConfig,
    WebSearchToolConfig,
    ImageSearchToolConfig,
    ImageGenToolConfig,
    PythonSandboxConfig,
    ExternalSkillsConfig,
    PluginStoreConfig,
    WorkerProfilesConfig,
    DataRSIConfig,
    DecisionConfig,
    WikiConfig,
    ShellToolConfig,
    SkillsConfig,
    CompatSkillsConfig,
    TelemetryConfig,
    UsageAlertConfig,
    ToolsConfig,
    SchedulerConfig,
    MCPServerConfig,
    AudioASRConfig,
    AudioTTSConfig,
    AudioPTTConfig,
    AudioConfig,
    BatchContextConfig,
    GodotConfig,
    UIConfig,
    BackgroundTaskConfig,
    ExperimentalFeaturesConfig,
    BrowserAutomationConfig,
    ShortcutsConfig,
    DeepSeekConfig,
    GeminiConfig,
    StepFunConfig,
    AppConfig,
    is_local_provider,
)

import os
import re
from brain.platform.paths import get_default_wiki_dir
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

import yaml

from protocol.models import PrivacyMode, ProfileInfo

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_REPO_ROOT = Path(__file__).resolve().parent.parent

def _expand_env_vars(value: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return _ENV_VAR_RE.sub(_replace, value)


def resolve_config_path(explicit_path: Optional[Path] = None) -> Path:
    if explicit_path is not None:
        return explicit_path
    env_path = os.environ.get("QIMINGXING_CONFIG")
    if env_path:
        return Path(env_path)
    local_cfg = _REPO_ROOT / "config.yaml"
    if local_cfg.exists():
        return local_cfg
    return _REPO_ROOT / "config.example.yaml"


def load_config(path: Optional[Path] = None) -> AppConfig:
    cfg_path = resolve_config_path(path)
    if not cfg_path.exists():
        return AppConfig(
            profiles={
                "mock_local": ProfileConfig(
                    name="mock_local",
                    label="本地模拟模型 (无需 Key)",
                    provider="mock",
                    model="qimingxing-mock-v1",
                )
            }
        )

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    srv_raw = raw.get("server") or {}
    server = ServerConfig(
        host=str(srv_raw.get("host", "127.0.0.1")),
        port=int(srv_raw.get("port", 18790)),
    )

    profiles: Dict[str, ProfileConfig] = {}
    for name, item in (raw.get("profiles") or {}).items():
        raw_key = str(item.get("api_key", "") or "")
        expanded_key = _expand_env_vars(raw_key)
        raw_in = item.get("input_cny_per_1m")
        raw_hit = item.get("cache_hit_cny_per_1m")
        raw_out = item.get("output_cny_per_1m")
        b_url = str(item.get("base_url", "") or "").rstrip("/")
        proto = str(item.get("provider", "openai_compatible"))
        profiles[name] = ProfileConfig(
            name=name,
            label=str(item.get("label", name)),
            provider=proto,
            model=str(item.get("model", "")),
            base_url=b_url,
            api_key=expanded_key,
            temperature=float(item.get("temperature", 0.7)),
            timeout_seconds=float(item.get("timeout_seconds", 30.0)),
            supports_vision=bool(item.get("supports_vision", False)),
            context_window=int(item.get("context_window", 0) or 0),
            max_output_tokens=int(item.get("max_output_tokens", 0) or 0),
            request_max_tokens=int(item.get("request_max_tokens", 0) or 0),
            capability_source=str(item.get("capability_source", "default") or "default"),
            input_cny_per_1m=float(raw_in) if raw_in is not None else None,
            cache_hit_cny_per_1m=float(raw_hit) if raw_hit is not None else None,
            output_cny_per_1m=float(raw_out) if raw_out is not None else None,
            provider_id=str(item.get("provider_id") or _infer_provider_id_from_url(b_url, proto)),
        )

    default_profile = str(raw.get("default_profile", ""))
    if default_profile not in profiles and profiles:
        default_profile = next(iter(profiles))

    providers: Dict[str, ProviderConfig] = {}
    for spec in DEFAULT_PROVIDER_SPECS:
        pname = str(spec["name"])
        providers[pname] = ProviderConfig(
            name=pname,
            label=str(spec["label"]),
            protocol=str(spec["protocol"]),
            base_url=str(spec["base_url"]),
            api_key=str(spec.get("api_key", "")),
            auth_required=bool(spec.get("auth_required", True)),
            models=list(spec.get("models", [])),
        )
    raw_providers = raw.get("providers") or {}
    if isinstance(raw_providers, dict):
        for pid, p_item in raw_providers.items():
            if not isinstance(p_item, dict):
                continue
            pid_str = str(pid).strip()
            if not pid_str:
                continue
            proto = str(p_item.get("protocol", "openai_compatible") or "openai_compatible").strip()
            b_url = str(p_item.get("base_url", "") or "").strip().rstrip("/")
            p_key = _expand_env_vars(str(p_item.get("api_key", "") or ""))
            local = is_local_provider(pid_str, b_url, proto)
            raw_models = p_item.get("models")
            base_models = list(providers[pid_str].models) if pid_str in providers else []
            models_list = (
                [str(m).strip() for m in raw_models if str(m).strip()]
                if isinstance(raw_models, list) and raw_models
                else base_models
            )
            providers[pid_str] = ProviderConfig(
                name=pid_str,
                label=str(p_item.get("label") or (providers[pid_str].label if pid_str in providers else pid_str)),
                protocol=proto,
                base_url=b_url or (providers[pid_str].base_url if pid_str in providers else ""),
                api_key=p_key or ("ollama" if local and not p_key else ""),
                auth_required=bool(p_item.get("auth_required", not local)),
                models=models_list,
            )

    raw_routing = raw.get("model_routing") or {}
    has_explicit_routing = isinstance(raw_routing, dict) and bool(raw_routing)

    ocr_raw = raw.get("ocr") or {}
    ocr_key = _expand_env_vars(str(ocr_raw.get("api_key", "") or ""))
    if not ocr_key:
        for prof in profiles.values():
            if "deepseek" in prof.base_url and prof.api_key:
                ocr_key = prof.api_key
                break
    if not providers["deepseek"].api_key:
        providers["deepseek"].api_key = ocr_key or os.environ.get("DEEPSEEK_API_KEY", "")
    elif not ocr_key:
        ocr_key = providers["deepseek"].api_key

    ocr = OCRConfig(
        provider=str(ocr_raw.get("provider", "deepseek_ocr")),
        base_url=str(ocr_raw.get("base_url", "https://api.deepseek.com/v1") or "").rstrip("/"),
        api_key=ocr_key,
        mode=str(ocr_raw.get("mode", "text_recognition")),
        timeout_seconds=float(ocr_raw.get("timeout_seconds", 20.0)),
    )

    priv_raw = raw.get("privacy") or {}
    raw_mode = str(priv_raw.get("default_mode", "meta_only")).lower()
    default_mode: PrivacyMode = (
        raw_mode if raw_mode in ("off", "meta_only", "full_on_demand") else "meta_only"
    )  # type: ignore[assignment]
    privacy = PrivacyConfig(
        default_mode=default_mode,
        blocked_apps=list(priv_raw.get("blocked_apps", DEFAULT_BLOCKED_APPS)),
        blocked_title_keywords=list(
            priv_raw.get("blocked_title_keywords", DEFAULT_BLOCKED_TITLE_KEYWORDS)
        ),
    )

    mem_raw = raw.get("memory") or {}
    ext_raw = mem_raw.get("extraction") or {}
    emb_raw = mem_raw.get("embedding") or {}
    emb_key = _expand_env_vars(str(emb_raw.get("api_key", "") or ""))
    if not emb_key and emb_raw.get("api_key_env"):
        emb_key = os.environ.get(str(emb_raw["api_key_env"]), "")

    ext_profile = str(ext_raw.get("profile", "fast_deepseek"))
    if ext_profile not in profiles and default_profile:
        ext_profile = default_profile

    memory = MemoryConfig(
        backend=str(mem_raw.get("backend", "sqlite")),
        sqlite_path=str(mem_raw.get("sqlite_path", "data/qimingxing_memory.db")),
        hot_message_limit=int(mem_raw.get("hot_message_limit", 10000)),
        archive_batch_size=int(mem_raw.get("archive_batch_size", 2000)),
        recall_min_score=max(0.0, float(mem_raw.get("recall_min_score", 0.0))),
        extraction=MemoryExtractionConfig(
            enabled=bool(ext_raw.get("enabled", True)),
            profile=ext_profile,
            batch_turns=int(ext_raw.get("batch_turns", 4)),
            idle_seconds=float(ext_raw.get("idle_seconds", 120.0)),
            persist_desktop_footprints=bool(ext_raw.get("persist_desktop_footprints", True)),
            compress_enabled=bool(ext_raw.get("compress_enabled", True)),
            compress_trigger_turns=int(ext_raw.get("compress_trigger_turns", 10)),
            compress_batch_turns=int(ext_raw.get("compress_batch_turns", 6)),
            compress_high_ratio=float(ext_raw.get("compress_high_ratio", 1.0)),
            compress_low_ratio=float(ext_raw.get("compress_low_ratio", 0.55)),
            compress_summary_max_chars=int(ext_raw.get("compress_summary_max_chars", 1600)),
            compress_max_batches=int(ext_raw.get("compress_max_batches", 4)),
        ),
        embedding=EmbeddingConfig(
            provider=str(emb_raw.get("provider", "null")),
            base_url=str(emb_raw.get("base_url", "http://127.0.0.1:11434/v1") or "").rstrip("/"),
            api_key=emb_key,
            model=str(emb_raw.get("model", "bge-m3")),
            timeout_ms=int(emb_raw.get("timeout_ms", 800)),
        ),
    )

    budget_raw = raw.get("context_budget") or {}
    if "input_tier_tokens" in budget_raw or "l1_profile_floor_tokens" in budget_raw:
        context_budget = ContextBudgetConfig(
            input_tier_tokens=int(budget_raw.get("input_tier_tokens", 32000)),
            request_max_tokens=int(budget_raw.get("request_max_tokens", 8192)),
            fallback_context_window=int(budget_raw.get("fallback_context_window", 64000)),
            l1_profile_floor_tokens=int(budget_raw.get("l1_profile_floor_tokens", 600)),
            l1_profile_tokens=int(budget_raw.get("l1_profile_tokens", 1200)),
            l2_summary_floor_tokens=int(budget_raw.get("l2_summary_floor_tokens", 1000)),
            l2_summary_tokens=int(budget_raw.get("l2_summary_tokens", 1500)),
            l2_recent_floor_tokens=int(budget_raw.get("l2_recent_floor_tokens", 3000)),
            l2_recent_tokens=int(budget_raw.get("l2_recent_tokens", 6000)),
            l3_recall_tokens=int(budget_raw.get("l3_recall_tokens", 800)),
            l3_skills_tokens=int(budget_raw.get("l3_skills_tokens", 1000)),
            l3_attachments_tokens=int(budget_raw.get("l3_attachments_tokens", 2000)),
            l3_desktop_ocr_tokens=int(budget_raw.get("l3_desktop_ocr_tokens", 2000)),
            l3_total_ratio=float(budget_raw.get("l3_total_ratio", 0.35)),
            total_max_tokens=int(budget_raw.get("total_max_tokens", 32000)),
        )
    else:
        # Legacy fixed-budget configs (e.g. total 6000) are superseded by the
        # Phase A floor+flex model. Keep the YAML untouched; use the new
        # defaults at runtime until the user saves new values via settings.
        context_budget = ContextBudgetConfig()

    tools_raw = raw.get("tools") or {}
    ws_raw = tools_raw.get("web_search") or {}
    ws_key = _expand_env_vars(str(ws_raw.get("api_key", "") or "")) or ocr_key
    is_raw = tools_raw.get("image_search") or {}
    is_key = _expand_env_vars(str(is_raw.get("api_key", "") or "")) or os.environ.get(
        "TAVILY_API_KEY", ""
    )
    ws_tavily_key = (
        _expand_env_vars(str(ws_raw.get("tavily_api_key", "") or ""))
        or is_key
        or os.environ.get("TAVILY_API_KEY", "")
    )
    ws_fallback_order = [
        str(item).strip().lower()
        for item in (ws_raw.get("fallback_order") or [])
        if str(item).strip().lower() in ("deepseek", "tavily")
    ]
    ig_raw = tools_raw.get("image_gen") or {}
    shell_raw = tools_raw.get("shell") or {}
    telemetry_raw = tools_raw.get("telemetry") or {}
    if not isinstance(telemetry_raw, dict):
        telemetry_raw = {}
    skills_raw = tools_raw.get("skills") or {}
    compat_raw = tools_raw.get("compat_skills") or {}
    if not isinstance(compat_raw, dict):
        compat_raw = {}
    external_raw = tools_raw.get("external_skills") or {}
    if not isinstance(external_raw, dict):
        external_raw = {}
    plugin_store_raw = tools_raw.get("plugin_store") or {}
    if not isinstance(plugin_store_raw, dict):
        plugin_store_raw = {}
    worker_profiles_raw = tools_raw.get("worker_profiles") or {}
    if not isinstance(worker_profiles_raw, dict):
        worker_profiles_raw = {}
    data_rsi_raw = tools_raw.get("data_rsi") or {}
    if not isinstance(data_rsi_raw, dict):
        data_rsi_raw = {}
    usage_raw = tools_raw.get("usage_alert") or {}
    learn_prof = str(skills_raw.get("learn_profile", ext_profile))
    if learn_prof not in profiles and default_profile:
        learn_prof = default_profile

    tools = ToolsConfig(
        enabled=bool(tools_raw.get("enabled", True)),
        max_tool_steps=int(tools_raw.get("max_tool_steps", 8)),
        approval_timeout_sec=int(tools_raw.get("approval_timeout_sec", 60)),
        web_search=WebSearchToolConfig(
            enabled=bool(ws_raw.get("enabled", True)),
            provider=str(ws_raw.get("provider", "deepseek") or "deepseek").strip().lower(),
            base_url=str(ws_raw.get("base_url", "https://api.deepseek.com/v1") or "").rstrip("/"),
            api_key=ws_key,
            tavily_base_url=str(
                ws_raw.get("tavily_base_url")
                or is_raw.get("base_url")
                or "https://api.tavily.com"
            ).rstrip("/"),
            tavily_api_key=ws_tavily_key,
            fallback_order=ws_fallback_order,
            browser_fallback=bool(ws_raw.get("browser_fallback", True)),
            timeout_seconds=float(ws_raw.get("timeout_seconds", 15.0)),
            max_results=int(ws_raw.get("max_results", 5)),
            max_fetch_chars=int(ws_raw.get("max_fetch_chars", 6000)),
        ),
        image_search=ImageSearchToolConfig(
            enabled=bool(is_raw.get("enabled", True)),
            provider=str(is_raw.get("provider", "auto") or "auto").strip().lower(),
            base_url=str(is_raw.get("base_url", "https://api.tavily.com") or "").rstrip("/"),
            api_key=is_key,
            timeout_seconds=float(is_raw.get("timeout_seconds", 20.0)),
            max_results=max(1, min(8, int(is_raw.get("max_results", 4)))),
            max_bytes=max(1_000_000, int(is_raw.get("max_bytes", 10 * 1024 * 1024))),
            safe_search=bool(is_raw.get("safe_search", True)),
            cache_dir=str(is_raw.get("cache_dir", "data/media/image_search")),
        ),
        image_gen=ImageGenToolConfig(
            enabled=bool(ig_raw.get("enabled", True)),
            cache_dir=str(ig_raw.get("cache_dir", "data/media/generated")),
            timeout_seconds=float(ig_raw.get("timeout_seconds", 45.0)),
            max_bytes=max(1_000_000, int(ig_raw.get("max_bytes", 10 * 1024 * 1024))),
        ),
        python_sandbox=PythonSandboxConfig(
            enabled=bool(
                (tools_raw.get("python_sandbox") or {}).get("enabled", True)
            ),
            timeout_sec=max(
                1,
                int(
                    (tools_raw.get("python_sandbox") or {}).get(
                        "timeout_sec", 30
                    )
                ),
            ),
            max_timeout_sec=max(
                1,
                int(
                    (tools_raw.get("python_sandbox") or {}).get(
                        "max_timeout_sec", 60
                    )
                ),
            ),
            max_memory_mb=max(
                64,
                int(
                    (tools_raw.get("python_sandbox") or {}).get(
                        "max_memory_mb", 1024
                    )
                ),
            ),
            max_output_bytes=max(
                1024,
                int(
                    (tools_raw.get("python_sandbox") or {}).get(
                        "max_output_bytes", 50 * 1024 * 1024
                    )
                ),
            ),
            max_stdout_chars=max(
                500,
                int(
                    (tools_raw.get("python_sandbox") or {}).get(
                        "max_stdout_chars", 6000
                    )
                ),
            ),
            use_seatbelt=bool(
                (tools_raw.get("python_sandbox") or {}).get(
                    "use_seatbelt", True
                )
            ),
        ),
        shell=ShellToolConfig(
            enabled=bool(shell_raw.get("enabled", True)),
            safe_commands=list(shell_raw.get("safe_commands", DEFAULT_SAFE_SHELL_COMMANDS)),
            blocked_patterns=list(
                shell_raw.get("blocked_patterns", DEFAULT_BLOCKED_SHELL_PATTERNS)
            ),
            timeout_sec=int(shell_raw.get("timeout_sec", 30)),
            default_cwd=str(shell_raw.get("default_cwd", "~")),
            max_output_chars=int(shell_raw.get("max_output_chars", 4000)),
        ),
        telemetry=TelemetryConfig(
            enabled=bool(telemetry_raw.get("enabled", True)),
            max_queue_items=int(telemetry_raw.get("max_queue_items", 10_000)),
            max_queue_bytes=int(telemetry_raw.get("max_queue_bytes", 8 * 1024 * 1024)),
            flush_interval_ms=int(telemetry_raw.get("flush_interval_ms", 100)),
            flush_batch_size=int(telemetry_raw.get("flush_batch_size", 100)),
            ws_dispatch_interval_ms=int(telemetry_raw.get("ws_dispatch_interval_ms", 100)),
            retention_days=int(telemetry_raw.get("retention_days", 30)),
        ),
        skills=SkillsConfig(
            auto_learn=bool(skills_raw.get("auto_learn", True)),
            max_recalled_skills=int(skills_raw.get("max_recalled_skills", 2)),
            learn_profile=learn_prof,
            min_score=max(0.0, float(skills_raw.get("min_score", 0.05))),
            pack_filter_enabled=bool(skills_raw.get("pack_filter_enabled", True)),
        ),
        compat_skills=CompatSkillsConfig(
            enabled=bool(compat_raw.get("enabled", True)),
            max_skills=max(1, min(2000, int(compat_raw.get("max_skills", 200)))),
            max_depth=max(0, min(20, int(compat_raw.get("max_depth", 6)))),
            max_file_bytes=max(1024, int(compat_raw.get("max_file_bytes", 128 * 1024))),
            ttl_seconds=max(0.0, float(compat_raw.get("ttl_seconds", 30.0))),
            extra_readonly_roots=[
                str(item).strip()
                for item in (compat_raw.get("extra_readonly_roots") or [])
                if str(item).strip()
            ],
            disabled_skill_ids=list(
                dict.fromkeys(
                    str(item).strip()
                    for item in (compat_raw.get("disabled_skill_ids") or [])
                    if str(item).strip()
                )
            ),
        ),
        external_skills=ExternalSkillsConfig(
            enabled=bool(external_raw.get("enabled", True)),
            root_dir=str(
                external_raw.get("root_dir", "data/external_skills")
                or "data/external_skills"
            ),
            max_file_bytes=max(
                1024,
                int(external_raw.get("max_file_bytes", 200 * 1024)),
            ),
            max_total_bytes=max(
                4096,
                int(external_raw.get("max_total_bytes", 2 * 1024 * 1024)),
            ),
            max_files=max(1, int(external_raw.get("max_files", 200))),
            allow_tier_b=bool(external_raw.get("allow_tier_b", True)),
            trusted_sources=[
                str(item).strip().rstrip("/")
                for item in (external_raw.get("trusted_sources") or [])
                if str(item).strip()
            ],
            security_critic_enabled=bool(
                external_raw.get("security_critic_enabled", True)
            ),
            auto_promote_after_uses=max(
                1, int(external_raw.get("auto_promote_after_uses", 1))
            ),
            overlay_update_every=max(
                1, int(external_raw.get("overlay_update_every", 3))
            ),
            max_overlay_items=max(
                1, min(10, int(external_raw.get("max_overlay_items", 5)))
            ),
        ),
        plugin_store=PluginStoreConfig(
            enabled=bool(plugin_store_raw.get("enabled", True)),
            cache_ttl_sec=max(0, int(plugin_store_raw.get("cache_ttl_sec", 3600))),
            max_catalog_bytes=max(
                1024,
                min(16 * 1024 * 1024, int(plugin_store_raw.get("max_catalog_bytes", 1024 * 1024))),
            ),
            max_package_bytes=max(
                4096,
                min(128 * 1024 * 1024, int(plugin_store_raw.get("max_package_bytes", 64 * 1024 * 1024))),
            ),
        ),
        worker_profiles=WorkerProfilesConfig(
            enabled=bool(worker_profiles_raw.get("enabled", True)),
            root_dir=str(
                worker_profiles_raw.get("root_dir", "data/worker_profiles")
                or "data/worker_profiles"
            ),
            default_profile_id=str(
                worker_profiles_raw.get("default_profile_id") or ""
            ).strip(),
            allow_shared_import=bool(
                worker_profiles_raw.get("allow_shared_import", False)
            ),
            max_profiles=max(
                1, min(1000, int(worker_profiles_raw.get("max_profiles", 100)))
            ),
        ),
        data_rsi=DataRSIConfig(
            enabled=bool(data_rsi_raw.get("enabled", False)),
            schedule_kind=(
                str(data_rsi_raw.get("schedule_kind", "daily")).strip().lower()
                if str(data_rsi_raw.get("schedule_kind", "daily")).strip().lower()
                in ("daily", "interval")
                else "daily"
            ),  # type: ignore[arg-type]
            schedule_expr=str(
                data_rsi_raw.get("schedule_expr", "03:30") or "03:30"
            ).strip(),
            window_days=max(
                1, min(365, int(data_rsi_raw.get("window_days", 30)))
            ),
            min_cluster_failures=max(
                1, min(50, int(data_rsi_raw.get("min_cluster_failures", 2)))
            ),
            max_candidates_per_run=max(
                1, min(20, int(data_rsi_raw.get("max_candidates_per_run", 3)))
            ),
            output_path=str(
                data_rsi_raw.get(
                    "output_path", "evals/candidates/l2_candidates.yaml"
                )
                or "evals/candidates/l2_candidates.yaml"
            ).strip(),
            use_llm=bool(data_rsi_raw.get("use_llm", True)),
        ),
        usage_alert=UsageAlertConfig(
            enabled=bool(usage_raw.get("enabled", True)),
            daily_warn_cny=float(usage_raw.get("daily_warn_cny", 5.0)),
            turn_warn_tokens=int(usage_raw.get("turn_warn_tokens", 50000)),
            hard_block=False,  # Soft alert only; hard blocking disabled by design
        ),
    )

    sched_raw = raw.get("scheduler") or {}
    summary_prof = str(sched_raw.get("summary_profile", ext_profile))
    if summary_prof not in profiles and default_profile:
        summary_prof = default_profile
    scheduler = SchedulerConfig(
        enabled=bool(sched_raw.get("enabled", True)),
        poll_interval_sec=float(sched_raw.get("poll_interval_sec", 5.0)),
        summary_profile=summary_prof,
    )

    mcp_servers: List[MCPServerConfig] = []
    for item in raw.get("mcp_servers") or []:
        if not isinstance(item, dict):
            continue
        srv_name = str(item.get("name") or "").strip()
        if not srv_name:
            continue
        raw_trans = str(item.get("transport", "stdio")).strip().lower()
        trans: Literal["stdio", "sse", "streamable_http"] = (
            raw_trans if raw_trans in ("stdio", "sse", "streamable_http") else "stdio"  # type: ignore[assignment]
        )
        raw_env = {str(k): _expand_env_vars(str(v)) for k, v in (item.get("env") or {}).items()}
        raw_headers = {str(k): _expand_env_vars(str(v)) for k, v in (item.get("headers") or {}).items()}
        raw_auth = str(item.get("auth_mode", "none") or "none").strip().lower()
        auth_mode: Literal["none", "oauth"] = "oauth" if raw_auth == "oauth" else "none"
        mcp_servers.append(
            MCPServerConfig(
                name=srv_name,
                enabled=bool(item.get("enabled", True)),
                transport=trans,
                command=str(item.get("command", "") or ""),
                args=[str(a) for a in (item.get("args") or [])],
                env=raw_env,
                url=str(item.get("url", "") or ""),
                headers=raw_headers,
                safe_tools=[str(t) for t in (item.get("safe_tools") or [])],
                auth_mode=auth_mode,
                timeout_sec=float(item.get("timeout_sec", 30.0)),
                startup_timeout_sec=float(item.get("startup_timeout_sec", 15.0)),
            )
        )

    audio_raw = raw.get("audio") or {}
    asr_raw = audio_raw.get("asr") or {}
    tts_raw = audio_raw.get("tts") or {}
    ptt_raw = audio_raw.get("ptt") or {}
    ds_fallback_key = ocr_key or os.environ.get("DEEPSEEK_API_KEY", "")
    asr_key = _expand_env_vars(str(asr_raw.get("api_key", "") or "")) or ds_fallback_key
    tts_key = _expand_env_vars(str(tts_raw.get("api_key", "") or "")) or ds_fallback_key
    audio = AudioConfig(
        enabled=bool(audio_raw.get("enabled", True)),
        asr=AudioASRConfig(
            provider=str(asr_raw.get("provider", "deepseek")),
            base_url=str(asr_raw.get("base_url", "https://api.deepseek.com/v1") or "").rstrip("/"),
            api_key=asr_key,
            model=str(asr_raw.get("model", "deepseek-asr")),
            timeout_sec=float(asr_raw.get("timeout_sec", 15.0)),
        ),
        tts=AudioTTSConfig(
            enabled=bool(tts_raw.get("enabled", True)),
            provider=str(tts_raw.get("provider", "deepseek")),
            base_url=str(tts_raw.get("base_url", "https://api.deepseek.com/v1") or "").rstrip("/"),
            api_key=tts_key,
            model=str(tts_raw.get("model", "deepseek-tts")),
            voice=str(tts_raw.get("voice", "stella")),
            sample_rate=int(tts_raw.get("sample_rate", 24000)),
            filter_markdown=bool(tts_raw.get("filter_markdown", True)),
            timeout_sec=float(tts_raw.get("timeout_sec", 20.0)),
        ),
        ptt=AudioPTTConfig(
            hotkey=str(ptt_raw.get("hotkey", "") if ptt_raw.get("hotkey") is not None else "").strip().lower(),
            sample_rate=int(ptt_raw.get("sample_rate", 16000)),
            max_record_sec=int(ptt_raw.get("max_record_sec", 60)),
        ),
    )

    batch_raw = raw.get("batch_context") or {}
    batch_context = BatchContextConfig(
        inbox_dir=str(batch_raw.get("inbox_dir", "~/Desktop/给启明星")),
        max_paths=int(batch_raw.get("max_paths", 200)),
        max_tree_depth=int(batch_raw.get("max_tree_depth", 3)),
    )

    godot_raw = raw.get("godot") or {}
    godot = GodotConfig(
        auto_hide_on_capture=bool(godot_raw.get("auto_hide_on_capture", True)),
        earcons_enabled=bool(godot_raw.get("earcons_enabled", True)),
        ambient_duck_db=float(godot_raw.get("ambient_duck_db", -12.0)),
    )

    ui_raw = raw.get("ui") or {}
    if not isinstance(ui_raw, dict):
        ui_raw = {}
    ui = UIConfig(
        avatar_enabled=bool(ui_raw.get("avatar_enabled", False)),
        avatar_scale=max(0.5, min(1.5, float(ui_raw.get("avatar_scale", 1.0)))),
        roam=bool(ui_raw.get("roam", True)),
        earcons=bool(ui_raw.get("earcons", godot.earcons_enabled)),
        ambient=bool(ui_raw.get("ambient", False)),
    )

    bg_raw = raw.get("background_tasks") or {}
    if not isinstance(bg_raw, dict):
        bg_raw = {}
    background_tasks = BackgroundTaskConfig(
        enabled=bool(bg_raw.get("enabled", True)),
        max_concurrency=max(1, int(bg_raw.get("max_concurrency", 2))),
        max_steps=max(1, int(bg_raw.get("max_steps", 24))),
        timeout_sec=max(10, int(bg_raw.get("timeout_sec", 600))),
        auto_resume_on_restart=bool(bg_raw.get("auto_resume_on_restart", True)),
        watchdog_enabled=bool(bg_raw.get("watchdog_enabled", True)),
        watchdog_interval_sec=max(5, int(bg_raw.get("watchdog_interval_sec", 30))),
        watchdog_stall_sec=max(30, int(bg_raw.get("watchdog_stall_sec", 90))),
        watchdog_max_nudges=max(0, min(5, int(bg_raw.get("watchdog_max_nudges", 2)))),
        plan_enabled=bool(bg_raw.get("plan_enabled", True)),
        critic_enabled=bool(bg_raw.get("critic_enabled", True)),
        parallel_readonly_tools=bool(bg_raw.get("parallel_readonly_tools", True)),
    )

    experimental_raw = raw.get("experimental") or {}
    if not isinstance(experimental_raw, dict):
        experimental_raw = {}
    experimental = ExperimentalFeaturesConfig(
        lean_harness=bool(experimental_raw.get("lean_harness", False)),
    )

    browser_raw = raw.get("browser") or {}
    if not isinstance(browser_raw, dict):
        browser_raw = {}
    browser_cfg = BrowserAutomationConfig(
        cdp_endpoint=str(browser_raw.get("cdp_endpoint") or "http://127.0.0.1:9222").strip(),
        headless=bool(browser_raw.get("headless", True)),
        channel=str(browser_raw.get("channel") or "chrome").strip(),
    )

    shortcuts_raw = raw.get("shortcuts") or {}
    if not isinstance(shortcuts_raw, dict):
        shortcuts_raw = {}
    if "ptt_hotkey" in shortcuts_raw and shortcuts_raw["ptt_hotkey"] is not None:
        ptt_shortcut = str(shortcuts_raw["ptt_hotkey"]).strip().lower()
    else:
        ptt_shortcut = str(audio.ptt.hotkey or "").strip().lower()
    audio.ptt.hotkey = ptt_shortcut

    def _sc_val(key: str, default: str) -> str:
        if key in shortcuts_raw and shortcuts_raw[key] is not None:
            return str(shortcuts_raw[key]).strip().lower()
        return default

    shortcuts = ShortcutsConfig(
        ptt_hotkey=ptt_shortcut,
        chat_input_hotkey=_sc_val("chat_input_hotkey", "option+space"),
        cancel_hotkey=_sc_val("cancel_hotkey", ""),
        toggle_dock_hotkey=_sc_val("toggle_dock_hotkey", ""),
        settings_hotkey=_sc_val("settings_hotkey", ""),
    )

    ds_raw = raw.get("deepseek") or {}
    if not isinstance(ds_raw, dict):
        ds_raw = {}
    ds_thinking = str(ds_raw.get("thinking", "auto") or "auto").strip().lower()
    if ds_thinking not in ("auto", "enabled", "disabled"):
        ds_thinking = "auto"
    ds_effort = str(ds_raw.get("reasoning_effort", "") or "").strip().lower()
    if ds_effort not in ("", "low", "high", "max"):
        ds_effort = ""
    ds_user_id = re.sub(
        r"[^A-Za-z0-9_-]",
        "",
        str(ds_raw.get("user_id", "qimingxing-desktop") or "").strip(),
    )[:512]
    deepseek = DeepSeekConfig(
        thinking=ds_thinking,
        reasoning_effort=ds_effort,
        native_web_tools=bool(ds_raw.get("native_web_tools", True)),
        safety_check=bool(ds_raw.get("safety_check", False)),
        user_id=ds_user_id,
    )

    gem_raw = raw.get("gemini") or {}
    if not isinstance(gem_raw, dict):
        gem_raw = {}
    gem_level = str(gem_raw.get("thinking_level", "auto") or "auto").strip().lower()
    if gem_level not in ("auto", "low", "medium", "high", "xhigh"):
        gem_level = "auto"
    gemini = GeminiConfig(
        thinking_level=gem_level,
        google_search=bool(gem_raw.get("google_search", False)),
        url_context=bool(gem_raw.get("url_context", False)),
    )

    step_raw = raw.get("stepfun") or {}
    if not isinstance(step_raw, dict):
        step_raw = {}
    step_effort = str(step_raw.get("reasoning_effort", "") or "").strip().lower()
    if step_effort not in ("", "low", "medium", "high", "xhigh", "max"):
        step_effort = ""
    stepfun = StepFunConfig(reasoning_effort=step_effort)

    def _norm_fallbacks(raw_fb: Any, *, self_slot: str = "") -> List[str]:
        if isinstance(raw_fb, str):
            items = [part for part in re.split(r"[,;\s]+", raw_fb) if part]
        elif isinstance(raw_fb, (list, tuple)):
            items = list(raw_fb)
        else:
            return []
        self_clean = (self_slot or "").strip().lower()
        out: List[str] = []
        seen: set[str] = set()
        for item in items:
            token = str(item or "").strip()
            if not token:
                continue
            lower = token.lower()
            if self_clean and (lower == self_clean or lower == f"@slot:{self_clean}"):
                continue
            if lower in seen:
                continue
            seen.add(lower)
            out.append(token)
            if len(out) >= 5:
                break
        return out

    def _parse_slot(slot_key: str, def_prov: str, def_model: str, def_voice: str = "") -> SlotRouteConfig:
        sraw = raw_routing.get(slot_key) if isinstance(raw_routing, dict) else None
        if not isinstance(sraw, dict):
            return SlotRouteConfig(provider=def_prov, model=def_model, voice=def_voice)
        prov_id = str(sraw.get("provider") or def_prov).strip()
        model_id = str(sraw.get("model") or def_model).strip()
        voice_id = str(sraw.get("voice") or def_voice).strip()
        raw_extra = sraw.get("extra")
        extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
        raw_fb = sraw.get("fallback_slots") if "fallback_slots" in sraw else extra.get("fallback_slots")
        fallback_slots = _norm_fallbacks(raw_fb, self_slot=slot_key)
        if prov_id in providers and model_id and model_id not in providers[prov_id].models:
            providers[prov_id].models.append(model_id)
        return SlotRouteConfig(
            provider=prov_id,
            model=model_id,
            voice=voice_id,
            fallback_slots=fallback_slots,
            extra=extra,
        )

    raw_retry_max = raw_routing.get("retry_max_attempts", 2) if isinstance(raw_routing, dict) else 2
    raw_retry_base = raw_routing.get("retry_base_delay_sec", 0.8) if isinstance(raw_routing, dict) else 0.8
    raw_retry_cap = raw_routing.get("retry_max_delay_sec", 8.0) if isinstance(raw_routing, dict) else 8.0
    try:
        retry_max_attempts = max(0, min(5, int(raw_retry_max)))
    except (TypeError, ValueError):
        retry_max_attempts = 2
    try:
        retry_base_delay_sec = round(max(0.0, min(10.0, float(raw_retry_base))), 3)
    except (TypeError, ValueError):
        retry_base_delay_sec = 0.8
    try:
        retry_max_delay_sec = round(max(retry_base_delay_sec, min(60.0, float(raw_retry_cap))), 3)
    except (TypeError, ValueError):
        retry_max_delay_sec = max(retry_base_delay_sec, 8.0)
    raw_fb_routes = raw_routing.get("fallback_routes") if isinstance(raw_routing, dict) else None
    fallback_routes: Dict[str, List[str]] = {}
    if isinstance(raw_fb_routes, dict):
        for k, v in raw_fb_routes.items():
            k_clean = str(k or "").strip()
            if not k_clean:
                continue
            s_slot = k_clean[6:].strip().lower() if k_clean.lower().startswith("@slot:") else k_clean.lower()
            norm = _norm_fallbacks(v, self_slot=s_slot)
            if norm:
                fallback_routes[k_clean] = norm

    model_routing = ModelRoutingConfig(
        chat=_parse_slot("chat", "deepseek", "deepseek-chat"),
        vision_ocr=_parse_slot("vision_ocr", "deepseek", "deepseek-flash"),
        fast_utility=_parse_slot("fast_utility", "deepseek", "deepseek-chat"),
        worker=_parse_slot("worker", "", ""),
        worker_planner=_parse_slot("worker_planner", "", ""),
        worker_critic=_parse_slot("worker_critic", "", ""),
        decision=_parse_slot("decision", "", ""),
        image_gen=_parse_slot("image_gen", "", ""),
        asr=_parse_slot("asr", str(audio.asr.provider or "deepseek"), str(audio.asr.model or "deepseek-asr")),
        tts=_parse_slot("tts", str(audio.tts.provider or "deepseek"), str(audio.tts.model or "deepseek-tts"), str(audio.tts.voice or "stella")),
        retry_max_attempts=retry_max_attempts,
        retry_base_delay_sec=retry_base_delay_sec,
        retry_max_delay_sec=retry_max_delay_sec,
        fallback_routes=fallback_routes,
    )

    if has_explicit_routing:
        asr_prov = providers.get(model_routing.asr.provider)
        if asr_prov is not None:
            audio.asr.provider = asr_prov.name
            audio.asr.base_url = asr_prov.base_url.rstrip("/")
            audio.asr.api_key = asr_prov.api_key or audio.asr.api_key
            if model_routing.asr.model:
                audio.asr.model = model_routing.asr.model
        tts_prov = providers.get(model_routing.tts.provider)
        if tts_prov is not None:
            audio.tts.provider = tts_prov.name
            audio.tts.base_url = tts_prov.base_url.rstrip("/")
            audio.tts.api_key = tts_prov.api_key or audio.tts.api_key
            if model_routing.tts.model:
                audio.tts.model = model_routing.tts.model
            if model_routing.tts.voice:
                audio.tts.voice = model_routing.tts.voice
        vis_prov = providers.get(model_routing.vision_ocr.provider)
        if vis_prov is not None and "ocr" in (model_routing.vision_ocr.model or "").lower():
            ocr.base_url = vis_prov.base_url.rstrip("/")
            ocr.api_key = vis_prov.api_key or ocr.api_key
        chat_prov = providers.get(model_routing.chat.provider)
        if chat_prov is not None and model_routing.chat.model:
            local = (not chat_prov.auth_required) or is_local_provider(chat_prov.name, chat_prov.base_url, chat_prov.protocol)
            lower_cm = model_routing.chat.model.lower()
            routed_prof = ProfileConfig(
                name="routed_chat",
                label=f"{chat_prov.label} · {model_routing.chat.model}",
                provider=chat_prov.protocol,
                provider_id=chat_prov.name,
                model=model_routing.chat.model,
                base_url=chat_prov.base_url.rstrip("/"),
                api_key=chat_prov.api_key or ("ollama" if local and chat_prov.protocol == "openai_compatible" else ""),
                supports_vision=any(tok in lower_cm for tok in ("vl", "vision", "gpt-4o", "flash", "claude-3")),
                slot="chat",
            )
            profiles["routed_chat"] = AppConfig._apply_slot_extra(
                routed_prof, model_routing.chat
            )
            if raw.get("default_profile") in (None, "", "routed_chat"):
                default_profile = "routed_chat"

    decision_raw = raw.get("decision") or {}
    if not isinstance(decision_raw, dict):
        decision_raw = {}
    decision = DecisionConfig(
        enabled=bool(decision_raw.get("enabled", True)),
        timeout_sec=max(0.5, float(decision_raw.get("timeout_sec", 8.0))),
        watchdog_min_confidence=float(
            decision_raw.get("watchdog_min_confidence", 0.70)
        ),
        recall_min_noul=float(decision_raw.get("recall_min_noul", 0.65)),
        critic_fastpass_noul=float(
            decision_raw.get("critic_fastpass_noul", 0.85)
        ),
        critic_fastpass_score=float(
            decision_raw.get("critic_fastpass_score", 4.0)
        ),
    )
    wiki_raw = raw.get("wiki") or {}
    if not isinstance(wiki_raw, dict):
        wiki_raw = {}
    wiki = WikiConfig(
        enabled=bool(wiki_raw.get("enabled", True)),
        root_dir=str(
            wiki_raw.get("root_dir")
            or get_default_wiki_dir()
        ),
        auto_compile_enabled=bool(
            wiki_raw.get("auto_compile_enabled", True)
        ),
        read_min_noul=float(wiki_raw.get("read_min_noul", 0.70)),
        write_min_noul=float(wiki_raw.get("write_min_noul", 0.75)),
        journal_min_noul=float(wiki_raw.get("journal_min_noul", 0.70)),
    )

    return AppConfig(
        server=server,
        default_profile=default_profile,
        profiles=profiles,
        providers=providers,
        model_routing=model_routing,
        has_explicit_routing=has_explicit_routing,
        ocr=ocr,
        privacy=privacy,
        memory=memory,
        context_budget=context_budget,
        tools=tools,
        decision=decision,
        wiki=wiki,
        scheduler=scheduler,
        mcp_servers=mcp_servers,
        audio=audio,
        batch_context=batch_context,
        godot=godot,
        ui=ui,
        background_tasks=background_tasks,
        experimental=experimental,
        browser=browser_cfg,
        shortcuts=shortcuts,
        deepseek=deepseek,
        gemini=gemini,
        stepfun=stepfun,
    )


def apply_provider_key_fallbacks(cfg: AppConfig) -> None:
    """Backfill empty tool/OCR/audio keys from a provider entry with the same host.

    ``load_config`` parses those sections before models.db is merged in, so a
    YAML ``${DEEPSEEK_API_KEY}`` placeholder expands to "" when the app was
    launched from Finder (a GUI app inherits no shell environment) and stays
    empty even though the key lives in models.db. Filling it here keeps the
    provider chosen in the app as the single source of truth.
    """

    def _host(url: str) -> str:
        try:
            return (urlparse(url or "").hostname or "").strip().lower()
        except Exception:
            return ""

    def _backfill(target: Any, base_url: str = "") -> None:
        if target is None or (getattr(target, "api_key", "") or "").strip():
            return
        host = _host(base_url or getattr(target, "base_url", ""))
        if host:
            for prov in cfg.providers.values():
                if prov.api_key and _host(prov.base_url) == host:
                    target.api_key = prov.api_key
                    return
        # No host match: fall back to the DeepSeek provider for DeepSeek slots.
        ds = cfg.providers.get("deepseek")
        if ds is not None and ds.api_key:
            target.api_key = ds.api_key

    _backfill(getattr(getattr(cfg, "tools", None), "web_search", None))
    _backfill(getattr(cfg, "ocr", None))
    audio = getattr(cfg, "audio", None)
    if audio is not None:
        _backfill(getattr(audio, "asr", None))
        _backfill(getattr(audio, "tts", None))


def mask_secret(secret: str) -> str:
    """Return a non-reversible masked preview of a secret key."""
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}****{s[-4:]}"


def _is_masked_placeholder(value: str) -> bool:
    """Return True if a submitted secret looks like a redacted/masked placeholder."""
    s = (value or "").strip()
    if not s:
        return True
    return "****" in s or "***REDACTED***" in s


def get_sanitized_settings(cfg: AppConfig) -> Dict[str, Any]:
    """Export safe settings dictionary (API keys masked, never raw secrets)."""
    shared_ds_key = ""
    for p in cfg.profiles.values():
        if "deepseek" in (p.base_url or "").lower() and p.api_key:
            shared_ds_key = p.api_key
            break
    if not shared_ds_key:
        shared_ds_key = (
            cfg.ocr.api_key
            or cfg.tools.web_search.api_key
            or cfg.audio.asr.api_key
            or cfg.audio.tts.api_key
        )

    return {
        "default_profile": cfg.default_profile,
        "shared_deepseek_key": {
            "has_key": bool(shared_ds_key),
            "masked": mask_secret(shared_ds_key),
        },
        "profiles": {
            name: {
                "name": p.name,
                "label": p.label,
                "provider": p.provider,
                "model": p.model,
                "base_url": p.base_url,
                "supports_vision": p.supports_vision,
                "has_key": bool(p.api_key),
                "key_masked": mask_secret(p.api_key),
            }
            for name, p in cfg.profiles.items()
        },
        "ocr": {
            "provider": cfg.ocr.provider,
            "base_url": cfg.ocr.base_url,
            "mode": cfg.ocr.mode,
            "has_key": bool(cfg.ocr.api_key),
            "key_masked": mask_secret(cfg.ocr.api_key),
        },
        "web_search": {
            "enabled": cfg.tools.web_search.enabled,
            "provider": cfg.tools.web_search.provider,
            "base_url": cfg.tools.web_search.base_url,
            "has_key": bool(cfg.tools.web_search.api_key),
            "key_masked": mask_secret(cfg.tools.web_search.api_key),
            "tavily_base_url": cfg.tools.web_search.tavily_base_url,
            "tavily_has_key": bool(cfg.tools.web_search.tavily_api_key),
            "tavily_key_masked": mask_secret(cfg.tools.web_search.tavily_api_key),
            "fallback_order": list(cfg.tools.web_search.fallback_order),
            "browser_fallback": bool(cfg.tools.web_search.browser_fallback),
        },
        "image_search": {
            "enabled": cfg.tools.image_search.enabled,
            "provider": cfg.tools.image_search.provider,
            "base_url": cfg.tools.image_search.base_url,
            "has_key": bool(cfg.tools.image_search.api_key),
            "key_masked": mask_secret(cfg.tools.image_search.api_key),
            "max_results": cfg.tools.image_search.max_results,
        },
        "audio": {
            "enabled": cfg.audio.enabled,
            "asr": {
                "provider": cfg.audio.asr.provider,
                "base_url": cfg.audio.asr.base_url,
                "model": cfg.audio.asr.model,
                "has_key": bool(cfg.audio.asr.api_key),
                "key_masked": mask_secret(cfg.audio.asr.api_key),
            },
            "tts": {
                "enabled": cfg.audio.tts.enabled,
                "provider": cfg.audio.tts.provider,
                "base_url": cfg.audio.tts.base_url,
                "model": cfg.audio.tts.model,
                "voice": cfg.audio.tts.voice,
                "sample_rate": cfg.audio.tts.sample_rate,
                "has_key": bool(cfg.audio.tts.api_key),
                "key_masked": mask_secret(cfg.audio.tts.api_key),
            },
            "ptt": {
                "hotkey": cfg.audio.ptt.hotkey,
                "sample_rate": cfg.audio.ptt.sample_rate,
                "max_record_sec": cfg.audio.ptt.max_record_sec,
            },
        },
        "privacy": {
            "default_mode": cfg.privacy.default_mode,
        },
        "batch_context": {
            "inbox_dir": cfg.batch_context.inbox_dir,
            "max_paths": cfg.batch_context.max_paths,
            "max_tree_depth": cfg.batch_context.max_tree_depth,
        },
        "godot": {
            "auto_hide_on_capture": cfg.godot.auto_hide_on_capture,
            "earcons_enabled": cfg.godot.earcons_enabled,
            "ambient_duck_db": cfg.godot.ambient_duck_db,
        },
        "ui": {
            "avatar_enabled": cfg.ui.avatar_enabled,
            "avatar_scale": cfg.ui.avatar_scale,
            "roam": cfg.ui.roam,
            "earcons": cfg.ui.earcons,
            "ambient": cfg.ui.ambient,
        },
        "background_tasks": {
            "enabled": cfg.background_tasks.enabled,
            "max_concurrency": cfg.background_tasks.max_concurrency,
            "max_steps": cfg.background_tasks.max_steps,
            "timeout_sec": cfg.background_tasks.timeout_sec,
            "auto_resume_on_restart": cfg.background_tasks.auto_resume_on_restart,
            "watchdog_enabled": cfg.background_tasks.watchdog_enabled,
            "watchdog_interval_sec": cfg.background_tasks.watchdog_interval_sec,
            "watchdog_stall_sec": cfg.background_tasks.watchdog_stall_sec,
            "watchdog_max_nudges": cfg.background_tasks.watchdog_max_nudges,
            "plan_enabled": cfg.background_tasks.plan_enabled,
            "critic_enabled": cfg.background_tasks.critic_enabled,
            "parallel_readonly_tools": cfg.background_tasks.parallel_readonly_tools,
        },
        "experimental": {
            "lean_harness": cfg.experimental.lean_harness,
        },
        "decision": {
            "enabled": cfg.decision.enabled,
            "timeout_sec": cfg.decision.timeout_sec,
            "watchdog_min_confidence": cfg.decision.watchdog_min_confidence,
            "recall_min_noul": cfg.decision.recall_min_noul,
            "critic_fastpass_noul": cfg.decision.critic_fastpass_noul,
            "critic_fastpass_score": cfg.decision.critic_fastpass_score,
        },
        "wiki": {
            "enabled": cfg.wiki.enabled,
            "root_dir": cfg.wiki.root_dir,
            "auto_compile_enabled": cfg.wiki.auto_compile_enabled,
            "read_min_noul": cfg.wiki.read_min_noul,
            "write_min_noul": cfg.wiki.write_min_noul,
            "journal_min_noul": cfg.wiki.journal_min_noul,
        },
        "python_sandbox": {
            "enabled": cfg.tools.python_sandbox.enabled,
            "timeout_sec": cfg.tools.python_sandbox.timeout_sec,
            "max_timeout_sec": cfg.tools.python_sandbox.max_timeout_sec,
            "max_memory_mb": cfg.tools.python_sandbox.max_memory_mb,
            "max_output_bytes": cfg.tools.python_sandbox.max_output_bytes,
            "max_stdout_chars": cfg.tools.python_sandbox.max_stdout_chars,
            "use_seatbelt": cfg.tools.python_sandbox.use_seatbelt,
        },
        "skills": {
            "auto_learn": cfg.tools.skills.auto_learn,
            "max_recalled_skills": cfg.tools.skills.max_recalled_skills,
            "learn_profile": cfg.tools.skills.learn_profile,
            "min_score": cfg.tools.skills.min_score,
            "pack_filter_enabled": cfg.tools.skills.pack_filter_enabled,
        },
        "compat_skills": {
            "enabled": cfg.tools.compat_skills.enabled,
            "max_skills": cfg.tools.compat_skills.max_skills,
            "max_depth": cfg.tools.compat_skills.max_depth,
            "max_file_bytes": cfg.tools.compat_skills.max_file_bytes,
            "ttl_seconds": cfg.tools.compat_skills.ttl_seconds,
            "extra_readonly_roots": list(cfg.tools.compat_skills.extra_readonly_roots),
            "disabled_skill_ids": list(cfg.tools.compat_skills.disabled_skill_ids),
        },
        "plugin_store": {
            "enabled": cfg.tools.plugin_store.enabled,
            "cache_ttl_sec": cfg.tools.plugin_store.cache_ttl_sec,
            "max_catalog_bytes": cfg.tools.plugin_store.max_catalog_bytes,
            "max_package_bytes": cfg.tools.plugin_store.max_package_bytes,
        },
        "external_skills": {
            "enabled": cfg.tools.external_skills.enabled,
            "root_dir": cfg.tools.external_skills.root_dir,
            "max_file_bytes": cfg.tools.external_skills.max_file_bytes,
            "max_total_bytes": cfg.tools.external_skills.max_total_bytes,
            "max_files": cfg.tools.external_skills.max_files,
            "allow_tier_b": cfg.tools.external_skills.allow_tier_b,
            "trusted_sources": list(cfg.tools.external_skills.trusted_sources),
            "security_critic_enabled": cfg.tools.external_skills.security_critic_enabled,
            "auto_promote_after_uses": cfg.tools.external_skills.auto_promote_after_uses,
            "overlay_update_every": cfg.tools.external_skills.overlay_update_every,
            "max_overlay_items": cfg.tools.external_skills.max_overlay_items,
        },
        "worker_profiles": {
            "enabled": cfg.tools.worker_profiles.enabled,
            "root_dir": cfg.tools.worker_profiles.root_dir,
            "default_profile_id": cfg.tools.worker_profiles.default_profile_id,
            "allow_shared_import": cfg.tools.worker_profiles.allow_shared_import,
            "max_profiles": cfg.tools.worker_profiles.max_profiles,
        },
        "data_rsi": {
            "enabled": cfg.tools.data_rsi.enabled,
            "schedule_kind": cfg.tools.data_rsi.schedule_kind,
            "schedule_expr": cfg.tools.data_rsi.schedule_expr,
            "window_days": cfg.tools.data_rsi.window_days,
            "min_cluster_failures": cfg.tools.data_rsi.min_cluster_failures,
            "max_candidates_per_run": cfg.tools.data_rsi.max_candidates_per_run,
            "output_path": cfg.tools.data_rsi.output_path,
            "use_llm": cfg.tools.data_rsi.use_llm,
        },
        "shortcuts": {
            "ptt_hotkey": cfg.shortcuts.ptt_hotkey,
            "chat_input_hotkey": cfg.shortcuts.chat_input_hotkey,
            "cancel_hotkey": cfg.shortcuts.cancel_hotkey,
            "toggle_dock_hotkey": cfg.shortcuts.toggle_dock_hotkey,
            "settings_hotkey": cfg.shortcuts.settings_hotkey,
        },
        "deepseek": {
            "thinking": cfg.deepseek.thinking,
            "reasoning_effort": cfg.deepseek.reasoning_effort,
            "native_web_tools": cfg.deepseek.native_web_tools,
            "safety_check": cfg.deepseek.safety_check,
            "user_id": cfg.deepseek.user_id,
        },
        "gemini": {
            "thinking_level": cfg.gemini.thinking_level,
            "google_search": cfg.gemini.google_search,
            "url_context": cfg.gemini.url_context,
        },
        "stepfun": {
            "reasoning_effort": cfg.stepfun.reasoning_effort,
        },
        "providers": {
            pname: {
                "name": prov.name,
                "label": prov.label,
                "protocol": prov.protocol,
                "base_url": prov.base_url,
                "auth_required": prov.auth_required,
                "has_key": bool(prov.api_key and prov.auth_required),
                "key_masked": mask_secret(prov.api_key) if (prov.auth_required and prov.api_key) else "",
                "models": list(prov.models),
                "model_capabilities": {
                    model_id: cfg.model_capabilities.get(f"{pname}/{model_id}", {})
                    for model_id in prov.models
                    if cfg.model_capabilities.get(f"{pname}/{model_id}")
                },
            }
            for pname, prov in cfg.providers.items()
        },
        "model_routing": {
            "chat": {
                "provider": cfg.model_routing.chat.provider,
                "model": cfg.model_routing.chat.model,
                "fallback_slots": list(cfg.model_routing.chat.fallback_slots),
                "extra": cfg.model_routing.chat.extra,
            },
            "vision_ocr": {
                "provider": cfg.model_routing.vision_ocr.provider,
                "model": cfg.model_routing.vision_ocr.model,
                "fallback_slots": list(cfg.model_routing.vision_ocr.fallback_slots),
                "extra": cfg.model_routing.vision_ocr.extra,
            },
            "fast_utility": {
                "provider": cfg.model_routing.fast_utility.provider,
                "model": cfg.model_routing.fast_utility.model,
                "fallback_slots": list(cfg.model_routing.fast_utility.fallback_slots),
                "extra": cfg.model_routing.fast_utility.extra,
            },
            "worker": {
                "provider": cfg.model_routing.worker.provider,
                "model": cfg.model_routing.worker.model,
                "fallback_slots": list(cfg.model_routing.worker.fallback_slots),
                "extra": cfg.model_routing.worker.extra,
            },
            "worker_planner": {
                "provider": cfg.model_routing.worker_planner.provider,
                "model": cfg.model_routing.worker_planner.model,
                "fallback_slots": list(cfg.model_routing.worker_planner.fallback_slots),
                "extra": cfg.model_routing.worker_planner.extra,
            },
            "worker_critic": {
                "provider": cfg.model_routing.worker_critic.provider,
                "model": cfg.model_routing.worker_critic.model,
                "fallback_slots": list(cfg.model_routing.worker_critic.fallback_slots),
                "extra": cfg.model_routing.worker_critic.extra,
            },
            "decision": {
                "provider": cfg.model_routing.decision.provider,
                "model": cfg.model_routing.decision.model,
                "fallback_slots": list(cfg.model_routing.decision.fallback_slots),
                "extra": cfg.model_routing.decision.extra,
            },
            "image_gen": {
                "provider": cfg.model_routing.image_gen.provider,
                "model": cfg.model_routing.image_gen.model,
                "fallback_slots": list(cfg.model_routing.image_gen.fallback_slots),
                "extra": cfg.model_routing.image_gen.extra,
            },
            "asr": {
                "provider": cfg.model_routing.asr.provider,
                "model": cfg.model_routing.asr.model,
                "fallback_slots": list(cfg.model_routing.asr.fallback_slots),
                "extra": cfg.model_routing.asr.extra,
            },
            "tts": {
                "provider": cfg.model_routing.tts.provider,
                "model": cfg.model_routing.tts.model,
                "voice": cfg.model_routing.tts.voice,
                "fallback_slots": list(cfg.model_routing.tts.fallback_slots),
                "extra": cfg.model_routing.tts.extra,
            },
            "retry_max_attempts": cfg.model_routing.retry_max_attempts,
            "retry_base_delay_sec": cfg.model_routing.retry_base_delay_sec,
            "retry_max_delay_sec": cfg.model_routing.retry_max_delay_sec,
            "fallback_routes": {
                k: list(v) for k, v in (cfg.model_routing.fallback_routes or {}).items()
            },
        },
    }


def resolve_writable_config_path(explicit_path: Optional[Path] = None) -> Path:
    if explicit_path is not None:
        return explicit_path
    env_path = os.environ.get("QIMINGXING_CONFIG")
    if env_path:
        return Path(env_path)
    return _REPO_ROOT / "config.yaml"


def _load_raw_yaml_for_edit(target: Path) -> Dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw: Dict[str, Any] = {}
    if target.exists():
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    elif (_REPO_ROOT / "config.example.yaml").exists():
        raw = yaml.safe_load((_REPO_ROOT / "config.example.yaml").read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, dict) else {}


def _write_yaml_atomic_0600(raw: Dict[str, Any], target: Path) -> AppConfig:
    tmp_path = target.with_suffix(".yaml.tmp")
    dumped = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    tmp_path.write_text(dumped, encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return load_config(target)


def get_sanitized_mcp_servers(cfg: AppConfig) -> List[Dict[str, Any]]:
    """Export configured MCP servers with header/env secrets masked cleanly."""
    items: List[Dict[str, Any]] = []
    for srv in cfg.mcp_servers:
        items.append(
            {
                "name": srv.name,
                "enabled": srv.enabled,
                "transport": srv.transport,
                "command": srv.command,
                "args": list(srv.args),
                "env": {k: mask_secret(v) for k, v in srv.env.items()},
                "url": srv.url,
                "headers": {k: mask_secret(v) for k, v in srv.headers.items()},
                "safe_tools": list(srv.safe_tools),
                "auth_mode": srv.auth_mode,
                "timeout_sec": srv.timeout_sec,
                "startup_timeout_sec": srv.startup_timeout_sec,
            }
        )
    return items


def upsert_mcp_server_in_yaml(
    server_data: Dict[str, Any],
    *,
    config_path: Optional[Path] = None,
) -> AppConfig:
    """Create or update an MCP server definition in `config.yaml` (0600)."""
    name = str(server_data.get("name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
        raise ValueError("MCP 名称仅支持 1–48 位字母、数字、下划线或短横线")

    transport = str(server_data.get("transport") or "streamable_http").strip().lower()
    if transport not in ("stdio", "sse", "streamable_http"):
        raise ValueError(f"不支持的 transport: {transport}")

    auth_mode = str(server_data.get("auth_mode") or "none").strip().lower()
    if auth_mode not in ("none", "oauth"):
        raise ValueError(f"不支持的 auth_mode: {auth_mode}")

    url = str(server_data.get("url") or "").strip()
    command = str(server_data.get("command") or "").strip()
    if transport in ("sse", "streamable_http"):
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("远程 MCP 必须填写以 http:// 或 https:// 开头的 URL")
    elif not command:
        raise ValueError("stdio 模式必须填写本地启动命令 command")

    raw_args = server_data.get("args")
    if isinstance(raw_args, str):
        args = [a for a in raw_args.split() if a]
    elif isinstance(raw_args, list):
        args = [str(a).strip() for a in raw_args if str(a).strip()]
    else:
        args = []

    raw_safe = server_data.get("safe_tools")
    if isinstance(raw_safe, str):
        safe_tools = [t.strip() for t in re.split(r"[,;\s]+", raw_safe) if t.strip()]
    elif isinstance(raw_safe, list):
        safe_tools = [str(t).strip() for t in raw_safe if str(t).strip()]
    else:
        safe_tools = []

    target = resolve_writable_config_path(config_path)
    raw = _load_raw_yaml_for_edit(target)
    servers_raw = raw.setdefault("mcp_servers", [])
    if not isinstance(servers_raw, list):
        servers_raw = []
        raw["mcp_servers"] = servers_raw

    existing: Dict[str, Any] = {}
    existing_idx = -1
    for idx, entry in enumerate(servers_raw):
        if isinstance(entry, dict) and str(entry.get("name") or "").strip() == name:
            existing = entry
            existing_idx = idx
            break

    def _merge_kv(incoming: Any, prev_map: Any) -> Dict[str, str]:
        prev_dict = prev_map if isinstance(prev_map, dict) else {}
        if not isinstance(incoming, dict):
            return {str(k): str(v) for k, v in prev_dict.items()}
        out: Dict[str, str] = {}
        for k_raw, v_raw in incoming.items():
            k = str(k_raw).strip()
            v = str(v_raw or "").strip()
            if not k:
                continue
            if _is_masked_placeholder(v):
                if k in prev_dict and str(prev_dict[k]).strip():
                    out[k] = str(prev_dict[k])
            else:
                out[k] = v
        return out

    new_entry: Dict[str, Any] = {
        "name": name,
        "enabled": bool(server_data.get("enabled", True)),
        "transport": transport,
        "auth_mode": auth_mode,
        "url": url if transport in ("sse", "streamable_http") else "",
        "command": command if transport == "stdio" else "",
        "args": args if transport == "stdio" else [],
        "safe_tools": safe_tools,
        "headers": _merge_kv(server_data.get("headers"), existing.get("headers")),
        "env": _merge_kv(server_data.get("env"), existing.get("env")),
        "timeout_sec": float(server_data.get("timeout_sec") or existing.get("timeout_sec") or 30.0),
        "startup_timeout_sec": float(
            server_data.get("startup_timeout_sec") or existing.get("startup_timeout_sec") or 20.0
        ),
    }

    if existing_idx >= 0:
        servers_raw[existing_idx] = new_entry
    else:
        servers_raw.append(new_entry)
    return _write_yaml_atomic_0600(raw, target)


def delete_mcp_server_in_yaml(
    server_name: str,
    *,
    config_path: Optional[Path] = None,
) -> AppConfig:
    """Remove an MCP server definition from `config.yaml` (0600)."""
    target_name = str(server_name or "").strip()
    target = resolve_writable_config_path(config_path)
    raw = _load_raw_yaml_for_edit(target)
    servers_raw = raw.get("mcp_servers")
    if isinstance(servers_raw, list):
        raw["mcp_servers"] = [
            entry
            for entry in servers_raw
            if not (isinstance(entry, dict) and str(entry.get("name") or "").strip() == target_name)
        ]
    return _write_yaml_atomic_0600(raw, target)


def save_settings_to_yaml(
    updates: Dict[str, Any],
    *,
    config_path: Optional[Path] = None,
) -> AppConfig:
    """Safely update user config YAML (`config.yaml`) with 0600 permissions and reload AppConfig."""
    target = resolve_writable_config_path(config_path)
    raw = _load_raw_yaml_for_edit(target)

    profiles_raw = raw.setdefault("profiles", {})
    if not isinstance(profiles_raw, dict):
        profiles_raw = {}
        raw["profiles"] = profiles_raw

    # 1. Shared DeepSeek key shortcut (updates DeepSeek profiles + OCR + web_search + audio)
    shared_ds_key = str(updates.get("shared_deepseek_api_key") or "").strip()
    if shared_ds_key and not _is_masked_placeholder(shared_ds_key):
        for pname, pdict in profiles_raw.items():
            if isinstance(pdict, dict):
                base_u = str(pdict.get("base_url") or "").lower()
                prov = str(pdict.get("provider") or "").lower()
                if prov != "mock" and ("deepseek" in base_u or "deepseek" in str(pname).lower()):
                    pdict["api_key"] = shared_ds_key
        ocr_sec = raw.setdefault("ocr", {})
        if isinstance(ocr_sec, dict):
            ocr_sec["api_key"] = shared_ds_key
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            ws_sec = tools_sec.setdefault("web_search", {})
            if isinstance(ws_sec, dict):
                ws_sec["api_key"] = shared_ds_key
        audio_sec = raw.setdefault("audio", {})
        if isinstance(audio_sec, dict):
            asr_sec = audio_sec.setdefault("asr", {})
            tts_sec = audio_sec.setdefault("tts", {})
            if isinstance(asr_sec, dict):
                asr_sec["api_key"] = shared_ds_key
            if isinstance(tts_sec, dict):
                tts_sec["api_key"] = shared_ds_key

    # 2. Per-profile updates (empty api_key preserves existing secret)
    prof_updates = updates.get("profiles")
    if isinstance(prof_updates, dict):
        for pname, patch in prof_updates.items():
            if not isinstance(patch, dict):
                continue
            cur = profiles_raw.get(pname)
            if not isinstance(cur, dict):
                cur = {"label": str(patch.get("label") or pname), "provider": str(patch.get("provider") or "openai_compatible")}
                profiles_raw[pname] = cur
            for field_name in ("label", "provider", "model", "base_url"):
                if field_name in patch and patch[field_name] is not None:
                    val_str = str(patch[field_name]).strip()
                    if val_str:
                        cur[field_name] = val_str
            if "supports_vision" in patch and patch["supports_vision"] is not None:
                cur["supports_vision"] = bool(patch["supports_vision"])
            new_key = str(patch.get("api_key") or "").strip()
            if new_key and not _is_masked_placeholder(new_key):
                cur["api_key"] = new_key

    # 3. Active default profile
    req_def = str(updates.get("default_profile") or "").strip()
    if req_def and req_def in profiles_raw:
        raw["default_profile"] = req_def

    # 4. Audio settings
    audio_up = updates.get("audio")
    if isinstance(audio_up, dict):
        audio_sec = raw.setdefault("audio", {})
        if not isinstance(audio_sec, dict):
            audio_sec = {}
            raw["audio"] = audio_sec
        if "enabled" in audio_up:
            audio_sec["enabled"] = bool(audio_up["enabled"])
        for sub_key in ("asr", "tts", "ptt"):
            sub_up = audio_up.get(sub_key)
            if isinstance(sub_up, dict):
                sub_sec = audio_sec.setdefault(sub_key, {})
                if not isinstance(sub_sec, dict):
                    sub_sec = {}
                    audio_sec[sub_key] = sub_sec
                for k, v in sub_up.items():
                    if k == "api_key":
                        kval = str(v or "").strip()
                        if kval and not _is_masked_placeholder(kval):
                            sub_sec["api_key"] = kval
                    elif v is not None:
                        sub_sec[k] = v

    # 5. Privacy mode
    priv_up = updates.get("privacy")
    if isinstance(priv_up, dict) and "default_mode" in priv_up:
        mode_str = str(priv_up["default_mode"]).strip().lower()
        if mode_str in ("off", "meta_only", "full_on_demand"):
            priv_sec = raw.setdefault("privacy", {})
            if isinstance(priv_sec, dict):
                priv_sec["default_mode"] = mode_str

    # 6. Batch context & Godot preferences
    batch_up = updates.get("batch_context")
    if isinstance(batch_up, dict):
        batch_sec = raw.setdefault("batch_context", {})
        if isinstance(batch_sec, dict):
            if "inbox_dir" in batch_up and str(batch_up["inbox_dir"]).strip():
                batch_sec["inbox_dir"] = str(batch_up["inbox_dir"]).strip()
            if "max_paths" in batch_up and batch_up["max_paths"] is not None:
                batch_sec["max_paths"] = max(10, int(batch_up["max_paths"]))
            if "max_tree_depth" in batch_up and batch_up["max_tree_depth"] is not None:
                batch_sec["max_tree_depth"] = max(1, int(batch_up["max_tree_depth"]))

    godot_up = updates.get("godot")
    if isinstance(godot_up, dict):
        godot_sec = raw.setdefault("godot", {})
        if isinstance(godot_sec, dict):
            for k in ("auto_hide_on_capture", "earcons_enabled"):
                if k in godot_up:
                    godot_sec[k] = bool(godot_up[k])
            if "ambient_duck_db" in godot_up and godot_up["ambient_duck_db"] is not None:
                godot_sec["ambient_duck_db"] = float(godot_up["ambient_duck_db"])

    ui_up = updates.get("ui")
    if isinstance(ui_up, dict):
        ui_sec = raw.setdefault("ui", {})
        if isinstance(ui_sec, dict):
            for k in ("avatar_enabled", "roam", "earcons", "ambient"):
                if k in ui_up:
                    ui_sec[k] = bool(ui_up[k])
            if "avatar_scale" in ui_up and ui_up["avatar_scale"] is not None:
                ui_sec["avatar_scale"] = max(0.5, min(1.5, float(ui_up["avatar_scale"])))
            if "earcons" in ui_sec:
                godot_sec = raw.setdefault("godot", {})
                if isinstance(godot_sec, dict):
                    godot_sec["earcons_enabled"] = bool(ui_sec["earcons"])

    bg_up = updates.get("background_tasks")
    if isinstance(bg_up, dict):
        bg_sec = raw.setdefault("background_tasks", {})
        if isinstance(bg_sec, dict):
            if "enabled" in bg_up:
                bg_sec["enabled"] = bool(bg_up["enabled"])
            if "max_concurrency" in bg_up and bg_up["max_concurrency"] is not None:
                bg_sec["max_concurrency"] = max(1, int(bg_up["max_concurrency"]))
            if "max_steps" in bg_up and bg_up["max_steps"] is not None:
                bg_sec["max_steps"] = max(1, int(bg_up["max_steps"]))
            if "timeout_sec" in bg_up and bg_up["timeout_sec"] is not None:
                bg_sec["timeout_sec"] = max(10, int(bg_up["timeout_sec"]))
            if "auto_resume_on_restart" in bg_up:
                bg_sec["auto_resume_on_restart"] = bool(bg_up["auto_resume_on_restart"])
            if "watchdog_enabled" in bg_up:
                bg_sec["watchdog_enabled"] = bool(bg_up["watchdog_enabled"])
            if "watchdog_interval_sec" in bg_up and bg_up["watchdog_interval_sec"] is not None:
                bg_sec["watchdog_interval_sec"] = max(5, int(bg_up["watchdog_interval_sec"]))
            if "watchdog_stall_sec" in bg_up and bg_up["watchdog_stall_sec"] is not None:
                bg_sec["watchdog_stall_sec"] = max(30, int(bg_up["watchdog_stall_sec"]))
            if "watchdog_max_nudges" in bg_up and bg_up["watchdog_max_nudges"] is not None:
                bg_sec["watchdog_max_nudges"] = max(0, min(5, int(bg_up["watchdog_max_nudges"])))
            for flag in (
                "plan_enabled",
                "critic_enabled",
                "parallel_readonly_tools",
            ):
                if flag in bg_up:
                    bg_sec[flag] = bool(bg_up[flag])

    experimental_up = updates.get("experimental")
    if isinstance(experimental_up, dict):
        experimental_sec = raw.setdefault("experimental", {})
        if isinstance(experimental_sec, dict) and "lean_harness" in experimental_up:
            experimental_sec["lean_harness"] = bool(experimental_up["lean_harness"])

    # 6b-2. System One / Wiki / sandbox / skill learning toggles
    decision_up = updates.get("decision")
    if isinstance(decision_up, dict):
        dec_sec = raw.setdefault("decision", {})
        if isinstance(dec_sec, dict):
            if "enabled" in decision_up:
                dec_sec["enabled"] = bool(decision_up["enabled"])
            if "timeout_sec" in decision_up and decision_up["timeout_sec"] is not None:
                dec_sec["timeout_sec"] = max(1.0, min(30.0, float(decision_up["timeout_sec"])))
            for key in (
                "watchdog_min_confidence",
                "recall_min_noul",
                "critic_fastpass_noul",
                "critic_fastpass_score",
            ):
                if key in decision_up and decision_up[key] is not None:
                    val = float(decision_up[key])
                    if key == "critic_fastpass_score":
                        dec_sec[key] = max(0.0, min(5.0, val))
                    else:
                        dec_sec[key] = max(0.0, min(1.0, val))

    wiki_up = updates.get("wiki")
    if isinstance(wiki_up, dict):
        wiki_sec = raw.setdefault("wiki", {})
        if isinstance(wiki_sec, dict):
            if "enabled" in wiki_up:
                wiki_sec["enabled"] = bool(wiki_up["enabled"])
            if "auto_compile_enabled" in wiki_up:
                wiki_sec["auto_compile_enabled"] = bool(wiki_up["auto_compile_enabled"])
            root_dir = str(wiki_up.get("root_dir") or "").strip()
            if root_dir:
                wiki_sec["root_dir"] = root_dir
            for key in ("read_min_noul", "write_min_noul", "journal_min_noul"):
                if key in wiki_up and wiki_up[key] is not None:
                    wiki_sec[key] = max(0.0, min(1.0, float(wiki_up[key])))

    sandbox_up = updates.get("python_sandbox")
    if isinstance(sandbox_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            sb_sec = tools_sec.setdefault("python_sandbox", {})
            if isinstance(sb_sec, dict):
                if "enabled" in sandbox_up:
                    sb_sec["enabled"] = bool(sandbox_up["enabled"])
                if "use_seatbelt" in sandbox_up:
                    sb_sec["use_seatbelt"] = bool(sandbox_up["use_seatbelt"])
                for key, floor, ceiling in (
                    ("timeout_sec", 1, 600),
                    ("max_timeout_sec", 1, 600),
                    ("max_memory_mb", 64, 16384),
                ):
                    if key in sandbox_up and sandbox_up[key] is not None:
                        sb_sec[key] = max(floor, min(ceiling, int(sandbox_up[key])))
                if (
                    "max_output_bytes" in sandbox_up
                    and sandbox_up["max_output_bytes"] is not None
                ):
                    sb_sec["max_output_bytes"] = max(
                        1024, int(sandbox_up["max_output_bytes"])
                    )
                if (
                    "max_stdout_chars" in sandbox_up
                    and sandbox_up["max_stdout_chars"] is not None
                ):
                    sb_sec["max_stdout_chars"] = max(
                        500, int(sandbox_up["max_stdout_chars"])
                    )

    skills_up = updates.get("skills")
    if isinstance(skills_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            sk_sec = tools_sec.setdefault("skills", {})
            if isinstance(sk_sec, dict):
                if "auto_learn" in skills_up:
                    sk_sec["auto_learn"] = bool(skills_up["auto_learn"])
                if "pack_filter_enabled" in skills_up:
                    sk_sec["pack_filter_enabled"] = bool(
                        skills_up["pack_filter_enabled"]
                    )
                if (
                    "max_recalled_skills" in skills_up
                    and skills_up["max_recalled_skills"] is not None
                ):
                    sk_sec["max_recalled_skills"] = max(
                        0, min(8, int(skills_up["max_recalled_skills"]))
                    )
                if "min_score" in skills_up and skills_up["min_score"] is not None:
                    sk_sec["min_score"] = max(
                        0.0, min(1.0, float(skills_up["min_score"]))
                    )
                learn_profile = str(skills_up.get("learn_profile") or "").strip()
                if learn_profile:
                    sk_sec["learn_profile"] = learn_profile

    compat_up = updates.get("compat_skills")
    if isinstance(compat_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            cs_sec = tools_sec.setdefault("compat_skills", {})
            if isinstance(cs_sec, dict):
                if "enabled" in compat_up:
                    cs_sec["enabled"] = bool(compat_up["enabled"])
                if "extra_readonly_roots" in compat_up and isinstance(
                    compat_up["extra_readonly_roots"], list
                ):
                    cs_sec["extra_readonly_roots"] = list(
                        dict.fromkeys(
                            str(item).strip()
                            for item in compat_up["extra_readonly_roots"]
                            if str(item).strip()
                        )
                    )
                if "disabled_skill_ids" in compat_up and isinstance(
                    compat_up["disabled_skill_ids"], list
                ):
                    cs_sec["disabled_skill_ids"] = list(
                        dict.fromkeys(
                            str(item).strip()
                            for item in compat_up["disabled_skill_ids"]
                            if str(item).strip()
                        )
                    )

    plugin_store_up = updates.get("plugin_store")
    if isinstance(plugin_store_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            store_sec = tools_sec.setdefault("plugin_store", {})
            if isinstance(store_sec, dict):
                if "enabled" in plugin_store_up:
                    store_sec["enabled"] = bool(plugin_store_up["enabled"])
                for key, floor, ceiling in (
                    ("cache_ttl_sec", 0, None),
                    ("max_catalog_bytes", 1024, 16 * 1024 * 1024),
                    ("max_package_bytes", 4096, 128 * 1024 * 1024),
                ):
                    if key in plugin_store_up and plugin_store_up[key] is not None:
                        value = max(floor, int(plugin_store_up[key]))
                        store_sec[key] = value if ceiling is None else min(ceiling, value)

    external_up = updates.get("external_skills")
    if isinstance(external_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            ext_sec = tools_sec.setdefault("external_skills", {})
            if isinstance(ext_sec, dict):
                for key in ("enabled", "allow_tier_b", "security_critic_enabled"):
                    if key in external_up:
                        ext_sec[key] = bool(external_up[key])
                if "root_dir" in external_up:
                    root_dir = str(external_up.get("root_dir") or "").strip()
                    if root_dir:
                        ext_sec["root_dir"] = root_dir
                for key, floor in (
                    ("max_file_bytes", 1024),
                    ("max_total_bytes", 4096),
                    ("max_files", 1),
                    ("auto_promote_after_uses", 1),
                    ("overlay_update_every", 1),
                ):
                    if key in external_up and external_up[key] is not None:
                        ext_sec[key] = max(floor, int(external_up[key]))
                if "max_overlay_items" in external_up and external_up["max_overlay_items"] is not None:
                    ext_sec["max_overlay_items"] = max(
                        1, min(10, int(external_up["max_overlay_items"]))
                    )
                if isinstance(external_up.get("trusted_sources"), list):
                    ext_sec["trusted_sources"] = [
                        str(item).strip().rstrip("/")
                        for item in external_up["trusted_sources"]
                        if str(item).strip()
                    ]

    worker_profiles_up = updates.get("worker_profiles")
    if isinstance(worker_profiles_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            wp_sec = tools_sec.setdefault("worker_profiles", {})
            if isinstance(wp_sec, dict):
                for key in ("enabled", "allow_shared_import"):
                    if key in worker_profiles_up:
                        wp_sec[key] = bool(worker_profiles_up[key])
                for key in ("root_dir", "default_profile_id"):
                    value = str(worker_profiles_up.get(key) or "").strip()
                    if value or key == "default_profile_id":
                        wp_sec[key] = value
                if (
                    "max_profiles" in worker_profiles_up
                    and worker_profiles_up["max_profiles"] is not None
                ):
                    wp_sec["max_profiles"] = max(
                        1,
                        min(1000, int(worker_profiles_up["max_profiles"])),
                    )

    data_rsi_up = updates.get("data_rsi")
    if isinstance(data_rsi_up, dict):
        tools_sec = raw.setdefault("tools", {})
        if isinstance(tools_sec, dict):
            dr_sec = tools_sec.setdefault("data_rsi", {})
            if isinstance(dr_sec, dict):
                for key in ("enabled", "use_llm"):
                    if key in data_rsi_up:
                        dr_sec[key] = bool(data_rsi_up[key])
                if "schedule_kind" in data_rsi_up:
                    sk = str(data_rsi_up["schedule_kind"] or "daily").strip().lower()
                    if sk in ("daily", "interval"):
                        dr_sec["schedule_kind"] = sk
                for key in ("schedule_expr", "output_path"):
                    if key in data_rsi_up:
                        val = str(data_rsi_up.get(key) or "").strip()
                        if val:
                            dr_sec[key] = val
                for key, floor, ceiling in (
                    ("window_days", 1, 365),
                    ("min_cluster_failures", 1, 50),
                    ("max_candidates_per_run", 1, 20),
                ):
                    if key in data_rsi_up and data_rsi_up[key] is not None:
                        dr_sec[key] = max(floor, min(ceiling, int(data_rsi_up[key])))

    browser_up = updates.get("browser")
    if isinstance(browser_up, dict):
        browser_sec = raw.setdefault("browser", {})
        if isinstance(browser_sec, dict):
            if "cdp_endpoint" in browser_up:
                endpoint = str(browser_up.get("cdp_endpoint") or "").strip()
                if endpoint:
                    browser_sec["cdp_endpoint"] = endpoint
            if "headless" in browser_up:
                browser_sec["headless"] = bool(browser_up["headless"])
            if "channel" in browser_up:
                channel = str(browser_up.get("channel") or "").strip()
                if channel:
                    browser_sec["channel"] = channel

    shortcuts_up = updates.get("shortcuts")
    if isinstance(shortcuts_up, dict):
        sc_sec = raw.setdefault("shortcuts", {})
        if isinstance(sc_sec, dict):
            for k in (
                "ptt_hotkey",
                "chat_input_hotkey",
                "cancel_hotkey",
                "toggle_dock_hotkey",
                "settings_hotkey",
            ):
                if k in shortcuts_up and shortcuts_up[k] is not None:
                    sc_sec[k] = str(shortcuts_up[k]).strip().lower()
            if "ptt_hotkey" in sc_sec:
                audio_sec = raw.setdefault("audio", {})
                if isinstance(audio_sec, dict):
                    ptt_sec = audio_sec.setdefault("ptt", {})
                    if isinstance(ptt_sec, dict):
                        ptt_sec["hotkey"] = sc_sec["ptt_hotkey"]
    elif isinstance(audio_up, dict) and isinstance(audio_up.get("ptt"), dict):
        if "hotkey" in audio_up["ptt"] and audio_up["ptt"]["hotkey"] is not None:
            sc_sec = raw.setdefault("shortcuts", {})
            if isinstance(sc_sec, dict):
                sc_sec["ptt_hotkey"] = str(audio_up["ptt"]["hotkey"]).strip().lower()

    # 6b. DeepSeek-specific chat features
    ds_up = updates.get("deepseek")
    if isinstance(ds_up, dict):
        ds_sec = raw.setdefault("deepseek", {})
        if isinstance(ds_sec, dict):
            if "thinking" in ds_up:
                val = str(ds_up["thinking"] or "auto").strip().lower()
                if val in ("auto", "enabled", "disabled"):
                    ds_sec["thinking"] = val
            if "reasoning_effort" in ds_up:
                val = str(ds_up["reasoning_effort"] or "").strip().lower()
                if val in ("", "low", "high", "max"):
                    ds_sec["reasoning_effort"] = val
            for key in ("native_web_tools", "safety_check"):
                if key in ds_up:
                    ds_sec[key] = bool(ds_up[key])
            if "user_id" in ds_up:
                uid = re.sub(
                    r"[^A-Za-z0-9_-]", "", str(ds_up["user_id"] or "").strip()
                )[:512]
                ds_sec["user_id"] = uid

    # 6c. Gemini-specific chat features
    gem_up = updates.get("gemini")
    if isinstance(gem_up, dict):
        gem_sec = raw.setdefault("gemini", {})
        if isinstance(gem_sec, dict):
            if "thinking_level" in gem_up:
                val = str(gem_up["thinking_level"] or "auto").strip().lower()
                if val in ("auto", "low", "medium", "high", "xhigh"):
                    gem_sec["thinking_level"] = val
            for key in ("google_search", "url_context"):
                if key in gem_up:
                    gem_sec[key] = bool(gem_up[key])

    # 6d. StepFun-specific reasoning controls
    step_up = updates.get("stepfun")
    if isinstance(step_up, dict):
        step_sec = raw.setdefault("stepfun", {})
        if isinstance(step_sec, dict) and "reasoning_effort" in step_up:
            val = str(step_up["reasoning_effort"] or "").strip().lower()
            if val in ("", "low", "medium", "high", "xhigh", "max"):
                step_sec["reasoning_effort"] = val

    # 6e. Image search provider
    img_up = updates.get("image_search")
    if isinstance(img_up, dict):
        img_sec = raw.setdefault("tools", {}).setdefault("image_search", {})
        if isinstance(img_sec, dict):
            if "enabled" in img_up:
                img_sec["enabled"] = bool(img_up["enabled"])
            if "provider" in img_up:
                provider = str(img_up["provider"] or "auto").strip().lower()
                if provider in ("auto", "tavily", "wikimedia", "openverse"):
                    img_sec["provider"] = provider
            if "max_results" in img_up and img_up["max_results"] is not None:
                img_sec["max_results"] = max(1, min(8, int(img_up["max_results"])))
            new_key = str(img_up.get("api_key") or "").strip()
            if new_key and not _is_masked_placeholder(new_key):
                img_sec["api_key"] = new_key

    # 6f. Web search multi-backend provider (deepseek | tavily | auto)
    ws_up = updates.get("web_search")
    if isinstance(ws_up, dict):
        ws_sec = raw.setdefault("tools", {}).setdefault("web_search", {})
        if isinstance(ws_sec, dict):
            if "enabled" in ws_up:
                ws_sec["enabled"] = bool(ws_up["enabled"])
            if "provider" in ws_up:
                provider = str(ws_up["provider"] or "deepseek").strip().lower()
                if provider in ("auto", "deepseek", "tavily"):
                    ws_sec["provider"] = provider
            if "base_url" in ws_up and ws_up["base_url"]:
                ws_sec["base_url"] = str(ws_up["base_url"]).strip().rstrip("/")
            if "tavily_base_url" in ws_up and ws_up["tavily_base_url"]:
                ws_sec["tavily_base_url"] = str(ws_up["tavily_base_url"]).strip().rstrip("/")
            if "browser_fallback" in ws_up:
                ws_sec["browser_fallback"] = bool(ws_up["browser_fallback"])
            if "fallback_order" in ws_up and isinstance(ws_up["fallback_order"], list):
                ws_sec["fallback_order"] = [
                    str(item).strip().lower()
                    for item in ws_up["fallback_order"]
                    if str(item).strip().lower() in ("deepseek", "tavily")
                ]
            new_ws_key = str(ws_up.get("api_key") or "").strip()
            if new_ws_key and not _is_masked_placeholder(new_ws_key):
                ws_sec["api_key"] = new_ws_key
            new_tavily_key = str(ws_up.get("tavily_api_key") or "").strip()
            if new_tavily_key and not _is_masked_placeholder(new_tavily_key):
                ws_sec["tavily_api_key"] = new_tavily_key

    # 7. Providers pool & 5-slot model routing (preserving masked placeholders & 0600 secrets)
    prov_updates = updates.get("providers")
    if isinstance(prov_updates, dict) or isinstance(updates.get("model_routing"), dict):
        provs_raw = raw.setdefault("providers", {})
        if not isinstance(provs_raw, dict):
            provs_raw = {}
            raw["providers"] = provs_raw
        for spec in DEFAULT_PROVIDER_SPECS:
            sp_name = str(spec["name"])
            if sp_name not in provs_raw:
                provs_raw[sp_name] = {
                    "label": str(spec["label"]),
                    "protocol": str(spec["protocol"]),
                    "base_url": str(spec["base_url"]),
                    "auth_required": bool(spec.get("auth_required", True)),
                    "models": list(spec.get("models", [])),
                }
                if sp_name == "local_ollama":
                    provs_raw[sp_name]["api_key"] = "ollama"
                elif sp_name == "deepseek":
                    # Preserve legacy deepseek key when initializing providers block
                    legacy_ocr_k = str((raw.get("ocr") or {}).get("api_key") or "")
                    if legacy_ocr_k:
                        provs_raw[sp_name]["api_key"] = legacy_ocr_k

        if isinstance(prov_updates, dict):
            for pid_raw, patch in prov_updates.items():
                pid = str(pid_raw or "").strip()
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) or not isinstance(patch, dict):
                    continue
                if bool(patch.get("delete")):
                    provs_raw.pop(pid, None)
                    continue
                cur_p = provs_raw.get(pid)
                if not isinstance(cur_p, dict):
                    cur_p = {"label": pid, "protocol": "openai_compatible"}
                    provs_raw[pid] = cur_p
                for fk in ("label", "protocol", "base_url"):
                    if fk in patch and patch[fk] is not None:
                        v_s = str(patch[fk]).strip()
                        if v_s:
                            cur_p[fk] = v_s.rstrip("/") if fk == "base_url" else v_s
                local_p = is_local_provider(
                    pid, str(cur_p.get("base_url") or ""), str(cur_p.get("protocol") or "")
                )
                cur_p["auth_required"] = bool(patch.get("auth_required", not local_p))
                if isinstance(patch.get("models"), list):
                    cur_p["models"] = [str(m).strip() for m in patch["models"] if str(m).strip()]
                new_pk = str(patch.get("api_key") or "").strip()
                if new_pk and not _is_masked_placeholder(new_pk):
                    cur_p["api_key"] = new_pk
                    if pid == "deepseek":
                        for pname, pdict in profiles_raw.items():
                            if isinstance(pdict, dict) and "deepseek" in str(pdict.get("base_url") or "").lower():
                                pdict["api_key"] = new_pk
                        if isinstance(raw.get("ocr"), dict):
                            raw["ocr"]["api_key"] = new_pk

    if shared_ds_key and not _is_masked_placeholder(shared_ds_key):
        provs_raw = raw.setdefault("providers", {})
        if isinstance(provs_raw, dict) and isinstance(provs_raw.get("deepseek"), dict):
            provs_raw["deepseek"]["api_key"] = shared_ds_key

    routing_up = updates.get("model_routing")
    if isinstance(routing_up, dict):
        provs_raw = raw.get("providers") or {}
        mr_raw = raw.setdefault("model_routing", {})
        if not isinstance(mr_raw, dict):
            mr_raw = {}
            raw["model_routing"] = mr_raw
        for slot_k in (
            "chat",
            "vision_ocr",
            "fast_utility",
            "asr",
            "tts",
            "worker",
            "worker_planner",
            "worker_critic",
            "decision",
            "image_gen",
        ):
            su = routing_up.get(slot_k)
            if not isinstance(su, dict):
                continue
            p_id = str(su.get("provider") or "").strip()
            m_id = str(su.get("model") or "").strip()
            if slot_k in (
                "worker",
                "worker_planner",
                "worker_critic",
                "decision",
                "image_gen",
            ) and not p_id and not m_id:
                # Empty optional slot means "auto/default"; remove the override
                # instead of preserving stale values.
                mr_raw.pop(slot_k, None)
                continue
            entry: Dict[str, Any] = {}
            if p_id:
                entry["provider"] = p_id
            elif isinstance(mr_raw.get(slot_k), dict):
                entry["provider"] = str(mr_raw[slot_k].get("provider") or "deepseek")
            if m_id:
                entry["model"] = m_id
            elif isinstance(mr_raw.get(slot_k), dict):
                entry["model"] = str(mr_raw[slot_k].get("model") or "")
            if slot_k == "tts":
                voice_val = str(su.get("voice") or "").strip()
                if voice_val:
                    entry["voice"] = voice_val
                elif isinstance(mr_raw.get("tts"), dict) and mr_raw["tts"].get("voice"):
                    entry["voice"] = str(mr_raw["tts"]["voice"])
            if "fallback_slots" in su and isinstance(su.get("fallback_slots"), list):
                fb_clean = [
                    str(x).strip()
                    for x in su["fallback_slots"]
                    if str(x).strip() and str(x).strip().lower() not in (slot_k, f"@slot:{slot_k}")
                ][:5]
                if fb_clean:
                    entry["fallback_slots"] = fb_clean
            elif isinstance(mr_raw.get(slot_k), dict) and isinstance(mr_raw[slot_k].get("fallback_slots"), list):
                entry["fallback_slots"] = list(mr_raw[slot_k]["fallback_slots"])
            mr_raw[slot_k] = entry

            # Record custom model ID onto the target provider's preset list for convenience
            if p_id and m_id and isinstance(provs_raw, dict) and isinstance(provs_raw.get(p_id), dict):
                m_list = provs_raw[p_id].setdefault("models", [])
                if isinstance(m_list, list) and m_id not in m_list:
                    m_list.append(m_id)

        if "retry_max_attempts" in routing_up and routing_up["retry_max_attempts"] is not None:
            mr_raw["retry_max_attempts"] = max(0, min(5, int(routing_up["retry_max_attempts"])))
        if "retry_base_delay_sec" in routing_up and routing_up["retry_base_delay_sec"] is not None:
            mr_raw["retry_base_delay_sec"] = round(
                max(0.0, min(10.0, float(routing_up["retry_base_delay_sec"]))), 3
            )
        if "retry_max_delay_sec" in routing_up and routing_up["retry_max_delay_sec"] is not None:
            base_d = float(mr_raw.get("retry_base_delay_sec", 0.8))
            mr_raw["retry_max_delay_sec"] = round(
                max(base_d, min(60.0, float(routing_up["retry_max_delay_sec"]))), 3
            )
        if isinstance(routing_up.get("fallback_routes"), dict):
            cleaned_routes: Dict[str, List[str]] = {}
            for fk, fv in routing_up["fallback_routes"].items():
                fk_s = str(fk or "").strip()
                if fk_s and isinstance(fv, list):
                    vals = [str(x).strip() for x in fv if str(x).strip()][:5]
                    if vals:
                        cleaned_routes[fk_s] = vals
            mr_raw["fallback_routes"] = cleaned_routes

        # Synchronize audio & chat routed_chat profile from saved slots
        audio_sec = raw.setdefault("audio", {})
        if isinstance(audio_sec, dict):
            for a_slot in ("asr", "tts"):
                sr = mr_raw.get(a_slot)
                if isinstance(sr, dict) and sr.get("provider"):
                    ap_dict = provs_raw.get(sr["provider"], {}) if isinstance(provs_raw, dict) else {}
                    a_sub = audio_sec.setdefault(a_slot, {})
                    if isinstance(a_sub, dict):
                        a_sub["provider"] = str(sr["provider"])
                        if ap_dict.get("base_url"):
                            a_sub["base_url"] = str(ap_dict["base_url"]).rstrip("/")
                        if ap_dict.get("api_key"):
                            a_sub["api_key"] = str(ap_dict["api_key"])
                        if sr.get("model"):
                            a_sub["model"] = str(sr["model"])
                        if a_slot == "tts" and sr.get("voice"):
                            a_sub["voice"] = str(sr["voice"])

        chat_r = mr_raw.get("chat")
        if isinstance(chat_r, dict) and chat_r.get("model"):
            cp_id = str(chat_r.get("provider") or "deepseek")
            cp_dict = provs_raw.get(cp_id, {}) if isinstance(provs_raw, dict) else {}
            cm_id = str(chat_r["model"])
            cp_label = str(cp_dict.get("label") or cp_id)
            local_c = is_local_provider(cp_id, str(cp_dict.get("base_url") or ""), str(cp_dict.get("protocol") or ""))
            profiles_raw["routed_chat"] = {
                "label": f"{cp_label} · {cm_id}",
                "provider": str(cp_dict.get("protocol") or "openai_compatible"),
                "provider_id": cp_id,
                "model": cm_id,
                "base_url": str(cp_dict.get("base_url") or "https://api.deepseek.com/v1").rstrip("/"),
                "api_key": str(cp_dict.get("api_key") or ("ollama" if local_c else "")),
                "supports_vision": any(t in cm_id.lower() for t in ("vl", "vision", "gpt-4o", "flash", "claude-3")),
            }
            if not req_def:
                raw["default_profile"] = "routed_chat"

    return _write_yaml_atomic_0600(raw, target)
