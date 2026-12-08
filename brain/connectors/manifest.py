from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ConnectorCategory = Literal[
    "local",
    "os_native",
    "webhook",
    "communication",
    "productivity",
]
ConnectorRuntimeKind = Literal[
    "builtin_native",
    "builtin_webhook",
    "mcp_stdio",
    "mcp_http",
]
ConnectorAuthKind = Literal["none", "keychain_secret", "oauth2"]
ToolRisk = Literal["safe", "confirm", "high"]
EventSourceMode = Literal["fsevents", "cursor_poll", "webhook"]
TrustTier = Literal["local_event", "verified_webhook", "untrusted_external"]

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
_FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "client_secret",
        "webhook_secret",
        "token",
        "access_token",
        "refresh_token",
        "password",
        "private_key",
    }
)


def assert_no_plaintext_secrets(payload: Dict[str, Any], *, path: str = "") -> None:
    """Reject obvious plaintext credential keys before persisting to SQLite."""
    for raw_k, val in payload.items():
        key = str(raw_k).strip().lower()
        full_path = f"{path}.{key}" if path else key
        if key in _FORBIDDEN_SECRET_KEYS or any(
            key.endswith(suffix)
            for suffix in ("_secret", "_token", "_password", "_api_key")
        ):
            raise ValueError(
                f"Plaintext secret field '{full_path}' is forbidden in SQLite state; "
                "store credentials in macOS Keychain via brain/keychain.py instead."
            )
        if isinstance(val, dict):
            assert_no_plaintext_secrets(val, path=full_path)


class ConnectorRuntimeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ConnectorRuntimeKind
    command: Optional[str] = None
    args: List[str] = Field(default_factory=list)
    url: Optional[str] = None
    timeout_sec: int = Field(default=30, ge=5, le=120)

    @model_validator(mode="after")
    def _validate_runtime_fields(self) -> "ConnectorRuntimeSpec":
        if self.kind == "mcp_stdio" and not (self.command or "").strip():
            raise ValueError("mcp_stdio runtime requires a non-empty 'command'")
        if self.kind == "mcp_http" and not (self.url or "").strip():
            raise ValueError("mcp_http runtime requires a non-empty 'url'")
        return self


class ConnectorAuthSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ConnectorAuthKind = "none"
    keychain_service: Optional[str] = None
    scopes: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_keychain_binding(self) -> "ConnectorAuthSpec":
        if self.kind in ("keychain_secret", "oauth2") and not (
            self.keychain_service or ""
        ).strip():
            raise ValueError(
                f"auth.kind='{self.kind}' requires a non-empty 'keychain_service'"
            )
        return self


class ConnectorToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    risk: ToolRisk = "safe"
    side_effect: bool = False

    @model_validator(mode="after")
    def _validate_risk_alignment(self) -> "ConnectorToolSpec":
        if self.side_effect and self.risk == "safe":
            raise ValueError(
                f"Tool '{self.name}' with side_effect=True cannot be marked risk='safe'"
            )
        return self


class ConnectorEventSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    display_name: str
    mode: EventSourceMode
    default_trust_tier: TrustTier
    poll_interval_sec: Optional[int] = Field(default=None, ge=10, le=3600)
    requires_allowlist: bool = False

    @field_validator("event_type")
    @classmethod
    def _validate_event_type(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _EVENT_TYPE_RE.match(clean):
            raise ValueError(
                f"Invalid event_type '{value}': expected '<domain>.<action>' lowercase format"
            )
        return clean

    @model_validator(mode="after")
    def _validate_mode_fields(self) -> "ConnectorEventSourceSpec":
        if self.mode == "cursor_poll" and self.poll_interval_sec is None:
            raise ValueError("cursor_poll event source requires 'poll_interval_sec'")
        return self


class ConnectorManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_id: str
    version: str = "1.0.0"
    display_name: str = Field(min_length=1, max_length=64)
    description: str = ""
    category: ConnectorCategory
    builtin: bool = False
    runtime: ConnectorRuntimeSpec
    auth: ConnectorAuthSpec = Field(default_factory=ConnectorAuthSpec)
    tools: List[ConnectorToolSpec] = Field(default_factory=list)
    event_sources: List[ConnectorEventSourceSpec] = Field(default_factory=list)

    @field_validator("connector_id")
    @classmethod
    def _validate_connector_id(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _ID_RE.match(clean):
            raise ValueError(
                f"Invalid connector_id '{value}': must match ^[a-z][a-z0-9_]{{1,47}}$"
            )
        return clean

    @model_validator(mode="after")
    def _validate_unique_names(self) -> "ConnectorManifest":
        tool_names = [t.name for t in self.tools]
        if len(tool_names) != len(set(tool_names)):
            raise ValueError(f"Duplicate tool names in connector '{self.connector_id}'")
        event_types = [e.event_type for e in self.event_sources]
        if len(event_types) != len(set(event_types)):
            raise ValueError(
                f"Duplicate event_types in connector '{self.connector_id}'"
            )
        return self
