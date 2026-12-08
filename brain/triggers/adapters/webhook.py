from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Callable, Dict, Optional

from brain.triggers.models import NormalizedTriggerEvent, TriggerDecision

WEBHOOK_MAX_BODY_BYTES = 256 * 1024  # 256 KB hard cap per ADR-0005
WEBHOOK_REPLAY_WINDOW_SEC = 300      # ±5 min timestamp window


class WebhookVerificationError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = str(detail)


def compute_webhook_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    """Compute canonical `sha256=<hex>` HMAC over `<timestamp>.<raw_body>`."""
    msg = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(
    *,
    secret: str,
    timestamp_header: str,
    signature_header: str,
    raw_body: bytes,
    now: Optional[float] = None,
    replay_window_sec: int = WEBHOOK_REPLAY_WINDOW_SEC,
) -> None:
    if not secret:
        raise WebhookVerificationError(401, "Webhook secret is not configured.")
    ts_str = str(timestamp_header or "").strip()
    sig_str = str(signature_header or "").strip()
    if not ts_str or not sig_str:
        raise WebhookVerificationError(
            401, "Missing X-QMX-Timestamp or X-QMX-Signature header."
        )
    try:
        ts_val = float(ts_str)
    except ValueError as exc:
        raise WebhookVerificationError(401, "Invalid X-QMX-Timestamp header.") from exc
    current = now if now is not None else time.time()
    if abs(current - ts_val) > float(replay_window_sec):
        raise WebhookVerificationError(
            401, "Webhook timestamp outside 5-minute replay window."
        )
    expected = compute_webhook_signature(secret, ts_str, raw_body)
    if not hmac.compare_digest(expected, sig_str):
        raise WebhookVerificationError(401, "Invalid HMAC-SHA256 signature.")


SecretResolver = Callable[[str], Optional[str]]


class WebhookAdapter:
    """Stateless HMAC-verified Webhook ingestion gateway for EventTriggerEngine."""

    def __init__(
        self,
        engine: Any,
        *,
        secret_resolver: SecretResolver,
        max_body_bytes: int = WEBHOOK_MAX_BODY_BYTES,
    ) -> None:
        self.engine = engine
        self.secret_resolver = secret_resolver
        self.max_body_bytes = int(max_body_bytes)

    async def handle_request(
        self,
        *,
        trigger_id: str,
        raw_body: bytes,
        content_type: str,
        timestamp_header: str,
        signature_header: str,
        idempotency_key: str,
        source_identity: str = "webhook",
        now: Optional[float] = None,
    ) -> TriggerDecision:
        if len(raw_body) > self.max_body_bytes:
            raise WebhookVerificationError(
                413, f"Webhook payload exceeds {self.max_body_bytes} byte limit."
            )
        clean_ct = (content_type or "").split(";")[0].strip().lower()
        if clean_ct != "application/json":
            raise WebhookVerificationError(415, "Webhook requires application/json.")

        rule = await self.engine.backend.get_trigger_rule(trigger_id)
        if rule is None or rule.connector_id != "webhook":
            raise WebhookVerificationError(404, f"Webhook trigger '{trigger_id}' not found.")

        secret = self.secret_resolver(trigger_id)
        verify_webhook_signature(
            secret=secret or "",
            timestamp_header=timestamp_header,
            signature_header=signature_header,
            raw_body=raw_body,
            now=now,
        )

        try:
            parsed = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise WebhookVerificationError(400, "Invalid JSON payload.") from exc
        if not isinstance(parsed, dict):
            raise WebhookVerificationError(400, "Webhook JSON payload must be an object.")

        idem = str(idempotency_key or "").strip()
        if not idem:
            idem = hashlib.sha256(
                f"{timestamp_header}.".encode("utf-8") + raw_body
            ).hexdigest()[:32]

        event = NormalizedTriggerEvent(
            connector_id="webhook",
            event_type=rule.event_type or "webhook.received",
            trigger_id=rule.trigger_id,
            dedup_key=f"wh:{idem}",
            verified_identity=str(source_identity or "webhook").strip(),
            payload=parsed,
            trust_tier=rule.trust_tier or "verified_webhook",  # type: ignore[arg-type]
            received_at=now if now is not None else time.time(),
        )
        decisions = await self.engine.ingest(event, now=now)
        if not decisions:
            raise WebhookVerificationError(404, "No active trigger matched.")
        return decisions[0]
