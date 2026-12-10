from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
from pydantic import ValidationError

from brain.git_engine import GitEngine
from brain.workers.spec import BUILTIN_WORKERS, SLUG_RE, WorkerSpec

logger = logging.getLogger("qimingxing.workers.store")

_WORKER_FILENAME = "worker.yaml"
_MAX_YAML_BYTES = 256 * 1024
_MENTION_TOKEN_CHARS = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
)
_REPO_LOCKS: Dict[str, asyncio.Lock] = {}


def _repo_lock(repo_root: Path) -> asyncio.Lock:
    key = str(repo_root)
    return _REPO_LOCKS.setdefault(key, asyncio.Lock())


class WorkerSpecError(ValueError):
    """Raised when a WorkerSpec fails validation, lookup, or storage rules."""


class WorkerSpecStore:
    """Git-backed YAML store for custom and overridden WorkerSpecs.

    Files are persisted under `<workers_root>/<slug>/worker.yaml`. Built-in
    workers are always available from code defaults and can be customized
    (e.g., toggled or edited) via an overlay YAML file, while refusing deletion.
    """

    def __init__(
        self,
        workers_root: Path | str,
        *,
        git_engine: Optional[GitEngine] = None,
        repo_root: Optional[Path | str] = None,
    ) -> None:
        self.root = Path(workers_root).expanduser().resolve()
        self.git_engine = git_engine
        self.repo_root = (
            Path(repo_root).expanduser().resolve() if repo_root is not None else None
        )
        self._ephemeral: Dict[str, WorkerSpec] = {}

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def _validate_slug(self, slug: str) -> str:
        clean = str(slug or "").strip().lower()
        if not SLUG_RE.fullmatch(clean):
            raise WorkerSpecError(f"非法 Worker slug: {slug}")
        return clean

    def _worker_path(self, slug: str) -> Path:
        clean = self._validate_slug(slug)
        directory = self.root / clean
        raw = directory / _WORKER_FILENAME
        if directory.is_symlink() or raw.is_symlink():
            raise WorkerSpecError("Worker 配置不允许符号链接")
        resolved = raw.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise WorkerSpecError("Worker 配置路径越界")
        return resolved

    def _load_yaml(self, path: Path, expected_slug: str) -> WorkerSpec:
        if path.is_symlink() or not path.is_file():
            raise WorkerSpecError(f"Worker 不存在: {expected_slug}")
        if path.stat().st_size > _MAX_YAML_BYTES:
            raise WorkerSpecError("Worker YAML 文件过大")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except (OSError, yaml.YAMLError) as exc:
            raise WorkerSpecError(f"Worker YAML 解析失败: {exc}") from exc
        if not isinstance(raw, dict):
            raise WorkerSpecError("Worker YAML 顶层必须是映射对象")
        try:
            spec = WorkerSpec.model_validate(raw)
        except ValidationError as exc:
            raise WorkerSpecError(f"Worker 配置校验失败: {exc}") from exc
        if spec.slug != expected_slug:
            raise WorkerSpecError("Worker slug 与目录名不一致")
        if expected_slug in BUILTIN_WORKERS:
            spec.identity.builtin = True
        return spec

    def _atomic_write_yaml(self, path: Path, spec: WorkerSpec) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex[:8]}")
        rendered = yaml.safe_dump(
            spec.to_yaml_dict(),
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
        temp.write_text(rendered, encoding="utf-8")
        os.chmod(temp, 0o600)
        temp.replace(path)

    async def _maybe_git_commit(self, message: str, path: Path) -> str:
        if self.git_engine is None or self.repo_root is None:
            return ""
        try:
            if not (self.repo_root / ".git").exists():
                return ""
            relative = path.relative_to(self.repo_root)
            return await self.git_engine.checkpoint_commit(
                self.repo_root,
                message,
                paths=[relative.as_posix()],
            )
        except (OSError, ValueError):
            logger.debug("WorkerSpecStore path is outside git repo", exc_info=True)
            return ""
        except Exception:
            logger.debug("WorkerSpecStore git commit skipped", exc_info=True)
            return ""

    def register_ephemeral(self, spec: WorkerSpec) -> WorkerSpec:
        """Expose a plugin-owned Worker without persisting or overriding user files."""
        clean = self._validate_slug(spec.slug)
        if clean in BUILTIN_WORKERS or clean in self._ephemeral or self.exists(clean):
            raise WorkerSpecError(f"Worker 命名空间冲突: {clean}")
        if clean != spec.slug:
            raise WorkerSpecError("Worker slug 必须使用规范化形式")
        snapshot = spec.model_copy(deep=True)
        snapshot.identity.builtin = False
        self._ephemeral[clean] = snapshot
        return snapshot

    def unregister_ephemeral(
        self, slug: str, *, expected: Optional[WorkerSpec] = None
    ) -> WorkerSpec:
        """Remove only the currently registered ephemeral generation."""
        clean = self._validate_slug(slug)
        existing = self._ephemeral.get(clean)
        if existing is None:
            raise WorkerSpecError(f"临时 Worker 不存在: {clean}")
        if expected is not None and existing is not expected:
            raise WorkerSpecError(f"临时 Worker 已被其他代际替换: {clean}")
        del self._ephemeral[clean]
        return existing

    def get(self, slug: str) -> WorkerSpec:
        self.ensure()
        clean = self._validate_slug(slug)
        ephemeral = self._ephemeral.get(clean)
        if ephemeral is not None:
            return ephemeral.model_copy(deep=True)
        path = self._worker_path(clean)
        if path.is_file():
            return self._load_yaml(path, clean)
        if clean in BUILTIN_WORKERS:
            return BUILTIN_WORKERS[clean].model_copy(deep=True)
        raise WorkerSpecError(f"Worker 不存在: {clean}")

    def exists(self, slug: str) -> bool:
        try:
            self.get(slug)
            return True
        except WorkerSpecError:
            return False

    def list_workers(self) -> Tuple[List[WorkerSpec], List[Dict[str, str]]]:
        """Return (valid_workers, invalid_diagnostics) with builtins first."""
        self.ensure()
        by_slug: Dict[str, WorkerSpec] = {
            slug: spec.model_copy(deep=True)
            for slug, spec in BUILTIN_WORKERS.items()
        }
        by_slug.update(
            (slug, spec.model_copy(deep=True))
            for slug, spec in self._ephemeral.items()
        )
        invalid: List[Dict[str, str]] = []
        for path in sorted(self.root.glob(f"*/{_WORKER_FILENAME}")):
            slug = path.parent.name
            try:
                by_slug[slug] = self._load_yaml(path, slug)
            except WorkerSpecError as exc:
                invalid.append({"slug": slug, "error": str(exc)[:300]})
            except OSError:
                invalid.append({"slug": slug, "error": "无法读取 Worker 配置"})
        ordered = sorted(
            by_slug.values(),
            key=lambda item: (0 if item.identity.builtin else 1, item.slug),
        )
        return ordered, invalid

    async def save(
        self,
        spec: WorkerSpec,
        *,
        create_only: bool = False,
    ) -> Tuple[WorkerSpec, str]:
        self.ensure()
        clean = self._validate_slug(spec.slug)
        spec.validate_references()
        if create_only and self.exists(clean):
            raise WorkerSpecError(f"Worker 已存在: {clean}")
        if clean in BUILTIN_WORKERS:
            spec.identity.builtin = True
        else:
            spec.identity.builtin = False
        path = self._worker_path(clean)
        self._atomic_write_yaml(path, spec)
        commit_sha = await self._maybe_git_commit(
            f"worker(save): {clean} ({spec.identity.name})", path
        )
        return self.get(clean), commit_sha

    @property
    def has_git_repo(self) -> bool:
        return (
            self.git_engine is not None
            and self.repo_root is not None
            and (self.repo_root / ".git").exists()
        )

    async def save_committed(
        self,
        spec: WorkerSpec,
        *,
        expected_base_commit: str = "",
        expected_before_yaml: str = "",
    ) -> Tuple[WorkerSpec, str]:
        """Atomically save a proposal patch with Git commit when available, or YAML snapshot guard otherwise."""
        self.ensure()
        clean = self._validate_slug(spec.slug)
        spec.validate_references()
        spec.identity.builtin = clean in BUILTIN_WORKERS
        path = self._worker_path(clean)
        if not self.has_git_repo:
            async with _repo_lock(self.root):
                if expected_before_yaml:
                    try:
                        current_spec = self.get(clean)
                        current_yaml = yaml.safe_dump(
                            current_spec.to_yaml_dict(),
                            allow_unicode=True,
                            sort_keys=False,
                        )
                    except WorkerSpecError:
                        current_yaml = ""
                    if current_yaml.strip() and current_yaml.strip() != expected_before_yaml.strip():
                        raise WorkerSpecError("Worker 配置已被其他修改，请刷新后重试")
                self._atomic_write_yaml(path, spec)
                return self.get(clean), ""

        assert self.git_engine is not None and self.repo_root is not None
        async with _repo_lock(self.repo_root):
            head = await self.git_engine.current_head(self.repo_root)
            if expected_base_commit and head != expected_base_commit:
                raise WorkerSpecError("Worker 配置已被其他修改，请刷新后重试")
            original = path.read_bytes() if path.is_file() else None
            self._atomic_write_yaml(path, spec)
            try:
                sha = await self.git_engine.checkpoint_commit(
                    self.repo_root,
                    f"worker(proposal): {clean}",
                    paths=[path.relative_to(self.repo_root).as_posix()],
                )
            except Exception:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(original)
                raise
            if not sha or sha == head:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(original)
                raise WorkerSpecError("Worker 提案没有产生 Git 提交")
            return self.get(clean), sha

    async def revert_committed(
        self,
        slug: str,
        applied_commit: str,
        *,
        restore_yaml: str = "",
    ) -> Tuple[WorkerSpec, str]:
        """Revert a proposal via Git commit when available, or restore the before_yaml snapshot."""
        clean = self._validate_slug(slug)
        if self.has_git_repo and applied_commit:
            assert self.git_engine is not None and self.repo_root is not None
            async with _repo_lock(self.repo_root):
                result = await self.git_engine.revert_ticket(self.repo_root, applied_commit)
                if not result.ok:
                    raise WorkerSpecError(result.message or "Worker 提案回滚冲突")
                return self.get(clean), result.merged_commit
        if restore_yaml:
            try:
                raw = yaml.safe_load(restore_yaml)
                restored = WorkerSpec.model_validate(raw)
            except (yaml.YAMLError, ValidationError, TypeError) as exc:
                raise WorkerSpecError(f"Worker 提案回滚快照无效: {exc}") from exc
            if restored.slug != clean:
                raise WorkerSpecError("Worker 提案回滚快照 slug 不匹配")
            restored.validate_references()
            restored.identity.builtin = clean in BUILTIN_WORKERS
            path = self._worker_path(clean)
            async with _repo_lock(self.root):
                self._atomic_write_yaml(path, restored)
                return self.get(clean), ""
        raise WorkerSpecError("Worker 提案回滚缺少 Git 提交或原始快照")

    async def toggle(
        self,
        slug: str,
        *,
        enabled: Optional[bool] = None,
    ) -> Tuple[WorkerSpec, str]:
        current = self.get(slug)
        current.identity.enabled = (
            (not current.identity.enabled) if enabled is None else bool(enabled)
        )
        return await self.save(current)

    async def delete(self, slug: str) -> str:
        self.ensure()
        clean = self._validate_slug(slug)
        if clean in BUILTIN_WORKERS:
            raise WorkerSpecError("内置 Worker 不能删除（可选择停用）")
        path = self._worker_path(clean)
        if not path.is_file():
            raise WorkerSpecError(f"Worker 不存在: {clean}")
        shutil.rmtree(path.parent)
        return await self._maybe_git_commit(f"worker(delete): {clean}", path.parent)

    def find_by_mention(self, text: str) -> Optional[WorkerSpec]:
        """Match whole mention tokens, preferring the longest alias.

        Slug aliases use ASCII token boundaries so ``@research`` does not match
        ``@researcher`` or an email address. Chinese aliases may be attached to
        ordinary prose (``请@调研员看一下``), while longer aliases still win.
        """
        raw = str(text or "")
        if "@" not in raw:
            return None
        matches: List[Tuple[int, int, int, WorkerSpec]] = []
        for order, spec in enumerate(self.list_workers()[0]):
            if not spec.identity.enabled:
                continue
            tokens = [f"@{spec.slug}"] + list(spec.identity.triggers.mentions)
            for token in tokens:
                mention = token.strip()
                if not mention.startswith("@"):
                    mention = f"@{mention}"
                pattern = re.compile(
                    re.escape(mention) + r"(?![A-Za-z0-9_])",
                    re.IGNORECASE,
                )
                for match in pattern.finditer(raw):
                    # A preceding word character only matters when the mention
                    # itself starts with a token character (e.g. email locals).
                    if (
                        len(mention) > 1
                        and mention[1] in _MENTION_TOKEN_CHARS
                        and match.start() > 0
                        and raw[match.start() - 1] in _MENTION_TOKEN_CHARS
                    ):
                        continue
                    matches.append((-len(mention), match.start(), order, spec))
        if not matches:
            return None
        matches.sort(key=lambda item: item[:3])
        return matches[0][3]
