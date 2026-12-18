from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import WebSocket
from pydantic import ValidationError

from brain.artifact_store import ArtifactStore
from brain.audio import (
    ASRProvider,
    RoutedASRProvider,
    RoutedTTSProvider,
    SentenceChunker,
    TTSProvider,
    estimate_tts_cost_cny,
)
from brain.config import AppConfig
from brain.context_budget import estimate_tools_tokens, resolve_context_budget
from brain.context_builder import BuildStats, ContextBuilder
from brain.context_store import ContextStore
from brain.history_store import InMemorySlidingWindowStore, MemoryStore
from brain.intent_detector import ScreenIntentDetector
from brain.intent_resolver import build_capability_catalog, build_intent_hint
from brain.llm_router import LLMError, LLMRouter, LLMUsage
from brain.memory.backend import MemoryBackend
from brain.memory.embeddings import NullEmbeddingProvider
from brain.memory.extractor import MemoryExtractor
from brain.memory.models import (
    MemoryFact,
    MemorySkill,
    UsageLedgerRecord,
    WorkHistoryRecord,
    new_thread_id,
    new_work_id,
    normalize_thread_id,
)
from brain.memory.retrieval import MemoryRetriever
from brain.memory.skills import SkillManager
from brain.prompts import BASE_SYSTEM_PROMPT
from brain.rich_content import (
    clean_answer_and_sources,
    collect_media,
    extract_source_snippets,
    extract_table_media,
    label_sources_with_llm,
    needs_source_labeling,
)
from protocol.models import MediaItem, SourceItem
from brain.screen_router import DeepSeekOCRProvider, ScreenUnderstandingRouter
from brain.stream_parser import CardEvent, EmotionEvent, StreamParser, TextEvent
from brain.worker import build_router_registry
from brain.tools import (
    BatchPathContextStore,
    ToolExecutionContext,
    ToolExecutor,
    ToolRegistry,
    actions_for_media_type,
    build_default_tool_registry,
    infer_media_type,
)
from brain.tools.base import ToolTraceStep
from brain.tools.desktop_io import AttachPathsResult
from brain.tools.observation_store import ObservationStore, ReadObservationTool
from brain.utils import get_app_version
from brain.hub.connection import ClientConnection
from brain.hub.approvals import ApprovalMixin
from brain.hub.turns import TurnStreamMixin
from brain.hub.media import MediaMixin
from brain.hub.ui_state import UIStateMixin
from brain.platform import (
    HostCapabilityBroker,
    HostCapabilityResult,
    LocalPlatformAdapter,
    SurfaceActionResult,
    SurfaceBroker,
)
from protocol.models import (
    AudioInputChunkPayload,
    AudioInputEndPayload,
    AudioInputStartPayload,
    AudioOutputChunkPayload,
    AudioOutputEndPayload,
    AudioOutputStartPayload,
    AvatarStatePayload,
    CardAction,
    ClientCapabilities,
    ContextGameStatePayload,
    ContextOcrSnippetPayload,
    ContextScreenRefPayload,
    ContextWindowChangedPayload,
    Envelope,
    HostCapabilityResultPayload,
    InputActionPayload,
    InputCancelPayload,
    InputTextPayload,
    OutputArtifactCapsulePayload,
    OutputCardPayload,
    OutputProactiveNoticePayload,
    OutputTextDeltaPayload,
    OutputToolStatusPayload,
    OutputTurnEndPayload,
    OutputTurnStartPayload,
    PermissionStatus,
    PrivacyMode,
    RiskLevel,
    SensesCaptureRequestPayload,
    SourceRole,
    SurfaceActionResultPayload,
    SurfaceContextChangedPayload,
    SystemCaptureDonePayload,
    SystemCapturePreparePayload,
    SystemConfigSetPayload,
    SystemErrorPayload,
    SystemHelloPayload,
    SystemHotkeyTriggeredPayload,
    SystemPingPayload,
    SystemPongPayload,
    SystemPrivacySetPayload,
    SystemPrivacyStatePayload,
    SystemShortcutsSyncPayload,
    SystemWelcomePayload,
    TaskFollowupAckedPayload,
    TaskStateChangedPayload,
    TaskStatusPayload,
    TaskWatchdogAlertPayload,
    ToolApprovalRequestPayload,
    ToolApprovalResolvedPayload,
    ToolApprovalResponsePayload,
    UICommandPayload,
    UICommandResultPayload,
    UISetStatePayload,
    UIStatePayload,
    make_envelope,
    new_turn_id,
    parse_envelope,
    parse_payload,
)

logger = logging.getLogger("qimingxing.hub")


SERVER_VERSION = get_app_version()
CAPTURE_TIMEOUT_SECONDS = 3.5
RECONNECT_APPROVAL_GRACE_SECONDS = 120.0
_DANGEROUS_OPEN_EXTENSIONS = {
    ".sh",
    ".command",
    ".app",
    ".pkg",
    ".dmg",
    ".scpt",
    ".applescript",
    ".py",
    ".rb",
    ".pl",
    ".exe",
    ".bat",
    ".ps1",
    ".workflow",
}
_OBSERVATION_STORE_CACHE_LIMIT = 32



@dataclass
class _AudioInputBuffer:
    turn_id: str
    source_client_id: str
    sample_rate: int = 16000
    channels: int = 1
    pcm_chunks: List[bytes] = field(default_factory=list)
    total_bytes: int = 0
    max_bytes: int = 16000 * 2 * 60



class Hub(UIStateMixin, ApprovalMixin, TurnStreamMixin, MediaMixin):
    """Central star-topology WebSocket hub orchestrating Body, Senses, and Brain components."""

    def __init__(
        self,
        llm_router: LLMRouter,
        *,
        config: Optional[AppConfig] = None,
        context_store: Optional[ContextStore] = None,
        artifact_store: Optional[ArtifactStore] = None,
        memory_store: Optional[MemoryStore] = None,
        memory_backend: Optional[MemoryBackend] = None,
        memory_retriever: Optional[MemoryRetriever] = None,
        context_builder: Optional[ContextBuilder] = None,
        memory_extractor: Optional[MemoryExtractor] = None,
        intent_detector: Optional[ScreenIntentDetector] = None,
        screen_router: Optional[ScreenUnderstandingRouter] = None,
        tool_registry: Optional[ToolRegistry] = None,
        tool_executor: Optional[ToolExecutor] = None,
        skill_manager: Optional[SkillManager] = None,
        external_skill_store: Optional[Any] = None,
        client_skill_catalog: Optional[Any] = None,
        wiki_organizer: Optional[Any] = None,
        asr_provider: Optional[ASRProvider] = None,
        tts_provider: Optional[TTSProvider] = None,
        batch_path_store: Optional[BatchPathContextStore] = None,
        task_runner: Optional[Any] = None,
        plugin_kernel: Optional[Any] = None,
        local_platform_adapter: Optional[LocalPlatformAdapter] = None,
        capture_timeout_seconds: float = CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        self.llm_router = llm_router
        self.config = config or AppConfig()
        self.context_store = context_store or ContextStore()
        self.artifact_store = artifact_store or ArtifactStore()
        self.memory_store: MemoryStore = memory_store or InMemorySlidingWindowStore()
        self.memory_backend: Optional[MemoryBackend] = memory_backend
        from brain.hub.turn_runtime import HubTurnRuntime

        self.turn_runtime = HubTurnRuntime(memory=memory_backend)

        hub_ref = self

        class _HubAuthorityRevalidator:
            """Read-only live authority revalidator for durable recovery & handoff (D3 / B05)."""

            def revalidate(
                self,
                *,
                thread_id: str,
                requested_tools: Any,
                authorized_tools: Any,
                extensions: Any,
            ) -> tuple[list[str], dict[str, dict[str, Any]]]:
                reg = getattr(hub_ref, "tool_registry", None)
                live_tools = (
                    {t.name for t in reg.list_tools()}
                    if reg is not None and callable(getattr(reg, "list_tools", None))
                    else set(authorized_tools or ())
                )
                auth_set = set(authorized_tools or ()) & live_tools if authorized_tools else live_tools
                kept_tools = [str(t) for t in (requested_tools or ()) if str(t) in auth_set]
                out_ext: dict[str, dict[str, Any]] = {
                    str(k): dict(v) for k, v in (extensions or {}).items() if isinstance(v, dict)
                }
                skills_ext = out_ext.get("skills")
                if isinstance(skills_ext, dict):
                    sdata = skills_ext.get("data")
                    if isinstance(sdata, dict) and isinstance(sdata.get("selected_skill_ids"), list):
                        from brain.worker_stages.continuity import filter_currently_authorized_skills

                        kept_sids, _, _ = filter_currently_authorized_skills(
                            sdata["selected_skill_ids"],
                            skill_manager=getattr(hub_ref, "skill_manager", None),
                            external_skill_store=getattr(hub_ref, "external_skill_store", None),
                            client_skill_catalog=getattr(hub_ref, "client_skill_catalog", None),
                        )
                        new_sdata = dict(sdata)
                        new_sdata["selected_skill_ids"] = kept_sids
                        out_ext["skills"] = {**skills_ext, "data": new_sdata}
                return kept_tools, out_ext

        self.turn_runtime.register_permission_revalidator(_HubAuthorityRevalidator())
        self.context_builder = context_builder or ContextBuilder(self.config.context_budget)
        if memory_retriever is not None:
            self.memory_retriever: Optional[MemoryRetriever] = memory_retriever
        elif memory_backend is not None:
            self.memory_retriever = MemoryRetriever(
                memory_backend,
                NullEmbeddingProvider(),
                timeout_ms=self.config.memory.embedding.timeout_ms,
            )
        else:
            self.memory_retriever = None
        if memory_extractor is not None:
            self.memory_extractor: Optional[MemoryExtractor] = memory_extractor
        elif memory_backend is not None:
            self.memory_extractor = MemoryExtractor(
                memory_backend,
                llm_router,
                NullEmbeddingProvider(),
                self.config.memory.extraction,
                hot_message_limit=self.config.memory.hot_message_limit,
                archive_batch_size=self.config.memory.archive_batch_size,
            )
        else:
            self.memory_extractor = None

        self.intent_detector = intent_detector or ScreenIntentDetector()
        self.screen_router = screen_router or ScreenUnderstandingRouter(
            DeepSeekOCRProvider(self.config.ocr, self.config),
            config=self.config,
        )
        self.tool_registry = (
            tool_registry
            if tool_registry is not None
            else build_default_tool_registry(self.config)
        )
        self.router_include_mcp = False
        self.router_extra_tool_names: Set[str] = {ReadObservationTool.name}
        if self.tool_registry.get(ReadObservationTool.name) is None:
            self.tool_registry.register(ReadObservationTool())
        self.router_tool_registry = build_router_registry(
            self.tool_registry,
            extra_tool_names=self.router_extra_tool_names,
        )
        from brain.tools.result_cache import ToolResultCache

        cache_file: Optional[Path] = None
        sqlite_path = str(getattr(self.config.memory, "sqlite_path", "") or "").strip()
        if sqlite_path and sqlite_path != ":memory:":
            try:
                cache_file = Path(sqlite_path).expanduser().resolve().parent / "tool_result_cache.json"
            except Exception:
                cache_file = None
        self.tool_result_cache = ToolResultCache(persist_path=cache_file)
        observation_base = (
            cache_file.parent
            if cache_file is not None
            else Path(sqlite_path or "data/qimingxing_memory.db").expanduser().resolve().parent
        )
        self.observation_root = observation_base / "observations" / "sessions"
        self._observation_store_cache_limit = _OBSERVATION_STORE_CACHE_LIMIT
        self._observation_stores: OrderedDict[str, ObservationStore] = OrderedDict()
        self.tool_executor = tool_executor or ToolExecutor(
            llm_router,
            result_cache=self.tool_result_cache,
            observation_store_factory=self._observation_store_for_context,
        )
        if skill_manager is not None:
            self.skill_manager: Optional[SkillManager] = skill_manager
        elif memory_backend is not None:
            self.skill_manager = SkillManager(
                memory_backend, llm_router, self.config.tools.skills
            )
        else:
            self.skill_manager = None
        self.external_skill_store = external_skill_store
        self.client_skill_catalog = client_skill_catalog
        self.asr_provider: ASRProvider = asr_provider or RoutedASRProvider(
            self.config.audio.asr
        )
        self.tts_provider: TTSProvider = tts_provider or RoutedTTSProvider(
            self.config.audio.tts
        )
        self.batch_path_store: BatchPathContextStore = (
            batch_path_store or BatchPathContextStore()
        )
        self.task_runner: Optional[Any] = task_runner
        self.plugin_kernel = plugin_kernel
        from brain.plugins.card_actions import get_card_action_registry

        self._card_action_registry = (
            getattr(self.plugin_kernel, "card_actions", None)
            or getattr(self.plugin_kernel, "card_action_registry", None)
            or get_card_action_registry()
        )
        if self.plugin_kernel is not None and hasattr(self.plugin_kernel, "register_core_command"):
            from brain.hub.builtin_commands import register_builtin_commands

            register_builtin_commands(self.plugin_kernel)
        self.wiki_organizer = wiki_organizer
        self.capture_timeout_seconds = capture_timeout_seconds

        self.clients: Dict[str, ClientConnection] = {}
        self.host_broker = HostCapabilityBroker(
            clients_provider=lambda: self.clients.values(),
            local_adapter=local_platform_adapter,
        )
        self.surface_broker = SurfaceBroker(
            clients_provider=lambda: self.clients.values(),
        )
        self._conn_seq = 0
        self.privacy_mode: PrivacyMode = self.config.privacy.default_mode
        self.senses_platform: str = "unknown"
        self.senses_permissions = PermissionStatus()
        self.senses_permission_hint: str = ""
        self._pending_captures: Dict[str, asyncio.Future[ContextScreenRefPayload]] = {}
        self._pending_approvals: Dict[str, tuple[str, asyncio.Future[ToolApprovalResponsePayload]]] = {}
        self._pending_approval_requests: Dict[str, ToolApprovalRequestPayload] = {}
        self._approval_responders: Dict[str, tuple[str, str]] = {}
        self._command_requesters: Dict[str, str] = {}
        self._ui_command_futures: Dict[str, asyncio.Future[UICommandResultPayload]] = {}
        self._orphaned_conns: Dict[str, ClientConnection] = {}
        self._conn_aliases: Dict[str, ClientConnection] = {}
        self._turn_cancel_events: Dict[str, asyncio.Event] = {}
        self._turn_end_sent: Set[str] = set()
        self._turn_finalizers: Dict[str, Any] = {}
        self._turn_start_locks: Dict[str, asyncio.Lock] = {}
        self._turn_task_ids: Dict[int, str] = {}
        self._active_audio_inputs: Dict[str, _AudioInputBuffer] = {}
        self._latest_audio_turn_by_client: Dict[str, str] = {}
        self._tts_tasks: Dict[str, asyncio.Task[None]] = {}
        # Approval "remember" is scoped per client identity, not process-wide.
        self._approved_tools_by_client: Dict[str, set[str]] = {}
        # card_id -> allowed action ids. Cards stay clickable after the turn
        # ends, so entries are evicted FIFO by capacity, not per turn.
        self._card_actions: Dict[str, set[str]] = {}
        self._card_action_prompts: Dict[str, Dict[str, str]] = {}
        self._card_action_limit = 200
        self.last_build_stats: Optional[BuildStats] = None

    def _observation_store_for_context(self, ctx: ToolExecutionContext) -> ObservationStore:
        """Return a session-private store from a bounded, lazy LRU cache."""
        stores = getattr(self, "_observation_stores", None)
        if not isinstance(stores, OrderedDict):
            stores = OrderedDict(stores or ())
            self._observation_stores = stores
        session_key = str(ctx.session_id or "session")
        store = stores.get(session_key)
        if store is not None:
            stores.move_to_end(session_key)
            return store

        root = ObservationStore.scoped_root(self.observation_root, session_key)
        store = ObservationStore(root_dir=root, redactor=ctx.config.redact_secrets)
        stores[session_key] = store
        limit = max(
            1,
            int(getattr(self, "_observation_store_cache_limit", _OBSERVATION_STORE_CACHE_LIMIT)),
        )
        while len(stores) > limit:
            stores.popitem(last=False)
        return store

    def register(self, websocket: WebSocket) -> ClientConnection:
        self._conn_seq += 1
        client_id = f"client_{self._conn_seq}"
        conn = ClientConnection(client_id=client_id, websocket=websocket)
        self.clients[client_id] = conn
        return conn

    async def unregister(
        self,
        conn: ClientConnection,
        websocket: Optional[WebSocket] = None,
    ) -> None:
        transport_id = conn.client_id
        resolved = self._resolve_conn(conn)
        if resolved is None:
            return
        # A late disconnect from the old transport must not tear down a
        # connection that has already been rebound to a new WebSocket.
        if websocket is not None and resolved.websocket is not websocket:
            return
        self._conn_aliases.pop(transport_id, None)
        conn = resolved
        self._conn_aliases = {
            key: value for key, value in self._conn_aliases.items() if value is not conn
        }
        conn.disconnected = True
        self.host_broker.on_client_disconnected(conn.client_id)
        self.surface_broker.on_client_disconnected(conn.client_id)

        instance_id = conn.client_instance_id
        if (
            instance_id
            and conn.active_turn_id
            and self._has_pending_approval_for_turn(conn.active_turn_id)
        ):
            # Keep the turn (and its approval future) alive for a short window so
            # the same shell instance can reconnect, receive ui.state, and answer.
            conn.disconnected = True
            self.clients.pop(conn.client_id, None)
            self._orphaned_conns[instance_id] = conn
            if conn.grace_task is not None and not conn.grace_task.done():
                conn.grace_task.cancel()
            conn.grace_task = asyncio.create_task(
                self._expire_orphaned_conn(instance_id, conn, conn.active_turn_id)
            )
            logger.info(
                "Disconnected client=%s while awaiting approval; keeping turn=%s for %.0fs (instance=%s)",
                conn.client_id,
                conn.active_turn_id,
                RECONNECT_APPROVAL_GRACE_SECONDS,
                instance_id,
            )
            return

        await self._cancel_active_turn(conn, notify=False)
        self.clients.pop(conn.client_id, None)
        if instance_id:
            self._orphaned_conns.pop(instance_id, None)
        logger.info("Disconnected client=%s role=%s", conn.client_id, conn.role)
        if conn.role == "senses":
            await self._broadcast_privacy_state()

    def _resolve_conn(self, conn: Optional[ClientConnection]) -> Optional[ClientConnection]:
        if conn is None:
            return None
        return self._conn_aliases.get(conn.client_id, conn)

    async def _expire_orphaned_conn(
        self, instance_id: str, conn: ClientConnection, turn_id: str
    ) -> None:
        try:
            await asyncio.sleep(RECONNECT_APPROVAL_GRACE_SECONDS)
            if self._orphaned_conns.get(instance_id) is not conn:
                return
            self._orphaned_conns.pop(instance_id, None)
            for approval_id, (pending_turn, fut) in list(self._pending_approvals.items()):
                if pending_turn == turn_id and not fut.done():
                    fut.cancel()
            await self._cancel_active_turn(conn, notify=False)
            logger.warning(
                "Reconnect grace expired for instance=%s; cancelled turn=%s",
                instance_id,
                turn_id,
            )
        except asyncio.CancelledError:
            pass

    async def _maybe_resume_connection(
        self, conn: ClientConnection, payload: SystemHelloPayload
    ) -> ClientConnection:
        instance_id = (payload.client_instance_id or "").strip()
        conn.client_instance_id = instance_id
        if not instance_id:
            return conn
        old = self._orphaned_conns.pop(instance_id, None)
        if old is None:
            return conn

        if old.grace_task is not None and not old.grace_task.done():
            old.grace_task.cancel()
        old.grace_task = None
        old.websocket = conn.websocket
        old.disconnected = False

        # Keep the original ClientConnection object so the in-flight turn's
        # closure now writes to the new transport; alias the new transport id.
        self.clients.pop(conn.client_id, None)
        self.clients[old.client_id] = old
        self._conn_aliases[conn.client_id] = old
        logger.info(
            "Resumed connection instance=%s old_client=%s new_transport=%s",
            instance_id,
            old.client_id,
            conn.client_id,
        )
        return old

    async def _flush_outbox(self, conn: ClientConnection) -> None:
        if not conn.outbox:
            return
        pending = conn.outbox
        conn.outbox = []
        for envelope in pending:
            await conn.send_envelope(envelope)

    def _get_active_senses(self) -> Optional[ClientConnection]:
        for client in self.clients.values():
            if client.role == "senses":
                return client
        return None

    async def handle_raw_message(self, conn: ClientConnection, raw_text: str) -> None:
        resolved = self._resolve_conn(conn)
        if resolved is None:
            return
        conn = resolved
        try:
            envelope = parse_envelope(raw_text)
        except (ValueError, ValidationError) as exc:
            logger.warning("Invalid envelope from %s: %s", conn.client_id, exc)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(
                        code="INVALID_ENVELOPE",
                        message="消息信封格式非法，已忽略。",
                        recoverable=True,
                    ),
                )
            )
            return

        try:
            payload = parse_payload(envelope)
        except ValidationError as exc:
            logger.warning("Invalid payload for %s from %s: %s", envelope.type, conn.client_id, exc)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(
                        code="INVALID_PAYLOAD",
                        message=f"事件 {envelope.type} 的 payload 字段校验失败。",
                        recoverable=True,
                    ),
                    turn_id=envelope.turn_id,
                )
            )
            return

        if payload is None:
            logger.debug("Ignoring unknown event type=%s from client=%s", envelope.type, conn.client_id)
            return

        await self._dispatch(conn, envelope, payload)

    async def _dispatch(self, conn: ClientConnection, env: Envelope, payload: object) -> None:
        if isinstance(payload, SystemHelloPayload):
            conn = await self._maybe_resume_connection(conn, payload)
            conn.role = payload.role
            conn.client_name = payload.client_name
            conn.client_type = payload.client_type or (
                "body_generic" if payload.role == "body" else "senses"
            )
            conn.platform = payload.platform or (
                "macos"
                if conn.client_type == "body_macos"
                else ("windows" if conn.client_type == "body_windows" else "unknown")
            )
            conn.app_version = payload.app_version or ""
            conn.capabilities = payload.capabilities
            conn.ui_subscribed = bool(
                conn.client_type in ("body_macos", "body_windows")
                or conn.capabilities.native_approvals
                or conn.capabilities.native_desktop
                or conn.capabilities.mirror_turns
            )
            if payload.role == "senses":
                raw_payload = env.payload or {}
                self.senses_platform = str(raw_payload.get("platform", self.senses_platform))
                perms = raw_payload.get("permissions")
                if isinstance(perms, dict):
                    self.senses_permissions = PermissionStatus.model_validate(perms)
                self.senses_permission_hint = str(raw_payload.get("permission_hint", ""))
            logger.info(
                "Handshake hello: client=%s role=%s type=%s name=%s platform=%s audio_out=%s auto_hide=%s host_caps=%d surfaces=%d",
                conn.client_id,
                conn.role,
                conn.client_type,
                conn.client_name,
                conn.platform,
                conn.capabilities.audio_output,
                conn.capabilities.auto_hide,
                len(conn.capabilities.host_capabilities),
                len(conn.capabilities.surfaces),
            )
            await self._send_welcome(conn)
            await self._send_privacy_state(conn)
            if conn.ui_subscribed or (conn.role == "body" and self._pending_approval_requests):
                await self._send_ui_state(conn)
            if payload.role == "senses":
                await self._broadcast_privacy_state(exclude_client_id=conn.client_id)
            await self._flush_outbox(conn)
            return

        if isinstance(payload, SystemPingPayload):
            await conn.send_envelope(
                make_envelope("brain", "system.pong", SystemPongPayload(client_ts=payload.client_ts))
            )
            return

        if isinstance(payload, SystemHotkeyTriggeredPayload):
            logger.info(
                "Received system.hotkey_triggered from %s action=%s hotkey=%s",
                conn.client_id,
                payload.action,
                payload.hotkey,
            )
            if payload.action == "cancel":
                await self._cancel_active_turn_or_bodies(conn, notify=True, target_turn_id=env.turn_id)
            out_env = make_envelope("brain", "system.hotkey_triggered", payload)
            for client in list(self.clients.values()):
                if client.role in ("body", None):
                    try:
                        await client.send_envelope(out_env)
                    except Exception:
                        logger.debug("Failed broadcasting hotkey action to %s", client.client_id)
            return

        if isinstance(payload, SystemConfigSetPayload):
            try:
                self.llm_router.set_active_profile(payload.profile)
            except LLMError as exc:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "system.error",
                        SystemErrorPayload(code=exc.code, message=exc.message, recoverable=exc.recoverable),
                    )
                )
                return
            await self._broadcast_welcome_to_bodies()
            return

        if isinstance(payload, SystemPrivacySetPayload):
            self.privacy_mode = payload.mode
            if self.privacy_mode == "off":
                self.context_store.clear_window_context()
            logger.info("Privacy mode updated -> %s", self.privacy_mode)
            await self._broadcast_privacy_state()
            return

        if isinstance(payload, ContextWindowChangedPayload):
            if self.privacy_mode == "off":
                logger.debug("Ignoring window update because privacy_mode is OFF")
                return
            self.context_store.update_window(payload)
            logger.info(
                "Updated context.window_changed: app=%s masked=%s self=%s",
                payload.app_name,
                payload.privacy_masked,
                payload.is_self_window,
            )
            await self._broadcast_privacy_state()
            return

        if isinstance(payload, ContextGameStatePayload):
            self.context_store.update_game_state(payload)
            return

        if isinstance(payload, ContextOcrSnippetPayload):
            self.context_store.update_ocr(payload)
            return

        if isinstance(payload, ContextScreenRefPayload):
            fut = self._pending_captures.get(payload.request_id)
            if fut is not None and not fut.done():
                fut.set_result(payload)
            elif payload.artifact_id:
                self.artifact_store.delete(payload.artifact_id)
            return

        if isinstance(payload, ToolApprovalResponsePayload):
            entry = self._pending_approvals.get(payload.approval_id)
            if entry is not None:
                _, fut = entry
                if not fut.done():
                    responder = conn.client_type or conn.client_name or conn.client_id
                    self._approval_responders[payload.approval_id] = (
                        responder,
                        payload.answer_text or "",
                    )
                    fut.set_result(payload)
                return
            # D3: Post-restart recovered wait condition (no in-memory future):
            # resolve atomically in SQLite; only the first valid responder wins.
            if getattr(self, "turn_runtime", None) is not None:
                ok_res, _, proj = await self.turn_runtime.resolve_wait_by_request_id(
                    payload.approval_id,
                    turn_id=str(getattr(payload, "turn_id", "") or ""),
                    next_status="running" if payload.approved else "cancelled",
                )
                if ok_res and proj is not None:
                    responder = conn.client_type or conn.client_name or conn.client_id
                    await self._broadcast_approval_resolved(
                        approval_id=payload.approval_id,
                        turn_id=str(proj.get("turn_id") or payload.turn_id or ""),
                        approved=bool(payload.approved),
                        answered_by=responder,
                        answer_text=payload.answer_text or "",
                    )
            return

        if isinstance(payload, UISetStatePayload):
            conn.ui_subscribed = True
            await self._handle_ui_set_state(payload)
            return

        if isinstance(payload, UICommandPayload):
            await self._handle_ui_command(conn, payload)
            return

        if isinstance(payload, UICommandResultPayload):
            fut = self._ui_command_futures.pop(payload.command_id, None)
            if fut is not None and not fut.done():
                fut.set_result(payload)
            req_cid = self._command_requesters.pop(payload.command_id, None)
            if req_cid and req_cid in self.clients:
                try:
                    await self.clients[req_cid].send_envelope(
                        make_envelope("brain", "ui.command_result", payload)
                    )
                except Exception:
                    pass
            return

        if isinstance(payload, HostCapabilityResultPayload):
            self.host_broker.handle_result(payload, client_id=conn.client_id)
            return

        if isinstance(payload, SurfaceContextChangedPayload):
            self.surface_broker.update_context(conn.client_id, payload)
            return

        if isinstance(payload, SurfaceActionResultPayload):
            self.surface_broker.handle_result(payload, client_id=conn.client_id)
            return

        if isinstance(payload, InputCancelPayload):
            target_turn = env.turn_id or conn.active_turn_id
            logger.info(
                "Received input.cancel from %s target_turn=%s reason=%s",
                conn.client_id,
                target_turn,
                payload.reason,
            )
            await self._cancel_active_turn_or_bodies(
                conn, notify=True, target_turn_id=target_turn
            )
            return

        if isinstance(payload, AudioInputStartPayload):
            await self._handle_audio_input_start(conn, env, payload)
            return

        if isinstance(payload, AudioInputChunkPayload):
            await self._handle_audio_input_chunk(conn, env, payload)
            return

        if isinstance(payload, AudioInputEndPayload):
            await self._handle_audio_input_end(conn, env, payload)
            return

        if isinstance(payload, InputTextPayload):
            turn_id = env.turn_id or new_turn_id()
            await self._start_turn(
                conn,
                turn_id,
                payload.text,
                attachments=list(payload.attachments or []),
                context_refs=list(payload.context_refs or []),
                worker_slug=payload.worker_slug,
                selected_skill_ids=list(payload.selected_skill_ids or []),
                allow_worker_mention_fallback=payload.allow_worker_mention_fallback,
                turn_mode=payload.turn_mode or "default",
                source_text=payload.source_text or "",
                thinking_mode=payload.thinking_mode,
                permission_mode=payload.permission_mode,
                thread_id=payload.thread_id,
            )
            return

        if isinstance(payload, InputActionPayload):
            await self._handle_action(conn, env, payload)
            return

    async def _handle_action(
        self,
        conn: ClientConnection,
        env: Envelope,
        payload: InputActionPayload,
    ) -> None:
        if payload.action == "thread_new":
            prev_thread_id = normalize_thread_id(payload.thread_id)
            requested_new_id = normalize_thread_id(
                str((payload.data or {}).get("new_thread_id") or "")
            )
            requested_title = str((payload.data or {}).get("title") or "").strip()[:120]
            archive_previous = bool((payload.data or {}).get("archive_previous", False))
            self._approved_tools_by_client.pop(self._approval_scope_key(conn), None)
            created_thread_id = requested_new_id or new_thread_id()
            if self.memory_backend is not None:
                if prev_thread_id:
                    self.context_builder.invalidate_l1_snapshot(prev_thread_id)
                    if archive_previous:
                        await self.memory_backend.archive_session(prev_thread_id, archived=True)
                    if self.memory_extractor is not None:
                        self.memory_extractor.schedule_session_archive(
                            session_id=prev_thread_id,
                            context_store=self.context_store,
                        )
                new_sess = await self.memory_backend.get_or_create_session(
                    created_thread_id,
                    title=requested_title,
                    reactivate=True,
                )
                created_thread_id = new_sess.session_id
            else:
                self.memory_store.clear(f"{conn.client_id}:{created_thread_id}")
            logger.info(
                "Started new conversation thread=%s (prev=%s, archive_prev=%s) for client=%s",
                created_thread_id,
                prev_thread_id or "-",
                archive_previous,
                conn.client_id,
            )
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "output.tool_status",
                    OutputToolStatusPayload(
                        status="completed",
                        tool="thread",
                        label="已开启新对话，原有对话仍保存在工作区",
                    ),
                )
            )
            return

        if payload.action == "thread_resume":
            target_tid = normalize_thread_id(
                payload.thread_id or str((payload.data or {}).get("thread_id") or "")
            )
            if target_tid and self.memory_backend is not None:
                await self.memory_backend.get_or_create_session(target_tid, reactivate=True)
            logger.info(
                "Resumed conversation thread=%s for client=%s",
                target_tid or "default",
                conn.client_id,
            )
            return

        if payload.action == "clear_history":
            target_tid = normalize_thread_id(payload.thread_id)
            self._approved_tools_by_client.pop(self._approval_scope_key(conn), None)
            if target_tid:
                self.memory_store.clear(f"{conn.client_id}:{target_tid}")
                if self.memory_backend is not None:
                    self.context_builder.invalidate_l1_snapshot(target_tid)
                    await self.memory_backend.archive_session(target_tid, archived=True)
                    if self.memory_extractor is not None:
                        self.memory_extractor.schedule_session_archive(
                            session_id=target_tid,
                            context_store=self.context_store,
                        )
                logger.info(
                    "Cleared & archived thread=%s for client=%s",
                    target_tid,
                    conn.client_id,
                )
            else:
                self.memory_store.clear(conn.client_id)
                if self.memory_backend is not None:
                    prev_session = await self.memory_backend.get_or_create_active_session()
                    self.context_builder.invalidate_l1_snapshot(prev_session.session_id)
                    await self.memory_backend.create_new_session(archive_previous=True)
                    if self.memory_extractor is not None:
                        self.memory_extractor.schedule_session_archive(
                            session_id=prev_session.session_id,
                            context_store=self.context_store,
                        )
                logger.info("Cleared short-term memory & archived active session for client=%s", conn.client_id)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "output.tool_status",
                    OutputToolStatusPayload(
                        status="completed",
                        tool="memory",
                        label="已清空本轮对话并归档记忆（桌面感知状态保持正常）",
                    ),
                )
            )
            return

        if payload.action == "dismiss":
            # Fold/unfold is client-local. Accept it silently instead of
            # synthesising a turn (the v1 behaviour was an LLM prompt).
            return

        turn_id = env.turn_id or new_turn_id()

        # D4: Durable Turn control actions (turn_steer / turn_replay) have independent
        # server-side thread ownership, turn_id, and cursor validation (bypassing card_id
        # anti-forgery while keeping ordinary card anti-forgery 100% intact below).
        if payload.action in ("turn_steer", "turn_replay"):
            data = payload.data if isinstance(payload.data, dict) else {}
            target_turn_id = str(data.get("turn_id") or env.turn_id or "").strip()
            conn_thread = str(getattr(conn, "active_thread_id", "") or "").strip()
            req_thread = str(payload.thread_id or data.get("thread_id") or "").strip()
            if not target_turn_id:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.tool_status",
                        OutputToolStatusPayload(
                            status="error",
                            tool=payload.action,
                            label="缺少目标 turn_id",
                            detail=json.dumps({"ok": False, "error": "missing_turn_id"}, ensure_ascii=False),
                        ),
                        turn_id=turn_id,
                    )
                )
                return
            if conn_thread and req_thread and conn_thread != req_thread:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.tool_status",
                        OutputToolStatusPayload(
                            status="error",
                            tool=payload.action,
                            label="线程归属校验失败",
                            detail=json.dumps({"ok": False, "error": "thread_mismatch"}, ensure_ascii=False),
                        ),
                        turn_id=target_turn_id,
                    )
                )
                return
            effective_thread = conn_thread or req_thread
            if not effective_thread:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.tool_status",
                        OutputToolStatusPayload(
                            status="error",
                            tool=payload.action,
                            label="缺少会话线程标识",
                            detail=json.dumps({"ok": False, "error": "missing_thread_id"}, ensure_ascii=False),
                        ),
                        turn_id=target_turn_id,
                    )
                )
                return

            if payload.action == "turn_steer":
                steer_text = str(data.get("content") or "").strip()
                steer_id = str(data.get("steer_id") or "").strip() or None
                ok, reason, steer_rec = await self.turn_runtime.submit_steer(
                    turn_id=target_turn_id,
                    thread_id=effective_thread,
                    content=steer_text,
                    steer_id=steer_id,
                )
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.tool_status",
                        OutputToolStatusPayload(
                            status="completed" if ok else "error",
                            tool="turn_steer",
                            label=f"插话{reason}" if not ok else "已接收并落库插话，将在下一个安全边界生效",
                            detail=json.dumps(
                                {"ok": ok, "reason": reason, "steer": steer_rec},
                                ensure_ascii=False,
                            ),
                        ),
                        turn_id=target_turn_id,
                    )
                )
                return

            # payload.action == "turn_replay"
            raw_seq = data.get("last_seq", 0)
            raw_epoch = data.get("run_epoch")
            try:
                if isinstance(raw_seq, bool):
                    raise ValueError("bool cursor")
                last_seq = int(raw_seq)
                if last_seq < 0:
                    raise ValueError("negative cursor")
                client_epoch: Optional[int] = None
                if raw_epoch is not None:
                    if isinstance(raw_epoch, bool):
                        raise ValueError("bool epoch")
                    client_epoch = int(raw_epoch)
                    if client_epoch < 0:
                        raise ValueError("negative epoch")
            except (TypeError, ValueError):
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.tool_status",
                        OutputToolStatusPayload(
                            status="error",
                            tool="turn_replay",
                            label="回放游标无效",
                            detail=json.dumps({"ok": False, "error": "invalid_cursor"}, ensure_ascii=False),
                        ),
                        turn_id=target_turn_id,
                    )
                )
                return

            replay = await self.turn_runtime.replay_or_snapshot(
                turn_id=target_turn_id,
                thread_id=effective_thread,
                client_epoch=client_epoch,
                last_seq=last_seq,
            )
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "output.tool_status",
                    OutputToolStatusPayload(
                        status="done" if replay.get("ok") else "error",
                        tool="turn_replay",
                        label="已同步会话状态" if replay.get("ok") else str(replay.get("error") or "sync_failed"),
                        detail=json.dumps(replay, ensure_ascii=False),
                    ),
                    turn_id=target_turn_id,
                )
            )
            return

        # Card actions must match a card the server just issued. This is both
        # the anti-forgery check and the reason unknown actions can no longer
        # be interpolated into a prompt.
        card_id = str(payload.card_id or "")
        allowed_actions = self._card_actions.get(card_id)
        if allowed_actions is None or payload.action not in allowed_actions:
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(
                        code="invalid_card_action",
                        message="卡片动作已失效，请重新发起请求。",
                        recoverable=True,
                    ),
                    turn_id=turn_id,
                )
            )
            return

        if payload.capability_token is not None:
            await self._handle_plugin_card_action(conn, env, payload)
            return

        if payload.action == "more_hint":
            prompt_text = "请基于刚才的防剧透提示，给出更进一步的第 2 级提示（依然尽量避免直接剧透结局）。"
        else:
            registered_prompts = self._card_action_prompts.get(card_id) or {}
            prompt_text = str(registered_prompts.get(payload.action) or "").strip()
            if prompt_text and isinstance(payload.data, dict) and payload.data:
                import json as _json
                compact_data = _json.dumps(payload.data, ensure_ascii=False)[:1500]
                prompt_text = f"{prompt_text}\n\n【用户在交互界面中的当前状态】\n{compact_data}"
        if not prompt_text:
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(
                        code="unsupported_card_action",
                        message="该卡片动作暂不支持。",
                        recoverable=True,
                    ),
                    turn_id=turn_id,
                )
            )
            return
        await self._start_turn(
            conn,
            turn_id,
            prompt_text,
            context_refs=list(payload.context_refs or []),
            worker_slug=payload.worker_slug,
            selected_skill_ids=list(payload.selected_skill_ids or []),
            allow_worker_mention_fallback=payload.allow_worker_mention_fallback,
            turn_mode=payload.turn_mode or "default",
            source_text=payload.source_text or "",
            thinking_mode=payload.thinking_mode,
            thread_id=payload.thread_id,
        )

    async def _handle_plugin_card_action(
        self,
        conn: ClientConnection,
        env: Envelope,
        payload: InputActionPayload,
    ) -> None:
        """Consume a server capability and dispatch without starting an LLM turn."""
        from brain.hub.turn_finalizer import TurnFinalizer
        from brain.plugins.card_actions import CardActionCapabilityError

        turn_id = env.turn_id or new_turn_id()
        thread_id = normalize_thread_id(payload.thread_id)
        data = payload.data if isinstance(payload.data, dict) else {}
        finalizer = TurnFinalizer(self, conn, turn_id, "", thread_id)
        self._turn_finalizers[turn_id] = finalizer
        trace_handle = None
        from brain.tools.base import finish_trace_span, resolve_trace_emitter, start_trace_span

        trace_emitter = resolve_trace_emitter(self)
        invocation = None
        try:
            if trace_emitter is not None:
                trace_handle = start_trace_span(
                    trace_emitter,
                    self.config,
                    trace_id=f"trc_{turn_id}",
                    turn_id=turn_id,
                    origin_turn_id=turn_id,
                    session_id=thread_id,
                    phase="execute",
                    component=f"card_action:{payload.action}",
                    summary=f"确定性卡片动作 {payload.action}",
                )
                finalizer.bind_trace(trace_handle)
            invocation = self._card_action_registry.consume(
                payload.capability_token or "",
                card_id=str(payload.card_id or ""),
                thread_id=thread_id,
                plugin_id=str(data.get("plugin_id") or "") or None,
                action_id=payload.action,
                data=data,
            )
            handler = self._card_action_registry.handler_for(
                invocation.plugin_id, invocation.action_id
            )
            await finalizer.start(command=True)
            result = handler(invocation)
            if inspect.isawaitable(result):
                result = await result
            if result is None:
                answer = "已完成。"
                card = None
            elif isinstance(result, str):
                answer = result
                card = None
            elif isinstance(result, dict):
                if result.get("ok") is False:
                    await finalizer.fail(
                        code="card_action_failed",
                        message=self.config.redact_secrets(
                            str(result.get("error") or result.get("output") or "卡片动作执行失败。")
                        ),
                    )
                    return
                answer = str(result.get("text") or result.get("output") or "")
                card = result.get("card")
            else:
                answer = json.dumps(result, ensure_ascii=False, default=str)
                card = None
            answer = self.config.redact_secrets(answer)
            if answer:
                await finalizer.emit_text(answer)
                await finalizer.finish_text()
            history_cards = []
            if isinstance(card, dict):
                card = {"card_id": card.get("card_id") or f"card_{turn_id}", **card}
                await finalizer.emit_card(card)
                history_cards.append(card)
            elif card is not None:
                await finalizer.emit_card(card)
                history_cards.append(
                    card.model_dump() if hasattr(card, "model_dump") else dict(card)
                )
            persist_task = asyncio.create_task(
                finalizer.persist_history(answer, card_payloads=history_cards)
            )
            await finalizer.complete()
            await asyncio.shield(persist_task)
        except CardActionCapabilityError as exc:
            logger.info("Rejected card action %s: %s", payload.action, exc.code)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(code=exc.code, message=exc.args[0], recoverable=True),
                    turn_id=turn_id,
                )
            )
        except asyncio.CancelledError:
            await finalizer.cancel()
            raise
        except Exception:
            logger.warning("Card action handler failed: %s", payload.action, exc_info=True)
            await finalizer.fail(
                code="card_action_failed",
                message="卡片动作执行失败，请稍后重试。",
            )
        finally:
            finalizer.finish_trace()
            finalizer.close()

    async def _send_welcome(self, conn: ClientConnection) -> None:
        welcome = SystemWelcomePayload(
            server_version=SERVER_VERSION,
            active_profile=self.llm_router.active_profile,
            profiles=self.llm_router.list_public_profiles(),
            shortcuts=self._build_shortcuts_sync_payload(),
        )
        await conn.send_envelope(make_envelope("brain", "system.welcome", welcome))

    def _build_privacy_state(self) -> SystemPrivacyStatePayload:
        return SystemPrivacyStatePayload(
            mode=self.privacy_mode,
            senses_connected=self._get_active_senses() is not None,
            platform=self.senses_platform,
            permissions=self.senses_permissions,
            permission_hint=self.senses_permission_hint,
            active_window_summary=self.context_store.get_window_summary(),
        )

    async def _send_privacy_state(self, conn: ClientConnection) -> None:
        state_payload = self._build_privacy_state()
        await conn.send_envelope(make_envelope("brain", "system.privacy_state", state_payload))

    async def _broadcast_privacy_state(self, *, exclude_client_id: Optional[str] = None) -> None:
        state_payload = self._build_privacy_state()
        for client in list(self.clients.values()):
            if exclude_client_id and client.client_id == exclude_client_id:
                continue
            if client.role in ("body", "senses"):
                try:
                    await client.send_envelope(
                        make_envelope("brain", "system.privacy_state", state_payload)
                    )
                except Exception:
                    logger.debug("Failed sending privacy_state to %s", client.client_id)

    async def _broadcast_welcome_to_bodies(self) -> None:
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await self._send_welcome(client)
                except Exception:
                    logger.debug("Failed sending welcome broadcast to %s", client.client_id)

    async def _cancel_active_turn_or_bodies(
        self,
        sender_conn: ClientConnection,
        *,
        notify: bool,
        target_turn_id: Optional[str] = None,
    ) -> None:
        if sender_conn.role == "senses":
            for client in list(self.clients.values()):
                if client.role == "body":
                    await self._cancel_active_turn(
                        client, notify=notify, target_turn_id=target_turn_id
                    )
            return
        await self._cancel_active_turn(
            sender_conn, notify=notify, target_turn_id=target_turn_id
        )

    async def _cancel_tts_for_turn(self, turn_id: Optional[str]) -> None:
        if not turn_id:
            return
        tts_task = self._tts_tasks.pop(turn_id, None)
        if tts_task is not None and not tts_task.done():
            tts_task.cancel()
            try:
                await tts_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    async def _cancel_active_turn(
        self,
        conn: ClientConnection,
        *,
        notify: bool,
        target_turn_id: Optional[str] = None,
    ) -> None:
        active_task = conn.active_task
        await self._cancel_turn_task(
            conn,
            task=active_task,
            old_turn_id=self._turn_task_ids.get(id(active_task), conn.active_turn_id) if active_task is not None else conn.active_turn_id,
            old_thread_id=getattr(conn, "active_thread_id", None) or "",
            notify=notify,
            target_turn_id=target_turn_id,
        )

    async def _cancel_turn_task(
        self,
        conn: ClientConnection,
        *,
        task: Optional[asyncio.Task[None]],
        old_turn_id: Optional[str],
        old_thread_id: str,
        notify: bool,
        target_turn_id: Optional[str] = None,
        preserve_reservation: bool = False,
    ) -> None:
        finalizer = self._turn_finalizers.get(old_turn_id or "")
        if task is None or task.done():
            if task is not None:
                self._turn_task_ids.pop(id(task), None)
            if not preserve_reservation and conn.active_task is task:
                conn.active_task = None
                conn.active_turn_id = None
                if hasattr(conn, "active_thread_id"):
                    conn.active_thread_id = None
            cancel_tid = target_turn_id or old_turn_id
            if cancel_tid:
                if getattr(self, "turn_runtime", None) is not None:
                    try:
                        await self.turn_runtime.cancel_turn(cancel_tid)
                    except Exception:
                        pass
                await self._cancel_tts_for_turn(cancel_tid)
            return

        if target_turn_id and old_turn_id and target_turn_id != old_turn_id:
            return

        # Capture this before cancelling: the task's finally block discards the
        # marker, but we must not emit a second turn_end for a turn that has
        # already completed (only its audio was still playing).
        end_already_sent = bool(old_turn_id and old_turn_id in self._turn_end_sent)
        logger.info("Cancelling active turn task turn_id=%s", old_turn_id)
        if old_turn_id and old_turn_id in self._turn_cancel_events:
            self._turn_cancel_events[old_turn_id].set()
        if old_turn_id and getattr(self, "turn_runtime", None) is not None:
            try:
                await self.turn_runtime.cancel_turn(old_turn_id)
            except Exception:
                pass
        for aid, (pending_tid, fut) in list(self._pending_approvals.items()):
            if pending_tid == old_turn_id and not fut.done():
                fut.cancel()
        await self._cancel_tts_for_turn(old_turn_id)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            self._turn_task_ids.pop(id(task), None)
            if not preserve_reservation and conn.active_task is task:
                conn.active_task = None
                conn.active_turn_id = None
                if hasattr(conn, "active_thread_id"):
                    conn.active_thread_id = None

        if notify and old_turn_id and not end_already_sent:
            if finalizer is not None:
                await finalizer.cancel()
            else:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "output.turn_end",
                        OutputTurnEndPayload(finish_reason="cancelled", thread_id=old_thread_id),
                        turn_id=old_turn_id,
                    )
                )
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "avatar.state",
                        AvatarStatePayload(emotion="neutral", intensity=0.5, activity="idle"),
                        turn_id=old_turn_id,
                    )
                )

    async def _send_shell_ui_action(
        self, action: str, args: Dict[str, Any]
    ) -> tuple[bool, str]:
        """Send a ui.command to the native shell and wait briefly for its ack.

        Used by Brain-side tools (e.g. opening the workspace) so the assistant
        can drive its own UI without going through the filesystem.
        """
        candidates = [
            c
            for c in self.clients.values()
            if c.role == "body" and c.capabilities.native_desktop
        ]
        if not candidates:
            return False, "shell_offline"
        target = candidates[0]

        command = UICommandPayload(
            command_id=f"ui_{uuid.uuid4().hex[:12]}",
            target="shell",
            action=action,
            args=args,
        )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[UICommandResultPayload] = loop.create_future()
        self._ui_command_futures[command.command_id] = fut
        try:
            await target.send_envelope(make_envelope("brain", "ui.command", command))
        except Exception:
            self._ui_command_futures.pop(command.command_id, None)
            return False, "target_send_failed"

        try:
            result = await asyncio.wait_for(fut, timeout=2.0)
        except asyncio.TimeoutError:
            self._ui_command_futures.pop(command.command_id, None)
            return True, ""
        if result.ok:
            return True, ""
        return False, result.error or "ui_command_failed"

    async def _handle_ui_command(
        self, conn: ClientConnection, payload: UICommandPayload
    ) -> None:
        if payload.action == "open_path":
            raw_path = str((payload.args or {}).get("path") or "").strip()
            # Resolve symlinks before checking the extension: a benign-looking
            # .md link must not be able to point at a .app/.command payload.
            resolved_path = os.path.realpath(os.path.expanduser(raw_path))
            suffix = Path(resolved_path).suffix.lower()
            if suffix in _DANGEROUS_OPEN_EXTENSIONS:
                await conn.send_envelope(
                    make_envelope(
                        "brain",
                        "ui.command_result",
                        UICommandResultPayload(
                            command_id=payload.command_id,
                            ok=False,
                            error="dangerous_executable_blocked",
                            data={"path": resolved_path, "suffix": suffix},
                        ),
                    )
                )
                return

        if payload.target == "all" and payload.action == "sync_state":
            conn.ui_subscribed = True
            await self._broadcast_ui_state()
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "ui.command_result",
                    UICommandResultPayload(command_id=payload.command_id, ok=True),
                )
            )
            return

        target_conn: Optional[ClientConnection] = None
        if payload.target == "avatar":
            for c in self.clients.values():
                if c.role == "body" and c.client_type == "body_godot":
                    target_conn = c
                    break
        elif payload.target == "shell":
            candidates = [
                c
                for c in self.clients.values()
                if c.role == "body" and c.capabilities.native_desktop
            ]
            if conn.platform != "unknown":
                for c in candidates:
                    if c.platform == conn.platform:
                        target_conn = c
                        break
            if target_conn is None and candidates:
                target_conn = candidates[0]
        elif payload.target == "senses":
            target_conn = self._get_active_senses()

        if target_conn is None:
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "ui.command_result",
                    UICommandResultPayload(
                        command_id=payload.command_id,
                        ok=False,
                        error="target_offline",
                    ),
                )
            )
            return

        self._command_requesters[payload.command_id] = conn.client_id
        try:
            await target_conn.send_envelope(make_envelope("brain", "ui.command", payload))
        except Exception:
            self._command_requesters.pop(payload.command_id, None)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "ui.command_result",
                    UICommandResultPayload(
                        command_id=payload.command_id,
                        ok=False,
                        error="target_send_failed",
                    ),
                )
            )

    async def invoke_host_capability(
        self,
        capability: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        turn_id: Optional[str] = None,
        preferred_client_id: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> HostCapabilityResult:
        return await self.host_broker.invoke(
            capability,
            args,
            turn_id=turn_id,
            preferred_client_id=preferred_client_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    async def invoke_background_host_capability(
        self,
        task_id: str,
        capability: str,
        args: Dict[str, Any],
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> HostCapabilityResult:
        return await self.invoke_host_capability(
            capability,
            args,
            turn_id=task_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    async def invoke_surface_action(
        self,
        surface_type: str,
        action: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        surface_id: str = "workspace_live_doc",
        turn_id: Optional[str] = None,
        preferred_client_id: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> SurfaceActionResult:
        return await self.surface_broker.invoke_action(
            surface_type,
            action,
            args,
            surface_id=surface_id,
            turn_id=turn_id,
            preferred_client_id=preferred_client_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    async def invoke_background_surface_action(
        self,
        task_id: str,
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> SurfaceActionResult:
        return await self.invoke_surface_action(
            surface_type,
            action,
            args,
            turn_id=task_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    def _get_primary_body_conn(
        self, fallback_conn: Optional[ClientConnection] = None
    ) -> Optional[ClientConnection]:
        bodies = [
            c
            for c in self.clients.values()
            if c.role == "body" and not getattr(c, "disconnected", False)
        ]
        # Any native desktop shell (macOS, Windows, etc.) is the product primary
        # surface; Godot is an optional decorative plugin and must never steal
        # primary routing.
        for c in bodies:
            if c.client_type != "body_godot" and getattr(c.capabilities, "native_desktop", False):
                return c
        for c in bodies:
            if c.client_type == "body_godot" or getattr(c.capabilities, "audio_output", False):
                return c
        if bodies:
            return bodies[0]
        return fallback_conn

    def _get_tts_target_conns(self, primary_conn: ClientConnection) -> List[ClientConnection]:
        godot_audio = [
            c
            for c in self.clients.values()
            if c.role == "body" and c.client_type == "body_godot" and c.capabilities.audio_output
        ]
        if godot_audio:
            return godot_audio
        targets: List[ClientConnection] = []
        seen: set[str] = set()
        for c in (primary_conn, *self.clients.values()):
            if c.client_id in seen:
                continue
            seen.add(c.client_id)
            if c.role == "body" and c.capabilities.audio_output:
                targets.append(c)
        return targets

    def attach_context_paths(
        self,
        raw_paths: List[str],
        *,
        source: str = "manual",
        append: bool = True,
    ) -> AttachPathsResult:
        return self.batch_path_store.attach(
            raw_paths,
            source=source,
            append=append,
            max_paths=self.config.batch_context.max_paths,
            max_tree_depth=self.config.batch_context.max_tree_depth,
        )

    async def apply_config_update(self, fresh_cfg: AppConfig) -> None:
        """Apply hot-reloaded settings (API keys, profiles, audio, privacy, godot) across Hub."""
        self.config = fresh_cfg
        self.llm_router.reload_config(fresh_cfg)
        self.privacy_mode = fresh_cfg.privacy.default_mode
        if hasattr(self.asr_provider, "update_config"):
            self.asr_provider.update_config(fresh_cfg.audio.asr)  # type: ignore[attr-defined]
        elif hasattr(self.asr_provider, "config"):
            self.asr_provider.config = fresh_cfg.audio.asr  # type: ignore[attr-defined]
        if hasattr(self.tts_provider, "update_config"):
            self.tts_provider.update_config(fresh_cfg.audio.tts)  # type: ignore[attr-defined]
        elif hasattr(self.tts_provider, "config"):
            self.tts_provider.config = fresh_cfg.audio.tts  # type: ignore[attr-defined]
        if hasattr(self.screen_router, "reload_config"):
            self.screen_router.reload_config(fresh_cfg)
        elif hasattr(self.screen_router, "ocr_provider") and hasattr(
            self.screen_router.ocr_provider, "config"
        ):
            self.screen_router.ocr_provider.config = fresh_cfg.ocr  # type: ignore[attr-defined]
        inbox_tool = self.tool_registry.get("inbox_scan")
        if inbox_tool is not None and hasattr(inbox_tool, "config"):
            inbox_tool.config = fresh_cfg  # type: ignore[attr-defined]
        image_tool = self.tool_registry.get("web_image_search")
        if fresh_cfg.tools.image_search.enabled:
            if image_tool is not None and hasattr(image_tool, "update_config"):
                image_tool.update_config(fresh_cfg.tools.image_search)  # type: ignore[attr-defined]
            elif image_tool is None:
                from brain.tools.image_search import ImageSearchTool

                self.tool_registry.register(ImageSearchTool(fresh_cfg.tools.image_search))
        elif image_tool is not None:
            self.tool_registry.unregister("web_image_search")
            close = getattr(image_tool, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    logger.debug("Failed closing disabled image search tool", exc_info=True)
        image_gen_tool = self.tool_registry.get("generate_image")
        if fresh_cfg.tools.image_gen.enabled:
            if image_gen_tool is not None and hasattr(image_gen_tool, "update_config"):
                image_gen_tool.update_config(fresh_cfg.tools.image_gen)  # type: ignore[attr-defined]
            elif image_gen_tool is None:
                from brain.tools.image_gen import ImageGenerationTool

                self.tool_registry.register(ImageGenerationTool(fresh_cfg.tools.image_gen))
        elif image_gen_tool is not None:
            self.tool_registry.unregister("generate_image")
            close = getattr(image_gen_tool, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    logger.debug("Failed closing disabled image gen tool", exc_info=True)
        # web_search/web_fetch cache their API key at construction time; without
        # this a key entered in settings only took effect after an app restart.
        for tool_name in ("web_search", "web_fetch"):
            web_tool = self.tool_registry.get(tool_name)
            if web_tool is None:
                continue
            if hasattr(web_tool, "update_config"):
                web_tool.update_config(fresh_cfg.tools.web_search)  # type: ignore[attr-defined]
            elif hasattr(web_tool, "config"):
                web_tool.config = fresh_cfg.tools.web_search  # type: ignore[attr-defined]
        self.router_include_mcp = False
        self.router_tool_registry = build_router_registry(
            self.tool_registry,
            extra_tool_names=self.router_extra_tool_names,
        )
        await self._broadcast_welcome_to_bodies()
        await self._broadcast_privacy_state()
        await self._broadcast_shortcuts_sync()
        await self._broadcast_ui_state()

    async def broadcast_tool_notice(self, tool: str, label: str) -> None:
        env = make_envelope(
            "brain",
            "output.tool_status",
            OutputToolStatusPayload(status="completed", tool=tool, label=label),
        )
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await client.send_envelope(env)
                except Exception:
                    logger.debug("Failed broadcasting tool notice to %s", client.client_id)

    async def handle_raw_bytes(self, conn: ClientConnection, raw_bytes: bytes) -> None:
        """Accept raw binary WS PCM chunk routed to client's active audio input session."""
        resolved = self._resolve_conn(conn)
        if resolved is None:
            return
        conn = resolved
        tid = self._latest_audio_turn_by_client.get(conn.client_id)
        if not tid:
            return
        buf = self._active_audio_inputs.get(tid)
        if buf is None:
            return
        remaining = max(0, buf.max_bytes - buf.total_bytes)
        if remaining > 0 and raw_bytes:
            sliced = raw_bytes[:remaining]
            buf.pcm_chunks.append(sliced)
            buf.total_bytes += len(sliced)

    async def _handle_audio_input_start(
        self,
        conn: ClientConnection,
        env: Envelope,
        payload: AudioInputStartPayload,
    ) -> None:
        # Barge-in immediately on any active speech / turn
        await self._cancel_active_turn_or_bodies(conn, notify=True, target_turn_id=None)
        tid = payload.turn_id or env.turn_id or new_turn_id()
        sr = max(8000, int(payload.sample_rate or self.config.audio.ptt.sample_rate))
        ch = max(1, int(payload.channels or 1))
        max_bytes = sr * ch * 2 * max(5, int(self.config.audio.ptt.max_record_sec))
        self._active_audio_inputs[tid] = _AudioInputBuffer(
            turn_id=tid,
            source_client_id=conn.client_id,
            sample_rate=sr,
            channels=ch,
            max_bytes=max_bytes,
        )
        self._latest_audio_turn_by_client[conn.client_id] = tid
        target = self._get_primary_body_conn(fallback_conn=conn)
        if target is not None:
            try:
                await target.send_envelope(
                    make_envelope(
                        "brain",
                        "avatar.state",
                        AvatarStatePayload(emotion="neutral", intensity=0.8, activity="thinking"),
                        turn_id=tid,
                    )
                )
            except Exception:
                pass

    async def _handle_audio_input_chunk(
        self,
        conn: ClientConnection,
        env: Envelope,
        payload: AudioInputChunkPayload,
    ) -> None:
        tid = payload.turn_id or env.turn_id or self._latest_audio_turn_by_client.get(conn.client_id)
        if not tid:
            return
        buf = self._active_audio_inputs.get(tid)
        if buf is None or not payload.data_b64:
            return
        try:
            chunk = base64.b64decode(payload.data_b64)
        except Exception:
            return
        remaining = max(0, buf.max_bytes - buf.total_bytes)
        if remaining > 0 and chunk:
            sliced = chunk[:remaining]
            buf.pcm_chunks.append(sliced)
            buf.total_bytes += len(sliced)

    async def _handle_audio_input_end(
        self,
        conn: ClientConnection,
        env: Envelope,
        payload: AudioInputEndPayload,
    ) -> None:
        tid = payload.turn_id or env.turn_id or self._latest_audio_turn_by_client.get(conn.client_id)
        if not tid:
            return
        buf = self._active_audio_inputs.pop(tid, None)
        if self._latest_audio_turn_by_client.get(conn.client_id) == tid:
            self._latest_audio_turn_by_client.pop(conn.client_id, None)
        if buf is None:
            return

        target = self._get_primary_body_conn(fallback_conn=conn)
        if target is None:
            return

        if not self.config.audio.enabled:
            await self._emit_direct_guidance(
                target,
                tid,
                "语音功能当前已在配置中关闭。",
                emotion="neutral",
            )
            return

        pcm_bytes = b"".join(buf.pcm_chunks)
        if not pcm_bytes:
            await target.send_envelope(
                make_envelope(
                    "brain",
                    "avatar.state",
                    AvatarStatePayload(emotion="neutral", intensity=0.5, activity="idle"),
                    turn_id=tid,
                )
            )
            return

        await target.send_envelope(
            make_envelope(
                "brain",
                "output.tool_status",
                OutputToolStatusPayload(status="running", tool="asr", label="正在识别语音…"),
                turn_id=tid,
            )
        )
        try:
            asr_res = await self.asr_provider.transcribe_pcm(
                pcm_bytes, sample_rate=buf.sample_rate, channels=buf.channels
            )
        except Exception as exc:
            safe_err = self.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning("ASR transcription failed (falling back to text bubble): %s", safe_err)
            await target.send_envelope(
                make_envelope(
                    "brain",
                    "output.tool_status",
                    OutputToolStatusPayload(status="error", tool="asr", label="语音识别失败，请改用文字或重试"),
                    turn_id=tid,
                )
            )
            await target.send_envelope(
                make_envelope(
                    "brain",
                    "avatar.state",
                    AvatarStatePayload(emotion="confused", intensity=0.7, activity="idle"),
                    turn_id=tid,
                )
            )
            return

        if self.memory_backend is not None and asr_res.estimated_cost_cny > 0:
            active_session_id = ""
            try:
                sess = await self.memory_backend.get_or_create_active_session()
                active_session_id = sess.session_id
            except Exception:
                pass
            await self._record_usage_and_alert(
                conn=target,
                turn_id=tid,
                session_id=active_session_id,
                turn_usages=[
                    LLMUsage(
                        profile="audio_asr",
                        provider=self.config.audio.asr.provider,
                        slot="asr",
                        model=self.config.audio.asr.model,
                        estimated_cost_cny=asr_res.estimated_cost_cny,
                    )
                ],
            )

        transcript = (asr_res.text or "").strip()
        if not transcript:
            await target.send_envelope(
                make_envelope(
                    "brain",
                    "output.tool_status",
                    OutputToolStatusPayload(status="completed", tool="asr", label="未检测到清晰语音"),
                    turn_id=tid,
                )
            )
            await target.send_envelope(
                make_envelope(
                    "brain",
                    "avatar.state",
                    AvatarStatePayload(emotion="neutral", intensity=0.5, activity="idle"),
                    turn_id=tid,
                )
            )
            return

        await target.send_envelope(
            make_envelope(
                "brain",
                "output.tool_status",
                OutputToolStatusPayload(status="completed", tool="asr", label=f"我听到：「{transcript[:60]}」"),
                turn_id=tid,
            )
        )
        await self._start_turn(target, tid, transcript)

    async def _run_tts_worker(
        self,
        *,
        turn_id: str,
        targets: List[ClientConnection],
        queue: asyncio.Queue[Optional[str]],
        cancel_event: asyncio.Event,
        session_id: str,
        usage_conn: ClientConnection,
    ) -> None:
        started = False
        seq = 0
        sentence_index = 0
        finish_reason: str = "completed"
        sample_rate = max(8000, int(self.config.audio.tts.sample_rate or 24000))

        try:
            while True:
                sentence = await queue.get()
                if sentence is None:
                    break
                if cancel_event.is_set():
                    finish_reason = "cancelled"
                    break

                if not started:
                    start_env = make_envelope(
                        "brain",
                        "audio.output_start",
                        AudioOutputStartPayload(
                            turn_id=turn_id,
                            sample_rate=sample_rate,
                            channels=1,
                            format="pcm_s16le",
                        ),
                        turn_id=turn_id,
                    )
                    for t in targets:
                        await t.send_envelope(start_env)
                    started = True

                async for pcm_chunk in self.tts_provider.synthesize_pcm_stream(
                    sentence, voice=self.config.audio.tts.voice
                ):
                    if cancel_event.is_set():
                        finish_reason = "cancelled"
                        raise asyncio.CancelledError
                    if not pcm_chunk:
                        continue
                    seq += 1
                    chunk_env = make_envelope(
                        "brain",
                        "audio.output_chunk",
                        AudioOutputChunkPayload(
                            turn_id=turn_id,
                            seq=seq,
                            sentence_index=sentence_index,
                            data_b64=base64.b64encode(pcm_chunk).decode("ascii"),
                            sample_rate=sample_rate,
                            format="pcm_s16le",
                        ),
                        turn_id=turn_id,
                    )
                    for t in targets:
                        await t.send_envelope(chunk_env)

                if self.memory_backend is not None:
                    tts_cost = estimate_tts_cost_cny(sentence)
                    if tts_cost > 0:
                        await self._record_usage_and_alert(
                            conn=usage_conn,
                            turn_id=turn_id,
                            session_id=session_id,
                            turn_usages=[
                                LLMUsage(
                                    profile="audio_tts",
                                    provider=self.config.audio.tts.provider,
                                    slot="tts",
                                    model=self.config.audio.tts.model,
                                    estimated_cost_cny=tts_cost,
                                )
                            ],
                        )
                sentence_index += 1
        except asyncio.CancelledError:
            finish_reason = "cancelled"
            raise
        except Exception as exc:
            finish_reason = "error"
            safe_err = self.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning("TTS synthesis degraded gracefully (%s): %s", turn_id, safe_err)
        finally:
            self._tts_tasks.pop(turn_id, None)
            if started:
                end_env = make_envelope(
                    "brain",
                    "audio.output_end",
                    AudioOutputEndPayload(
                        turn_id=turn_id,
                        finish_reason=finish_reason,  # type: ignore[arg-type]
                    ),
                    turn_id=turn_id,
                )
                for t in targets:
                    try:
                        await t.send_envelope(end_env)
                    except Exception:
                        pass

    async def broadcast_proactive_notice(
        self, notice: OutputProactiveNoticePayload
    ) -> None:
        env = make_envelope("brain", "output.proactive_notice", notice)
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await client.send_envelope(env)
                except Exception:
                    logger.debug("Failed broadcasting proactive_notice to %s", client.client_id)

    async def broadcast_soft_alert(self, message: str) -> None:
        env = make_envelope(
            "brain",
            "system.error",
            SystemErrorPayload(code="USAGE_SOFT_ALERT", message=message, recoverable=True),
        )
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await client.send_envelope(env)
                except Exception:
                    logger.debug("Failed broadcasting soft_alert to %s", client.client_id)

    async def broadcast_task_status(self, payload: TaskStatusPayload) -> None:
        env = make_envelope("brain", "task.status", payload, turn_id=payload.task_id)
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await client.send_envelope(env)
                except Exception:
                    logger.debug("Failed broadcasting task.status to %s", client.client_id)

    async def dispatch_trace_events(self, events: List[Dict[str, Any]]) -> None:
        """Dispatch expendable Trace events without blocking task execution."""
        clients = [
            client for client in list(self.clients.values())
            if client.role in ("body", None) and client.ui_subscribed and not client.disconnected
        ]
        if not clients or not events:
            return

        async def _send_client(client: ClientConnection) -> None:
            for event in events:
                envelope = make_envelope(
                    "brain",
                    "trace.span_event",
                    event,
                    turn_id=str(event.get("origin_turn_id") or event.get("turn_id") or "") or None,
                )
                await client.send_envelope(envelope, queue_on_disconnect=False)

        async def _send_bounded(client: ClientConnection) -> None:
            try:
                await asyncio.wait_for(_send_client(client), timeout=0.5)
            except Exception:
                logger.debug("Trace client %s dropped a batch", client.client_id)

        await asyncio.gather(*(_send_bounded(client) for client in clients), return_exceptions=True)

    async def _broadcast_to_bodies(self, envelope: Any, label: str) -> None:
        for client in list(self.clients.values()):
            if client.role in ("body", None):
                try:
                    await client.send_envelope(envelope)
                except Exception:
                    logger.debug("Failed broadcasting %s to %s", label, client.client_id)

    async def broadcast_task_state_changed(self, payload: TaskStateChangedPayload) -> None:
        env = make_envelope(
            "brain", "task.state_changed", payload, turn_id=payload.task_id
        )
        await self._broadcast_to_bodies(env, "task.state_changed")

    async def broadcast_task_followup_acked(self, payload: TaskFollowupAckedPayload) -> None:
        env = make_envelope(
            "brain", "task.followup_acked", payload, turn_id=payload.task_id
        )
        await self._broadcast_to_bodies(env, "task.followup_acked")

    async def broadcast_task_watchdog_alert(self, payload: TaskWatchdogAlertPayload) -> None:
        env = make_envelope(
            "brain", "task.watchdog_alert", payload, turn_id=payload.task_id
        )
        await self._broadcast_to_bodies(env, "task.watchdog_alert")

    async def _emit_direct_guidance(
        self,
        conn: ClientConnection,
        turn_id: str,
        message: str,
        *,
        emotion: str = "warning",
        thread_id: str = "",
    ) -> None:
        await conn.send_envelope(
            make_envelope(
                "brain",
                "avatar.state",
                AvatarStatePayload(emotion=emotion, intensity=0.7, activity="speaking"),  # type: ignore[arg-type]
                turn_id=turn_id,
            )
        )
        await conn.send_envelope(
            make_envelope(
                "brain",
                "output.text_delta",
                OutputTextDeltaPayload(seq=1, delta=message, is_final=False),
                turn_id=turn_id,
            )
        )
        await conn.send_envelope(
            make_envelope(
                "brain",
                "output.text_delta",
                OutputTextDeltaPayload(seq=2, delta="", is_final=True),
                turn_id=turn_id,
            )
        )
        await conn.send_envelope(
            make_envelope(
                "brain",
                "output.turn_end",
                OutputTurnEndPayload(finish_reason="completed", elapsed_ms=10, thread_id=thread_id),
                turn_id=turn_id,
            )
        )
        await conn.send_envelope(
            make_envelope(
                "brain",
                "avatar.state",
                AvatarStatePayload(emotion="neutral", intensity=0.5, activity="idle"),
                turn_id=turn_id,
            )
        )

    async def _record_usage_and_alert(
        self,
        *,
        conn: ClientConnection,
        turn_id: str,
        session_id: str,
        turn_usages: List[LLMUsage],
    ) -> None:
        if self.memory_backend is None or not turn_usages:
            return
        turn_tokens = 0
        for u in turn_usages:
            if (
                u.total_tokens <= 0
                and u.prompt_tokens <= 0
                and u.completion_tokens <= 0
                and u.estimated_cost_cny <= 0
            ):
                continue
            turn_tokens += u.total_tokens or (u.prompt_tokens + u.completion_tokens)
            cached = int(u.cached_input_tokens or u.prompt_cache_hit_tokens or 0)
            cached = max(0, min(int(u.prompt_tokens or 0), cached))
            rate = (cached / u.prompt_tokens) if u.prompt_tokens > 0 else 0.0
            logger.debug(
                "usage turn=%s provider=%s slot=%s model=%s cache_hit=%d/%d (%.1f%%)",
                turn_id,
                u.provider,
                u.slot,
                u.model,
                cached,
                u.prompt_tokens,
                rate * 100.0,
            )
            await self.memory_backend.add_usage_record(
                UsageLedgerRecord(
                    session_id=session_id,
                    turn_id=turn_id,
                    profile=u.profile,
                    provider=u.provider,
                    slot=u.slot,
                    model=u.model,
                    prompt_tokens=u.prompt_tokens,
                    prompt_cache_hit_tokens=u.prompt_cache_hit_tokens,
                    cached_input_tokens=cached,
                    completion_tokens=u.completion_tokens,
                    estimated_cost_cny=u.estimated_cost_cny,
                )
            )
        alert_cfg = self.config.tools.usage_alert
        if not alert_cfg.enabled:
            return
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        summary = await self.memory_backend.get_usage_summary(since_ts=day_start)
        reasons: List[str] = []
        if alert_cfg.turn_warn_tokens > 0 and turn_tokens >= alert_cfg.turn_warn_tokens:
            reasons.append(f"单轮消耗 {turn_tokens} tokens（提醒阈值 {alert_cfg.turn_warn_tokens}）")
        if alert_cfg.daily_warn_cny > 0 and summary.total_cost_cny >= alert_cfg.daily_warn_cny:
            reasons.append(
                f"今日累计估算 ¥{summary.total_cost_cny:.4f}（提醒阈值 ¥{alert_cfg.daily_warn_cny:.2f}）"
            )
        if reasons:
            msg = (
                f"用量软提醒：{'；'.join(reasons)}。"
                f"当前缓存命中率 {summary.cache_hit_rate * 100:.1f}%，已按策略继续放行后续对话。"
            )
            logger.warning("Usage soft alert (%s): %s", turn_id, msg)
            await conn.send_envelope(
                make_envelope(
                    "brain",
                    "system.error",
                    SystemErrorPayload(
                        code="USAGE_SOFT_ALERT",
                        message=msg,
                        recoverable=True,
                    ),
                    turn_id=turn_id,
                )
            )
