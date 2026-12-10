from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from brain.connectors.builtin import build_builtin_manifests
from brain.connectors.manifest import (
    ConnectorEventSourceSpec,
    ConnectorManifest,
    assert_no_plaintext_secrets,
)


@dataclass
class ConnectorView:
    manifest: ConnectorManifest
    enabled: bool = False
    settings: Dict[str, Any] = field(default_factory=dict)
    health_status: str = "idle"
    last_error: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "manifest": self.manifest.model_dump(mode="json"),
            "enabled": self.enabled,
            "settings": dict(self.settings),
            "health_status": self.health_status,
            "last_error": self.last_error,
            "updated_at": self.updated_at,
        }


class ConnectorRegistry:
    """In-memory catalog of ConnectorManifests backed by SQLite connector_states."""

    def __init__(
        self,
        backend: Optional[Any] = None,
        *,
        extra_manifests: Optional[Iterable[ConnectorManifest]] = None,
    ) -> None:
        self._backend = backend
        self._manifests: Dict[str, ConnectorManifest] = {}
        for manifest in build_builtin_manifests():
            self._manifests[manifest.connector_id] = manifest
        for manifest in extra_manifests or ():
            self.register(manifest)

    def register(self, manifest: ConnectorManifest) -> None:
        if manifest.connector_id in self._manifests and self._manifests[
            manifest.connector_id
        ].builtin:
            raise ValueError(
                f"Cannot overwrite builtin connector '{manifest.connector_id}'"
            )
        self._manifests[manifest.connector_id] = manifest

    def unregister(self, connector_id: str, *, expected: Optional[ConnectorManifest] = None) -> ConnectorManifest:
        """Remove a non-builtin manifest, optionally guarding the exact object.

        This is the reverser for plugin-owned connector registrations.  A stale
        disposer cannot remove a newer generation or any builtin connector.
        """
        clean = str(connector_id).strip().lower()
        existing = self._manifests.get(clean)
        if existing is None:
            raise KeyError(f"Unknown connector '{connector_id}'")
        if existing.builtin:
            raise ValueError(f"Cannot unregister builtin connector '{clean}'")
        if expected is not None and existing is not expected:
            raise ValueError(f"Connector '{clean}' changed since registration")
        del self._manifests[clean]
        return existing

    def get_manifest(self, connector_id: str) -> Optional[ConnectorManifest]:
        return self._manifests.get(str(connector_id).strip().lower())

    def list_manifests(self) -> List[ConnectorManifest]:
        return list(self._manifests.values())

    def get_event_source(
        self, connector_id: str, event_type: str
    ) -> Optional[ConnectorEventSourceSpec]:
        manifest = self.get_manifest(connector_id)
        if manifest is None:
            return None
        target = str(event_type).strip().lower()
        for src in manifest.event_sources:
            if src.event_type == target:
                return src
        return None

    async def list_views(self) -> List[ConnectorView]:
        states_by_id: Dict[str, ConnectorStateRecord] = {}
        if self._backend is not None and hasattr(self._backend, "list_connector_states"):
            for state in await self._backend.list_connector_states():
                states_by_id[state.connector_id] = state
        views: List[ConnectorView] = []
        for manifest in self._manifests.values():
            st = states_by_id.get(manifest.connector_id)
            views.append(
                ConnectorView(
                    manifest=manifest,
                    enabled=bool(st.enabled) if st is not None else False,
                    settings=dict(st.settings) if st is not None else {},
                    health_status=st.health_status if st is not None else "idle",
                    last_error=st.last_error if st is not None else "",
                    updated_at=st.updated_at if st is not None else 0.0,
                )
            )
        return views

    async def set_enabled(
        self,
        connector_id: str,
        enabled: bool,
        *,
        settings: Optional[Dict[str, Any]] = None,
    ) -> ConnectorView:
        # Imported lazily to avoid connectors.__init__ -> registry -> memory
        # when memory.trigger_store is itself being imported.
        from brain.memory.trigger_store import ConnectorStateRecord

        manifest = self.get_manifest(connector_id)
        if manifest is None:
            raise KeyError(f"Unknown connector '{connector_id}'")
        if settings is not None:
            assert_no_plaintext_secrets(settings)
        existing: Optional[ConnectorStateRecord] = None
        if self._backend is not None and hasattr(self._backend, "get_connector_state"):
            existing = await self._backend.get_connector_state(manifest.connector_id)
        merged_settings = (
            dict(settings)
            if settings is not None
            else (dict(existing.settings) if existing is not None else {})
        )
        rec = ConnectorStateRecord(
            connector_id=manifest.connector_id,
            enabled=bool(enabled),
            settings=merged_settings,
            health_status="ready" if enabled else "idle",
            last_error="",
        )
        if self._backend is not None and hasattr(self._backend, "upsert_connector_state"):
            rec = await self._backend.upsert_connector_state(rec)
        return ConnectorView(
            manifest=manifest,
            enabled=rec.enabled,
            settings=dict(rec.settings),
            health_status=rec.health_status,
            last_error=rec.last_error,
            updated_at=rec.updated_at,
        )
