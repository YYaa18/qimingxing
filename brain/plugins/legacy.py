"""Read-only virtual views for legacy ``external_skills/ext_*`` packages.

The adapter never installs, rewrites, executes, or registers legacy content.
Existing ExternalSkillStore/ClientSkillCatalog behavior remains the source of
truth; these views only make legacy ownership visible in the plugin catalog.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable


@dataclass(frozen=True)
class LegacyPluginView:
    plugin_id: str
    name: str
    description: str
    version: str
    path: str
    digest: str
    trust_tier: str = "declarative"
    legacy: bool = True
    status: str = "active"

    @property
    def generation(self) -> str:
        return self.digest[:12]

    def to_dict(self) -> dict[str, object]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "path": self.path,
            "generation": self.generation,
            "generation_hash": self.digest,
            "digest": self.digest,
            "trust_tier": self.trust_tier,
            "status": self.status,
            "enabled": self.status == "active",
            "legacy": True,
            "config_epoch": 0,
            "revision": 0,
        }


class LegacyExtSkillPluginAdapter:
    def __init__(
        self,
        root: Path | str,
        *,
        explicit_plugin_ids: Callable[[], Iterable[str]] = (),
    ) -> None:
        self.root = Path(root).expanduser()
        self._explicit_plugin_ids = explicit_plugin_ids

    def _explicit_ids(self) -> set[str]:
        value = self._explicit_plugin_ids
        try:
            return set(value() if callable(value) else value)
        except Exception:
            return set()

    def discover(self) -> list[LegacyPluginView]:
        if not self.root.is_dir() or self.root.is_symlink():
            return []
        explicit = self._explicit_ids()
        views: list[LegacyPluginView] = []
        try:
            entries = sorted(self.root.iterdir(), key=lambda path: path.name)
        except OSError:
            return []
        for directory in entries:
            plugin_id = directory.name
            if not plugin_id.startswith("ext_") or plugin_id in explicit:
                continue
            if directory.is_symlink() or not directory.is_dir():
                continue
            manifest_path = directory / "manifest.json"
            skill_path = directory / "SKILL.md"
            if manifest_path.is_symlink() or skill_path.is_symlink():
                continue
            if not manifest_path.is_file() or not skill_path.is_file():
                continue
            try:
                if manifest_path.stat().st_size > 256 * 1024 or skill_path.stat().st_size > 1024 * 1024:
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                if not isinstance(manifest, dict):
                    continue
                digest = hashlib.sha256()
                for path in (manifest_path, skill_path):
                    relative = path.relative_to(directory).as_posix().encode("utf-8")
                    data = path.read_bytes()
                    digest.update(len(relative).to_bytes(4, "big"))
                    digest.update(relative)
                    digest.update(data)
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            name = str(manifest.get("name") or plugin_id)[:120]
            status = str(manifest.get("status") or "active")
            if status not in {"active", "disabled", "quarantined"}:
                status = "unknown"
            views.append(
                LegacyPluginView(
                    plugin_id=plugin_id,
                    name=name,
                    description=str(manifest.get("description") or "")[:500],
                    version=str(manifest.get("version") or "legacy")[:64],
                    path=str(directory),
                    digest=digest.hexdigest(),
                    status=status,
                )
            )
        return views

    def active_plugin_ids(self) -> set[str]:
        return {view.plugin_id for view in self.discover() if view.status == "active"}
