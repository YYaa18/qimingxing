from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from brain.sheet.store import SheetStore, SheetStoreError

_SCRIPT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MAX_SCRIPT_BYTES = 100 * 1024


class SheetScriptError(SheetStoreError):
    """Raised for invalid or missing table scripts/recipes."""


@dataclass
class SheetScript:
    script_id: str
    name: str
    code: str
    expected_columns: List[str] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)
    kind: str = "script"
    path: str = ""
    updated_at: float = 0.0
    description: str = ""
    recipe_slug: str = ""
    content_hash: str = ""
    approved_hash: str = ""
    approved_at: float = 0.0
    last_run_at: float = 0.0
    last_status: str = ""
    last_duration_ms: int = 0
    last_summary: str = ""
    run_count: int = 0
    runs: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def needs_approval(self) -> bool:
        return not self.approved_hash or self.approved_hash != self.content_hash


def _content_hash(code: str) -> str:
    return hashlib.sha256(str(code or "").encode("utf-8")).hexdigest()


def _meta_run_fields(meta: Dict[str, Any], code: str) -> Dict[str, Any]:
    runs = meta.get("runs")
    return {
        "content_hash": _content_hash(code),
        "approved_hash": str(meta.get("approved_hash") or "").strip(),
        "approved_at": float(meta.get("approved_at") or 0),
        "last_run_at": float(meta.get("last_run_at") or 0),
        "last_status": str(meta.get("last_status") or "").strip(),
        "last_duration_ms": int(meta.get("last_duration_ms") or 0),
        "last_summary": str(meta.get("last_summary") or "").strip(),
        "run_count": int(meta.get("run_count") or 0),
        "runs": [item for item in runs if isinstance(item, dict)][-10:]
        if isinstance(runs, list)
        else [],
    }


class SheetScriptStore:
    """Persisted table scripts and cross-table recipes under `sheets/`."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root = Path(root_dir).expanduser().resolve()

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "_recipes").mkdir(parents=True, exist_ok=True)

    def _script_dir(self, sheet_path: str) -> Path:
        slug = SheetStore.slug_from_path(sheet_path)
        if not slug or slug in {".", ".."} or "/" in slug or "\\" in slug:
            raise SheetScriptError("非法表格路径")
        directory = (self.root / f"{slug}.scripts").resolve()
        if directory != self.root and self.root not in directory.parents:
            raise SheetScriptError("脚本目录越界")
        return directory

    def _script_file(self, sheet_path: str, script_id: str) -> Path:
        key = str(script_id or "").strip()
        if not _SCRIPT_ID_RE.match(key):
            raise SheetScriptError("script_id 只能包含字母、数字、下划线和连字符")
        directory = self._script_dir(sheet_path)
        target = (directory / f"{key}.py").resolve()
        if directory not in target.parents:
            raise SheetScriptError("脚本路径越界")
        return target

    def _meta_file(self, sheet_path: str, script_id: str) -> Path:
        return self._script_file(sheet_path, script_id).with_suffix(".meta.json")

    def _recipe_dir(self, recipe_slug: str) -> Path:
        key = str(recipe_slug or "").strip()
        if not _SCRIPT_ID_RE.match(key):
            raise SheetScriptError("recipe_slug 只能包含字母、数字、下划线和连字符")
        directory = (self.root / "_recipes" / key).resolve()
        root = (self.root / "_recipes").resolve()
        if directory != root and root not in directory.parents:
            raise SheetScriptError("配方路径越界")
        return directory

    def _read_json(self, path: Path) -> Dict[str, Any]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def list_scripts(self, sheet_path: str) -> List[SheetScript]:
        directory = self._script_dir(sheet_path)
        if not directory.is_dir():
            return []
        scripts: List[SheetScript] = []
        for path in sorted(directory.glob("*.py")):
            if path.is_symlink() or not path.is_file():
                continue
            script_id = path.stem
            meta = self._read_json(path.with_suffix(".meta.json"))
            code = path.read_text(encoding="utf-8-sig")
            scripts.append(
                SheetScript(
                    script_id=script_id,
                    name=str(meta.get("name") or script_id),
                    code=code,
                    expected_columns=[
                        str(item) for item in (meta.get("expected_columns") or [])
                    ],
                    parameters=meta.get("parameters")
                    if isinstance(meta.get("parameters"), dict)
                    else {},
                    kind="script",
                    path=path.relative_to(self.root).as_posix(),
                    updated_at=float(meta.get("updated_at") or path.stat().st_mtime),
                    description=str(meta.get("description") or ""),
                    **_meta_run_fields(meta, code),
                )
            )
        scripts.sort(key=lambda item: item.name.casefold())
        return scripts

    def read_script(self, sheet_path: str, script_id: str) -> SheetScript:
        path = self._script_file(sheet_path, script_id)
        if not path.is_file():
            raise SheetScriptError(f"脚本不存在: {script_id}")
        meta = self._read_json(path.with_suffix(".meta.json"))
        code = path.read_text(encoding="utf-8-sig")
        return SheetScript(
            script_id=path.stem,
            name=str(meta.get("name") or path.stem),
            code=code,
            expected_columns=[str(item) for item in (meta.get("expected_columns") or [])],
            parameters=meta.get("parameters")
            if isinstance(meta.get("parameters"), dict)
            else {},
            kind="script",
            path=path.relative_to(self.root).as_posix(),
            updated_at=float(meta.get("updated_at") or path.stat().st_mtime),
            description=str(meta.get("description") or ""),
            **_meta_run_fields(meta, code),
        )

    def save_script(
        self,
        sheet_path: str,
        script_id: str,
        *,
        name: str,
        code: str,
        expected_columns: Optional[Sequence[str]] = None,
        parameters: Optional[Dict[str, Any]] = None,
        description: str = "",
    ) -> SheetScript:
        self.ensure()
        path = self._script_file(sheet_path, script_id)
        payload = str(code or "")
        if not payload.strip():
            raise SheetScriptError("脚本代码不能为空")
        if len(payload.encode("utf-8")) > _MAX_SCRIPT_BYTES:
            raise SheetScriptError(f"脚本超过 {_MAX_SCRIPT_BYTES} 字节上限")
        meta_path = path.with_suffix(".meta.json")
        previous = self._read_json(meta_path)
        now = time.time()
        content_hash = _content_hash(payload)
        meta = {
            "script_id": path.stem,
            "name": str(name or path.stem).strip() or path.stem,
            "description": str(description or "").strip(),
            "expected_columns": [
                str(item) for item in (expected_columns or []) if str(item).strip()
            ],
            "parameters": parameters if isinstance(parameters, dict) else {},
            "created_at": float(previous.get("created_at") or now),
            "updated_at": now,
            "content_hash": content_hash,
            "approved_hash": content_hash,
            "approved_at": now,
            "last_run_at": previous.get("last_run_at", 0),
            "last_status": previous.get("last_status", ""),
            "last_duration_ms": previous.get("last_duration_ms", 0),
            "last_summary": previous.get("last_summary", ""),
            "run_count": previous.get("run_count", 0),
            "runs": previous.get("runs", [])[-10:]
            if isinstance(previous.get("runs"), list)
            else [],
        }
        self._atomic_write(path, payload)
        self._atomic_write(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        )
        return SheetScript(
            script_id=path.stem,
            name=meta["name"],
            code=payload,
            expected_columns=list(meta["expected_columns"]),
            parameters=dict(meta["parameters"]),
            kind="script",
            path=path.relative_to(self.root).as_posix(),
            updated_at=now,
            description=meta["description"],
            **_meta_run_fields(meta, payload),
        )

    def save_recipe(
        self,
        recipe_slug: str,
        *,
        name: str,
        code: str,
        expected_columns: Optional[Sequence[str]] = None,
        parameters: Optional[Dict[str, Any]] = None,
        description: str = "",
    ) -> SheetScript:
        self.ensure()
        directory = self._recipe_dir(recipe_slug)
        payload = str(code or "")
        if not payload.strip():
            raise SheetScriptError("配方代码不能为空")
        if len(payload.encode("utf-8")) > _MAX_SCRIPT_BYTES:
            raise SheetScriptError(f"配方超过 {_MAX_SCRIPT_BYTES} 字节上限")
        meta_path = directory / "recipe.json"
        previous = self._read_json(meta_path)
        now = time.time()
        content_hash = _content_hash(payload)
        meta = {
            "name": str(name or recipe_slug).strip() or recipe_slug,
            "description": str(description or "").strip(),
            "expected_columns": [
                str(item) for item in (expected_columns or []) if str(item).strip()
            ],
            "parameters": parameters if isinstance(parameters, dict) else {},
            "created_at": float(previous.get("created_at") or now),
            "updated_at": now,
            "content_hash": content_hash,
            "approved_hash": content_hash,
            "approved_at": now,
            "last_run_at": previous.get("last_run_at", 0),
            "last_status": previous.get("last_status", ""),
            "last_duration_ms": previous.get("last_duration_ms", 0),
            "last_summary": previous.get("last_summary", ""),
            "run_count": previous.get("run_count", 0),
            "runs": previous.get("runs", [])[-10:]
            if isinstance(previous.get("runs"), list)
            else [],
        }
        self._atomic_write(directory / "script.py", payload)
        self._atomic_write(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        )
        return SheetScript(
            script_id=directory.name,
            name=meta["name"],
            code=payload,
            expected_columns=list(meta["expected_columns"]),
            parameters=dict(meta["parameters"]),
            kind="recipe",
            path=(directory / "script.py").relative_to(self.root).as_posix(),
            updated_at=now,
            description=meta["description"],
            recipe_slug=directory.name,
            **_meta_run_fields(meta, payload),
        )

    def promote_script(
        self,
        sheet_path: str,
        script_id: str,
        *,
        recipe_slug: str = "",
        expected_columns: Optional[Sequence[str]] = None,
    ) -> SheetScript:
        self.ensure()
        script = self.read_script(sheet_path, script_id)
        return self.save_recipe(
            recipe_slug or script.script_id,
            name=script.name,
            code=script.code,
            expected_columns=(
                list(expected_columns)
                if expected_columns is not None
                else script.expected_columns
            ),
            parameters=script.parameters,
            description=script.description,
        )

    def list_recipes(self) -> List[SheetScript]:
        root = (self.root / "_recipes").resolve()
        if not root.is_dir():
            return []
        recipes: List[SheetScript] = []
        for directory in sorted(root.iterdir()):
            if directory.is_symlink() or not directory.is_dir():
                continue
            recipe = self._read_recipe_dir(directory)
            if recipe is not None:
                recipes.append(recipe)
        recipes.sort(key=lambda item: item.name.casefold())
        return recipes

    def read_recipe(self, recipe_slug: str) -> SheetScript:
        directory = self._recipe_dir(recipe_slug)
        recipe = self._read_recipe_dir(directory)
        if recipe is None:
            raise SheetScriptError(f"配方不存在: {recipe_slug}")
        return recipe

    def match_recipes(self, column_names: Sequence[str]) -> List[SheetScript]:
        normalized = {str(name).strip().casefold() for name in column_names}
        matched: List[SheetScript] = []
        for recipe in self.list_recipes():
            if recipe.expected_columns and all(
                name.casefold() in normalized for name in recipe.expected_columns
            ):
                matched.append(recipe)
        matched.sort(key=lambda item: (-len(item.expected_columns), item.name.casefold()))
        return matched

    def approve_script(self, sheet_path: str, script_id: str) -> SheetScript:
        path = self._script_file(sheet_path, script_id)
        if not path.is_file() or path.is_symlink():
            raise SheetScriptError(f"脚本不存在: {script_id}")
        code = path.read_text(encoding="utf-8-sig")
        meta_path = path.with_suffix(".meta.json")
        meta = self._read_json(meta_path)
        meta.update(
            {
                "script_id": path.stem,
                "name": str(meta.get("name") or path.stem),
                "approved_hash": _content_hash(code),
                "approved_at": time.time(),
            }
        )
        self._atomic_write(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        )
        return self.read_script(sheet_path, script_id)

    def approve_recipe(self, recipe_slug: str) -> SheetScript:
        directory = self._recipe_dir(recipe_slug)
        script_path = directory / "script.py"
        meta_path = directory / "recipe.json"
        if not script_path.is_file() or script_path.is_symlink():
            raise SheetScriptError(f"配方不存在: {recipe_slug}")
        code = script_path.read_text(encoding="utf-8-sig")
        meta = self._read_json(meta_path)
        meta.update(
            {
                "name": str(meta.get("name") or recipe_slug),
                "approved_hash": _content_hash(code),
                "approved_at": time.time(),
            }
        )
        self._atomic_write(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        )
        return self.read_recipe(recipe_slug)

    def delete_script(self, sheet_path: str, script_id: str) -> None:
        path = self._script_file(sheet_path, script_id)
        if not path.is_file() or path.is_symlink():
            raise SheetScriptError(f"脚本不存在: {script_id}")
        path.unlink(missing_ok=True)
        path.with_suffix(".meta.json").unlink(missing_ok=True)

    def delete_recipe(self, recipe_slug: str) -> None:
        directory = self._recipe_dir(recipe_slug)
        script_path = directory / "script.py"
        meta_path = directory / "recipe.json"
        if not script_path.is_file() or script_path.is_symlink():
            raise SheetScriptError(f"配方不存在: {recipe_slug}")
        script_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError:
            pass

    def record_run(
        self,
        *,
        sheet_path: str,
        script_id: str,
        kind: str,
        status: str,
        duration_ms: int,
        summary: str = "",
        proposal_id: str = "",
        error: str = "",
    ) -> None:
        if kind == "recipe":
            directory = self._recipe_dir(script_id)
            meta_path = directory / "recipe.json"
            script_path = directory / "script.py"
        else:
            script_path = self._script_file(sheet_path, script_id)
            meta_path = script_path.with_suffix(".meta.json")
        meta = self._read_json(meta_path)
        now = time.time()
        runs = [item for item in (meta.get("runs") or []) if isinstance(item, dict)]
        runs.append(
            {
                "at": now,
                "status": str(status or ""),
                "duration_ms": max(0, int(duration_ms or 0)),
                "summary": str(summary or "")[:500],
                "proposal_id": str(proposal_id or ""),
                "error": str(error or "")[:500],
            }
        )
        meta.update(
            {
                "name": str(meta.get("name") or script_id),
                "last_run_at": now,
                "last_status": str(status or ""),
                "last_duration_ms": max(0, int(duration_ms or 0)),
                "last_summary": str(summary or "")[:500],
                "run_count": int(meta.get("run_count") or 0) + 1,
                "runs": runs[-10:],
            }
        )
        self._atomic_write(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
        )

    def _read_recipe_dir(self, directory: Path) -> Optional[SheetScript]:
        meta_path = directory / "recipe.json"
        script_path = directory / "script.py"
        if meta_path.is_symlink() or script_path.is_symlink():
            return None
        if not meta_path.is_file() or not script_path.is_file():
            return None
        meta = self._read_json(meta_path)
        code = script_path.read_text(encoding="utf-8-sig")
        return SheetScript(
            script_id=directory.name,
            name=str(meta.get("name") or directory.name),
            code=code,
            expected_columns=[
                str(item) for item in (meta.get("expected_columns") or [])
            ],
            parameters=meta.get("parameters")
            if isinstance(meta.get("parameters"), dict)
            else {},
            kind="recipe",
            path=script_path.relative_to(self.root).as_posix(),
            updated_at=float(meta.get("updated_at") or script_path.stat().st_mtime),
            description=str(meta.get("description") or ""),
            recipe_slug=directory.name,
            **_meta_run_fields(meta, code),
        )

    def _atomic_write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
