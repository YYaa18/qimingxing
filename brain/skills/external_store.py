from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx

from brain.config_models import ExternalSkillsConfig
from brain.memory.models import MemorySkill
from brain.skills.security_scanner import SecurityScanReport

_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_SKIP_NAMES = {".DS_Store", "__pycache__", ".git", ".pytest_cache"}


class ExternalSkillError(RuntimeError):
    pass


def _now() -> float:
    return time.time()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _slugify(text: str, fallback: str = "skill") -> str:
    raw = str(text or "").strip().lower()
    slug = _SAFE_SLUG_RE.sub("-", raw).strip("-")
    if not slug:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        slug = f"{fallback}-{digest}" if raw else f"{fallback}-{uuid.uuid4().hex[:8]}"
    return slug[:64].strip("-") or f"{fallback}-{uuid.uuid4().hex[:8]}"


def _title_from_markdown(text: str, fallback: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title[:120]
    return fallback[:120]


def _safe_destination(root: Path, relative: str) -> Path:
    clean = str(relative or "").replace("\\", "/").lstrip("/")
    parts = [part for part in clean.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        raise ExternalSkillError(f"非法包内路径: {relative}")
    target = (root / Path(*parts)).resolve()
    root_resolved = root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ExternalSkillError(f"包内路径越界: {relative}")
    return target


def _copy_source_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for base, dirs, files in os.walk(source, followlinks=False):
        base_path = Path(base)
        dirs[:] = [name for name in dirs if name not in _SKIP_NAMES]
        for name in dirs:
            item = base_path / name
            if item.is_symlink():
                raise ExternalSkillError(f"安装源包含符号链接: {item}")
        for name in files:
            if name in _SKIP_NAMES:
                continue
            item = base_path / name
            if item.is_symlink():
                raise ExternalSkillError(f"安装源包含符号链接: {item}")
            relative = item.relative_to(source).as_posix()
            dest = _safe_destination(target, relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, dest)


def _extract_zip(data: bytes, target: Path, config: ExternalSkillsConfig) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        total = 0
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            if info.file_size > config.max_file_bytes:
                raise ExternalSkillError(f"压缩包单文件超限: {name}")
            total += info.file_size
            if total > config.max_total_bytes:
                raise ExternalSkillError("压缩包总大小超限")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ExternalSkillError(f"压缩包包含符号链接: {name}")
            dest = _safe_destination(target, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(info))


def _extract_tar(data: bytes, target: Path, config: ExternalSkillsConfig) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        total = 0
        for member in archive.getmembers():
            if member.isdir():
                continue
            if not member.isfile():
                raise ExternalSkillError(f"压缩包包含非普通文件: {member.name}")
            if member.size > config.max_file_bytes:
                raise ExternalSkillError(f"压缩包单文件超限: {member.name}")
            total += member.size
            if total > config.max_total_bytes:
                raise ExternalSkillError("压缩包总大小超限")
            dest = _safe_destination(target, member.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            handle = archive.extractfile(member)
            if handle is None:
                raise ExternalSkillError(f"无法读取压缩包成员: {member.name}")
            dest.write_bytes(handle.read())


async def _download_limited(
    url: str,
    *,
    max_bytes: int,
    timeout_sec: float = 30.0,
) -> bytes:
    if url.startswith("file://"):
        data = Path(url[7:]).read_bytes()
        if len(data) > max_bytes:
            raise ExternalSkillError(f"文件超过 {max_bytes} 字节上限")
        return data
    async with httpx.AsyncClient(
        follow_redirects=True, timeout=timeout_sec
    ) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            chunks: List[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ExternalSkillError(
                        f"下载超过 {max_bytes} 字节上限"
                    )
                chunks.append(chunk)
            return b"".join(chunks)


@dataclass
class StagedSkill:
    root: Path
    slug: str
    tier: str
    name: str
    description: str
    source_url: str = ""
    pack_tags: List[str] = field(default_factory=list)
    manifest: Dict[str, Any] = field(default_factory=dict)


class ExternalSkillStore:
    """Filesystem-backed external skill lifecycle with SHA-256 integrity."""

    def __init__(
        self,
        config: ExternalSkillsConfig,
        backend: Optional[Any] = None,
        *,
        root_dir: Optional[Path | str] = None,
    ) -> None:
        self.config = config
        self.backend = backend
        self.root = Path(
            root_dir if root_dir is not None else config.root_dir
        ).expanduser().resolve()

    # ------------------------------------------------------------- paths
    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".staging").mkdir(parents=True, exist_ok=True)

    def _package_dir(self, slug: str) -> Path:
        clean = _slugify(slug)
        target = (self.root / clean).resolve()
        if target != self.root and self.root not in target.parents:
            raise ExternalSkillError("技能目录越界")
        return target

    def _manifest_path(self, directory: Path) -> Path:
        return directory / "manifest.json"

    def _overlay_path(self, directory: Path) -> Path:
        return directory / "overlay.json"

    def _write_json(self, path: Path, value: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex[:8]}")
        temp.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temp, 0o600)
        temp.replace(path)

    def _read_json(self, path: Path, fallback: Dict[str, Any]) -> Dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return dict(fallback)
        return value if isinstance(value, dict) else dict(fallback)

    def _content_files(self, directory: Path) -> List[Path]:
        files: List[Path] = []
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ExternalSkillError(f"技能包包含符号链接: {path}")
            if not path.is_file():
                continue
            if path.name in ("manifest.json", "overlay.json"):
                continue
            files.append(path)
        return files

    def _file_hashes(self, directory: Path) -> Dict[str, str]:
        hashes: Dict[str, str] = {}
        for path in self._content_files(directory):
            relative = path.relative_to(directory).as_posix()
            hashes[relative] = _sha256(path.read_bytes())
        return hashes

    def _load_manifest(self, directory: Path) -> Dict[str, Any]:
        manifest = self._read_json(self._manifest_path(directory), {})
        if not manifest.get("skill_id"):
            raise ExternalSkillError(f"技能 manifest 无效: {directory.name}")
        return manifest

    def _default_overlay(self) -> Dict[str, Any]:
        return {
            "when_to_use": [],
            "when_not_to_use": [],
            "best_practices": [],
            "local_pitfalls": [],
            "telemetry": {
                "uses": 0,
                "critic_first_pass": 0,
                "reworks": 0,
                "failures": 0,
                "avg_steps": 0.0,
                "last_used_at": 0.0,
            },
        }

    # ---------------------------------------------------------- prepare
    async def prepare(
        self,
        source: str,
        *,
        tier: str = "A",
        name: str = "",
        description: str = "",
        source_url: str = "",
        pack_tags: Optional[Sequence[str]] = None,
    ) -> StagedSkill:
        self.ensure()
        tier = str(tier or "A").strip().upper()
        if tier not in ("A", "B"):
            raise ExternalSkillError("tier 仅支持 A 或 B")
        if tier == "B" and not self.config.allow_tier_b:
            raise ExternalSkillError("Tier B 未启用")
        staging = (self.root / ".staging" / uuid.uuid4().hex).resolve()
        staging.mkdir(parents=True, exist_ok=False)
        try:
            raw_source = str(source or "").strip()
            if not raw_source:
                raise ExternalSkillError("source 不能为空")
            local = Path(raw_source).expanduser()
            if local.exists():
                if local.is_dir():
                    _copy_source_tree(local, staging)
                elif local.suffix.lower() in (".md", ".markdown", ".txt"):
                    (staging / "SKILL.md").write_text(
                        local.read_text(encoding="utf-8-sig", errors="replace"),
                        encoding="utf-8",
                    )
                else:
                    raise ExternalSkillError("本地 source 必须是目录或 Markdown 文件")
            elif raw_source.startswith(("http://", "https://", "file://")):
                data = await _download_limited(
                    raw_source,
                    max_bytes=self.config.max_total_bytes,
                )
                if data[:2] == b"PK":
                    _extract_zip(data, staging, self.config)
                elif data[:2] == b"\x1f\x8b":
                    _extract_tar(data, staging, self.config)
                else:
                    (staging / "SKILL.md").write_bytes(data)
                source_url = source_url or raw_source
            else:
                raise ExternalSkillError("source 不存在且不是 HTTP(S) URL")

            skill_md = staging / "SKILL.md"
            if not skill_md.is_file():
                raise ExternalSkillError("技能包缺少 SKILL.md")
            body = skill_md.read_text(encoding="utf-8-sig", errors="replace")
            fallback_name = local.stem if local.exists() else "external-skill"
            resolved_name = (name or "").strip() or _title_from_markdown(
                body, fallback_name
            )
            slug = _slugify(resolved_name, fallback="skill")
            resolved_description = (
                description.strip()
                or " ".join(
                    line.strip()
                    for line in body.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")
                )[:240]
            )
            manifest = {
                "skill_id": f"ext_{slug}",
                "slug": slug,
                "name": resolved_name,
                "description": resolved_description,
                "tier": tier,
                "source_url": source_url,
                "source_tier": "A" if tier == "A" else "B",
                "status": "staged",
                "pack_tags": [str(item) for item in (pack_tags or []) if str(item)],
                "files_sha256": {},
                "security_scan": {},
                "created_at": _now(),
                "updated_at": _now(),
            }
            return StagedSkill(
                root=staging,
                slug=slug,
                tier=tier,
                name=resolved_name,
                description=resolved_description,
                source_url=source_url,
                pack_tags=list(manifest["pack_tags"]),
                manifest=manifest,
            )
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def discard(self, staged: StagedSkill) -> None:
        shutil.rmtree(staged.root, ignore_errors=True)

    async def commit(
        self,
        staged: StagedSkill,
        scan: SecurityScanReport,
        *,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        if scan.blocked:
            self.discard(staged)
            raise ExternalSkillError("安全扫描未通过，拒绝安装")
        target = self._package_dir(staged.slug)
        if target.exists():
            if not overwrite:
                self.discard(staged)
                raise ExternalSkillError(f"技能已存在: {staged.slug}")
            shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged.root), str(target))
        manifest = dict(staged.manifest)
        manifest["files_sha256"] = self._file_hashes(target)
        manifest["security_scan"] = scan.to_dict()
        manifest["status"] = "active"
        manifest["installed_at"] = _now()
        manifest["updated_at"] = _now()
        self._write_json(self._manifest_path(target), manifest)
        overlay = self._default_overlay()
        self._write_json(self._overlay_path(target), overlay)
        await self._sync_memory(manifest)
        return self._summary(target, manifest, overlay)

    # ----------------------------------------------------------- read
    def _find_dir(self, skill_id: str) -> Path:
        raw = str(skill_id or "").strip()
        if raw.startswith("ext_"):
            candidate = self._package_dir(raw[4:])
            if (candidate / "manifest.json").is_file():
                return candidate
        if not self.root.exists():
            raise ExternalSkillError(f"外部技能不存在: {skill_id}")
        for directory in sorted(self.root.iterdir()):
            if not directory.is_dir() or directory.name == ".staging":
                continue
            manifest_path = directory / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = self._load_manifest(directory)
            except ExternalSkillError:
                continue
            if str(manifest.get("skill_id")) == raw:
                return directory
        raise ExternalSkillError(f"外部技能不存在: {raw}")

    def verify_integrity(self, directory: Path, manifest: Dict[str, Any]) -> bool:
        expected = manifest.get("files_sha256") or {}
        if not isinstance(expected, dict) or not expected:
            return False
        actual = self._file_hashes(directory)
        return actual == expected

    async def _mark_quarantined(self, directory: Path, manifest: Dict[str, Any]) -> None:
        manifest["status"] = "quarantined"
        manifest["updated_at"] = _now()
        self._write_json(self._manifest_path(directory), manifest)
        await self._sync_memory(manifest)

    async def load(
        self,
        skill_id: str,
        *,
        reference: str = "",
        script: str = "",
    ) -> Dict[str, Any]:
        directory = self._find_dir(skill_id)
        manifest = self._load_manifest(directory)
        if manifest.get("status") not in ("active", "staged"):
            raise ExternalSkillError(
                f"技能当前不可加载: {manifest.get('status')}"
            )
        if not self.verify_integrity(directory, manifest):
            await self._mark_quarantined(directory, manifest)
            raise ExternalSkillError("技能文件 SHA-256 校验失败，已隔离")
        skill_md = directory / "SKILL.md"
        body = skill_md.read_text(encoding="utf-8-sig", errors="replace")
        overlay = self._read_json(self._overlay_path(directory), self._default_overlay())
        reference_text = ""
        if reference:
            clean = str(reference).strip().replace("\\", "/").lstrip("/")
            if not clean.startswith("references/"):
                clean = f"references/{clean}"
            target = _safe_destination(directory, clean)
            if target.suffix.lower() not in (".md", ".markdown", ".txt"):
                raise ExternalSkillError("reference 仅支持 Markdown/文本文件")
            if not target.is_file():
                raise ExternalSkillError(f"reference 不存在: {clean}")
            reference_text = target.read_text(encoding="utf-8-sig", errors="replace")
        script_text = ""
        if script:
            if str(manifest.get("tier") or "A").upper() != "B":
                raise ExternalSkillError("只有 Tier B 技能可以加载 scripts/")
            clean = str(script).strip().replace("\\", "/").lstrip("/")
            if not clean.startswith("scripts/"):
                clean = f"scripts/{clean}"
            target = _safe_destination(directory, clean)
            if target.suffix.lower() != ".py":
                raise ExternalSkillError("script 仅支持 .py 文件")
            if not target.is_file():
                raise ExternalSkillError(f"script 不存在: {clean}")
            if target.stat().st_size > self.config.max_file_bytes:
                raise ExternalSkillError("script 超过单文件大小上限")
            script_text = target.read_text(encoding="utf-8-sig", errors="replace")
        return {
            "skill_id": manifest.get("skill_id"),
            "name": manifest.get("name"),
            "tier": manifest.get("tier"),
            "source_tier": manifest.get("source_tier"),
            "status": manifest.get("status"),
            "body": body,
            "overlay": overlay,
            "reference": reference_text,
            "script": script_text,
            "path": str(directory),
        }

    def list_installed(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        if not self.root.exists():
            return []
        out: List[Dict[str, Any]] = []
        for directory in sorted(self.root.iterdir()):
            if not directory.is_dir() or directory.name == ".staging":
                continue
            manifest_path = directory / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = self._load_manifest(directory)
            except ExternalSkillError:
                continue
            if status and str(manifest.get("status")) != status:
                continue
            overlay = self._read_json(
                self._overlay_path(directory), self._default_overlay()
            )
            out.append(self._summary(directory, manifest, overlay))
            if len(out) >= limit:
                break
        return out

    def _summary(
        self,
        directory: Path,
        manifest: Dict[str, Any],
        overlay: Dict[str, Any],
    ) -> Dict[str, Any]:
        telemetry = overlay.get("telemetry") or {}
        uses = int(telemetry.get("uses") or 0)
        failures = int(telemetry.get("failures") or 0)
        reworks = int(telemetry.get("reworks") or 0)
        try:
            integrity_ok = self.verify_integrity(directory, manifest)
        except Exception:
            integrity_ok = False
        return {
            "skill_id": manifest.get("skill_id"),
            "name": manifest.get("name"),
            "description": manifest.get("description"),
            "tier": manifest.get("tier"),
            "source_tier": manifest.get("source_tier"),
            "source_url": manifest.get("source_url"),
            "status": manifest.get("status"),
            "pack_tags": list(manifest.get("pack_tags") or []),
            "overlay": {
                key: list(overlay.get(key) or [])
                for key in (
                    "when_to_use",
                    "when_not_to_use",
                    "best_practices",
                    "local_pitfalls",
                )
            },
            "telemetry": {
                "uses": uses,
                "failures": failures,
                "reworks": reworks,
                "critic_first_pass": int(
                    telemetry.get("critic_first_pass") or 0
                ),
                "avg_steps": float(telemetry.get("avg_steps") or 0.0),
                "last_used_at": float(telemetry.get("last_used_at") or 0.0),
            },
            "path": str(directory),
            "updated_at": float(manifest.get("updated_at") or 0.0),
            "security_scan": manifest.get("security_scan") or {},
            "integrity_ok": integrity_ok,
        }

    # ---------------------------------------------------------- manage
    async def set_status(self, skill_id: str, status: str) -> Dict[str, Any]:
        allowed = ("active", "disabled", "quarantined", "staged")
        clean = str(status or "").strip().lower()
        if clean not in allowed:
            raise ExternalSkillError(f"不支持的技能状态: {status}")
        directory = self._find_dir(skill_id)
        manifest = self._load_manifest(directory)
        if clean == "active" and not self.verify_integrity(directory, manifest):
            await self._mark_quarantined(directory, manifest)
            raise ExternalSkillError("技能文件 SHA-256 校验失败，已隔离")
        manifest["status"] = clean
        manifest["updated_at"] = _now()
        self._write_json(self._manifest_path(directory), manifest)
        await self._sync_memory(manifest)
        overlay = self._read_json(
            self._overlay_path(directory), self._default_overlay()
        )
        return self._summary(directory, manifest, overlay)

    async def uninstall(self, skill_id: str) -> bool:
        directory = self._find_dir(skill_id)
        manifest = self._load_manifest(directory)
        shutil.rmtree(directory)
        if self.backend is not None:
            try:
                await self.backend.delete_skill(str(manifest.get("skill_id")))
            except Exception:
                pass
        return True

    async def revalidate(self, skill_id: str) -> Dict[str, Any]:
        directory = self._find_dir(skill_id)
        manifest = self._load_manifest(directory)
        if self.verify_integrity(directory, manifest):
            if manifest.get("status") == "quarantined":
                manifest["status"] = "active"
            manifest["updated_at"] = _now()
            self._write_json(self._manifest_path(directory), manifest)
            await self._sync_memory(manifest)
        else:
            await self._mark_quarantined(directory, manifest)
        overlay = self._read_json(
            self._overlay_path(directory), self._default_overlay()
        )
        return self._summary(directory, manifest, overlay)

    async def reset_overlay(self, skill_id: str) -> Dict[str, Any]:
        directory = self._find_dir(skill_id)
        manifest = self._load_manifest(directory)
        overlay = self._read_json(
            self._overlay_path(directory), self._default_overlay()
        )
        reset = self._default_overlay()
        reset["telemetry"] = overlay.get("telemetry") or reset["telemetry"]
        self._write_json(self._overlay_path(directory), reset)
        return self._summary(directory, manifest, reset)

    async def record_outcome(
        self,
        skill_id: str,
        *,
        success: bool,
        rework_count: int = 0,
        step_count: int = 0,
    ) -> Optional[Dict[str, Any]]:
        try:
            directory = self._find_dir(skill_id)
            manifest = self._load_manifest(directory)
        except ExternalSkillError:
            return None
        overlay = self._read_json(
            self._overlay_path(directory), self._default_overlay()
        )
        telemetry = dict(overlay.get("telemetry") or {})
        uses = int(telemetry.get("uses") or 0) + 1
        telemetry["uses"] = uses
        telemetry["last_used_at"] = _now()
        if success:
            telemetry["critic_first_pass"] = int(
                telemetry.get("critic_first_pass") or 0
            ) + (1 if rework_count <= 0 else 0)
        else:
            telemetry["failures"] = int(telemetry.get("failures") or 0) + 1
        telemetry["reworks"] = int(telemetry.get("reworks") or 0) + max(
            0, int(rework_count)
        )
        prior_avg = float(telemetry.get("avg_steps") or 0.0)
        telemetry["avg_steps"] = round(
            prior_avg + (float(max(0, step_count)) - prior_avg) / uses, 2
        )
        overlay["telemetry"] = telemetry
        if (
            manifest.get("status") == "staged"
            and uses >= self.config.auto_promote_after_uses
            and success
        ):
            manifest["status"] = "active"
        failures_plus_reworks = int(telemetry.get("failures") or 0) + int(
            telemetry.get("reworks") or 0
        )
        if uses >= 4 and (failures_plus_reworks / uses) >= 0.6:
            manifest["status"] = "disabled"
        manifest["updated_at"] = _now()
        self._write_json(self._manifest_path(directory), manifest)
        self._write_json(self._overlay_path(directory), overlay)
        await self._sync_memory(manifest)
        return self._summary(directory, manifest, overlay)

    # ---------------------------------------------------------- memory
    async def _sync_memory(self, manifest: Dict[str, Any]) -> None:
        if self.backend is None:
            return
        skill_id = str(manifest.get("skill_id") or "")
        if not skill_id:
            return
        # Keep external skills out of the learned-skill FTS/injection path.
        # They are surfaced only through the bounded L0 card + skill_load.
        memory_status = "cold"
        name = str(manifest.get("name") or skill_id)
        description = str(manifest.get("description") or "")
        pack_tags = [str(item) for item in (manifest.get("pack_tags") or [])]
        existing = None
        try:
            existing = await self.backend.get_skill(skill_id)
        except Exception:
            existing = None
        try:
            await self.backend.upsert_skill(
                MemorySkill(
                    skill_id=skill_id,
                    name=name,
                    trigger_intent=description[:200] or name,
                    tool_preference="hybrid",
                    prerequisites="",
                    steps_json=json.dumps(
                        ["按需调用 skill_load 读取 SKILL.md 与 overlay.json"],
                        ensure_ascii=False,
                    ),
                    success_count=existing.success_count if existing else 0,
                    failure_count=existing.failure_count if existing else 0,
                    status=memory_status,  # type: ignore[arg-type]
                    kind="procedure",
                    anti_patterns_json="[]",
                    pack_tags_json=json.dumps(pack_tags, ensure_ascii=False),
                )
            )
        except Exception:
            return
