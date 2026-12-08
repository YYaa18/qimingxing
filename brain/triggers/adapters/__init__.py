from __future__ import annotations

from brain.triggers.adapters.base import EventSourceAdapter
from brain.triggers.adapters.email_poll import EmailPollAdapter
from brain.triggers.adapters.email_providers import (
    CompositeEmailFetchProvider,
    IMAPEmailFetchProvider,
    MCPEmailFetchProvider,
)
from brain.triggers.adapters.file_watch import FileWatchAdapter
from brain.triggers.adapters.macos_native import MacOSNativeEventAdapter
from brain.triggers.adapters.webhook import (
    WEBHOOK_MAX_BODY_BYTES,
    WEBHOOK_REPLAY_WINDOW_SEC,
    WebhookAdapter,
    WebhookVerificationError,
    compute_webhook_signature,
    verify_webhook_signature,
)

__all__ = [
    "CompositeEmailFetchProvider",
    "EmailPollAdapter",
    "EventSourceAdapter",
    "FileWatchAdapter",
    "IMAPEmailFetchProvider",
    "MCPEmailFetchProvider",
    "MacOSNativeEventAdapter",
    "WEBHOOK_MAX_BODY_BYTES",
    "WEBHOOK_REPLAY_WINDOW_SEC",
    "WebhookAdapter",
    "WebhookVerificationError",
    "compute_webhook_signature",
    "verify_webhook_signature",
]
