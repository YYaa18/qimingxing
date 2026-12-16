from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional


@dataclass
class RouteDeps:
    """Shared objects a route group needs, passed explicitly instead of
    captured from create_app's local scope."""

    hub: Any
    config: Any
    model_store: Any
    mcp: Any
    oauth: Any
    backend: Any
    task_runner: Any
    loopback_hosts: set[str]
    settings_config_path: Optional[Path]
    config_injected: bool
    desktop_command_runner: Any
    probe_transport: Any
    wiki_store: Any = None
    external_skill_store: Any = None
    client_skill_catalog: Any = None
    vein_store: Any = None
    sheet_task_executor: Any = None
    connector_registry: Any = None
    connector_bridge: Any = None
    trigger_engine: Any = None
    webhook_adapter: Any = None
    webhook_secret_store: Any = None
    plugin_kernel: Any = None
