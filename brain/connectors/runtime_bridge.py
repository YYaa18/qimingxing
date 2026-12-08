from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from brain.config import MCPServerConfig
from brain.connectors.manifest import ConnectorManifest
from brain.connectors.registry import ConnectorRegistry, ConnectorView

logger = logging.getLogger("qimingxing.connectors.bridge")

MANAGED_SERVER_PREFIX = "connector_"


def managed_mcp_server_name(connector_id: str) -> str:
    return f"{MANAGED_SERVER_PREFIX}{str(connector_id or '').strip().lower()}"


class ConnectorRuntimeBridge:
    """Bridges declarative ConnectorManifests with MCPClientManager & MCPOAuthCoordinator."""

    def __init__(
        self,
        *,
        registry: ConnectorRegistry,
        mcp_manager: Optional[Any] = None,
        oauth_coordinator: Optional[Any] = None,
        tool_registry: Optional[Any] = None,
        redact: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.mcp_manager = mcp_manager
        self.oauth_coordinator = oauth_coordinator
        self.tool_registry = tool_registry
        self._redact = redact or (lambda text: str(text))

    def resolve_mcp_server_name(self, connector_id: str) -> str:
        """Return matching MCP server name (prefers existing exact id, else connector_<id>)."""
        cid = str(connector_id or "").strip().lower()
        managed = managed_mcp_server_name(cid)
        if self.mcp_manager is not None:
            names = {s.name for s in self.mcp_manager.list_statuses()}
            if cid in names:
                return cid
            if managed in names:
                return managed
        return managed

    def _find_mcp_status(self, connector_id: str) -> Optional[Any]:
        if self.mcp_manager is None:
            return None
        cid = str(connector_id or "").strip().lower()
        managed = managed_mcp_server_name(cid)
        by_name = {s.name: s for s in self.mcp_manager.list_statuses()}
        return by_name.get(cid) or by_name.get(managed)

    def build_mcp_server_config(
        self,
        manifest: ConnectorManifest,
        *,
        enabled: bool,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Optional[MCPServerConfig]:
        """Build an MCPServerConfig from a connector manifest without escalating tool risk."""
        if manifest.runtime.kind not in ("mcp_stdio", "mcp_http"):
            return None
        cfg_settings = settings if isinstance(settings, dict) else {}
        server_name = self.resolve_mcp_server_name(manifest.connector_id)
        safe_tools = [t.name for t in manifest.tools if t.risk == "safe" and not t.side_effect]

        remote_url = str(cfg_settings.get("url") or manifest.runtime.url or "").strip()
        if remote_url:
            transport = str(cfg_settings.get("transport") or "streamable_http").strip().lower()
            if transport not in ("streamable_http", "sse"):
                transport = "streamable_http"
            auth_mode = "oauth" if manifest.auth.kind == "oauth2" else "none"
            return MCPServerConfig(
                name=server_name,
                enabled=bool(enabled),
                transport=transport,
                url=remote_url,
                auth_mode=auth_mode,
                safe_tools=safe_tools,
            )

        if manifest.runtime.kind == "mcp_stdio" and manifest.runtime.command:
            return MCPServerConfig(
                name=server_name,
                enabled=bool(enabled),
                transport="stdio",
                command=manifest.runtime.command,
                args=list(manifest.runtime.args),
                auth_mode="none",
                safe_tools=safe_tools,
            )
        return None

    async def enrich_view(self, view: ConnectorView) -> Dict[str, Any]:
        """Return serialized ConnectorView enriched with live MCP & OAuth runtime state."""
        data = view.to_dict()
        manifest = view.manifest
        mcp_status = self._find_mcp_status(manifest.connector_id)
        server_name = self.resolve_mcp_server_name(manifest.connector_id)
        has_oauth = False
        if self.oauth_coordinator is not None and manifest.auth.kind == "oauth2":
            has_oauth = bool(
                self.oauth_coordinator.has_saved_token(server_name)
                or self.oauth_coordinator.has_saved_token(manifest.connector_id)
            )
        if mcp_status is not None:
            if not view.enabled:
                data["health_status"] = "idle"
            elif mcp_status.status == "connected":
                data["health_status"] = "ready"
            elif mcp_status.status == "needs_auth":
                data["health_status"] = "needs_auth"
            else:
                data["health_status"] = "error" if mcp_status.error else "offline"
            if mcp_status.error:
                data["last_error"] = self._redact(str(mcp_status.error))
            data["mcp_server_name"] = mcp_status.name
            data["mcp_status"] = mcp_status.status
            data["connected_tools"] = list(getattr(mcp_status, "tools", []) or [])
            has_oauth = has_oauth or bool(getattr(mcp_status, "has_oauth_token", False))
        elif manifest.runtime.kind in ("mcp_stdio", "mcp_http"):
            data["mcp_server_name"] = server_name
            data["mcp_status"] = "disabled" if not view.enabled else (
                "needs_auth" if (manifest.auth.kind == "oauth2" and not has_oauth) else "standby"
            )
            data["connected_tools"] = []
        data["has_oauth_token"] = has_oauth
        return data

    async def list_enriched_views(self) -> List[Dict[str, Any]]:
        views = await self.registry.list_views()
        return [await self.enrich_view(v) for v in views]

    async def sync_connector_runtime(
        self,
        connector_id: str,
        *,
        enabled: bool,
        settings: Optional[Dict[str, Any]] = None,
    ) -> ConnectorView:
        """Persist connector state and hot-sync its managed MCP server if applicable."""
        view = await self.registry.set_enabled(
            connector_id,
            enabled,
            settings=settings,
        )
        manifest = view.manifest
        if (
            self.mcp_manager is None
            or self.tool_registry is None
            or manifest.runtime.kind not in ("mcp_stdio", "mcp_http")
        ):
            return view

        desired = self.build_mcp_server_config(
            manifest,
            enabled=enabled,
            settings=view.settings,
        )
        if desired is None:
            return view

        existing_servers: List[MCPServerConfig] = list(
            getattr(getattr(self.mcp_manager, "config", None), "mcp_servers", []) or []
        )
        updated: List[MCPServerConfig] = []
        replaced = False
        for srv in existing_servers:
            if srv.name == desired.name:
                updated.append(desired)
                replaced = True
            else:
                updated.append(srv)
        if not replaced:
            updated.append(desired)

        try:
            await self.mcp_manager.reload(self.tool_registry, servers=updated)
        except Exception as exc:
            logger.warning(
                "Connector '%s' MCP sync degraded (isolated): %s",
                manifest.connector_id,
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
        return view

    async def authorize_connector(self, connector_id: str) -> Dict[str, Any]:
        """Start OAuth 2.1 authorization flow for an OAuth-backed connector."""
        manifest = self.registry.get_manifest(connector_id)
        if manifest is None:
            raise KeyError(f"Unknown connector '{connector_id}'")
        if manifest.auth.kind != "oauth2":
            raise ValueError(f"连接器 '{manifest.connector_id}' 不使用 OAuth 2.0 认证。")
        if self.mcp_manager is None or self.tool_registry is None:
            raise RuntimeError("MCP client manager unavailable.")

        # Ensure the connector is enabled and synced into MCPClientManager before authorizing
        views = {v.manifest.connector_id: v for v in await self.registry.list_views()}
        current = views.get(manifest.connector_id)
        current_settings = dict(current.settings) if current is not None else {}
        view = await self.sync_connector_runtime(
            manifest.connector_id,
            enabled=True,
            settings=current_settings,
        )
        server_name = self.resolve_mcp_server_name(manifest.connector_id)
        result = await self.mcp_manager.start_oauth_authorization(
            server_name, self.tool_registry
        )
        if isinstance(result.get("error"), str) and result["error"]:
            result["error"] = self._redact(result["error"])
        enriched = await self.enrich_view(view)
        return {**result, "connector": enriched}
