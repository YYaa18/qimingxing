from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import httpx

from brain.config_models import ExternalSkillsConfig
from brain.skills.external_store import ExternalSkillStore

_ASCII_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _terms(text: str) -> set[str]:
    lower = (text or "").lower()
    terms = set(_ASCII_RE.findall(lower))
    for run in _CJK_RE.findall(lower):
        terms.update(run[i : i + 2] for i in range(max(1, len(run) - 1)))
    return terms


def _relevance(query: str, candidate: Dict[str, Any]) -> float:
    q = _terms(query)
    if not q:
        return 0.0
    haystack = " ".join(
        str(candidate.get(key) or "")
        for key in ("name", "description", "skill_id", "pack_tags")
    )
    return len(q & _terms(haystack)) / float(len(q))


def _normalize_candidate(
    raw: Dict[str, Any],
    *,
    source: str,
    default_tier: str = "A",
) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    url = str(
        raw.get("url") or raw.get("source_url") or raw.get("path") or ""
    ).strip()
    skill_id = str(raw.get("skill_id") or raw.get("slug") or "").strip()
    if not url or not skill_id:
        return None
    tier = str(raw.get("tier") or default_tier).strip().upper()
    if tier not in ("A", "B"):
        tier = "A"
    pack_tags = raw.get("pack_tags") or raw.get("tags") or []
    if not isinstance(pack_tags, list):
        pack_tags = []
    return {
        "skill_id": skill_id,
        "name": str(raw.get("name") or skill_id)[:120],
        "description": str(raw.get("description") or "")[:300],
        "tier": tier,
        "source_tier": str(raw.get("source_tier") or tier),
        "url": url,
        "source": source,
        "pack_tags": [str(item) for item in pack_tags if str(item).strip()],
    }


def _load_local_catalog(root: Path) -> List[Dict[str, Any]]:
    path = root / "catalog.json"
    if not path.is_file():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    skills = value.get("skills") if isinstance(value, dict) else value
    if not isinstance(skills, list):
        return []
    return [item for item in skills if isinstance(item, dict)]


async def discover_external_skills(
    query: str,
    *,
    config: ExternalSkillsConfig,
    store: Optional[ExternalSkillStore] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Search the local catalog and configured trusted source indexes.

    Discovery never downloads a package; it only returns metadata for a later
    explicit skill_install.
    """
    store = store or ExternalSkillStore(config)
    raw_candidates: List[Dict[str, Any]] = []
    for item in _load_local_catalog(store.root):
        candidate = _normalize_candidate(item, source="local")
        if candidate:
            raw_candidates.append(candidate)
    if config.trusted_sources:
        timeout = httpx.Timeout(8.0, connect=4.0)
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        ) as client:
            for source in config.trusted_sources:
                index_url = (
                    source
                    if source.endswith(".json")
                    else f"{source.rstrip('/')}/index.json"
                )
                try:
                    response = await client.get(index_url)
                    response.raise_for_status()
                    payload = response.json()
                except Exception:
                    continue
                skills = (
                    payload.get("skills") if isinstance(payload, dict) else payload
                )
                if not isinstance(skills, list):
                    continue
                for item in skills:
                    candidate = _normalize_candidate(item, source=source)
                    if candidate:
                        raw_candidates.append(candidate)
    dedup: Dict[str, Dict[str, Any]] = {}
    for candidate in raw_candidates:
        key = candidate.get("skill_id") or candidate.get("url")
        if key and key not in dedup:
            dedup[str(key)] = candidate
    ranked = [
        (_relevance(query, candidate), candidate)
        for candidate in dedup.values()
    ]
    if (query or "").strip():
        ranked = [item for item in ranked if item[0] > 0]
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [candidate for _score, candidate in ranked[: max(1, limit)]]
