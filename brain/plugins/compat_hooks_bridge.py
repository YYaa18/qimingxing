"""Explicit, sandbox-only bridge for Claude Code / Codex ``hooks.json``.

Loading is data-only and never activates a hook. Callers must opt in to this
bridge after Tier-1 approval, then call :meth:`CompatHooksBridge.execute`.
Every command runs through ``run_sandboxed_argv`` (macOS strict_exec, globally
network-denied) with a hard 3000ms wall timeout and process-group cleanup.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.plugins.sandbox_bridge import SandboxBridgeError, SandboxUnavailable, run_sandboxed_argv

_MAX_FILE_BYTES = 256 * 1024
_MAX_PAYLOAD_BYTES = 256 * 1024
_MAX_HOOKS = 16
_MAX_COMMAND_CHARS = 16 * 1024
_TIMEOUT_MS = 3000
_EVENT = re.compile(r"^[A-Za-z][A-Za-z0-9_/-]{0,79}$")


class CompatHookError(RuntimeError):
    """A compatibility Hook declaration or execution failed closed."""


@dataclass(frozen=True)
class CompatHook:
    source: str
    event: str
    matcher: str
    command: str
    declared_timeout_ms: int

    def matches(self, tool_name: str | None) -> bool:
        if self.matcher == "*":
            return True
        candidates = {item for item in self.matcher.split("|") if item}
        return bool(candidates) and (tool_name in candidates or "*" in candidates)


@dataclass(frozen=True)
class CompatHookResult:
    hook: CompatHook
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _duplicate_safe_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CompatHookError(f"Duplicate hooks.json key: {key}")
        result[key] = value
    return result


def _parse(document: Any, source: str) -> tuple[CompatHook, ...]:
    if not isinstance(document, dict) or set(document) != {"hooks"} or not isinstance(document["hooks"], dict):
        raise CompatHookError("hooks.json must contain one hooks object")
    if len(document["hooks"]) > 32:
        raise CompatHookError("Too many hook events")
    hooks: list[CompatHook] = []
    for event, groups in document["hooks"].items():
        if not isinstance(event, str) or not _EVENT.fullmatch(event):
            raise CompatHookError("Invalid hook event name")
        if not isinstance(groups, list) or len(groups) > _MAX_HOOKS:
            raise CompatHookError("Hook event entries must be bounded arrays")
        for group in groups:
            if not isinstance(group, dict) or set(group) - {"matcher", "hooks"}:
                raise CompatHookError("Invalid hook group")
            matcher = group.get("matcher", "*")
            if not isinstance(matcher, str) or len(matcher) > 256 or any(ord(ch) < 32 for ch in matcher):
                raise CompatHookError("Invalid hook matcher")
            entries = group.get("hooks")
            if not isinstance(entries, list) or not entries or len(entries) > _MAX_HOOKS:
                raise CompatHookError("Hook groups require bounded command arrays")
            for entry in entries:
                if not isinstance(entry, dict) or set(entry) - {"type", "command", "timeout"}:
                    raise CompatHookError("Only command hooks are supported")
                if entry.get("type") != "command" or not isinstance(entry.get("command"), str):
                    raise CompatHookError("Only command hooks are supported")
                command = entry["command"]
                if not command.strip() or len(command) > _MAX_COMMAND_CHARS or "\x00" in command:
                    raise CompatHookError("Invalid hook command")
                timeout = entry.get("timeout", 60)
                if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                    raise CompatHookError("Invalid declared hook timeout")
                # Declared timeouts are metadata only. The host's 3000ms ceiling
                # is authoritative and cannot be raised by hooks.json.
                hooks.append(CompatHook(source, event, matcher, command, int(timeout * 1000)))
                if len(hooks) > _MAX_HOOKS:
                    raise CompatHookError("Too many compatibility hooks")
    return tuple(hooks)


class CompatHooksBridge:
    """Parsed, explicitly activated compatibility Hooks for one package root."""

    def __init__(self, package_root: Path, source: str, hooks: Sequence[CompatHook]) -> None:
        self.package_root = package_root
        self.source = source
        self.hooks = tuple(hooks)

    @classmethod
    def load(cls, path_or_root: str | Path, *, source: str | None = None) -> CompatHooksBridge:
        """Read ``.claude/hooks.json`` or ``.codex/hooks.json`` without executing it."""
        given = Path(path_or_root).expanduser()
        root = given.resolve()
        if given.is_file():
            if given.name != "hooks.json" or given.parent.name not in {".claude", ".codex"}:
                raise CompatHookError("Expected a package root or .claude/.codex hooks.json")
            if source is not None and source.lstrip(".") != given.parent.name.lstrip("."):
                raise CompatHookError("Hook source does not match hooks.json path")
            source = given.parent.name.lstrip(".")
            hooks_path = given.parent.resolve() / given.name
            root = hooks_path.parent.parent
        else:
            if source is None:
                present = [name for name in ("claude", "codex") if (root / f".{name}" / "hooks.json").is_file()]
                if len(present) != 1:
                    raise CompatHookError("An explicit source is required unless exactly one hooks.json exists")
                source = present[0]
            else:
                source = source.lstrip(".")
            if source not in {"claude", "codex"}:
                raise CompatHookError("source must be claude or codex")
            hooks_path = root / f".{source}" / "hooks.json"
        try:
            parent = hooks_path.parent
            if parent.is_symlink() or parent.resolve(strict=True) != parent:
                raise CompatHookError("Hook directory must not be a symlink")
            stat = hooks_path.lstat()
            if not hooks_path.is_file() or hooks_path.is_symlink():
                raise CompatHookError("hooks.json must be a regular non-symlink file")
            if stat.st_size > _MAX_FILE_BYTES:
                raise CompatHookError("hooks.json exceeds the size limit")
            raw = hooks_path.read_bytes()
        except OSError as exc:
            raise CompatHookError("hooks.json is unreadable") from exc
        if len(raw) > _MAX_FILE_BYTES:
            raise CompatHookError("hooks.json exceeds the size limit")
        try:
            document = json.loads(raw.decode("utf-8"), object_pairs_hook=_duplicate_safe_object)
        except (UnicodeError, ValueError) as exc:
            if isinstance(exc, CompatHookError):
                raise
            raise CompatHookError("hooks.json is not valid JSON") from exc
        return cls(root, source, _parse(document, source))

    async def execute(
        self,
        event: str,
        payload: Mapping[str, Any],
        *,
        tool_name: str | None = None,
        writable_paths: Sequence[str | Path] = (),
    ) -> list[CompatHookResult]:
        """Execute matching command hooks sequentially inside strict Seatbelt.

        Hook JSON is supplied on stdin. Timeout, spawn failure, and nonzero exit
        all raise :class:`CompatHookError`, so a security-relevant caller cannot
        accidentally treat a failed Hook as permission to proceed.
        """
        if not isinstance(event, str) or not _EVENT.fullmatch(event):
            raise CompatHookError("Invalid hook event")
        if not isinstance(payload, Mapping):
            raise CompatHookError("Hook payload must be an object")
        try:
            stdin_data = json.dumps(
                {**dict(payload), "hook_event_name": event, "tool_name": tool_name},
                ensure_ascii=True,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8") + b"\n"
        except (TypeError, ValueError, UnicodeError) as exc:
            raise CompatHookError("Hook payload must be finite JSON") from exc
        if len(stdin_data) > _MAX_PAYLOAD_BYTES:
            raise CompatHookError("Hook payload exceeds the size limit")
        selected = [hook for hook in self.hooks if hook.event == event and hook.matches(tool_name)]
        if len(selected) > _MAX_HOOKS:
            raise CompatHookError("Too many matching compatibility hooks")
        results: list[CompatHookResult] = []
        for hook in selected:
            try:
                python = shlex.quote(str(Path(sys.executable).resolve()))
                command = (
                    f"python3() {{ {python} \"$@\"; }}; "
                    f"python() {{ {python} \"$@\"; }}; "
                    f"{hook.command}"
                )
                execution = await run_sandboxed_argv(
                    ["/bin/bash", "--posix", "-c", command],
                    cwd=self.package_root,
                    readable_paths=(self.package_root,),
                    writable_paths=writable_paths,
                    env_overrides=(
                        ("QMX_HOOK_EVENT", event),
                        ("QMX_HOOK_SOURCE", self.source),
                        ("QMX_HOOK_TOOL_NAME", tool_name or ""),
                    ),
                    stdin_data=stdin_data,
                    timeout_ms=_TIMEOUT_MS,
                    extra_executables=(str(Path(sys.executable).resolve()),),
                )
            except (SandboxUnavailable, SandboxBridgeError) as exc:
                raise CompatHookError(f"Compatibility hook failed closed: {exc}") from exc
            result = CompatHookResult(
                hook=hook,
                exit_code=execution.exit_code,
                stdout=execution.stdout.decode("utf-8", errors="replace"),
                stderr=execution.stderr.decode("utf-8", errors="replace"),
                timed_out=execution.timed_out,
            )
            if result.timed_out:
                raise CompatHookError("Compatibility hook timed out after 3000ms")
            if result.exit_code != 0:
                raise CompatHookError(f"Compatibility hook failed with exit code {result.exit_code}")
            results.append(result)
        return results


__all__ = ["CompatHook", "CompatHookError", "CompatHookResult", "CompatHooksBridge"]
