"""Cross-platform per-user application directory resolution.

Keeps macOS paths byte-for-byte identical to existing production conventions
while providing native Windows (%APPDATA%) and Linux (XDG_DATA_HOME) paths.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping, Optional

APP_NAME = "Qimingxing"
APP_SLUG = "qimingxing"


def _normalized_platform(platform: Optional[str] = None) -> str:
    return (platform or sys.platform).strip().lower()


def get_app_data_dir(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Return the per-user writable data directory for Qimingxing."""
    plat = _normalized_platform(platform)
    env_map = env if env is not None else os.environ
    home_dir = Path(home) if home is not None else Path.home()

    if plat in ("darwin", "macos"):
        return home_dir / "Library" / "Application Support" / APP_NAME
    if plat.startswith("win") or plat == "nt":
        appdata = (env_map.get("APPDATA") or env_map.get("LOCALAPPDATA") or "").strip()
        base = Path(appdata) if appdata else home_dir / "AppData" / "Roaming"
        return base / APP_NAME

    xdg = (env_map.get("XDG_DATA_HOME") or "").strip()
    base = Path(xdg) if xdg else home_dir / ".local" / "share"
    return base / APP_SLUG


def get_default_wiki_dir(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> str:
    """Return the default wiki root_dir string for config defaults."""
    plat = _normalized_platform(platform)
    env_map = env if env is not None else os.environ
    override = str(env_map.get("QIMINGXING_WIKI_ROOT") or "").strip()
    if override:
        return override
    if plat in ("darwin", "macos") and home is None:
        return "~/Library/Application Support/Qimingxing/wiki"
    return str(get_app_data_dir(platform=plat, env=env, home=home) / "wiki")


def get_default_oauth_dir(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Return the per-user MCP OAuth token storage directory."""
    return get_app_data_dir(platform=platform, env=env, home=home) / "mcp_oauth"


def get_default_credentials_dir(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Return the per-user encrypted credential storage directory (used on Windows DPAPI)."""
    return get_app_data_dir(platform=platform, env=env, home=home) / "credentials"


def get_default_logs_dir(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Return the per-user log directory."""
    plat = _normalized_platform(platform)
    home_dir = Path(home) if home is not None else Path.home()
    if plat in ("darwin", "macos"):
        return home_dir / "Library" / "Logs" / APP_NAME
    return get_app_data_dir(platform=plat, env=env, home=home) / "logs"
