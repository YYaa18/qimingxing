from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

import yaml

CONTRACTS_DIR = Path(__file__).resolve().parent / "contracts"
_NAME_RE = re.compile(r"^[a-z0-9_]+$")


class ContractError(RuntimeError):
    pass


@dataclass(frozen=True)
class Contract:
    name: str
    metadata: Dict[str, Any]
    body: str


@lru_cache(maxsize=64)
def load_contract(name: str) -> Contract:
    clean = str(name or "").strip()
    if not _NAME_RE.fullmatch(clean):
        raise ContractError(f"非法契约名: {clean}")
    path = CONTRACTS_DIR / f"{clean}.dev.md"
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ContractError(f"契约不存在: {clean}") from exc
    metadata: Dict[str, Any] = {}
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) != 3:
            raise ContractError(f"契约 frontmatter 不完整: {clean}")
        try:
            parsed = yaml.safe_load(parts[1]) or {}
        except yaml.YAMLError as exc:
            raise ContractError(f"契约 frontmatter 无法解析: {clean}") from exc
        if not isinstance(parsed, dict):
            raise ContractError(f"契约 frontmatter 必须是对象: {clean}")
        metadata = parsed
        body = parts[2].strip()
    if not body:
        raise ContractError(f"契约正文为空: {clean}")
    return Contract(name=clean, metadata=metadata, body=body)


def load_prompt(name: str) -> str:
    contract = load_contract(name)
    if not contract.metadata.get("prompt"):
        raise ContractError(f"{name} 不是 Prompt 契约")
    return contract.body
