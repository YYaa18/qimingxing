from __future__ import annotations

from brain.platform.adapters import (
    HostCapabilityResult,
    LocalPlatformAdapter,
    MacOSLocalAdapter,
    NoopPlatformAdapter,
    build_default_local_adapter,
    build_desktop_action_command,
    build_macos_desktop_action_command,
)
from brain.platform.broker import HostCapabilityBroker
from brain.platform.paths import (
    get_app_data_dir,
    get_default_credentials_dir,
    get_default_logs_dir,
    get_default_oauth_dir,
    get_default_wiki_dir,
)
from brain.platform.process import (
    detached_popen_kwargs,
    terminate_process_tree,
)
from brain.platform.surface_broker import (
    ActiveSurfaceSnapshot,
    SurfaceActionResult,
    SurfaceBroker,
)
from brain.platform.windows_adapter import (
    WindowsLocalAdapter,
    build_windows_desktop_action_command,
)

__all__ = [
    "ActiveSurfaceSnapshot",
    "HostCapabilityBroker",
    "HostCapabilityResult",
    "LocalPlatformAdapter",
    "MacOSLocalAdapter",
    "NoopPlatformAdapter",
    "SurfaceActionResult",
    "SurfaceBroker",
    "WindowsLocalAdapter",
    "build_default_local_adapter",
    "build_desktop_action_command",
    "build_macos_desktop_action_command",
    "build_windows_desktop_action_command",
    "detached_popen_kwargs",
    "get_app_data_dir",
    "get_default_credentials_dir",
    "get_default_logs_dir",
    "get_default_oauth_dir",
    "get_default_wiki_dir",
    "terminate_process_tree",
]
