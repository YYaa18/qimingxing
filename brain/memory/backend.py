from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from brain.memory.models import (
    BackgroundTaskRecord,
    BackgroundTaskStatus,
    EpisodeKind,
    EpisodeStatus,
    FactStatus,
    FeedbackRecord,
    MemoryCategory,
    MemoryEpisode,
    MemoryFact,
    MemorySkill,
    MessageRecord,
    ScheduleKind,
    ScheduledTaskRecord,
    SessionRecord,
    SkillStatus,
    TaskStatus,
    TaskType,
    UsageLedgerRecord,
    UsageSlotSummary,
    UsageSummary,
    WorkHistoryRecord,
)

SNAPSHOT_SCHEMA_VERSION = "6.0"


class MemoryBackend(ABC):
    """Storage-agnostic async repository interface for Qimingxing 3-layer memory.

    All business logic (`hub`, `context_builder`, `retrieval`, `extractor`, `cli`)
    must interact exclusively with this interface so SQLite can be swapped for
    Docker PostgreSQL + pgvector with zero refactoring.
    """

    @abstractmethod
    async def initialize(self) -> None:
        """Initialize schema, indexes, and connection pool."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying connections cleanly."""

    # --- L1: Sessions & Messages ---

    @abstractmethod
    async def get_or_create_active_session(self) -> SessionRecord:
        """Return the latest active session, or create one if none exists."""

    @abstractmethod
    async def create_new_session(self, *, archive_previous: bool = True) -> SessionRecord:
        """Create a fresh active session, optionally archiving existing active sessions."""

    @abstractmethod
    async def get_session(self, session_id: str) -> Optional[SessionRecord]:
        """Fetch a session record by ID."""

    @abstractmethod
    async def list_sessions(self, *, limit: int = 20) -> List[SessionRecord]:
        """List recent sessions ordered by updated_at descending."""

    async def get_or_create_session(
        self,
        session_id: Optional[str] = None,
        *,
        title: str = "",
        reactivate: bool = True,
    ) -> SessionRecord:
        """Fetch or create a specific thread session without archiving sibling threads."""
        if not session_id:
            return await self.get_or_create_active_session()
        existing = await self.get_session(session_id)
        if existing is not None:
            return existing
        return await self.create_new_session(archive_previous=False)

    async def archive_session(
        self,
        session_id: str,
        *,
        archived: bool = True,
    ) -> Optional[SessionRecord]:
        """Archive or reactivate a single thread session without touching siblings."""
        return await self.get_session(session_id)

    async def update_session_title(
        self,
        session_id: str,
        title: str,
    ) -> Optional[SessionRecord]:
        """Rename a thread session's display title."""
        return await self.get_session(session_id)

    async def list_session_summaries(
        self,
        *,
        limit: int = 50,
        include_archived: bool = False,
        include_ephemeral: bool = False,
    ) -> List[Dict[str, Any]]:
        """List threads with turn counts and preview text ordered by updated_at DESC."""
        sessions = await self.list_sessions(limit=limit)
        out: List[Dict[str, Any]] = []
        for s in sessions:
            if not include_archived and s.status != "active":
                continue
            if not include_ephemeral and s.session_id.startswith("surface_"):
                continue
            out.append(
                {
                    "thread_id": s.session_id,
                    "title": s.title,
                    "status": s.status,
                    "started_at": s.started_at,
                    "updated_at": s.updated_at,
                    "rolling_summary": s.rolling_summary,
                    "turn_count": 0,
                    "message_count": 0,
                    "preview": "",
                }
            )
        return out

    @abstractmethod
    async def update_session_summary(
        self,
        session_id: str,
        rolling_summary: str,
        last_summarized_msg_id: int,
    ) -> None:
        """Persist updated rolling compression summary and watermark message ID."""

    async def compact_session(
        self,
        session_id: str,
        *,
        rolling_summary: str,
        compacted_up_to_msg_id: int,
    ) -> None:
        """Atomically replace the rolling summary and advance the L2 compaction cursor.

        This cursor is independent from ``last_summarized_msg_id`` (the memory
        extractor cursor), so deterministic /compact never steals extractor work.
        """
        raise NotImplementedError("Memory backend does not support deterministic compaction")

    @abstractmethod
    async def append_message(
        self,
        *,
        session_id: str,
        turn_id: str,
        role: str,
        content: str,
        emotion: str = "neutral",
        desktop_context_summary: str = "",
        sources: Optional[List[Dict[str, Any]]] = None,
        media: Optional[List[Dict[str, Any]]] = None,
        cards: Optional[List[Dict[str, Any]]] = None,
    ) -> MessageRecord:
        """Append a message to L1 session history."""

    @abstractmethod
    async def get_messages(
        self,
        session_id: str,
        *,
        after_msg_id: int = 0,
        limit: int = 50,
        oldest_first: bool = False,
    ) -> List[MessageRecord]:
        """Retrieve messages for a session with msg_id > after_msg_id.
        When oldest_first=False (default), returns the newest `limit` messages in chronological order.
        When oldest_first=True, returns the oldest `limit` messages (for rolling compression).
        """

    @abstractmethod
    async def count_unsummarized_messages(self, session_id: str) -> int:
        """Return the number of messages added after last_summarized_msg_id."""

    @abstractmethod
    async def get_message(self, msg_id: int) -> Optional[MessageRecord]:
        """Retrieve a hot message record by ID."""

    async def get_messages_by_ids(
        self, msg_ids: List[int]
    ) -> Dict[int, MessageRecord]:
        """Bulk variant used by retrieval; backends may override with one query."""
        out: Dict[int, MessageRecord] = {}
        for msg_id in msg_ids:
            record = await self.get_message(int(msg_id))
            if record is not None:
                out[int(msg_id)] = record
        return out

    @abstractmethod
    async def count_messages(self) -> Tuple[int, int]:
        """Return (hot_messages_count, archived_messages_count)."""

    @abstractmethod
    async def archive_old_messages(
        self,
        *,
        keep_latest: int = 10000,
        batch_size: int = 2000,
    ) -> int:
        """Move oldest messages beyond `keep_latest` from hot table into cold archive table."""

    # --- Dynamic Category Registry ---

    @abstractmethod
    async def register_category(self, category: MemoryCategory) -> MemoryCategory:
        """Register or update a dynamic memory category definition."""

    @abstractmethod
    async def get_category(self, category_key: str) -> Optional[MemoryCategory]:
        """Retrieve a dynamic memory category definition by key."""

    @abstractmethod
    async def list_categories(self) -> List[MemoryCategory]:
        """List all registered memory categories."""

    # --- L2: Long-term Facts ---

    @abstractmethod
    async def add_fact(self, fact: MemoryFact) -> MemoryFact:
        """Insert a new L2 long-term fact and update FTS index."""

    @abstractmethod
    async def get_fact(self, fact_id: str) -> Optional[MemoryFact]:
        """Retrieve a fact by ID."""

    async def get_facts_by_ids(self, fact_ids: List[str]) -> Dict[str, MemoryFact]:
        """Bulk variant used by retrieval; backends may override with one query."""
        out: Dict[str, MemoryFact] = {}
        for fact_id in fact_ids:
            record = await self.get_fact(str(fact_id))
            if record is not None:
                out[str(fact_id)] = record
        return out

    @abstractmethod
    async def list_facts(
        self,
        *,
        status: Optional[FactStatus] = "active",
        limit: int = 100,
    ) -> List[MemoryFact]:
        """List L2 facts optionally filtered by status."""

    @abstractmethod
    async def update_fact_status(self, fact_id: str, status: FactStatus) -> bool:
        """Mark a fact as active, superseded, or deleted."""

    @abstractmethod
    async def touch_fact(self, fact_id: str) -> None:
        """Update last_accessed_at when a fact is recalled."""

    @abstractmethod
    async def update_fact_embedding(
        self,
        fact_id: str,
        embedding: bytes,
        embedding_model: str,
    ) -> None:
        """Persist vector embedding bytes and model identifier for a fact."""

    # --- L3: Episodes & Desktop Footprints ---

    @abstractmethod
    async def add_episode(self, episode: MemoryEpisode) -> MemoryEpisode:
        """Insert an L3 episode or sanitized desktop footprint and update FTS index."""

    @abstractmethod
    async def get_episode(self, episode_id: str) -> Optional[MemoryEpisode]:
        """Retrieve an episode by ID."""

    async def get_episodes_by_ids(
        self, episode_ids: List[str]
    ) -> Dict[str, MemoryEpisode]:
        """Bulk variant used by retrieval; backends may override with one query."""
        out: Dict[str, MemoryEpisode] = {}
        for episode_id in episode_ids:
            record = await self.get_episode(str(episode_id))
            if record is not None:
                out[str(episode_id)] = record
        return out

    @abstractmethod
    async def list_episodes(
        self,
        *,
        status: Optional[EpisodeStatus] = "active",
        kind: Optional[EpisodeKind] = None,
        limit: int = 100,
    ) -> List[MemoryEpisode]:
        """List L3 episodes optionally filtered by status and kind."""

    @abstractmethod
    async def update_episode_status(self, episode_id: str, status: EpisodeStatus) -> bool:
        """Soft-delete or reactivate an L3 episode."""

    @abstractmethod
    async def update_episode_embedding(
        self,
        episode_id: str,
        embedding: bytes,
        embedding_model: str,
    ) -> None:
        """Persist vector embedding bytes and model identifier for an episode."""

    # --- Full-Text & Vector Candidate Retrieval ---

    @abstractmethod
    async def fts_search(
        self,
        query_expr: str,
        *,
        limit: int = 40,
    ) -> List[Tuple[str, str, float]]:
        """Execute keyword search returning (item_id, item_type, normalized_text_score)."""

    @abstractmethod
    async def list_embedded_items(
        self,
        embedding_model: str,
    ) -> List[Tuple[str, str, bytes]]:
        """Return active (item_id, item_type, embedding_blob) matching `embedding_model`."""

    # --- M4: Procedural Skills, Work History & Usage Ledger ---

    @abstractmethod
    async def upsert_skill(self, skill: MemorySkill) -> MemorySkill:
        """Insert or update a learned procedural skill and sync FTS index."""

    @abstractmethod
    async def get_skill(self, skill_id: str) -> Optional[MemorySkill]:
        """Fetch a skill by ID."""

    @abstractmethod
    async def list_skills(
        self,
        *,
        status: Optional[SkillStatus] = "active",
        limit: int = 100,
    ) -> List[MemorySkill]:
        """List stored skills ordered by success rate / updated_at."""

    @abstractmethod
    async def search_skills(
        self,
        query_expr: str,
        *,
        limit: int = 5,
        min_score: float = 0.0,
        allowed_packs: Optional[Sequence[str]] = None,
    ) -> List[MemorySkill]:
        """Search active skills via FTS5 with score/pack gates."""

    @abstractmethod
    async def record_skill_outcome(
        self, skill_id: str, *, success: bool
    ) -> Optional[MemorySkill]:
        """Increment success/failure counters and auto-deprecate consistently failing skills."""

    @abstractmethod
    async def update_skill_status(self, skill_id: str, status: SkillStatus) -> bool:
        """Mark a skill active or deprecated."""

    @abstractmethod
    async def delete_skill(self, skill_id: str) -> bool:
        """Permanently remove a learned skill and its FTS entry."""

    @abstractmethod
    async def archive_cold_skills(
        self,
        *,
        days: int = 60,
        limit: int = 500,
    ) -> int:
        """Move stale active skills out of the hot FTS index."""

    @abstractmethod
    async def add_feedback(self, record: FeedbackRecord) -> FeedbackRecord:
        """Persist explicit user feedback (thumbs up/down) for later evaluation."""

    @abstractmethod
    async def list_feedback(
        self,
        *,
        since_ts: float = 0.0,
        limit: int = 500,
    ) -> List[FeedbackRecord]:
        """List recent explicit user feedback ordered newest first."""

    @abstractmethod
    async def add_work_history(self, record: WorkHistoryRecord) -> WorkHistoryRecord:
        """Archive a multi-step tool/action execution trace without polluting main chat turns."""

    @abstractmethod
    async def get_work_history(self, work_id: str) -> Optional[WorkHistoryRecord]:
        """Fetch a work history entry by ID."""

    @abstractmethod
    async def list_work_history(
        self,
        *,
        session_id: Optional[str] = None,
        since_ts: float = 0.0,
        limit: int = 20,
    ) -> List[WorkHistoryRecord]:
        """List recent work history records."""

    @abstractmethod
    async def add_usage_record(self, record: UsageLedgerRecord) -> UsageLedgerRecord:
        """Append one real LLM API usage record to the usage ledger."""

    @abstractmethod
    async def get_usage_summary(self, *, since_ts: float = 0.0) -> UsageSummary:
        """Aggregate token usage, cache hit rate, and estimated cost since `since_ts`."""

    @abstractmethod
    async def get_usage_by_slot(self, *, since_ts: float = 0.0) -> List[UsageSlotSummary]:
        """Aggregate token usage and weighted cache hit rate per routing slot."""

    @abstractmethod
    async def list_usage_records(self, *, limit: int = 50) -> List[UsageLedgerRecord]:
        """List recent LLM usage ledger records ordered newest first."""

    # --- M5: Scheduled Tasks ---

    @abstractmethod
    async def add_scheduled_task(self, task: ScheduledTaskRecord) -> ScheduledTaskRecord:
        """Insert a scheduled task into SQLite."""

    @abstractmethod
    async def get_scheduled_task(self, task_id: str) -> Optional[ScheduledTaskRecord]:
        """Fetch a scheduled task by ID."""

    @abstractmethod
    async def list_scheduled_tasks(
        self,
        *,
        status: Optional[TaskStatus] = "active",
        limit: int = 50,
    ) -> List[ScheduledTaskRecord]:
        """List scheduled tasks ordered by next_run_at ascending."""

    @abstractmethod
    async def list_due_tasks(self, *, now: float) -> List[ScheduledTaskRecord]:
        """Return active tasks whose next_run_at <= now."""

    @abstractmethod
    async def update_scheduled_task(
        self,
        task_id: str,
        *,
        status: Optional[TaskStatus] = None,
        next_run_at: Optional[float] = None,
        last_run_at: Optional[float] = None,
        title: Optional[str] = None,
        schedule_kind: Optional[str] = None,
        schedule_expr: Optional[str] = None,
        payload_json: Optional[str] = None,
    ) -> Optional[ScheduledTaskRecord]:
        """Update status, schedule metadata, and timestamps of a scheduled task."""

    # --- GA 1.0: Background Long Tasks ---

    @abstractmethod
    async def add_background_task(
        self, task: BackgroundTaskRecord
    ) -> BackgroundTaskRecord:
        """Persist a new background task record."""

    @abstractmethod
    async def get_background_task(
        self, task_id: str
    ) -> Optional[BackgroundTaskRecord]:
        """Fetch a background task record by ID."""

    @abstractmethod
    async def list_background_tasks(
        self,
        *,
        status: Optional[BackgroundTaskStatus] = None,
        limit: int = 50,
    ) -> List[BackgroundTaskRecord]:
        """List background tasks ordered by created_at descending."""

    @abstractmethod
    async def update_background_task(
        self,
        task_id: str,
        *,
        status: Optional[BackgroundTaskStatus] = None,
        progress_pct: Optional[int] = None,
        current_step: Optional[str] = None,
        result_summary: Optional[str] = None,
        artifact_path: Optional[str] = None,
        error_message: Optional[str] = None,
        slot_used: Optional[str] = None,
        started_at: Optional[float] = None,
        finished_at: Optional[float] = None,
    ) -> Optional[BackgroundTaskRecord]:
        """Update mutable fields of a background task record."""

    @abstractmethod
    async def mark_unfinished_background_tasks_interrupted(
        self,
        *,
        reason: str = "服务重启，任务已中断",
    ) -> int:
        """Mark leftover queued/running/waiting_approval tasks as interrupted on startup."""

    # --- Lossless Migration Contract ---

    @abstractmethod
    async def list_referenced_media_paths(self) -> set[str]:
        """Return local media paths referenced by persisted messages.

        Media cache GC lives outside the storage layer; implementations that
        can enumerate message media should override this. The default is empty
        so read-only/mock backends remain valid.
        """
        return set()

    async def export_snapshot(self, output_path: Path) -> int:
        """Export all sessions, messages, facts, and episodes to standard JSONL."""

    @abstractmethod
    async def import_snapshot(self, input_path: Path) -> int:
        """Import records from a JSONL snapshot cleanly, rebuilding FTS indexes."""
