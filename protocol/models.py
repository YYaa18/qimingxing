from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Literal, Optional, Type, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROTOCOL_VERSION = "1.0"

ALLOWED_EMOTIONS = (
    "neutral",
    "happy",
    "thinking",
    "surprised",
    "confused",
    "warning",
)

Emotion = Literal[
    "neutral",
    "happy",
    "thinking",
    "surprised",
    "confused",
    "warning",
]

SourceRole = Literal["body", "brain", "senses"]

PrivacyMode = Literal["off", "meta_only", "full_on_demand"]

ThinkingMode = Literal["off", "auto", "deep"]


def new_event_id() -> str:
    """Generate a unique event ID."""
    return f"evt_{uuid.uuid4().hex[:12]}"


def new_turn_id() -> str:
    """Generate a unique turn ID."""
    return f"turn_{uuid.uuid4().hex[:12]}"


def now_ms() -> int:
    """Return the current Unix timestamp in milliseconds."""
    return int(time.time() * 1000)


class ProtocolModel(BaseModel):
    """Base Pydantic v2 model configured for forward compatibility."""

    model_config = ConfigDict(extra="ignore")


class Envelope(ProtocolModel):
    """Unified v1.0 WebSocket message envelope."""

    v: str = Field(default=PROTOCOL_VERSION, description="Protocol version")
    id: str = Field(default_factory=new_event_id, description="Unique message ID")
    turn_id: Optional[str] = Field(default=None, description="Conversation turn ID")
    ts: int = Field(default_factory=now_ms, description="Unix timestamp in milliseconds")
    source: SourceRole = Field(description="Sender role: body, brain, or senses")
    type: str = Field(description="Namespaced event type, e.g. output.text_delta")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Event payload")


# ---------------------------------------------------------------------------
# system.* payloads
# ---------------------------------------------------------------------------


class ClientCapabilities(ProtocolModel):
    avatar_mode: str = "simple_2d"
    supported_emotions: List[str] = Field(default_factory=lambda: list(ALLOWED_EMOTIONS))
    streaming_text: bool = True
    ui_cards: List[str] = Field(default_factory=lambda: ["markdown", "spoiler_steps"])
    audio_output: bool = False
    lip_sync: bool = False
    pin_image: bool = False
    auto_hide: bool = False
    mirror_turns: bool = False
    native_approvals: bool = False
    native_desktop: bool = False
    host_capabilities: List[str] = Field(default_factory=list)
    surfaces: List[str] = Field(default_factory=list)

    @field_validator("host_capabilities", "surfaces", mode="before")
    @classmethod
    def _normalize_string_capabilities(cls, value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return value
        seen: set[str] = set()
        out: List[str] = []
        for item in value:
            cap = str(item or "").strip()
            if cap and cap not in seen:
                seen.add(cap)
                out.append(cap)
        return out


class SystemHelloPayload(ProtocolModel):
    client_name: str
    role: SourceRole
    client_type: Optional[
        Literal["body_godot", "body_macos", "body_windows", "senses"]
    ] = None
    platform: Optional[str] = None
    app_version: Optional[str] = None
    # Stable per-install/per-process ID used to rebind a reconnecting client
    # (e.g. the macOS shell) to an in-flight turn waiting for approval.
    client_instance_id: Optional[str] = None
    capabilities: ClientCapabilities = Field(default_factory=ClientCapabilities)

    @field_validator("capabilities", mode="before")
    @classmethod
    def _coerce_capability_flags(cls, value: Any) -> Any:
        if isinstance(value, list):
            flags = {str(v).strip() for v in value}
            has_audio = ("audio_out" in flags) or ("audio_output" in flags)
            return {
                "audio_output": has_audio,
                "lip_sync": ("lip_sync" in flags) or has_audio,
                "pin_image": "pin_image" in flags,
                "auto_hide": "auto_hide" in flags,
                "mirror_turns": "mirror_turns" in flags,
                "native_approvals": "native_approvals" in flags,
                "native_desktop": "native_desktop" in flags,
            }
        return value


class SystemCapturePreparePayload(ProtocolModel):
    request_id: str
    turn_id: str
    hide_ms: int = 150


class SystemCaptureDonePayload(ProtocolModel):
    request_id: str
    turn_id: str


class ProfileInfo(ProtocolModel):
    """Public profile metadata exposed to clients (strictly excludes api_key)."""

    name: str
    label: str
    provider: str
    model: str
    supports_vision: bool = False
    context_window: int = 0
    is_local: bool = False


class SystemShortcutsSyncPayload(ProtocolModel):
    ptt_hotkey: str = "right_option"
    chat_input_hotkey: str = "option+space"
    cancel_hotkey: str = "option+esc"
    toggle_dock_hotkey: str = "option+h"
    settings_hotkey: str = "option+k"


class SystemWelcomePayload(ProtocolModel):
    server_version: str
    protocol_version: str = PROTOCOL_VERSION
    active_profile: str
    profiles: List[ProfileInfo] = Field(default_factory=list)
    shortcuts: SystemShortcutsSyncPayload = Field(default_factory=SystemShortcutsSyncPayload)


class SystemPingPayload(ProtocolModel):
    client_ts: Optional[int] = None


class SystemPongPayload(ProtocolModel):
    client_ts: Optional[int] = None
    server_ts: int = Field(default_factory=now_ms)


class SystemConfigSetPayload(ProtocolModel):
    profile: str


class SystemErrorPayload(ProtocolModel):
    code: str
    message: str
    recoverable: bool = True


class SystemPrivacySetPayload(ProtocolModel):
    mode: PrivacyMode


class PermissionStatus(ProtocolModel):
    window_meta: bool = True
    screen_capture: bool = True


class SystemPrivacyStatePayload(ProtocolModel):
    mode: PrivacyMode
    senses_connected: bool = False
    platform: str = "unknown"
    permissions: PermissionStatus = Field(default_factory=PermissionStatus)


class SystemHotkeyTriggeredPayload(ProtocolModel):
    action: Literal["chat_input", "cancel", "toggle_dock", "settings"]
    hotkey: str = ""
    permission_hint: str = ""
    active_window_summary: str = ""


# ---------------------------------------------------------------------------
# input.* payloads
# ---------------------------------------------------------------------------


class WorkspaceContextRef(ProtocolModel):
    """Typed QuickEntry reference to a workspace resource.

    `ref` is a workspace-relative path (`.qtable.json`, `.md`, recipe slug, …)
    validated by the corresponding store before any content is injected.
    """

    kind: str
    ref: str
    revision: Optional[str] = None
    view_id: Optional[str] = None
    mode: Literal["explicit", "auto", "pinned"] = "explicit"


class InputTextPayload(ProtocolModel):
    text: str
    attachments: List[str] = Field(default_factory=list)
    context_refs: List[WorkspaceContextRef] = Field(default_factory=list)
    worker_slug: Optional[str] = None
    selected_skill_ids: List[str] = Field(default_factory=list)
    allow_worker_mention_fallback: bool = True
    turn_mode: Optional[Literal["default", "rewrite", "explain", "summarize", "insert"]] = None
    source_text: Optional[str] = None
    thinking_mode: Optional[ThinkingMode] = None
    permission_mode: Literal["plan", "confirm", "autonomous", "full"] = "confirm"
    thread_id: Optional[str] = None


class InputActionPayload(ProtocolModel):
    action: str
    card_id: Optional[str] = None
    # Additive server-issued capability for deterministic plugin card actions.
    capability_token: Optional[str] = None
    data: Dict[str, Any] = Field(default_factory=dict)
    context_refs: List[WorkspaceContextRef] = Field(default_factory=list)
    worker_slug: Optional[str] = None
    selected_skill_ids: List[str] = Field(default_factory=list)
    allow_worker_mention_fallback: bool = True
    turn_mode: Optional[Literal["default", "rewrite", "explain", "summarize", "insert"]] = None
    source_text: Optional[str] = None
    thinking_mode: Optional[ThinkingMode] = None
    thread_id: Optional[str] = None


class InputCancelPayload(ProtocolModel):
    reason: str = "user_cancelled"


# ---------------------------------------------------------------------------
# context.* payloads
# ---------------------------------------------------------------------------


class ContextWindowChangedPayload(ProtocolModel):
    app_name: str
    process_name: str = ""
    window_title: str = ""
    scene: str = "general"
    privacy_masked: bool = False
    is_self_window: bool = False


class ContextGameStatePayload(ProtocolModel):
    game_id: str
    provider: str = "mock_senses"
    summary_version: int = 1
    data: Dict[str, Any] = Field(default_factory=dict)


class ContextOcrSnippetPayload(ProtocolModel):
    text: str
    region: str = "unknown"
    confidence: float = 1.0


class SensesCaptureRequestPayload(ProtocolModel):
    request_id: str
    turn_id: str
    reason: Literal["intent_triggered", "user_action", "tool_triggered"] = "intent_triggered"
    max_edge: int = 1280


class ContextScreenRefPayload(ProtocolModel):
    request_id: str
    turn_id: str
    status: Literal["ok", "privacy_blocked", "permission_denied", "error"]
    artifact_id: str = ""
    width: int = 0
    height: int = 0
    target_app: str = ""
    target_title: str = ""
    error_message: str = ""


# ---------------------------------------------------------------------------
# output.* payloads
# ---------------------------------------------------------------------------


class OutputTurnStartPayload(ProtocolModel):
    profile: str
    provider: str = ""
    model: str = ""
    origin_client_id: Optional[str] = None
    origin_client_type: Optional[str] = None
    # Mirrored user input so every body client can render a complete
    # conversation history (including turns started from voice or another UI).
    user_text: str = ""
    thread_id: str = ""


class SourceItem(ProtocolModel):
    title: str
    url: str
    domain: str = ""


class SheetPreview(ProtocolModel):
    name: str = ""
    columns: List[str] = Field(default_factory=list)
    rows: List[List[str]] = Field(default_factory=list)


class MediaItem(ProtocolModel):
    media_id: str
    kind: Literal["image", "audio", "video", "file"]
    title: str = ""
    local_path: str = ""
    mime_type: str = ""
    width: int = 0
    height: int = 0
    duration_sec: float = 0.0
    size_bytes: int = 0
    source_url: str = ""
    source_title: str = ""
    license: str = ""
    attribution: str = ""
    provider: str = ""
    # Optional, additive file-card metadata (v1.0-compatible defaults).
    file_ext: str = ""
    summary_badge: str = ""
    preview_columns: List[str] = Field(default_factory=list)
    preview_rows: List[List[str]] = Field(default_factory=list)
    sheet_names: List[str] = Field(default_factory=list)
    sheet_previews: List[SheetPreview] = Field(default_factory=list)


class OutputTurnEndPayload(ProtocolModel):
    finish_reason: Literal["completed", "cancelled", "error"] = "completed"
    elapsed_ms: Optional[int] = None
    sources: List[SourceItem] = Field(default_factory=list)
    media: List[MediaItem] = Field(default_factory=list)
    thread_id: str = ""


class OutputTextDeltaPayload(ProtocolModel):
    seq: int
    delta: str
    is_final: bool = False


class OutputReasoningDeltaPayload(ProtocolModel):
    seq: int
    delta: str
    is_final: bool = False


class OutputToolStatusPayload(ProtocolModel):
    status: Literal["running", "completed", "done", "error"]
    tool: str
    label: str = ""
    step: Optional[int] = None
    max_steps: Optional[int] = None
    detail: Optional[str] = None


class OutputProactiveNoticePayload(ProtocolModel):
    notice_id: str
    task_id: str = ""
    kind: Literal["reminder", "llm_summary"] = "reminder"
    title: str
    content: str
    created_at: str


RiskLevel = Literal["safe", "confirm", "blocked"]


class PluginInstallScanPayload(ProtocolModel):
    """Server-issued binding for a one-time plugin installation approval."""

    plugin_id: str = Field(min_length=1)
    staging_id: str = Field(min_length=1)
    pkg_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    trust_tier: Literal["declarative", "sandboxed", "in_process_trusted"]
    permissions: Dict[str, Any]
    host_version: str = Field(min_length=1)
    challenge: str = Field(min_length=1)
    expires_at: int = Field(gt=0, description="Unix timestamp in milliseconds")


class ToolApprovalRequestPayload(ProtocolModel):
    approval_id: str
    turn_id: str
    tool_name: str
    risk_level: RiskLevel = "confirm"
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)
    timeout_sec: int = 60
    # Additive, ignored by older clients. Existing approval requests leave this
    # empty; plugin installation supplies the staging challenge binding.
    plugin_install_scan: Optional[PluginInstallScanPayload] = None


class ToolApprovalResponsePayload(ProtocolModel):
    approval_id: str
    turn_id: str
    approved: bool
    remember_for_session: bool = False
    answer_text: str = ""


class CardAction(ProtocolModel):
    id: str
    label: str
    kind: Literal["prompt", "copy", "dismiss"] = "prompt"
    prompt: str = ""
    # Additive deterministic plugin-action capability. Legacy actions leave all
    # capability fields empty and retain their existing kind/prompt behavior.
    handler: Optional[Literal["plugin_action"]] = None
    # Opaque, single-use server capability. Binding fields remain optional for
    # wire compatibility; Hub always verifies this token for plugin handlers.
    capability_token: Optional[str] = Field(default=None, min_length=1)
    card_id: Optional[str] = Field(default=None, min_length=1)
    thread_id: Optional[str] = Field(default=None, min_length=1)
    plugin_id: Optional[str] = Field(default=None, min_length=1)
    action_id: Optional[str] = Field(default=None, min_length=1)
    expires_at: Optional[int] = Field(default=None, gt=0, description="Unix timestamp in milliseconds")
    args: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_plugin_action_binding(self) -> CardAction:
        binding = (self.card_id, self.thread_id, self.plugin_id, self.action_id, self.expires_at)
        if self.handler is None:
            if self.capability_token is not None:
                raise ValueError("plugin action capability requires handler='plugin_action'")
            if any(value is not None for value in binding) or self.args:
                raise ValueError("plugin action binding requires handler='plugin_action'")
            return self
        if any(value is None for value in binding):
            raise ValueError("plugin_action requires card_id, thread_id, plugin_id, action_id, and expires_at")
        return self


class OutputCardPayload(ProtocolModel):
    card_id: str
    card_type: str = "markdown"
    title: str
    content_markdown: str
    # Additive A2UI-aligned Card Surface v2 metadata (ignored by older clients).
    catalog_id: str = ""
    surface_version: int = 1
    props: Dict[str, Any] = Field(default_factory=dict)
    data_model: Dict[str, Any] = Field(default_factory=dict)
    actions: List[CardAction] = Field(default_factory=list)


class OutputArtifactCapsulePayload(ProtocolModel):
    turn_id: Optional[str] = None
    title: str
    path: str
    media_type: Literal["text", "pdf", "image", "video", "file"] = "file"
    actions: List[str] = Field(
        default_factory=lambda: ["quick_look", "copy_file", "reveal"]
    )


# ---------------------------------------------------------------------------
# audio.* payloads (streaming voice input/output)
# ---------------------------------------------------------------------------


class AudioInputStartPayload(ProtocolModel):
    turn_id: Optional[str] = None
    sample_rate: int = 16000
    channels: int = 1
    format: str = "pcm_s16le"


class AudioInputChunkPayload(ProtocolModel):
    turn_id: Optional[str] = None
    seq: int = 1
    data_b64: str = ""
    sample_rate: int = 16000
    channels: int = 1
    format: str = "pcm_s16le"


class AudioInputEndPayload(ProtocolModel):
    turn_id: Optional[str] = None
    reason: str = "ptt_released"


class AudioOutputStartPayload(ProtocolModel):
    turn_id: Optional[str] = None
    sample_rate: int = 24000
    channels: int = 1
    format: str = "pcm_s16le"


class AudioOutputChunkPayload(ProtocolModel):
    turn_id: Optional[str] = None
    seq: int = 1
    sentence_index: int = 0
    data_b64: str = ""
    sample_rate: int = 24000
    format: str = "pcm_s16le"


class AudioOutputEndPayload(ProtocolModel):
    turn_id: Optional[str] = None
    finish_reason: Literal["completed", "cancelled", "error"] = "completed"


# ---------------------------------------------------------------------------
# avatar.* payloads
# ---------------------------------------------------------------------------


class AvatarStatePayload(ProtocolModel):
    emotion: Emotion = "neutral"
    intensity: float = Field(default=0.7, ge=0.0, le=1.0)
    activity: Literal["idle", "thinking", "speaking", "tool_running"] = "idle"
    ext: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# GA 1.0 payloads: task.*, ui.*, tool.approval_resolved
# ---------------------------------------------------------------------------


class TaskStatusPayload(ProtocolModel):
    task_id: str
    origin_turn_id: str = ""
    title: str = ""
    status: str
    progress_pct: int = 0
    current_step: str = ""
    active_count: int = 0
    result_summary: str = ""
    result_body: str = ""
    artifact_path: str = ""
    bundle_path: str = ""
    result_files: List[str] = Field(default_factory=list)
    result_media: List[MediaItem] = Field(default_factory=list)
    wiki_topic_path: str = ""
    wiki_topic_title: str = ""
    verification_status: str = ""
    verification_issues: List[str] = Field(default_factory=list)
    rework_count: int = 0
    sandbox_used: bool = False
    error_message: str = ""
    verification_status: str = ""
    verification_issues: List[str] = Field(default_factory=list)


class TaskStateChangedPayload(ProtocolModel):
    task_id: str
    title: str = ""
    status: str
    current_step: str = ""
    progress_pct: int = 0
    block_reason: str = ""
    watchdog_reason: str = ""
    rework_count: int = 0
    sandbox_used: bool = False
    result_refs: List[str] = Field(default_factory=list)
    bundle_path: str = ""
    result_files: List[str] = Field(default_factory=list)
    result_media: List[MediaItem] = Field(default_factory=list)
    result_body: str = ""
    wiki_topic_path: str = ""
    wiki_topic_title: str = ""
    verification_status: str = ""
    verification_issues: List[str] = Field(default_factory=list)


class TaskFollowupAckedPayload(ProtocolModel):
    task_id: str
    accepted: bool = True
    message: str = ""


class TaskWatchdogAlertPayload(ProtocolModel):
    task_id: str
    action: str
    reason: str = ""


class UICommandPayload(ProtocolModel):
    command_id: str
    target: Literal["avatar", "shell", "senses", "all"]
    action: str
    args: Dict[str, Any] = Field(default_factory=dict)


class UICommandResultPayload(ProtocolModel):
    command_id: str
    ok: bool
    error: str = ""
    data: Dict[str, Any] = Field(default_factory=dict)


class UIStatePayload(ProtocolModel):
    avatar_enabled: bool = False
    avatar_scale: float = 1.0
    roam: bool = True
    earcons: bool = True
    ambient: bool = False
    docked: bool = False
    active_profile: str = ""
    privacy_mode: PrivacyMode = "meta_only"
    shortcuts: SystemShortcutsSyncPayload = Field(default_factory=SystemShortcutsSyncPayload)
    pending_approvals: List[ToolApprovalRequestPayload] = Field(default_factory=list)


class UISetStatePayload(ProtocolModel):
    origin: str = ""
    patch: Dict[str, Any] = Field(default_factory=dict)


class ToolApprovalResolvedPayload(ProtocolModel):
    approval_id: str
    turn_id: str
    approved: bool
    answered_by: str = ""
    answer_text: str = ""


# ---------------------------------------------------------------------------
# host.* payloads (additive Protocol v1.0 Host Capability Bridge)
# ---------------------------------------------------------------------------

HOST_CAPABILITY_ERROR_CODES = (
    "permission_denied",
    "not_supported",
    "timeout",
    "host_disconnected",
    "invalid_args",
    "execution_failed",
)

HostCapabilityErrorCode = Literal[
    "",
    "permission_denied",
    "not_supported",
    "timeout",
    "host_disconnected",
    "invalid_args",
    "execution_failed",
]


class HostCapabilityInvokePayload(ProtocolModel):
    request_id: str
    capability: str
    args: Dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=8000, ge=100, le=120000)


class HostCapabilityResultPayload(ProtocolModel):
    request_id: str
    capability: str = ""
    ok: bool
    data: Dict[str, Any] = Field(default_factory=dict)
    error_code: HostCapabilityErrorCode = ""
    error_message: str = ""


# ---------------------------------------------------------------------------
# surface.* payloads (additive Protocol v1.0 Collaborative Surfaces, ADR-0002)
# ---------------------------------------------------------------------------

SURFACE_ACTION_ERROR_CODES = (
    "not_open",
    "conflict",
    "anchor_not_found",
    "anchor_ambiguous",
    "not_supported",
    "timeout",
    "host_disconnected",
    "invalid_args",
    "execution_failed",
    "stale_revision",
    "proposal_expired",
    "not_found",
)

SurfaceActionErrorCode = Literal[
    "",
    "not_open",
    "conflict",
    "anchor_not_found",
    "anchor_ambiguous",
    "not_supported",
    "timeout",
    "host_disconnected",
    "invalid_args",
    "execution_failed",
    "stale_revision",
    "proposal_expired",
    "not_found",
]


class SurfaceSelection(ProtocolModel):
    from_pos: int = Field(default=0, alias="from")
    to_pos: int = Field(default=0, alias="to")
    selected_text: str = ""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class SheetSelection(ProtocolModel):
    """Cell/range selection for a live_sheet surface.

    Rows and columns are addressed by stable IDs rather than display indexes so
    sorting, filtering, and concurrent edits cannot silently retarget a
    selection.
    """

    row_ids: List[str] = Field(default_factory=list)
    column_ids: List[str] = Field(default_factory=list)
    cell_range: str = ""
    selected_text: str = ""


class SurfaceContextChangedPayload(ProtocolModel):
    surface_id: str = "workspace_live_doc"
    surface_type: str = "live_doc"
    active: bool = True
    # live_doc fields (unchanged, additive Protocol v1.0)
    doc_path: str = ""
    doc_title: str = ""
    doc_revision: str = ""
    dirty: bool = False
    heading_path: List[str] = Field(default_factory=list)
    selection: Optional[SurfaceSelection] = None
    surrounding_excerpt: str = ""
    # live_sheet fields (additive, ignored by older clients)
    sheet_path: str = ""
    sheet_title: str = ""
    sheet_revision: str = ""
    active_view: str = ""
    sheet_schema: Dict[str, Any] = Field(default_factory=dict)
    sheet_selection: Optional[SheetSelection] = None
    sample_rows: List[Dict[str, Any]] = Field(default_factory=list)
    bound_scripts: List[Dict[str, Any]] = Field(default_factory=list)


class SurfaceActionPayload(ProtocolModel):
    request_id: str
    surface_type: str = "live_doc"
    surface_id: str = "workspace_live_doc"
    action: str
    args: Dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=8000, ge=100, le=120000)


class SurfaceActionResultPayload(ProtocolModel):
    request_id: str
    surface_type: str = "live_doc"
    action: str = ""
    ok: bool
    status: str = ""
    data: Dict[str, Any] = Field(default_factory=dict)
    error_code: SurfaceActionErrorCode = ""
    error_message: str = ""


class TraceSpanEventPayload(ProtocolModel):
    """Compact realtime Trace event; full spans are fetched through REST."""

    span_id: str
    parent_span_id: str = ""
    trace_id: str
    ticket_id: str = ""
    turn_id: str = ""
    origin_turn_id: str = ""
    session_id: str = ""
    branch: str = "main"
    run_mode: Literal["prod", "dry_run"] = "prod"
    phase: Literal["router", "dispatch", "execute", "verify", "deliver"]
    component: str
    worker_slug: str = ""
    outcome: Literal["ok", "error", "blocked", "denied", "wasted", "retried"] = "ok"
    pitfall_code: str = ""
    started_at: float
    duration_ms: int = 0
    summary: str = ""


# ---------------------------------------------------------------------------
# Registry & Helpers
# ---------------------------------------------------------------------------

PAYLOAD_REGISTRY: Dict[str, Type[BaseModel]] = {
    "system.hello": SystemHelloPayload,
    "system.welcome": SystemWelcomePayload,
    "system.ping": SystemPingPayload,
    "system.pong": SystemPongPayload,
    "system.config_set": SystemConfigSetPayload,
    "system.error": SystemErrorPayload,
    "system.privacy_set": SystemPrivacySetPayload,
    "system.privacy_state": SystemPrivacyStatePayload,
    "system.shortcuts_sync": SystemShortcutsSyncPayload,
    "system.hotkey_triggered": SystemHotkeyTriggeredPayload,
    "system.capture_prepare": SystemCapturePreparePayload,
    "system.capture_done": SystemCaptureDonePayload,
    "input.text": InputTextPayload,
    "input.action": InputActionPayload,
    "input.cancel": InputCancelPayload,
    "audio.input_start": AudioInputStartPayload,
    "audio.input_chunk": AudioInputChunkPayload,
    "audio.input_end": AudioInputEndPayload,
    "audio.output_start": AudioOutputStartPayload,
    "audio.output_chunk": AudioOutputChunkPayload,
    "audio.output_end": AudioOutputEndPayload,
    "context.window_changed": ContextWindowChangedPayload,
    "context.game_state": ContextGameStatePayload,
    "context.ocr_snippet": ContextOcrSnippetPayload,
    "context.screen_ref": ContextScreenRefPayload,
    "senses.capture_request": SensesCaptureRequestPayload,
    "output.turn_start": OutputTurnStartPayload,
    "output.turn_end": OutputTurnEndPayload,
    "output.text_delta": OutputTextDeltaPayload,
    "output.reasoning_delta": OutputReasoningDeltaPayload,
    "output.tool_status": OutputToolStatusPayload,
    "output.proactive_notice": OutputProactiveNoticePayload,
    "output.card": OutputCardPayload,
    "output.artifact_capsule": OutputArtifactCapsulePayload,
    "tool.approval_request": ToolApprovalRequestPayload,
    "tool.approval_response": ToolApprovalResponsePayload,
    "tool.approval_resolved": ToolApprovalResolvedPayload,
    "avatar.state": AvatarStatePayload,
    "task.status": TaskStatusPayload,
    "task.state_changed": TaskStateChangedPayload,
    "task.followup_acked": TaskFollowupAckedPayload,
    "task.watchdog_alert": TaskWatchdogAlertPayload,
    "trace.span_event": TraceSpanEventPayload,
    "ui.command": UICommandPayload,
    "ui.command_result": UICommandResultPayload,
    "ui.state": UIStatePayload,
    "ui.set_state": UISetStatePayload,
    "host.capability_invoke": HostCapabilityInvokePayload,
    "host.capability_result": HostCapabilityResultPayload,
    "surface.context_changed": SurfaceContextChangedPayload,
    "surface.action": SurfaceActionPayload,
    "surface.action_result": SurfaceActionResultPayload,
}


def parse_envelope(data: Union[str, bytes, Dict[str, Any]]) -> Envelope:
    """Parse raw JSON string/bytes/dict into an Envelope, ignoring unknown fields."""
    if isinstance(data, (str, bytes)):
        obj = json.loads(data)
    else:
        obj = data
    return Envelope.model_validate(obj)


def parse_payload(envelope: Envelope) -> Optional[BaseModel]:
    """Validate and parse an envelope's payload by event type.

    Returns None for unrecognized event types to preserve forward compatibility.
    """
    model_cls = PAYLOAD_REGISTRY.get(envelope.type)
    if model_cls is None:
        return None
    return model_cls.model_validate(envelope.payload)


def make_envelope(
    source: SourceRole,
    event_type: str,
    payload: Union[BaseModel, Dict[str, Any]],
    *,
    turn_id: Optional[str] = None,
    event_id: Optional[str] = None,
    ts: Optional[int] = None,
) -> Envelope:
    """Construct a typed Envelope from a Pydantic payload model or dictionary."""
    payload_dict = payload.model_dump() if isinstance(payload, BaseModel) else dict(payload)
    return Envelope(
        v=PROTOCOL_VERSION,
        id=event_id or new_event_id(),
        turn_id=turn_id,
        ts=ts if ts is not None else now_ms(),
        source=source,
        type=event_type,
        payload=payload_dict,
    )
