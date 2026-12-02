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
