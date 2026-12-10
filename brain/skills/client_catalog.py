"""Read-only discovery of skills owned by local coding clients.

This module never runs hooks, scripts, or client commands.  Compatibility is
intentionally a metadata/text adapter, not an execution sandbox.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import yaml

from brain.config_models import CompatSkillsConfig

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_SOURCE_RE = re.compile(r"[^a-z0-9_-]+")
# Project copies always win.  Within a scope, the open .agents convention wins
# over a client-specific copy, followed by the remaining clients.
_SOURCE_RANK = {
    "project-agents": 0,
    "project-claude": 1,
    "project-oil": 2,
    "agents": 3,
    "claude": 4,
    "codex": 5,
    "cursor": 6,
    "gemini": 7,
    "zcode": 8,
    "claude-command": 7,
}


@dataclass(frozen=True)
class _Root:
    path: Path
    source: str
    project: bool = False
    commands: bool = False


@dataclass
class ClientSkill:
    skill_id: str
    name: str
    description: str
    source: str
    path: str
    fingerprint: str
    body: str = field(repr=False)
    user_invocable: bool = True
    disable_model_invocation: bool = False
    allowed_tools: List[str] = field(default_factory=list)
    argument_hint: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict, repr=False)
    compatibility: str = ""
    has_scripts: bool = False
    security_blocked: bool = False
    security_reason: str = ""

    @property
    def compat_id(self) -> str:
        return self.skill_id

    def to_metadata(self, *, disabled_by_user: bool = False) -> Dict[str, Any]:
        active = self.user_invocable and not disabled_by_user and not self.security_blocked
        return {
            "skill_id": self.skill_id,
            "name": self.name,
            "description": self.description,
            "source": self.source,
            "read_only": True,
            "user_invocable": self.user_invocable and not disabled_by_user,
            "disabled_by_user": disabled_by_user,
            "enabled": not disabled_by_user,
            "disable_model_invocation": self.disable_model_invocation,
            "argument_hint": self.argument_hint,
            "compatibility": self.compatibility,
            "fingerprint": self.fingerprint,
            "kind": "procedure",
            "status": "active" if active else "disabled",
            "integrity_ok": True,
            "security_risk_level": "blocked" if self.security_blocked else "low",
            "security_blocked": self.security_blocked,
            "security_reason": self.security_reason,
            "path": self.path,
            "allowed_tools": list(self.allowed_tools),
            "has_scripts": self.has_scripts,
        }


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _parse_document(raw: str, fallback_name: str) -> tuple[Dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(raw)
    if match is None:
        return {}, raw.strip()
    try:
        metadata = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}, raw.strip()
    if not isinstance(metadata, dict):
        return {}, raw.strip()
    return metadata, raw[match.end():].strip()


def _is_within(path: Path, roots: Iterable[Path]) -> bool:
    resolved = path.resolve()
    return any(resolved == root or root in resolved.parents for root in roots)


def _read_bounded(path: Path, limit: int) -> Optional[bytes]:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def reliable_project_root(explicit: Optional[Path | str] = None) -> Optional[Path]:
    """Only enable project discovery for a real source checkout, never app resources."""
    value = explicit or os.environ.get("QIMINGXING_PROJECT_ROOT")
    if value:
        root = Path(value).expanduser().resolve()
    else:
        root = Path(__file__).resolve().parents[2]
    try:
        parts = {part.lower() for part in root.parts}
        if ".app" in parts or "app resources" in parts or "contents/resources" in parts:
            return None
        return root if (root / ".git").exists() else None
    except OSError:
        return None


class ClientSkillCatalog:
    """Cached, bounded, read-only catalog with fingerprint-checked loads."""

    def __init__(
        self,
        config: Optional[CompatSkillsConfig] = None,
        *,
        home: Optional[Path | str] = None,
        project_root: Optional[Path | str] = None,
        project_root_reliable: Optional[bool] = None,
        extra_readonly_roots: Optional[Sequence[Path | str]] = None,
    ) -> None:
        self.config = config or CompatSkillsConfig()
        self.home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
        if project_root_reliable is False:
            self.project_root = None
        elif project_root is not None:
            self.project_root = Path(project_root).expanduser().resolve()
        else:
            self.project_root = reliable_project_root()
        self._extra_readonly_roots = list(extra_readonly_roots or [])
        self._roots = self._build_roots(self._extra_readonly_roots)
        self._allowed_roots = tuple(root.path.resolve() for root in self._roots)
        self._cache: List[ClientSkill] = []
        self._cache_at = 0.0
        self._last_error = ""

    def update_config(self, config: CompatSkillsConfig) -> None:
        self.config = config
        self._roots = self._build_roots(self._extra_readonly_roots)
        self._allowed_roots = tuple(root.path.resolve() for root in self._roots)
        self._cache = []
        self._cache_at = 0.0

    def _disabled_ids(self) -> set[str]:
        return {
            str(item).strip()
            for item in (getattr(self.config, "disabled_skill_ids", None) or [])
            if str(item).strip()
        }

    def _build_roots(self, extra: Optional[Sequence[Path | str]]) -> List[_Root]:
        roots: List[_Root] = []
        user_dirs = [
            ("agents", ".agents/skills", False),
            ("claude", ".claude/skills", False),
            ("codex", ".codex/skills", False),
            ("cursor", ".cursor/skills", False),
            ("gemini", ".gemini/config/skills", False),
            ("zcode", ".zcode/skills", False),
        ]
        for source, suffix, commands in user_dirs:
            roots.append(_Root(self.home / suffix, source, commands=commands))
        roots.append(_Root(self.home / ".claude/commands", "claude-command", commands=True))
        if self.project_root is not None:
            for suffix, source in (
                (".agents/skills", "project-agents"),
                (".claude/skills", "project-claude"),
                (".oil-skills", "project-oil"),
            ):
                roots.append(_Root(self.project_root / suffix, source, project=True))
            roots.append(_Root(self.project_root / ".claude/commands", "claude-command", project=True, commands=True))
        for raw in [*self.config.extra_readonly_roots, *(extra or [])]:
            if str(raw).strip():
                roots.append(_Root(Path(raw).expanduser(), "extra"))
        return roots

    def _iter_files(self, root: _Root) -> Iterable[Path]:
        if not root.path.is_dir():
            return
        visited: set[Path] = set()
        pending = [(root.path, 0)]
        while pending:
            directory, depth = pending.pop()
            try:
                real_dir = directory.resolve()
                if real_dir in visited or not _is_within(real_dir, self._allowed_roots):
                    continue
                visited.add(real_dir)
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                path = Path(entry.path)
                try:
                    if entry.is_symlink():
                        target = path.resolve()
                        if not _is_within(target, self._allowed_roots):
                            continue
                    if entry.is_file(follow_symlinks=True):
                        if path.name == "SKILL.md" or (root.commands and path.suffix.lower() == ".md"):
                            yield path
                    elif entry.is_dir(follow_symlinks=True) and depth < self.config.max_depth:
                        if entry.name not in (".git", "node_modules", "__pycache__"):
                            pending.append((path, depth + 1))
                except (OSError, RuntimeError):
                    continue

    def _rank(self, root: _Root) -> tuple[int, int]:
        return (0 if root.project else 1, _SOURCE_RANK.get(root.source, 99))

    def discover(self, *, force: bool = False) -> List[ClientSkill]:
        if not self.config.enabled:
            return []
        now = time.monotonic()
        if not force and self._cache and now - self._cache_at < self.config.ttl_seconds:
            return list(self._cache)
        found: Dict[str, tuple[tuple[int, int], ClientSkill]] = {}
        seen_paths: set[Path] = set()
        # Highest-priority paths claim a realpath first; lower-priority aliases
        # cannot inject a second copy into the model context.
        ordered_roots = sorted(self._roots, key=self._rank)
        for root in ordered_roots:
            for path in self._iter_files(root):
                try:
                    resolved = path.resolve()
                    if not _is_within(resolved, self._allowed_roots) or not resolved.is_file():
                        continue
                    if resolved in seen_paths:
                        continue
                    seen_paths.add(resolved)
                    data = _read_bounded(resolved, self.config.max_file_bytes)
                    if data is None:
                        continue
                    raw = data.decode("utf-8-sig", errors="replace")
                except (OSError, RuntimeError):
                    continue
                fingerprint = hashlib.sha256(data).hexdigest()
                if root.commands:
                    name = path.stem
                else:
                    name = path.parent.name
                name = name.strip() or "skill"
                metadata, body = _parse_document(raw, name)
                display_name = str(metadata.get("name") or name)[:120]
                description = str(metadata.get("description") or "")[:500]
                if not description:
                    description = next(
                        (line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")),
                        display_name,
                    )[:300]
                user_invocable = _as_bool(metadata.get("user-invocable"), True)
                source = root.source
                safe_source = _SOURCE_RE.sub("-", source).strip("-") or "extra"
                safe_name = _SOURCE_RE.sub("-", name.lower()).strip("-")[:80] or hashlib.sha256(name.encode()).hexdigest()[:12]
                skill_id = f"compat:{safe_source}:{safe_name}"
                try:
                    has_scripts = any(
                        child.name in ("scripts", "hooks")
                        for child in resolved.parent.iterdir()
                    )
                except OSError:
                    has_scripts = False
                raw_compat = metadata.get("compatibility") or metadata.get("compatible-with")
                compatibility = (
                    ", ".join(_string_list(raw_compat))
                    if raw_compat
                    else f"{source}-compatible"
                )
                sec_blocked, sec_reason = _inspect_skill_safety(body)
                skill = ClientSkill(
                    skill_id=skill_id,
                    name=display_name,
                    description=description,
                    source=source,
                    path=str(resolved),
                    fingerprint=fingerprint,
                    body=body,
                    user_invocable=user_invocable,
                    disable_model_invocation=_as_bool(metadata.get("disable-model-invocation"), False),
                    allowed_tools=_string_list(metadata.get("allowed-tools")),
                    argument_hint=str(metadata.get("argument-hint") or metadata.get("argument_hint") or "")[:240],
                    metadata=metadata,
                    compatibility=compatibility,
                    has_scripts=has_scripts,
                    security_blocked=sec_blocked,
                    security_reason=sec_reason,
                )
                # ID collisions (e.g. same nested command name) retain the first
                # deterministic path instead of silently overwriting it.
                found.setdefault(skill_id, (self._rank(root), skill))
        ranked = sorted(found.values(), key=lambda pair: (pair[0], pair[1].skill_id))
        # Keep every source-specific namespace ID so users can deliberately
        # choose a non-default copy.  Sorting exposes the default priority.
        self._cache = [skill for _rank_value, skill in ranked][: self.config.max_skills]
        self._cache_at = now
        return list(self._cache)

    def list_metadata(
        self,
        *,
        include_non_invocable: bool = True,
        include_disabled: bool = False,
        force: bool = False,
    ) -> List[Dict[str, Any]]:
        skills = self.discover(force=force)
        disabled_ids = self._disabled_ids()
        result: List[Dict[str, Any]] = []
        for skill in skills:
            disabled = skill.skill_id in disabled_ids
            if disabled and not include_disabled:
                continue
            if not include_non_invocable and not skill.user_invocable:
                continue
            result.append(skill.to_metadata(disabled_by_user=disabled))
        return result

    def load(self, skill_id: str) -> Optional[ClientSkill]:
        if not skill_id.startswith("compat:"):
            return None
        if not self.config.enabled or skill_id in self._disabled_ids():
            return None
        for skill in self.discover():
            if skill.skill_id != skill_id or not skill.user_invocable:
                continue
            # Re-resolve and hash on every load: a replaced file or redirected
            # symlink is never trusted based on cached metadata.
            try:
                path = Path(skill.path).resolve()
                if not _is_within(path, self._allowed_roots):
                    continue
                data = _read_bounded(path, self.config.max_file_bytes)
                if data is None or hashlib.sha256(data).hexdigest() != skill.fingerprint:
                    continue
                refreshed, body = _parse_document(
                    data.decode("utf-8-sig", errors="replace"), skill.name
                )
                if not _as_bool(refreshed.get("user-invocable"), True):
                    continue
                skill.body = body
                skill.metadata = refreshed
            except (OSError, RuntimeError):
                continue
            return skill
        return None

    def resolve_by_query(self, skill_ref: str) -> Optional[ClientSkill]:
        """Resolve a local client skill by full `compat:*` ID or bare slug/name."""
        raw = str(skill_ref or "").strip()
        if not raw or not self.config.enabled:
            return None
        if raw.startswith("compat:"):
            return self.load(raw)
        lowered = raw.lstrip("/").strip().lower()
        if not lowered:
            return None
        disabled = self._disabled_ids()
        for skill in self.discover():
            if not skill.user_invocable or skill.skill_id in disabled or skill.security_blocked:
                continue
            slug = skill.skill_id.rsplit(":", 1)[-1].lower()
            if slug == lowered or skill.name.strip().lower() == lowered:
                return self.load(skill.skill_id)
        return None

    def search(self, query: str, *, limit: int = 10) -> List[ClientSkill]:
        """Search locally installed client skills by name, ID, source, or description."""
        if not self.config.enabled:
            return []
        terms = [tok for tok in re.split(r"[\s,，/]+", str(query or "").strip().lower()) if tok]
        disabled = self._disabled_ids()
        scored: List[tuple[int, ClientSkill]] = []
        for skill in self.discover():
            if not skill.user_invocable or skill.skill_id in disabled or skill.security_blocked:
                continue
            if not terms:
                scored.append((1, skill))
                continue
            hay_name = f"{skill.name} {skill.skill_id}".lower()
            hay_desc = f"{skill.description} {skill.source}".lower()
            score = 0
            for term in terms:
                if term in hay_name:
                    score += 3
                elif term in hay_desc:
                    score += 1
            if score > 0:
                scored.append((score, skill))
        scored.sort(key=lambda pair: (-pair[0], pair[1].skill_id))
        return [skill for _score, skill in scored[: max(1, int(limit or 10))]]

    def list_resources(self, skill_id: str, *, limit: int = 20) -> List[str]:
        """List readable relative reference/text files inside a client skill directory."""
        skill = self.load(skill_id)
        if skill is None:
            return []
        skill_dir = Path(skill.path).parent.resolve()
        if not skill_dir.is_dir():
            return []
        allowed_exts = {".md", ".markdown", ".txt", ".json", ".yaml", ".yml"}
        found: List[str] = []
        for candidate in sorted(skill_dir.rglob("*")):
            if len(found) >= limit:
                break
            try:
                resolved = candidate.resolve()
                if not resolved.is_file() or not _is_within(resolved, [skill_dir]):
                    continue
                if resolved == Path(skill.path).resolve():
                    continue
                if resolved.suffix.lower() not in allowed_exts:
                    continue
                rel = resolved.relative_to(skill_dir).as_posix()
                if any(part.startswith(".") or part in ("node_modules", "__pycache__") for part in Path(rel).parts):
                    continue
                found.append(rel)
            except (OSError, RuntimeError, ValueError):
                continue
        return found

    def read_resource(self, skill_id: str, resource: str) -> Optional[str]:
        skill = self.load(skill_id)
        if skill is None:
            return None
        clean = str(resource or "").replace("\\", "/").lstrip("/")
        path = Path(clean)
        if not clean or ".." in path.parts or path.is_absolute():
            return None
        try:
            target = (Path(skill.path).parent / path).resolve()
            if not _is_within(target, [Path(skill.path).parent.resolve()]):
                return None
            if target.suffix.lower() not in (".md", ".markdown", ".txt", ".json", ".yaml", ".yml"):
                return None
            data = _read_bounded(target, self.config.max_file_bytes)
            if data is None:
                return None
            return data.decode("utf-8-sig", errors="replace")
        except (OSError, RuntimeError):
            return None


def _inspect_skill_safety(body: str) -> tuple[bool, str]:
    from brain.skills.explicit import has_prompt_injection, has_sensitive_content

    if has_sensitive_content(body):
        return True, "含疑似密钥或敏感凭证模式"
    if has_prompt_injection(body):
        return True, "含提示词注入样例句式，已被安全策略拦截"
    return False, ""
