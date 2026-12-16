"""Deterministic zero-token slash-command registration and parsing."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable

CommandHandler = Callable[["ResolvedCommand", list[str], Any], Any]
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# Core commands are reserved even before the core registers their handlers.
CORE_COMMAND_NAMES = frozenset({"compact", "plugins", "help", "stop", "clear", "new"})


class CommandRegistrationError(ValueError):
    """A command name is invalid, reserved, or already owned."""


class CommandParseError(ValueError):
    """The command arguments cannot be parsed unambiguously."""


@dataclass(frozen=True)
class SlashCommandSpec:
    name: str
    description: str = ""
    input_hint: str = ""
    risk: str = "safe"
    template: str | None = None
    card_template: str | None = None


@dataclass(frozen=True)
class ResolvedCommand:
    """Immutable command snapshot bound to its owning activation epoch."""

    name: str
    handler: CommandHandler
    plugin_id: str | None = None
    generation_hash: str = ""
    config_epoch: int = 0
    spec: SlashCommandSpec = field(default_factory=lambda: SlashCommandSpec(name=""))
    arguments: tuple[str, ...] = ()

    @property
    def core(self) -> bool:
        return self.plugin_id is None


class PluginCommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, ResolvedCommand] = {}

    @staticmethod
    def normalize_name(name: str) -> str:
        if not isinstance(name, str):
            raise CommandRegistrationError("command name must be a string")
        clean = name.strip().lstrip("/").lower()
        if not _NAME_RE.fullmatch(clean):
            raise CommandRegistrationError(f"Invalid command name: {name!r}")
        return clean

    def register(
        self,
        spec: SlashCommandSpec | str,
        handler: CommandHandler,
        *,
        plugin_id: str | None = None,
        generation_hash: str = "",
        config_epoch: int = 0,
    ) -> ResolvedCommand:
        if not callable(handler):
            raise CommandRegistrationError("command handler must be callable")
        if isinstance(spec, str):
            spec = SlashCommandSpec(name=spec)
        if not isinstance(spec, SlashCommandSpec):
            raise CommandRegistrationError("command spec must be SlashCommandSpec")
        name = self.normalize_name(spec.name)
        if plugin_id is not None and name in CORE_COMMAND_NAMES:
            raise CommandRegistrationError(f"Command '/{name}' is reserved for core use")
        existing = self._commands.get(name)
        if existing is not None:
            same_owner = existing.plugin_id == plugin_id
            same_activation = (
                existing.generation_hash == generation_hash
                and existing.config_epoch == config_epoch
            )
            if same_owner and same_activation:
                raise CommandRegistrationError(f"Command '/{name}' is already registered")
            raise CommandRegistrationError(f"Command '/{name}' is already registered")
        resolved = ResolvedCommand(
            name=name,
            handler=handler,
            plugin_id=plugin_id,
            generation_hash=generation_hash,
            config_epoch=config_epoch,
            spec=SlashCommandSpec(
                name=name,
                description=str(spec.description or ""),
                input_hint=str(spec.input_hint or ""),
                risk=str(spec.risk or "safe"),
                template=spec.template,
                card_template=spec.card_template,
            ),
        )
        self._commands[name] = resolved
        return resolved

    def register_core_command(self, name: str, handler: CommandHandler) -> ResolvedCommand:
        return self.register(name, handler, plugin_id=None)

    def unregister(self, name: str, *, plugin_id: str | None = None) -> bool:
        clean = self.normalize_name(name)
        existing = self._commands.get(clean)
        if existing is None:
            return False
        if plugin_id is not None and existing.plugin_id != plugin_id:
            return False
        if existing.core and plugin_id is not None:
            return False
        del self._commands[clean]
        return True

    def resolve_command(self, text: str) -> ResolvedCommand | None:
        if not isinstance(text, str):
            return None
        stripped = text.lstrip()
        if not stripped.startswith("/"):
            return None
        try:
            parts = shlex.split(stripped, posix=True)
        except ValueError as exc:
            raise CommandParseError(str(exc)) from exc
        if not parts or not parts[0].startswith("/"):
            return None
        try:
            name = self.normalize_name(parts[0])
        except CommandRegistrationError:
            return None
        existing = self._commands.get(name)
        if existing is None:
            return None
        return ResolvedCommand(
            name=existing.name,
            handler=existing.handler,
            plugin_id=existing.plugin_id,
            generation_hash=existing.generation_hash,
            config_epoch=existing.config_epoch,
            spec=existing.spec,
            arguments=tuple(parts[1:]),
        )

    def list_commands(self) -> list[ResolvedCommand]:
        return [self._commands[name] for name in sorted(self._commands)]
