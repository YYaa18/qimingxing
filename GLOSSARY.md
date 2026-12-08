# Qimingxing

Local-first desktop AI companion coordinating a Python reasoning core (`brain`), native desktop clients (`body`), and OS perception daemons (`senses`) over a local WebSocket protocol.

## Language

### Host Execution

**Host**:
An online connected client (`body` or `senses`) capable of performing native OS operations on behalf of the brain.
_Avoid_: Shell-only client, agent runner, desktop plugin

**Host Capability**:
A platform-neutral, dot-separated OS operation contract (such as `calendar.list` or `clipboard.read`) declared by a **Host** during handshake and invoked over WebSocket RPC with a structured JSON-object response.
_Avoid_: Native tool, OS hook, host action

**Host Capability Broker**:
The single routing module that dispatches a **Host Capability** call to an eligible online **Host**, falling back to a **Local Platform Adapter** only when no online **Host** declares that capability.
_Avoid_: Platform router, OS dispatcher, capability proxy

**Local Platform Adapter**:
An OS-specific local fallback implementation (macOS subprocess adapter or non-macOS no-op adapter) used by the **Host Capability Broker** when no online **Host** declares the requested **Host Capability**.
_Avoid_: Platform driver, local shim, OS fallback runner

### Voice Interaction

**Voice Session**:
A provider-agnostic realtime interaction that owns session/turn identity, audio input/output, transcription, interruption, cancellation, reconnection, and normalized voice events.
_Avoid_: Provider websocket, vendor call, audio stream

**Voice Capabilities**:
The neutral feature set negotiated between a **Host** and a **Realtime Voice Provider**, including audio input/output, full duplex, interruption, transcription, tool calling, session resumption, codec, sample rates, languages, and voices.
_Avoid_: Provider feature flag, vendor option list

**Realtime Voice Provider**:
The public asynchronous interface used by a **Voice Session** to connect, stream audio, receive normalized events, interrupt, and close without exposing provider-specific protocols.
_Avoid_: LLM provider, speech SDK, realtime endpoint

**Voice Adapter**:
A provider-specific implementation of **Realtime Voice Provider** that owns authentication, private wire messages, codec conversion, event normalization, and session recovery.
_Avoid_: Voice UI, provider branch, host integration

**Pipeline Voice Adapter**:
A **Voice Adapter** that wraps the existing ASR → LLM → TTS pipeline as an explicit capability-degraded voice path when a realtime provider is unavailable or not selected.
_Avoid_: Silent fallback, legacy voice hack

**Voice Stage**:
The provider-blind native UI surface that renders a **Voice Session** through unified states such as listening, thinking, speaking, and interrupted, plus public transcript and playback controls.
_Avoid_: Provider page, voice chatbot, audio player only

**Meeting Session**:
An independent background domain session with its own `meeting_id`, local recording, transcript index, optional realtime understanding, budget, and artifacts; it runs concurrently with QuickEntry turns, documents, tables, and Workers.
_Avoid_: Meeting modal, long turn, recording screen

**Meeting Recorder**:
The local-first component that continuously captures meeting audio with timestamps and persists it independently of cloud provider connectivity.
_Avoid_: Cloud buffer, Live session recording, transient audio cache

**Audio Capture Hub**:
The single per-device audio acquisition boundary that lets multiple consumers subscribe to one real microphone or system-audio stream without reopening the device or interrupting ongoing recording.
_Avoid_: Microphone manager, audio mixer, provider input

**Voice Capability Tier**:
The explicit product tier that determines available voice and meeting features: Tier 0 local essentials with no cloud key, Tier 1 any text model plus pipeline voice, and Tier 2 realtime provider enhancements.
_Avoid_: Provider tier, paywall, silent fallback

### Collaborative Surfaces

**Surface**:
An interactive AI-native workspace embedded inside a **Host** (such as `live_doc` for the knowledge workbench or `live_sheet` for AI Smart Tables) that publishes live user state to the brain and accepts structured collaborative actions over Protocol v1.0.
_Avoid_: View plugin, canvas widget, UI module

**Live Document**:
A local Markdown knowledge page managed by `WikiStore` (`topics/`, `Journal/`, `sources/`) rendered and edited in-place with Notion-grade block WYSIWYG UX, `[[wikilink]]` chips, and non-destructive AI review overlays.
_Avoid_: Rich note, doc tab, wiki preview

**AI Smart Table**:
A local-first `.qtable.json` table managed by `SheetStore` (`sheets/`), rendered in the `live_sheet` **Surface** with typed columns, views, `[[wikilink]]`/relation cells, AI columns, and non-destructive Inline Diff review.
_Avoid_: Excel clone, spreadsheet grid, data grid

**Table View Mode**:
A pure frontend presentation of the same `.qtable.json` payload—table, kanban swimlanes, Gantt timeline, summary dashboard, or gallery—that shares the active view filters/search and never mutates the canonical table.
_Avoid_: Separate board file, exported spreadsheet, view document

**Saved View**:
A named record in `.qtable.json` `views[]` that persists a presentation type, optional group/title/Gantt/measure columns, card fields, and filters; created/updated through `set_view` and removed through `delete_view`.
_Avoid_: Temporary tab state, dashboard copy

**Data Lineage**:
The bounded upstream/downstream panel shown in the gallery view, derived from the selected row's wikilinks, relation/formula/AI columns, and the table's saved views; it is explanatory UI, not a persisted graph.
_Avoid_: Dependency database, provenance ledger

**Sheet Inline Assist**:
The in-table `⌘J` assistant that streams a server-sourced table anchor through `/api/sheet/assist` and reuses the shared memory/tool loop; table modifications must be staged through `sheet_propose_diff` rather than written directly.
_Avoid_: Table chatbot, auto-writer, direct mutation

**Formula Column**:
A derived smart-table column whose restricted expression is re-evaluated on read; computed values are never persisted in `.qtable.json`, and direct cell writes to the column are rejected.
_Avoid_: Cached spreadsheet value, executable cell

**AI Column**:
A smart-table column whose values are generated in batches from a column-level prompt through `/api/sheet/ai_fill`, validated server-side and staged as a proposal rather than written directly.
_Avoid_: Direct LLM write, auto-filled cache

**Relation Column**:
A smart-table column whose cells store target `row_id` values and whose `relation` config names a target `.qtable.json` and display column; the web surface resolves labels from bounded `relation_targets` returned by the API.
_Avoid_: Foreign-key spreadsheet, embedded table

**Lookup / Rollup Column**:
A read-only derived column that projects a field from a relation target (`lookup`) or aggregates it (`rollup`: sum/avg/min/max/count); values are recomputed on read and never persisted.
_Avoid_: Copied foreign value, materialized join

**Table Recipe**:
A versioned, reusable Python sandbox script (`sheets/_recipes/<recipe_slug>/`) with an `expected_columns` signature, executed fail-closed in Seatbelt `python_sandbox` and converted into a reviewable diff proposal rather than writing the table directly.
_Avoid_: Macro, one-off snippet, auto-script

**Script Approval**:
A hash comparison recorded in script/recipe metadata: saving approves the current content hash, while an external edit changes the hash and blocks execution until the user re-approves.
_Avoid_: Trust-on-first-run, global script allowlist

**Sheet Proposal**:
A revision-checked set of table operations staged for user review, either inside an open `live_sheet` **Surface** or persisted in SQLite `sheet_proposals` until the table is opened.
_Avoid_: Auto-edit, silent migration, patch file

**Cell Annotation**:
A free-text note attached to a row + column (`row.annotations[]`), added/removed through `annotate_cells` / `delete_annotation`, and surfaced as a warm dot in the grid and notes in the row detail drawer.
_Avoid_: Cell comment thread, spreadsheet note

**Sheet Attachment**:
A local file stored under `sheets/.assets/<asset_id>/` and referenced from an attachment cell by `{asset_id, name, size, mime}`; upload/open goes through loopback APIs and the native macOS bridge.
_Avoid_: Embedded base64 blob, external URL-only cell

**Context Ref**:
A typed QuickEntry reference (`context_refs`) to a workspace artifact (table, document, recipe, topic, journal, source, artifact, or thread) that is validated server-side and injected as a bounded L3 summary.
_Avoid_: Attachment, prompt prefix, file path

**Surface Context**:
A lightweight, debounced snapshot pushed from a **Host** (`surface.context_changed`) describing the currently active **Surface**—document or table path, content revision hash, active heading/view, and bounded selection/cursor excerpt—injected only into a turn's L3 dynamic tail.
_Avoid_: Editor state dump, global prompt context, UI snapshot

**Surface Action**:
A typed, request/response RPC (`surface.action` / `surface.action_result`) initiated by the brain against a declared **Surface** (such as `doc.open` or `doc.propose_diff`) with fail-fast disconnect and conflict semantics.
_Avoid_: UI command, frontend callback, editor mutation

**Inline Diff Proposal**:
A non-destructive, revision-checked set of document hunks (`replace`, `insert_after`, `append`) or table operations staged inside a **Live Document** / **AI Smart Table** for per-item or batch Accept/Reject review before any change is committed to the editor state or persisted to `WikiStore` / `SheetStore`.
_Avoid_: Auto-edit, silent patch, draft file

**Harness Plan**:
An opt-in, bounded sequence of deterministic tool calls submitted once by the model and executed without intermediate model requests. A plan stops on failure, cancellation, or steering and returns control to the model.
_Avoid_: Autonomous workflow, hidden tool chain, background checkpoint

**Tool Result Data**:
Structured, JSON-compatible tool output kept in memory for deterministic plan parameter handoff. It is not model-visible output, trace content, or persistent storage.
_Avoid_: Prompt injection channel, trace payload, implicit cache
