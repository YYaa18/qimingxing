from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REDACTED = "***REDACTED***"


class RedactionError(ValueError):
    """Raised when shareable output would leak local or secret material."""


@dataclass
class RedactionFinding:
    kind: str
    severity: str
    preview: str
    start: int
    end: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "preview": self.preview,
            "start": self.start,
            "end": self.end,
        }


@dataclass
class RedactionReport:
    clean_text: str
    findings: List[RedactionFinding] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return bool(self.findings)

    @property
    def kinds(self) -> List[str]:
        return sorted({finding.kind for finding in self.findings})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "blocked": self.blocked,
            "kinds": self.kinds,
            "findings": [finding.to_dict() for finding in self.findings],
        }


_PATTERNS: Tuple[Tuple[str, str, str], ...] = (
    (
        "absolute_path",
        "medium",
        r"(?<![\w])(?:~/|/Users/|/home/|/private/var/folders/|/var/folders/|/Volumes/)"
        r"[^\s\"'`<>|，。；：、）】]+",
    ),
    (
        "windows_path",
        "medium",
        r"\b[A-Za-z]:\\Users\\[^\s\"'`<>|]+",
    ),
    (
        "private_ip",
        "medium",
        r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|"
        r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|127(?:\.\d{1,3}){3})\b",
    ),
    (
        "internal_host",
        "low",
        r"\b(?:localhost|(?:[a-z0-9-]+\.)+(?:internal|local|corp|lan|intranet))\b",
    ),
    (
        "private_ip",
        "medium",
        r"(?<![\w:])(?:::1|(?:fc|fd)[0-9a-f]{2}(?::[0-9a-f]{0,4}){2,})(?![\w:])",
    ),
    (
        "bearer_token",
        "high",
        r"\bBearer\s+[A-Za-z0-9._~+/=-]{10,}",
    ),
    (
        "api_key",
        "high",
        r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{12,}\b",
    ),
    (
        "aws_key",
        "high",
        r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    ),
    (
        "github_token",
        "high",
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b",
    ),
    (
        "google_key",
        "high",
        r"\bAIza[0-9A-Za-z_\-]{30,}\b",
    ),
    (
        "slack_token",
        "high",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
    ),
    (
        "private_key",
        "high",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    ),
    (
        "credential_param",
        "high",
        r"(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|password)"
        r"\s*[=:]\s*[^\s\"'&,;]{6,}",
    ),
)


def _iter_matches(
    text: str,
    deny_terms: Sequence[str],
) -> Iterable[Tuple[str, str, re.Match[str]]]:
    for kind, severity, pattern in _PATTERNS:
        flags = re.IGNORECASE | (re.DOTALL if kind == "private_key" else 0)
        for match in re.finditer(pattern, text, flags=flags):
            yield kind, severity, match
    for term in deny_terms:
        clean = str(term or "").strip()
        if len(clean) < 2:
            continue
        for match in re.finditer(re.escape(clean), text, flags=re.IGNORECASE):
            yield "business_identifier", "medium", match


def _preview(match: re.Match[str]) -> str:
    value = match.group(0)
    if len(value) <= 16:
        return value
    return f"{value[:8]}…{value[-4:]}"


def scan_text(
    text: str,
    *,
    deny_terms: Optional[Sequence[str]] = None,
) -> List[RedactionFinding]:
    findings: List[RedactionFinding] = []
    seen: set[Tuple[int, int, str]] = set()
    for kind, severity, match in _iter_matches(text or "", deny_terms or []):
        key = (match.start(), match.end(), kind)
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            RedactionFinding(
                kind=kind,
                severity=severity,
                preview=_preview(match),
                start=match.start(),
                end=match.end(),
            )
        )
    findings.sort(key=lambda item: (item.start, item.end, item.kind))
    return findings


def redact_text(
    text: str,
    *,
    deny_terms: Optional[Sequence[str]] = None,
    replacement: str = REDACTED,
) -> RedactionReport:
    source = text or ""
    findings = scan_text(source, deny_terms=deny_terms)
    if not findings:
        return RedactionReport(clean_text=source)
    spans: List[Tuple[int, int]] = []
    for finding in findings:
        if spans and finding.start < spans[-1][1]:
            # Nested/overlapping matches collapse into the first span.
            spans[-1] = (spans[-1][0], max(spans[-1][1], finding.end))
        else:
            spans.append((finding.start, finding.end))
    pieces: List[str] = []
    cursor = 0
    for start, end in spans:
        pieces.append(source[cursor:start])
        pieces.append(replacement)
        cursor = end
    pieces.append(source[cursor:])
    return RedactionReport(clean_text="".join(pieces), findings=findings)


def ensure_shareable(
    text: str,
    *,
    deny_terms: Optional[Sequence[str]] = None,
) -> str:
    report = redact_text(text, deny_terms=deny_terms)
    if report.blocked:
        raise RedactionError(
            "可分享内容包含敏感信息，已拦截: " + ", ".join(report.kinds)
        )
    return report.clean_text


def ensure_shareable_payload(
    payload: Any,
    *,
    deny_terms: Optional[Sequence[str]] = None,
) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return ensure_shareable(serialized, deny_terms=deny_terms)
