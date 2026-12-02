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

### Collaborative Surfaces

**Surface**:
An interactive AI-native workspace embedded inside a **Host** (such as `live_doc` for the knowledge workbench) that publishes live user state to the brain and accepts structured collaborative actions over Protocol v1.0.
_Avoid_: View plugin, canvas widget, UI module

**Live Document**:
A local Markdown knowledge page managed by `WikiStore` (`topics/`, `Journal/`, `sources/`) rendered and edited in-place with Notion-grade block WYSIWYG UX, `[[wikilink]]` chips, and non-destructive AI review overlays.
_Avoid_: Rich note, doc tab, wiki preview

**Surface Context**:
A lightweight, debounced snapshot pushed from a **Host** (`surface.context_changed`) describing the currently active **Surface**—document path, content revision hash, active heading, and bounded selection/cursor excerpt—injected only into a turn's L3 dynamic tail.
_Avoid_: Editor state dump, global prompt context, UI snapshot

**Surface Action**:
A typed, request/response RPC (`surface.action` / `surface.action_result`) initiated by the brain against a declared **Surface** (such as `doc.open` or `doc.propose_diff`) with fail-fast disconnect and conflict semantics.
_Avoid_: UI command, frontend callback, editor mutation

**Inline Diff Proposal**:
A non-destructive, revision-checked set of hunks (`replace`, `insert_after`, `append`) staged inside a **Live Document** for per-hunk or batch Accept/Reject review before any change is committed to the editor state or persisted to `WikiStore`.
_Avoid_: Auto-edit, silent patch, draft file
