from __future__ import annotations

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    rolling_summary TEXT NOT NULL DEFAULT '',
    last_summarized_msg_id INTEGER NOT NULL DEFAULT 0,
    compacted_up_to_msg_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS messages (
    msg_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    emotion TEXT NOT NULL DEFAULT 'neutral',
    desktop_context_summary TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    media_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_session_msg
    ON messages(session_id, msg_id);

CREATE TABLE IF NOT EXISTS message_feedback (
    feedback_id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    rating TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_turn
    ON message_feedback(turn_id);

CREATE INDEX IF NOT EXISTS idx_feedback_created
    ON message_feedback(created_at DESC);

CREATE TABLE IF NOT EXISTS memory_facts (
    fact_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.7,
    confidence REAL NOT NULL DEFAULT 0.9,
    status TEXT NOT NULL DEFAULT 'active',
    source_session_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_accessed_at REAL NOT NULL,
    embedding BLOB NULL,
    embedding_model TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_facts_status_imp
    ON memory_facts(status, importance DESC, updated_at DESC);

CREATE TABLE IF NOT EXISTS memory_episodes (
    episode_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '',
    importance REAL NOT NULL DEFAULT 0.6,
    time_start REAL NOT NULL,
    time_end REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    embedding BLOB NULL,
    embedding_model TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_episodes_status_time
    ON memory_episodes(status, time_end DESC);

CREATE TABLE IF NOT EXISTS memory_categories (
    category_key TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT 'episodic',
    retrieval_weight REAL NOT NULL DEFAULT 0.85,
    decay_rate REAL NOT NULL DEFAULT 0.05,
    inject_to_l1 INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages_archive (
    msg_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    emotion TEXT NOT NULL DEFAULT 'neutral',
    desktop_context_summary TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    media_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    archived_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_archive_session
    ON messages_archive(session_id, msg_id);

CREATE TABLE IF NOT EXISTS memory_skills (
    skill_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    trigger_intent TEXT NOT NULL,
    tool_preference TEXT NOT NULL DEFAULT 'shell',
    prerequisites TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    success_count INTEGER NOT NULL DEFAULT 1,
    failure_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    updated_at REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'procedure',
    dedup_key TEXT NOT NULL DEFAULT '',
    worker_slug TEXT NOT NULL DEFAULT '',
    tool_name TEXT NOT NULL DEFAULT '',
    pitfall_code TEXT NOT NULL DEFAULT '',
    evidence_count INTEGER NOT NULL DEFAULT 0,
    last_injected_at REAL NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    anti_patterns_json TEXT NOT NULL DEFAULT '[]',
    pack_tags_json TEXT NOT NULL DEFAULT '[]',
    last_used_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_skills_status_score
    ON memory_skills(status, success_count DESC, updated_at DESC);

CREATE TABLE IF NOT EXISTS work_history (
    work_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    trace_json TEXT NOT NULL DEFAULT '[]',
    step_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'completed',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_history_created
    ON work_history(created_at DESC);

CREATE TABLE IF NOT EXISTS usage_ledger (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    slot TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    prompt_cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_created
    ON usage_ledger(created_at DESC);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'reminder',
    schedule_kind TEXT NOT NULL DEFAULT 'once',
    schedule_expr TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    next_run_at REAL NOT NULL,
    last_run_at REAL NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_due
    ON scheduled_tasks(status, next_run_at ASC);

CREATE TABLE IF NOT EXISTS background_tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal_prompt TEXT NOT NULL,
    source_session_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    current_step TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    artifact_path TEXT NOT NULL DEFAULT '',
    bundle_path TEXT NOT NULL DEFAULT '',
    result_files_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT NOT NULL DEFAULT '',
    slot_used TEXT NOT NULL DEFAULT 'bg_task',
    worker_session_id TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'explicit_user',
    mandate_json TEXT NOT NULL DEFAULT '{}',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    result_refs_json TEXT NOT NULL DEFAULT '[]',
    watchdog_state_json TEXT NOT NULL DEFAULT '{}',
    handoff_id TEXT NULL,
    exec_owner_id TEXT NOT NULL DEFAULT '',
    exec_lease_until REAL NOT NULL DEFAULT 0,
    exec_epoch INTEGER NOT NULL DEFAULT 0,
    last_heartbeat_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL NULL,
    finished_at REAL NULL
);

CREATE INDEX IF NOT EXISTS idx_routing_history ON background_tasks(source_session_id,finished_at DESC);
CREATE INDEX IF NOT EXISTS idx_worker_task_cost ON usage_ledger(session_id,turn_id);

CREATE TABLE IF NOT EXISTS worker_reflections (
    task_id TEXT PRIMARY KEY REFERENCES background_tasks(task_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    finished_at REAL NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('completed','failed')),
    reflection_json TEXT,
    skill_md TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_worker_reflection_scope ON worker_reflections(session_id,finished_at DESC);

CREATE TABLE IF NOT EXISTS worker_experiences (
    experience_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES background_tasks(task_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    worker_slug TEXT NOT NULL,
    kind TEXT NOT NULL,
    lesson_json TEXT NOT NULL,
    learned_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_worker_experiences_scope
    ON worker_experiences(session_id, worker_slug, kind, learned_at DESC);

CREATE TABLE IF NOT EXISTS worker_experience_uses (
    task_id TEXT NOT NULL REFERENCES background_tasks(task_id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES worker_experiences(experience_id) ON DELETE CASCADE,
    PRIMARY KEY (source_id, task_id)
);

CREATE TABLE IF NOT EXISTS worker_experience_events (
    task_id TEXT NOT NULL REFERENCES background_tasks(task_id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES worker_experiences(experience_id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action IN ('confirm','merge','correct','obsolete')),
    replacement_id TEXT REFERENCES worker_experiences(experience_id) ON DELETE CASCADE,
    artifact TEXT NOT NULL,
    evidence TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (source_id,task_id,action)
);
CREATE INDEX IF NOT EXISTS idx_worker_experience_events_task ON worker_experience_events(task_id);

CREATE TABLE IF NOT EXISTS worker_experience_transfers (
    source_id TEXT NOT NULL REFERENCES worker_experiences(experience_id) ON DELETE CASCADE,
    receiver TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES background_tasks(task_id) ON DELETE CASCADE,
    outcome TEXT NOT NULL CHECK(outcome IN ('adopted','rejected')),
    local_id TEXT UNIQUE REFERENCES worker_experiences(experience_id) ON DELETE CASCADE,
    evidence TEXT NOT NULL,
    PRIMARY KEY(source_id, receiver)
);
CREATE INDEX IF NOT EXISTS idx_worker_transfers_task ON worker_experience_transfers(task_id);

CREATE TABLE IF NOT EXISTS task_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    sender TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL,
    consumed_at REAL
);

CREATE INDEX IF NOT EXISTS idx_task_inbox_pending
    ON task_inbox(task_id, consumed_at);

CREATE TABLE IF NOT EXISTS resource_locks (
    resource_key TEXT NOT NULL,
    task_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    lease_expires_at REAL NOT NULL,
    PRIMARY KEY (resource_key, task_id)
);

CREATE INDEX IF NOT EXISTS idx_resource_locks_expiry
    ON resource_locks(lease_expires_at);

CREATE INDEX IF NOT EXISTS idx_bg_tasks_status_created
    ON background_tasks(status, created_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    item_id UNINDEXED,
    item_type UNINDEXED,
    search_tokens,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS wiki_links (
    src_path TEXT NOT NULL,
    dst_path TEXT NOT NULL,
    relation TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (src_path, dst_path, relation)
);

CREATE INDEX IF NOT EXISTS idx_wiki_links_dst ON wiki_links(dst_path);

CREATE TABLE IF NOT EXISTS sheet_proposals (
    proposal_id TEXT PRIMARY KEY,
    sheet_path TEXT NOT NULL,
    base_revision TEXT NOT NULL,
    ops_json TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);

CREATE INDEX IF NOT EXISTS idx_sheet_proposals_path_status
    ON sheet_proposals(sheet_path, status, created_at DESC);

-- SQLite is the complete, bounded-retention source of truth for traces.
-- Trace tables are deliberately excluded from export_snapshot/import_snapshot.
CREATE TABLE IF NOT EXISTS trace_spans (
    span_id TEXT PRIMARY KEY,
    parent_span_id TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    origin_turn_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT 'main',
    run_mode TEXT NOT NULL DEFAULT 'prod',
    phase TEXT NOT NULL,
    component TEXT NOT NULL,
    worker_slug TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'ok',
    pitfall_code TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    summary TEXT NOT NULL DEFAULT '',
    input_preview TEXT NOT NULL DEFAULT '',
    output_preview TEXT NOT NULL DEFAULT '',
    artifact_ref TEXT NOT NULL DEFAULT '',
    injected_skill_ids_json TEXT NOT NULL DEFAULT '[]',
    resolved INTEGER NOT NULL DEFAULT 0,
    recovery_span_id TEXT NOT NULL DEFAULT '',
    is_abandoned INTEGER NOT NULL DEFAULT 0,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trace_spans_trace_time
    ON trace_spans(trace_id, created_at ASC, span_id ASC);
CREATE INDEX IF NOT EXISTS idx_trace_spans_worker_pitfall_time
    ON trace_spans(run_mode, worker_slug, pitfall_code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_trace_spans_ticket
    ON trace_spans(ticket_id, created_at ASC, span_id ASC);
CREATE INDEX IF NOT EXISTS idx_trace_spans_retention
    ON trace_spans(created_at ASC);

CREATE TABLE IF NOT EXISTS worker_proposals (
    proposal_id TEXT PRIMARY KEY,
    worker_slug TEXT NOT NULL,
    pitfall_code TEXT NOT NULL,
    title TEXT NOT NULL,
    rationale TEXT NOT NULL,
    patch_json TEXT NOT NULL DEFAULT '{}',
    evidence_trace_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    before_metrics_json TEXT NOT NULL DEFAULT '{}',
    after_metrics_json TEXT NOT NULL DEFAULT '{}',
    applied_git_commit TEXT NOT NULL DEFAULT '',
    base_git_commit TEXT NOT NULL DEFAULT '',
    reverted_git_commit TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    applied_at REAL NULL,
    reverted_at REAL NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_worker_proposals_slug_status
    ON worker_proposals(worker_slug, status, created_at DESC);

CREATE TABLE IF NOT EXISTS trace_distillations (
    trace_id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

-- Durable, idempotent queue for AI-maintained Wiki diary/topics.
CREATE TABLE IF NOT EXISTS wiki_organize_outbox (
    event_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL,
    run_mode TEXT NOT NULL DEFAULT 'prod',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    batch_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    processed_at REAL NULL
);

CREATE INDEX IF NOT EXISTS idx_wiki_organize_status_time
    ON wiki_organize_outbox(status, next_attempt_at, created_at);

CREATE TABLE IF NOT EXISTS skill_observation_events (
    observation_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    pitfall_code TEXT NOT NULL DEFAULT '',
    recovered INTEGER NOT NULL DEFAULT 0,
    run_mode TEXT NOT NULL DEFAULT 'prod',
    created_at REAL NOT NULL,
    UNIQUE(task_id, skill_id)
);

CREATE INDEX IF NOT EXISTS idx_skill_observations_skill_created
    ON skill_observation_events(skill_id, created_at DESC);

CREATE TABLE IF NOT EXISTS connector_states (
    connector_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    settings_json TEXT NOT NULL DEFAULT '{}',
    health_status TEXT NOT NULL DEFAULT 'idle',
    last_error TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS trigger_rules (
    trigger_id TEXT PRIMARY KEY,
    connector_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    name TEXT NOT NULL,
    source_config_json TEXT NOT NULL DEFAULT '{}',
    filter_json TEXT NOT NULL DEFAULT '{}',
    action_kind TEXT NOT NULL,
    action_config_json TEXT NOT NULL DEFAULT '{}',
    trust_tier TEXT NOT NULL DEFAULT 'untrusted_external',
    cooldown_sec INTEGER NOT NULL DEFAULT 30,
    max_runs_per_hour INTEGER NOT NULL DEFAULT 20,
    approval_ttl_sec INTEGER NOT NULL DEFAULT 86400,
    consecutive_rejections INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    last_triggered_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trigger_rules_connector
    ON trigger_rules(connector_id, event_type, status);

CREATE TABLE IF NOT EXISTS trigger_events (
    event_id TEXT PRIMARY KEY,
    trigger_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL UNIQUE,
    payload_sha256 TEXT NOT NULL,
    trust_tier TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    linked_task_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trigger_events_trigger_time
    ON trigger_events(trigger_id, created_at DESC);

CREATE TABLE IF NOT EXISTS trigger_cursors (
    trigger_id TEXT PRIMARY KEY,
    cursor_value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

-- Cross-platform Durable Hub Turn persistence (Phase 1-3)
CREATE TABLE IF NOT EXISTS hub_turns (
    turn_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    trace_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    state_version INTEGER NOT NULL DEFAULT 1,
    run_epoch INTEGER NOT NULL DEFAULT 1,
    active_executor TEXT NOT NULL DEFAULT 'foreground',
    step_index INTEGER NOT NULL DEFAULT 0,
    checkpoint_json TEXT,
    execution_facts_json TEXT NOT NULL DEFAULT '{}',
    wait_condition_json TEXT,
    handoff_id TEXT UNIQUE,
    handoff_task_id TEXT NOT NULL DEFAULT '',
    last_committed_seq INTEGER NOT NULL DEFAULT 0,
    final_answer_preview TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL
);

CREATE INDEX IF NOT EXISTS idx_hub_turns_thread_status
    ON hub_turns(thread_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_hub_turns_status_updated
    ON hub_turns(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS turn_side_effects (
    op_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    step_index INTEGER NOT NULL DEFAULT 0,
    tool_name TEXT NOT NULL,
    args_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    result_ref TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    next_step_hint TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_turn_side_effects_turn
    ON turn_side_effects(turn_id, created_at ASC);

CREATE TABLE IF NOT EXISTS turn_steers (
    steer_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL,
    applied_at_step INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_turn_steers_turn_status
    ON turn_steers(turn_id, status, created_at ASC);
"""
