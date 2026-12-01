from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.config_models import WorkerProfilesConfig
from brain.skills.profile_merge import (
    ProfileProjection,
    ProfileValidationError,
    project_profile,
    validate_components,
)
from brain.worker import WorkerMandate

_PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_MAX_PROFILE_BYTES = 256 * 1024
_PROFILE_FILENAME = "profile.json"

BUILTIN_PROFILES: Dict[str, Dict[str, Any]] = {
    "doc_office_strict": {
        "profile_id": "doc_office_strict",
        "name": "办公文档严格交付",
        "description": "只使用 doc_office，禁止 shell 兜底，所有产物必须落在授权目录。",
        "version": 1,
        "components": {
            "packs_and_tools": {
                "allowed_packs": ["doc_office"],
                "disable_tools": ["shell_exec"],
            },
            "instructions": {
                "append_worker_prompt": (
                    "只修改授权输出目录中的文件；不得覆盖源文件。"
                    "所有交付文件必须真实落盘并在最终回复中给出绝对路径。"
                )
            },
            "verifier": {
                "acceptance_criteria": [
                    "所有产物均位于授权目录且可正常打开",
                    "不得覆盖或改写源文件",
                ]
            },
        },
    },
    "browser_readonly": {
        "profile_id": "browser_readonly",
        "name": "浏览器只读采集",
        "description": "隔离浏览器只读采集，不提交表单、不登录、不执行写操作。",
        "version": 1,
        "components": {
            "packs_and_tools": {
                "allowed_packs": ["browser_auto", "doc_office"],
                "disable_tools": ["browser_act", "shell_exec"],
            },
            "mandate": {
                "browser_mode": "isolated",
                "allow_private_browser": False,
                "max_page_actions": 20,
            },
            "instructions": {
                "append_worker_prompt": (
                    "只读取页面公开内容，不提交表单、不点击写操作、"
                    "不执行登录或授权；需要交互时改为记录阻塞点。"
                )
            },
            "verifier": {
                "acceptance_criteria": [
                    "交付文件记录实际访问 URL",
                    "没有执行提交、删除或授权操作",
                ]
            },
        },
    },
}


@dataclass
class WorkerProfile:
    profile_id: str
    name: str
    description: str
    version: int
    components: Dict[str, Any]
    source: str = "local"
    path: str = ""
    seed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "components": self.components,
        }


class WorkerProfileStore:
    def __init__(
        self,
        config: WorkerProfilesConfig,
        *,
        root_dir: Optional[Path | str] = None,
    ) -> None:
        self.config = config
        self.root = Path(
            root_dir if root_dir is not None else config.root_dir
        ).expanduser().resolve()

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._seed_builtins()

    def _hash_payload(self, payload: Dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def _seed_file(self) -> Path:
        return self.root / ".profile-seed.json"

    def _read_seed(self) -> Dict[str, Any]:
        try:
            value = json.loads(self._seed_file().read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _write_seed(self, value: Dict[str, Any]) -> None:
        temp = self._seed_file().with_suffix(
            self._seed_file().suffix + f".tmp-{uuid.uuid4().hex[:8]}"
        )
        temp.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temp, 0o600)
        temp.replace(self._seed_file())

    def _write_profile(self, path: Path, doc: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex[:8]}")
        temp.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temp, 0o600)
        temp.replace(path)

    def _seed_builtins(self) -> None:
        seed = self._read_seed()
        changed = False
        for profile_id, doc in BUILTIN_PROFILES.items():
            directory = self.root / profile_id
            if directory.is_symlink():
                continue
            target = directory / _PROFILE_FILENAME
            if target.is_symlink():
                continue
            digest = self._hash_payload(doc)
            previous = (
                seed.get(profile_id, {}).get("sha256")
                if isinstance(seed.get(profile_id), dict)
                else ""
            )
            if not target.exists():
                self._write_profile(target, doc)
                seed[profile_id] = {"profile_id": profile_id, "sha256": digest}
                changed = True
                continue
            try:
                current_digest = self._hash_payload(
                    json.loads(target.read_text(encoding="utf-8-sig"))
                )
            except (OSError, json.JSONDecodeError):
                current_digest = ""
            if previous and current_digest == previous:
                self._write_profile(target, doc)
                seed[profile_id] = {"profile_id": profile_id, "sha256": digest}
                changed = True
            # User-modified copies are never overwritten.
        if changed:
            self._write_seed(seed)

    def _path(self, profile_id: str) -> Path:
        clean = str(profile_id or "").strip()
        if not _PROFILE_ID_RE.fullmatch(clean):
            raise ProfileValidationError("非法 WorkerProfile id")
        directory = self.root / clean
        raw = directory / _PROFILE_FILENAME
        if directory.is_symlink() or raw.is_symlink():
            raise ProfileValidationError("WorkerProfile 不允许符号链接")
        target = raw.resolve()
        if target != self.root and self.root not in target.parents:
            raise ProfileValidationError("WorkerProfile 路径越界")
        return target

    def load(self, profile_id: str) -> WorkerProfile:
        self.ensure()
        target = self._path(profile_id)
        if target.is_symlink() or not target.is_file():
            raise ProfileValidationError(f"WorkerProfile 不存在: {profile_id}")
        if target.stat().st_size > _MAX_PROFILE_BYTES:
            raise ProfileValidationError("WorkerProfile 文件过大")
        try:
            doc = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProfileValidationError(f"WorkerProfile 无法解析: {exc}") from exc
        if not isinstance(doc, dict):
            raise ProfileValidationError("WorkerProfile 必须是 JSON 对象")
        pid = str(doc.get("profile_id") or profile_id).strip()
        if pid != profile_id:
            raise ProfileValidationError("WorkerProfile id 与文件名不一致")
        components = validate_components(doc.get("components") or {})
        try:
            version = max(1, int(doc.get("version") or 1))
        except (TypeError, ValueError) as exc:
            raise ProfileValidationError("WorkerProfile version 必须是整数") from exc
        return WorkerProfile(
            profile_id=profile_id,
            name=str(doc.get("name") or profile_id)[:120],
            description=str(doc.get("description") or "")[:300],
            version=version,
            components=components,
            source="seed" if profile_id in BUILTIN_PROFILES else "local",
            path=str(target),
            seed=profile_id in BUILTIN_PROFILES,
        )

    def list_profiles(self) -> List[WorkerProfile]:
        profiles, _errors = self.list_profiles_with_errors()
        return profiles

    def list_profiles_with_errors(
        self,
    ) -> tuple[List[WorkerProfile], List[Dict[str, str]]]:
        """List valid profiles and surface broken ones without leaking paths."""
        self.ensure()
        profiles: List[WorkerProfile] = []
        errors: List[Dict[str, str]] = []
        for path in sorted(self.root.glob(f"*/{_PROFILE_FILENAME}")):
            profile_id = path.parent.name
            try:
                profiles.append(self.load(profile_id))
            except ProfileValidationError as exc:
                errors.append(
                    {"profile_id": profile_id, "error": str(exc)[:300]}
                )
                continue
            except OSError:
                errors.append(
                    {"profile_id": profile_id, "error": "无法读取配置文件"}
                )
                continue
            if len(profiles) >= self.config.max_profiles:
                break
        return profiles, errors

    def delete_profile(self, profile_id: str) -> bool:
        """Delete a local profile. Built-in seeded profiles stay recoverable."""
        self.ensure()
        clean_id = str(profile_id or "").strip()
        target = self._path(clean_id)
        if not target.is_file():
            raise ProfileValidationError(f"WorkerProfile 不存在: {clean_id}")
        if clean_id in BUILTIN_PROFILES:
            raise ProfileValidationError("内置 WorkerProfile 不能删除")
        shutil.rmtree(target.parent)
        return True

    def save_profile(
        self,
        profile_id: str,
        components: Dict[str, Any],
        *,
        name: str = "",
        description: str = "",
        version: int = 1,
    ) -> WorkerProfile:
        self.ensure()
        clean_id = str(profile_id or "").strip()
        target = self._path(clean_id)
        clean = validate_components(components)
        # Running the full projection catches unknown tools and invalid
        # narrowing regexes before anything reaches disk.
        project_profile(
            clean_id, clean, WorkerMandate(), enforce_escalation=False
        )
        if not target.exists() and len(self.list_profiles()) >= self.config.max_profiles:
            raise ProfileValidationError("WorkerProfile 数量已达上限")
        doc = {
            "profile_id": clean_id,
            "name": str(name or clean_id)[:120],
            "description": str(description or "")[:300],
            "version": max(1, int(version)),
            "components": clean,
        }
        self._write_profile(target, doc)
        return self.load(clean_id)

    def export_profile(
        self,
        profile_id: str,
        *,
        deny_terms: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        from brain.skills.redaction_gate import ensure_shareable_payload

        profile = self.load(profile_id)
        payload = profile.to_dict()
        ensure_shareable_payload(payload, deny_terms=deny_terms)
        return payload

    def import_profile(
        self,
        payload: Dict[str, Any],
        *,
        deny_terms: Optional[List[str]] = None,
    ) -> WorkerProfile:
        from brain.skills.redaction_gate import ensure_shareable_payload

        if not self.config.allow_shared_import:
            raise ProfileValidationError("共享 WorkerProfile 导入未启用")
        if not isinstance(payload, dict):
            raise ProfileValidationError("WorkerProfile 载荷必须是对象")
        ensure_shareable_payload(payload, deny_terms=deny_terms)
        profile_id = str(payload.get("profile_id") or "").strip()
        return self.save_profile(
            profile_id,
            payload.get("components") or {},
            name=str(payload.get("name") or ""),
            description=str(payload.get("description") or ""),
            version=int(payload.get("version") or 1),
        )

    def resolve(
        self,
        mandate: WorkerMandate,
    ) -> Optional[ProfileProjection]:
        if not self.config.enabled:
            return None
        explicit = str(mandate.profile_id or "").strip()
        profile_id = explicit or str(self.config.default_profile_id or "").strip()
        if not profile_id:
            return None
        profile = self.load(profile_id)
        projection = project_profile(profile_id, profile.components, mandate)
        projection.mandate.profile_id = profile_id
        return projection
