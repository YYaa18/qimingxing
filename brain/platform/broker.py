from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Optional

from brain.platform.adapters import (
    HostCapabilityResult,
    LocalPlatformAdapter,
    build_default_local_adapter,
)
from protocol.models import (
    HostCapabilityInvokePayload,
    HostCapabilityResultPayload,
    make_envelope,
)

logger = logging.getLogger("qimingxing.platform.broker")


@dataclass
class _PendingInvocation:
    client_id: str
    capability: str
    future: asyncio.Future[HostCapabilityResultPayload]


class HostCapabilityBroker:
    """Routes Host Capability calls to an eligible online Host, falling back locally only if none declares it.

    Per ADR-0001: once an online Host declares a capability, any RPC failure,
    timeout, or mid-flight disconnect fails fast and never falls back to the
    Local Platform Adapter.
    """

    def __init__(
        self,
        *,
        clients_provider: Optional[Callable[[], Iterable[Any]]] = None,
        local_adapter: Optional[LocalPlatformAdapter] = None,
        default_timeout_sec: float = 8.0,
    ) -> None:
        self._clients_provider = clients_provider
        self.local_adapter: LocalPlatformAdapter = (
            local_adapter if local_adapter is not None else build_default_local_adapter()
        )
        self.default_timeout_sec = max(0.1, float(default_timeout_sec))
        self._pending: Dict[str, _PendingInvocation] = {}

    def pending_count(self) -> int:
        return len(self._pending)

    def _iter_online_clients(self) -> list[Any]:
        if self._clients_provider is None:
            return []
        return [
            c
            for c in list(self._clients_provider())
            if not getattr(c, "disconnected", False)
        ]

    @staticmethod
    def _client_declares(client: Any, capability: str) -> bool:
        caps = getattr(client, "capabilities", None)
        if caps is None:
            return False
        declared = getattr(caps, "host_capabilities", None)
        if not declared:
            return False
        return capability in declared

    def select_host(
        self,
        capability: str,
        *,
        preferred_client_id: Optional[str] = None,
    ) -> Optional[Any]:
        """Select the highest-priority online Host declaring `capability`.

        Priority:
        1. `preferred_client_id` (originating turn connection) if online & declaring
        2. Non-Godot `body` with `capabilities.native_desktop == True`
        3. Any other `body`
        4. `senses`
        """
        candidates = [
            c for c in self._iter_online_clients() if self._client_declares(c, capability)
        ]
        if not candidates:
            return None

        if preferred_client_id:
            for c in candidates:
                if getattr(c, "client_id", None) == preferred_client_id:
                    return c

        for c in candidates:
            caps = getattr(c, "capabilities", None)
            if (
                getattr(c, "role", None) == "body"
                and getattr(c, "client_type", None) != "body_godot"
                and bool(getattr(caps, "native_desktop", False))
            ):
                return c

        for c in candidates:
            if getattr(c, "role", None) == "body":
                return c

        for c in candidates:
            if getattr(c, "role", None) == "senses":
                return c

        return candidates[0]

    def handle_result(
        self,
        payload: HostCapabilityResultPayload,
        *,
        client_id: Optional[str] = None,
    ) -> bool:
        """Resolve an in-flight RPC future from a Host's `host.capability_result`."""
        entry = self._pending.get(payload.request_id)
        if entry is None:
            return False
        if client_id is not None and entry.client_id and client_id != entry.client_id:
            logger.warning(
                "Ignoring host.capability_result request_id=%s from unexpected client=%s (expected=%s)",
                payload.request_id,
                client_id,
                entry.client_id,
            )
            return False
        self._pending.pop(payload.request_id, None)
        if not entry.future.done():
            entry.future.set_result(payload)
        return True

    def on_client_disconnected(self, client_id: str) -> int:
        """Immediately fail all in-flight RPC futures bound to a disconnected Host."""
        settled = 0
        for req_id, entry in list(self._pending.items()):
            if entry.client_id != client_id:
                continue
            self._pending.pop(req_id, None)
            if not entry.future.done():
                entry.future.set_result(
                    HostCapabilityResultPayload(
                        request_id=req_id,
                        capability=entry.capability,
                        ok=False,
                        error_code="host_disconnected",
                        error_message=f"宿主连接已断开，未能完成 `{entry.capability}`。",
                    )
                )
            settled += 1
        return settled

    async def invoke(
        self,
        capability: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        turn_id: Optional[str] = None,
        preferred_client_id: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> HostCapabilityResult:
        effective_timeout = (
            max(0.1, float(timeout_sec))
            if timeout_sec is not None
            else self.default_timeout_sec
        )
        call_args = dict(args or {})

        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError(f"Host capability `{capability}` cancelled before dispatch")

        target = self.select_host(capability, preferred_client_id=preferred_client_id)
        if target is None:
            return await self._invoke_local(
                capability,
                call_args,
                timeout_sec=effective_timeout,
                cancel_event=cancel_event,
            )

        return await self._invoke_remote_host(
            target=target,
            capability=capability,
            args=call_args,
            turn_id=turn_id,
            timeout_sec=effective_timeout,
            cancel_event=cancel_event,
        )

    async def _invoke_local(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float,
        cancel_event: Optional[asyncio.Event],
    ) -> HostCapabilityResult:
        if cancel_event is None:
            return await self.local_adapter.invoke(
                capability, args, timeout_sec=timeout_sec
            )

        local_task = asyncio.create_task(
            self.local_adapter.invoke(capability, args, timeout_sec=timeout_sec)
        )
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {local_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and not local_task.done():
                local_task.cancel()
                try:
                    await local_task
                except asyncio.CancelledError:
                    pass
                raise asyncio.CancelledError(f"Local capability `{capability}` cancelled")
            return await local_task
        finally:
            if not cancel_task.done():
                cancel_task.cancel()

    async def _invoke_remote_host(
        self,
        *,
        target: Any,
        capability: str,
        args: Dict[str, Any],
        turn_id: Optional[str],
        timeout_sec: float,
        cancel_event: Optional[asyncio.Event],
    ) -> HostCapabilityResult:
        request_id = f"hcap_{uuid.uuid4().hex[:12]}"
        client_id = str(getattr(target, "client_id", ""))
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[HostCapabilityResultPayload] = loop.create_future()
        self._pending[request_id] = _PendingInvocation(
            client_id=client_id,
            capability=capability,
            future=fut,
        )

        payload = HostCapabilityInvokePayload(
            request_id=request_id,
            capability=capability,
            args=args,
            timeout_ms=max(100, min(120000, int(timeout_sec * 1000))),
        )
        env = make_envelope("brain", "host.capability_invoke", payload, turn_id=turn_id)

        try:
            try:
                await target.send_envelope(env, queue_on_disconnect=False)
            except TypeError:
                await target.send_envelope(env)
        except Exception as exc:
            self._pending.pop(request_id, None)
            logger.warning(
                "Failed sending host.capability_invoke cap=%s client=%s: %s",
                capability,
                client_id,
                exc,
            )
            return HostCapabilityResult(
                ok=False,
                error_code="host_disconnected",
                error_message=f"向宿主发送 `{capability}` 请求失败。",
                source="host",
                host_client_id=client_id,
            )

        if getattr(target, "disconnected", False):
            self._pending.pop(request_id, None)
            return HostCapabilityResult(
                ok=False,
                error_code="host_disconnected",
                error_message=f"宿主连接已断开，未能发送 `{capability}`。",
                source="host",
                host_client_id=client_id,
            )

        cancel_task: Optional[asyncio.Task[bool]] = None
        try:
            if cancel_event is not None:
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, _ = await asyncio.wait(
                    {fut, cancel_task},
                    timeout=timeout_sec,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_task in done and not fut.done():
                    self._pending.pop(request_id, None)
                    fut.cancel()
                    raise asyncio.CancelledError(
                        f"Host capability `{capability}` cancelled while awaiting host"
                    )
                if fut not in done:
                    self._pending.pop(request_id, None)
                    fut.cancel()
                    return HostCapabilityResult(
                        ok=False,
                        error_code="timeout",
                        error_message=f"宿主执行 `{capability}` 超时（>{timeout_sec:.1f}s）。",
                        source="host",
                        host_client_id=client_id,
                    )
                resp = fut.result()
            else:
                try:
                    resp = await asyncio.wait_for(fut, timeout=timeout_sec)
                except asyncio.TimeoutError:
                    self._pending.pop(request_id, None)
                    return HostCapabilityResult(
                        ok=False,
                        error_code="timeout",
                        error_message=f"宿主执行 `{capability}` 超时（>{timeout_sec:.1f}s）。",
                        source="host",
                        host_client_id=client_id,
                    )
        finally:
            self._pending.pop(request_id, None)
            if cancel_task is not None and not cancel_task.done():
                cancel_task.cancel()

        if resp.ok:
            return HostCapabilityResult(
                ok=True,
                data=dict(resp.data or {}),
                source="host",
                host_client_id=client_id,
            )
        return HostCapabilityResult(
            ok=False,
            data=dict(resp.data or {}),
            error_code=resp.error_code or "execution_failed",
            error_message=resp.error_message or f"宿主执行 `{capability}` 失败。",
            source="host",
            host_client_id=client_id,
        )
