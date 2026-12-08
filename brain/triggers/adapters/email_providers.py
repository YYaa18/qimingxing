from __future__ import annotations

import asyncio
import email
import imaplib
import json
import logging
import time
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("qimingxing.triggers.email_providers")

_MCP_READ_TOOL_CANDIDATES: Tuple[str, ...] = (
    "gmail_search",
    "search_emails",
    "list_messages",
    "list_emails",
    "get_messages",
)


def _decode_mime_header(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parts: List[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_email_body(msg: email.message.Message) -> str:
    plain_parts: List[str] = []
    html_parts: List[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            ctype = str(part.get_content_type() or "").lower()
            if ctype not in ("text/plain", "text/html"):
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            else:
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if str(msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)
    if plain_parts:
        return "\n".join(plain_parts).strip()
    return "\n".join(html_parts).strip()


def _parse_mcp_email_payload(raw_result: Any) -> List[Dict[str, Any]]:
    """Extract normalized email dicts from an MCP call_tool result."""
    structured = getattr(raw_result, "structuredContent", None)
    candidates: Any = None
    if isinstance(structured, dict):
        candidates = (
            structured.get("messages")
            or structured.get("emails")
            or structured.get("items")
        )
    elif isinstance(structured, list):
        candidates = structured

    if candidates is None:
        blocks = getattr(raw_result, "content", None) or []
        text_chunks: List[str] = []
        for blk in blocks:
            txt = getattr(blk, "text", None)
            if txt:
                text_chunks.append(str(txt))
        joined = "\n".join(text_chunks).strip()
        if joined:
            try:
                parsed = json.loads(joined)
                if isinstance(parsed, list):
                    candidates = parsed
                elif isinstance(parsed, dict):
                    candidates = (
                        parsed.get("messages")
                        or parsed.get("emails")
                        or parsed.get("items")
                        or ([parsed] if ("id" in parsed or "message_id" in parsed) else [])
                    )
            except json.JSONDecodeError:
                candidates = []

    if not isinstance(candidates, list):
        return []

    out: List[Dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        msg_id = str(
            item.get("message_id") or item.get("id") or item.get("uid") or ""
        ).strip()
        if not msg_id:
            continue
        raw_sender = str(item.get("sender") or item.get("from") or "").strip()
        _, parsed_addr = parseaddr(raw_sender)
        sender = (parsed_addr or raw_sender).strip().lower()
        ts = item.get("received_at") or item.get("internalDate") or item.get("date")
        received_at: float
        if isinstance(ts, (int, float)):
            # Gmail internalDate is milliseconds
            received_at = float(ts) / 1000.0 if float(ts) > 1e12 else float(ts)
        else:
            try:
                received_at = float(str(ts))
                if received_at > 1e12:
                    received_at /= 1000.0
            except (TypeError, ValueError):
                received_at = time.time()
        out.append(
            {
                "message_id": msg_id,
                "sender": sender,
                "subject": str(item.get("subject") or ""),
                "body": str(
                    item.get("body")
                    or item.get("snippet")
                    or item.get("text")
                    or item.get("html")
                    or ""
                ),
                "received_at": received_at,
            }
        )
    return out


class MCPEmailFetchProvider:
    """Fetches incremental emails via a connected Gmail MCP server in MCPClientManager."""

    def __init__(
        self,
        mcp_manager: Any,
        *,
        server_names: Sequence[str] = ("email_gmail", "connector_email_gmail", "gmail"),
        redact: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.mcp_manager = mcp_manager
        self.server_names = tuple(server_names)
        self._redact = redact or (lambda text: str(text))

    def _resolve_connected_server(self) -> Optional[Tuple[str, str]]:
        if self.mcp_manager is None:
            return None
        statuses = {s.name: s for s in self.mcp_manager.list_statuses()}
        for name in self.server_names:
            st = statuses.get(name)
            if st is None or st.status != "connected":
                continue
            prefix = f"mcp__{name}__"
            raw_tools = [
                t[len(prefix) :] if t.startswith(prefix) else t
                for t in (getattr(st, "tools", []) or [])
            ]
            for candidate in _MCP_READ_TOOL_CANDIDATES:
                if candidate in raw_tools:
                    return name, candidate
            if raw_tools:
                # Prefer any search/list read-only tool if server uses custom naming
                for rt in raw_tools:
                    low = rt.lower()
                    if any(k in low for k in ("search", "list")) and "send" not in low:
                        return name, rt
        return None

    @property
    def is_ready(self) -> bool:
        return self._resolve_connected_server() is not None

    async def __call__(
        self,
        cursor: Optional[str],
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        resolved = self._resolve_connected_server()
        if resolved is None:
            return [], cursor
        server_name, tool_name = resolved
        query = "in:inbox"
        cursor_ts = 0.0
        if cursor and cursor.startswith("ts:"):
            try:
                cursor_ts = float(cursor[3:])
                query = f"in:inbox after:{int(cursor_ts)}"
            except ValueError:
                cursor_ts = 0.0
        try:
            raw = await self.mcp_manager.call_tool(
                server_name,
                tool_name,
                {"query": query, "maxResults": max(1, min(50, int(limit)))},
                timeout_sec=20.0,
            )
        except Exception as exc:
            logger.warning(
                "MCPEmailFetchProvider (%s.%s) failed: %s",
                server_name,
                tool_name,
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
            return [], cursor

        if bool(getattr(raw, "isError", False)):
            return [], cursor

        emails = _parse_mcp_email_payload(raw)
        if cursor_ts > 0.0:
            emails = [m for m in emails if float(m.get("received_at") or 0.0) > cursor_ts]
        emails.sort(key=lambda m: (float(m.get("received_at") or 0.0), str(m.get("message_id") or "")))
        if not emails:
            return [], cursor
        max_ts = max(float(m.get("received_at") or 0.0) for m in emails)
        next_cursor = f"ts:{int(max_ts)}" if max_ts > 0 else cursor
        return emails[: max(1, int(limit))], next_cursor


class IMAPEmailFetchProvider:
    """Incremental UID-based IMAP poller reading password strictly from Keychain."""

    def __init__(
        self,
        *,
        settings_loader: Callable[[], Any],
        secret_loader: Callable[[str], Optional[str]],
        imap_factory: Optional[Callable[[str, int], Any]] = None,
        redact: Optional[Callable[[str], str]] = None,
    ) -> None:
        self._settings_loader = settings_loader
        self._secret_loader = secret_loader
        self._imap_factory = imap_factory or (
            lambda host, port: imaplib.IMAP4_SSL(host, port, timeout=15)
        )
        self._redact = redact or (lambda text: str(text))

    async def __call__(
        self,
        cursor: Optional[str],
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        raw_settings = self._settings_loader()
        if asyncio.iscoroutine(raw_settings):
            raw_settings = await raw_settings
        cfg = raw_settings if isinstance(raw_settings, dict) else {}
        host = str(cfg.get("imap_host") or "").strip()
        user = str(cfg.get("imap_user") or "").strip()
        folder = str(cfg.get("imap_folder") or "INBOX").strip() or "INBOX"
        try:
            port = int(cfg.get("imap_port") or 993)
        except (TypeError, ValueError):
            port = 993
        if not host or not user:
            return [], cursor

        password = self._secret_loader(user)
        if not password:
            return [], cursor

        return await asyncio.to_thread(
            self._fetch_sync,
            host,
            port,
            user,
            password,
            folder,
            cursor,
            max(1, min(50, int(limit))),
        )

    def _fetch_sync(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        folder: str,
        cursor: Optional[str],
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        last_uid = 0
        if cursor and cursor.startswith("uid:"):
            try:
                last_uid = max(0, int(cursor[4:]))
            except ValueError:
                last_uid = 0

        client = None
        try:
            client = self._imap_factory(host, port)
            client.login(user, password)
            status, _ = client.select(folder, readonly=True)
            if status != "OK":
                return [], cursor

            criteria = f"UID {last_uid + 1}:*" if last_uid > 0 else "ALL"
            typ, data = client.uid("search", None, criteria)
            if typ != "OK" or not data or not data[0]:
                return [], cursor

            raw_uids = data[0].decode("ascii", errors="ignore").split()
            uids = sorted(
                u for u in (int(x) for x in raw_uids if x.isdigit()) if u > last_uid
            )
            if not uids:
                return [], cursor

            batch_uids = uids[-limit:] if last_uid == 0 else uids[:limit]
            emails: List[Dict[str, Any]] = []
            max_uid = last_uid
            for uid in batch_uids:
                ftyp, fdata = client.uid("fetch", str(uid), "(RFC822)")
                if ftyp != "OK" or not fdata:
                    continue
                raw_bytes: Optional[bytes] = None
                for entry in fdata:
                    if isinstance(entry, tuple) and len(entry) >= 2 and isinstance(entry[1], (bytes, bytearray)):
                        raw_bytes = bytes(entry[1])
                        break
                if not raw_bytes:
                    continue
                msg = email.message_from_bytes(raw_bytes)
                raw_from = _decode_mime_header(msg.get("From"))
                _, addr = parseaddr(raw_from)
                sender = (addr or raw_from).strip().lower()
                subject = _decode_mime_header(msg.get("Subject"))
                msg_id = str(msg.get("Message-ID") or f"imap-uid-{uid}").strip()
                received_at = time.time()
                date_hdr = msg.get("Date")
                if date_hdr:
                    try:
                        received_at = parsedate_to_datetime(date_hdr).timestamp()
                    except Exception:
                        pass
                emails.append(
                    {
                        "message_id": msg_id,
                        "uid": uid,
                        "sender": sender,
                        "subject": subject,
                        "body": _extract_email_body(msg),
                        "received_at": received_at,
                    }
                )
                if uid > max_uid:
                    max_uid = uid

            next_cursor = f"uid:{max_uid}" if max_uid > last_uid else cursor
            return emails, next_cursor
        except Exception as exc:
            logger.warning(
                "IMAPEmailFetchProvider failed (isolated): %s",
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
            return [], cursor
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:
                    pass


class CompositeEmailFetchProvider:
    """Production email provider: checks connector enabled state, prefers MCP, falls back to Keychain IMAP."""

    def __init__(
        self,
        *,
        backend: Any,
        connector_id: str = "email_gmail",
        mcp_provider: Optional[MCPEmailFetchProvider] = None,
        imap_provider: Optional[IMAPEmailFetchProvider] = None,
    ) -> None:
        self.backend = backend
        self.connector_id = str(connector_id).strip().lower()
        self.mcp_provider = mcp_provider
        self.imap_provider = imap_provider

    async def __call__(
        self,
        cursor: Optional[str],
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        if self.backend is not None and hasattr(self.backend, "get_connector_state"):
            state = await self.backend.get_connector_state(self.connector_id)
            if state is None or not state.enabled:
                return [], cursor

        if self.mcp_provider is not None and self.mcp_provider.is_ready:
            return await self.mcp_provider(cursor, limit)
        if self.imap_provider is not None:
            return await self.imap_provider(cursor, limit)
        return [], cursor
