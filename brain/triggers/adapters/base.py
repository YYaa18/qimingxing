from __future__ import annotations

from abc import ABC, abstractmethod


class EventSourceAdapter(ABC):
    """Lifecycle contract for all Milestone 1+ event source adapters."""

    @abstractmethod
    async def start(self) -> None:
        """Start background monitoring without blocking Brain startup."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop monitoring and cancel background tasks cleanly."""

    async def reload_rules(self) -> None:
        """Optional hook called when trigger rules change at runtime."""
