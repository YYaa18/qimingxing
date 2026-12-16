from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from brain.plugins import compat_hooks_bridge
from brain.plugins.compat_hooks_bridge import CompatHookError, CompatHooksBridge


def write_hook(root: Path, value, *, source: str = ".claude") -> Path:
    path = root / source / "hooks.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(value))
    return path


def hook_document(command: str = "printf hello", *, matcher: str = "Bash") -> dict:
    return {"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": command, "timeout": 60}]}]}}


def test_load_claude_and_codex_without_executing(tmp_path) -> None:
    write_hook(tmp_path, hook_document(), source=".claude")
    codex = hook_document("printf codex", matcher="*")
    write_hook(tmp_path, codex, source=".codex")
    claude = CompatHooksBridge.load(tmp_path, source="claude")
    codex_bridge = CompatHooksBridge.load(tmp_path, source="codex")
    assert len(claude.hooks) == 1
    assert claude.hooks[0].command == "printf hello"
    assert codex_bridge.hooks[0].command == "printf codex"


def test_load_requires_explicit_source_when_both_exist(tmp_path) -> None:
    write_hook(tmp_path, hook_document(), source=".claude")
    write_hook(tmp_path, hook_document(), source=".codex")
    with pytest.raises(CompatHookError, match="source"):
        CompatHooksBridge.load(tmp_path)


@pytest.mark.parametrize("document", [
    [],
    {"hooks": []},
    {"hooks": {"PreToolUse": "not-an-array"}},
    {"hooks": {"PreToolUse": [{"hooks": [{"type": "prompt", "command": "x"}]}]}},
    {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": ""}]}]}},
    {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "x\x00y"}]}]}},
])
def test_malformed_hooks_fail_closed(tmp_path, document) -> None:
    write_hook(tmp_path, document)
    with pytest.raises(CompatHookError):
        CompatHooksBridge.load(tmp_path, source="claude")


def test_duplicate_json_keys_and_oversize_file_are_rejected(tmp_path) -> None:
    path = tmp_path / ".claude" / "hooks.json"
    path.parent.mkdir()
    path.write_text('{"hooks": {}, "hooks": {}}')
    with pytest.raises(CompatHookError, match="[Dd]uplicate"):
        CompatHooksBridge.load(tmp_path, source="claude")
    path.write_text(" " * (256 * 1024 + 1))
    with pytest.raises(CompatHookError, match="size"):
        CompatHooksBridge.load(tmp_path, source="claude")


def test_symlinked_hooks_file_is_rejected(tmp_path) -> None:
    real = tmp_path / "real.json"
    real.write_text(json.dumps(hook_document()))
    path = tmp_path / ".claude" / "hooks.json"
    path.parent.mkdir()
    path.symlink_to(real)
    with pytest.raises(CompatHookError):
        CompatHooksBridge.load(tmp_path, source="claude")
    with pytest.raises(CompatHookError):
        CompatHooksBridge.load(path)


async def test_execute_uses_strict_runner_with_bounded_timeout_and_json_stdin(monkeypatch, tmp_path) -> None:
    write_hook(tmp_path, hook_document(), source=".claude")
    bridge = CompatHooksBridge.load(tmp_path, source="claude")
    calls = []

    async def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(exit_code=0, stdout=b"ok", stderr=b"", timed_out=False)

    monkeypatch.setattr(compat_hooks_bridge, "run_sandboxed_argv", runner)
    results = await bridge.execute("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "echo safe"}}, tool_name="Bash")
    assert results[0].stdout == "ok"
    argv, kwargs = calls[0]
    assert argv[:3] == ["/bin/bash", "--posix", "-c"]
    assert argv[3].endswith("printf hello")
    assert kwargs["timeout_ms"] == 3000
    assert kwargs["extra_executables"]
    assert json.loads(kwargs["stdin_data"])["tool_name"] == "Bash"
    assert kwargs["writable_paths"] == ()
    assert "QMX_HOOK_EVENT" in dict(kwargs["env_overrides"])


async def test_matcher_filters_non_matching_tools(monkeypatch, tmp_path) -> None:
    write_hook(tmp_path, hook_document(matcher="Bash|Edit"), source=".claude")
    bridge = CompatHooksBridge.load(tmp_path, source="claude")

    async def runner(*_, **__):
        pytest.fail("nonmatching hook must not execute")

    monkeypatch.setattr(compat_hooks_bridge, "run_sandboxed_argv", runner)
    assert await bridge.execute("PreToolUse", {}, tool_name="Read") == []


async def test_timeout_and_nonzero_exit_fail_closed(monkeypatch, tmp_path) -> None:
    write_hook(tmp_path, hook_document(), source=".claude")
    bridge = CompatHooksBridge.load(tmp_path, source="claude")

    async def timeout(*_, **__):
        return SimpleNamespace(exit_code=-1, stdout=b"", stderr=b"", timed_out=True)

    monkeypatch.setattr(compat_hooks_bridge, "run_sandboxed_argv", timeout)
    with pytest.raises(CompatHookError, match="timed out"):
        await bridge.execute("PreToolUse", {}, tool_name="Bash")

    async def nonzero(*_, **__):
        return SimpleNamespace(exit_code=2, stdout=b"", stderr=b"denied", timed_out=False)

    monkeypatch.setattr(compat_hooks_bridge, "run_sandboxed_argv", nonzero)
    with pytest.raises(CompatHookError, match="exit code 2"):
        await bridge.execute("PreToolUse", {}, tool_name="Bash")


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_real_hook_execution_is_sandboxed_and_network_denied(tmp_path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("parent-secret")
    write_hook(
        tmp_path,
        hook_document("cat \"$1\" 2>/dev/null; printf denied", matcher="*"),
        source=".claude",
    )
    # Hook shell builtins receive no positional arguments. Use an absolute
    # path embedded in the command to probe unauthorized reads and network.
    (tmp_path / ".claude" / "hooks.json").write_text(json.dumps(hook_document(
        f"read value < {secret} 2>/dev/null; printf '%s' \"$value\"; printf done", matcher="*"
    )))
    bridge = CompatHooksBridge.load(tmp_path, source="claude")
    result = (await bridge.execute("PreToolUse", {}, tool_name="Bash"))[0]
    assert result.stdout == "done"
    assert "parent-secret" not in result.stdout


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_real_python_hook_executes_inside_strict_sandbox(tmp_path) -> None:
    write_hook(
        tmp_path,
        hook_document("python3 -c 'import sys; print(sys.stdin.read())'", matcher="*"),
        source=".claude",
    )
    bridge = CompatHooksBridge.load(tmp_path, source="claude")
    result = (await bridge.execute("PreToolUse", {"value": 1}, tool_name="Bash"))[0]
    payload = json.loads(result.stdout)
    assert payload["value"] == 1
    assert payload["hook_event_name"] == "PreToolUse"


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_real_hook_timeout_kills_process(tmp_path) -> None:
    write_hook(tmp_path, hook_document("while :; do :; done", matcher="*"), source=".claude")
    bridge = CompatHooksBridge.load(tmp_path, source="claude")
    with pytest.raises(CompatHookError, match="timed out"):
        await bridge.execute("PreToolUse", {}, tool_name="Bash")


async def test_non_macos_fails_closed(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(compat_hooks_bridge.sys, "platform", "win32")
    write_hook(tmp_path, hook_document(), source=".claude")
    bridge = CompatHooksBridge.load(tmp_path, source="claude")
    with pytest.raises(CompatHookError, match="hard sandbox"):
        await bridge.execute("PreToolUse", {}, tool_name="Bash")
