from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional

from brain.connectors.manifest import TrustTier
from brain.memory.trigger_store import TriggerEventDecision, new_event_id


@dataclass
class NormalizedTriggerEvent:
    """Canonical event envelope emitted by FileWatch, Email, Webhook, or Native adapters."""

    connector_id: str
    event_type: str
    dedup_key: str
    verified_identity: str
    payload: Dict[str, Any] = field(default_factory=dict)
    trust_tier: TrustTier = "untrusted_external"
    trigger_id: str = ""
    event_id: str = field(default_factory=new_event_id)
    received_at: float = field(default_factory=time.time)

    def payload_sha256(self) -> str:
        raw = json.dumps(
            self.payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


@dataclass
class TriggerDecision:
    event_id: str
    trigger_id: str
    decision: TriggerEventDecision
    reason: str = ""
    linked_task_id: str = ""
    notice_sent: bool = False
    http_status: int = 200
    extra: Dict[str, Any] = field(default_factory=dict)
