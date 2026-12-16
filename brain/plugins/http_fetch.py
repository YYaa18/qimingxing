"""SSRF-resistant host HTTP proxy for Tier-1 plugins.

The sandbox never receives network access. This module resolves and validates
*every* address, then connects to a validated IP while retaining the original
hostname for TLS SNI and certificate verification. It deliberately ignores
proxy environment variables and never copies headers from the parent process.
"""

from __future__ import annotations

import base64
import http.client
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

_MAX_URL_BYTES = 8192
_MAX_HEADER_BYTES = 16 * 1024
_MAX_HEADERS = 64
_MAX_REQUEST_BODY = 1024 * 1024
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})


class HttpFetchDenied(RuntimeError):
    """A request violated the plugin's outbound network policy."""


def _domain(value: str) -> str:
    if not isinstance(value, str):
        raise HttpFetchDenied("allowed_domains must contain hostnames")
    try:
        host = value.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise HttpFetchDenied("Invalid allowed domain") from None
    if not host or len(host) > 253 or any(not _DOMAIN_LABEL.fullmatch(part) for part in host.split(".")):
        raise HttpFetchDenied("Invalid allowed domain")
    if host in _BLOCKED_HOSTS:
        raise HttpFetchDenied("Local hostnames cannot be allowed")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    if not ipaddress.ip_address(host).is_global:
        raise HttpFetchDenied("Allowed domains must be public hosts")
    return host


def _validate_url(url: str, domains: frozenset[str], ports: frozenset[int]) -> tuple[str, int, str]:
    if not isinstance(url, str) or len(url.encode("utf-8")) > _MAX_URL_BYTES:
        raise HttpFetchDenied("Invalid or oversized URL")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except (ValueError, UnicodeError):
        raise HttpFetchDenied("Malformed URL") from None
    if parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None:
        raise HttpFetchDenied("Only HTTPS URLs without userinfo are allowed")
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise HttpFetchDenied("Invalid URL hostname") from None
    if host not in domains or host in _BLOCKED_HOSTS:
        raise HttpFetchDenied("URL hostname is not in allowed_domains")
    port = 443 if port is None else port
    if port not in ports:
        raise HttpFetchDenied("HTTPS port is not allowed")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return host, port, path


def _headers(values: Mapping[str, str] | None) -> dict[str, str]:
    if values is None:
        return {}
    if not isinstance(values, Mapping) or len(values) > _MAX_HEADERS:
        raise HttpFetchDenied("Invalid request headers")
    result: dict[str, str] = {}
    total = 0
    for raw_name, raw_value in values.items():
        if not isinstance(raw_name, str) or not _TOKEN.fullmatch(raw_name):
            raise HttpFetchDenied("Invalid header name")
        name = raw_name.lower()
        if name in {"host", "content-length", "transfer-encoding", "connection", "proxy-connection", "upgrade", "te", "trailer"}:
            raise HttpFetchDenied("Transport-controlled header is not allowed")
        if not isinstance(raw_value, str):
            raise HttpFetchDenied("Header values must be strings")
        try:
            value = raw_value.encode("latin-1").decode("latin-1")
        except UnicodeError:
            raise HttpFetchDenied("Header values must be latin-1") from None
        if "\r" in value or "\n" in value or "\x00" in value:
            raise HttpFetchDenied("Invalid header value")
        total += len(raw_name) + len(value) + 4
        if total > _MAX_HEADER_BYTES:
            raise HttpFetchDenied("Request headers exceed the size limit")
        result[name] = value
    return result


def _public_address(address: str, *, allow_fake_ip: bool = False) -> str:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        raise HttpFetchDenied("DNS returned an invalid address") from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # Some networks (notably transparent fake-IP DNS/TUN setups) map public
    # domains into 198.18.0.0/15. The official store may opt into exactly this
    # benchmarking range; hostname policy, TLS verification and redirect checks
    # still apply. Runtime plugin fetchers keep the default strict rejection.
    if allow_fake_ip and ip in ipaddress.ip_network("198.18.0.0/15"):
        return str(ip)
    # is_global excludes loopback, private, link-local, multicast, unspecified,
    # reserved and CGNAT. Explicit checks document security-critical ranges.
    if (
        not ip.is_global
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise HttpFetchDenied("DNS resolved to a non-public address")
    return str(ip)


class SafePluginHttpFetcher:
    """Bounded HTTPS fetcher with exact-domain, port and redirect enforcement."""

    def __init__(
        self,
        *,
        allowed_domains: Sequence[str] = (),
        allow_network: bool = False,
        allowed_ports: Sequence[int] = (443,),
        max_body_bytes: int = 1024 * 1024,
        max_request_bytes: int = _MAX_REQUEST_BODY,
        timeout_sec: float = 10.0,
        max_redirects: int = 3,
        resolver: Callable[[str, int], Sequence[tuple[int, int, int, str, tuple[str, int]]]] | None = None,
        connection_factory: Callable[[str, int, str, float], socket.socket] | None = None,
        url_policy: Callable[[str], None] | None = None,
        allow_fake_ip: bool = False,
    ) -> None:
        if isinstance(allowed_domains, (str, bytes)) or isinstance(allowed_ports, (str, bytes)):
            raise HttpFetchDenied("Domain and port policies must be sequences")
        self.allowed_domains = frozenset(_domain(item) for item in allowed_domains)
        try:
            self.allowed_ports = frozenset(int(port) for port in allowed_ports)
        except (TypeError, ValueError):
            raise HttpFetchDenied("Invalid allowed port") from None
        if not self.allowed_ports or any(port < 1 or port > 65535 for port in self.allowed_ports):
            raise HttpFetchDenied("Invalid allowed port")
        self.allow_network = bool(allow_network)
        for name, value in (("max_body_bytes", max_body_bytes), ("max_request_bytes", max_request_bytes), ("max_redirects", max_redirects)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise HttpFetchDenied(f"Invalid {name}")
        if not max_body_bytes or not max_request_bytes or max_body_bytes > 16 * 1024 * 1024 or max_request_bytes > 16 * 1024 * 1024:
            raise HttpFetchDenied("HTTP size limits are outside the supported range")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not 0.05 <= timeout_sec <= 120:
            raise HttpFetchDenied("Invalid HTTP timeout")
        self.max_body_bytes = max_body_bytes
        self.max_request_bytes = max_request_bytes
        self.timeout_sec = float(timeout_sec)
        self.max_redirects = max_redirects
        self._resolver = resolver or socket.getaddrinfo
        self._connection_factory = connection_factory or self._connect_tls
        if url_policy is not None and not callable(url_policy):
            raise HttpFetchDenied("Invalid URL policy")
        self._url_policy = url_policy
        self.allow_fake_ip = bool(allow_fake_ip)

    @staticmethod
    def _connect_tls(host: str, port: int, address: str, timeout: float) -> socket.socket:
        context = ssl.create_default_context()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        raw = socket.create_connection((address, port), timeout=timeout)
        try:
            return context.wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise

    def _resolve(self, host: str, port: int, deadline: float) -> list[str]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HttpFetchDenied("HTTP request timed out")
        addresses: list[str] = []
        try:
            answers = iter(self._resolver(host, port))
            for index, answer in enumerate(answers):
                if index >= 32:
                    raise HttpFetchDenied("DNS returned too many addresses")
                try:
                    address = answer[4][0]
                except (IndexError, TypeError):
                    raise HttpFetchDenied("DNS returned an invalid answer") from None
                normalized = _public_address(address, allow_fake_ip=self.allow_fake_ip)
                if normalized not in addresses:
                    addresses.append(normalized)
        except HttpFetchDenied:
            raise
        except (OSError, UnicodeError, TypeError) as exc:
            raise HttpFetchDenied("DNS resolution failed") from exc
        if not addresses:
            raise HttpFetchDenied("DNS returned no addresses")
        return addresses

    def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: bytes | str | None = None,
    ) -> dict[str, Any]:
        """Fetch one URL, following only policy-compliant HTTPS redirects.

        Returns ``{status, headers, body_base64}``. Binary bodies are base64
        encoded so the JSON-RPC boundary stays lossless. No ambient credentials
        or proxy configuration are consulted.
        """
        chunks = bytearray()
        result = self._fetch(
            url,
            method=method,
            headers=headers,
            body=body,
            write=chunks.extend,
        )
        result["body_base64"] = base64.b64encode(chunks).decode("ascii")
        return result

    def download_to_file(
        self,
        url: str,
        destination: Path | str,
        *,
        max_body_bytes: int,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Stream a GET directly into a private file without whole-body buffering.

        The caller owns ``destination`` and must use a fresh private directory.
        Redirects are revalidated before every connection. The response body
        limit applies independently of the small JSON-RPC body limit.
        """
        if method != "GET":
            raise HttpFetchDenied("Streaming downloads only support GET")
        if isinstance(max_body_bytes, bool) or not isinstance(max_body_bytes, int) or not 0 < max_body_bytes <= 128 * 1024 * 1024:
            raise HttpFetchDenied("Invalid streaming download size limit")
        path = Path(destination)
        try:
            with path.open("xb") as stream:
                path.chmod(0o600)
                result = self._fetch(
                    url,
                    method=method,
                    headers=headers,
                    max_body_bytes=max_body_bytes,
                    timeout_sec=timeout_sec,
                    require_success=True,
                    write=stream.write,
                )
                stream.flush()
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return result

    def _fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: bytes | str | None = None,
        max_body_bytes: int | None = None,
        timeout_sec: float | None = None,
        require_success: bool = False,
        write: Callable[[bytes], Any],
    ) -> dict[str, Any]:
        if not self.allow_network:
            raise HttpFetchDenied("Plugin network permission is disabled")
        if not self.allowed_domains:
            raise HttpFetchDenied("Plugin declared no allowed_domains")
        if not isinstance(method, str) or method.upper() not in _METHODS:
            raise HttpFetchDenied("HTTP method is not allowed")
        method = method.upper()
        if body is None:
            payload = b""
        elif isinstance(body, str):
            try:
                payload = body.encode("utf-8")
            except UnicodeError:
                raise HttpFetchDenied("Request body is not valid UTF-8") from None
        elif isinstance(body, bytes):
            payload = body
        else:
            raise HttpFetchDenied("Request body must be text or bytes")
        if len(payload) > self.max_request_bytes:
            raise HttpFetchDenied("Request body exceeds the size limit")
        response_limit = self.max_body_bytes if max_body_bytes is None else max_body_bytes
        effective_timeout = self.timeout_sec if timeout_sec is None else timeout_sec
        if isinstance(effective_timeout, bool) or not isinstance(effective_timeout, (int, float)) or not 0.05 <= effective_timeout <= 120:
            raise HttpFetchDenied("Invalid HTTP timeout")
        request_headers = _headers(headers)
        deadline = time.monotonic() + float(effective_timeout)
        current_url = url
        for redirects in range(self.max_redirects + 1):
            host, port, path = _validate_url(current_url, self.allowed_domains, self.allowed_ports)
            if self._url_policy is not None:
                self._url_policy(current_url)
            addresses = self._resolve(host, port, deadline)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HttpFetchDenied("HTTP request timed out")
            connection: http.client.HTTPConnection | None = None
            try:
                last_error: OSError | None = None
                for address in addresses:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise HttpFetchDenied("HTTP request timed out")
                    sock = None
                    try:
                        sock = self._connection_factory(host, port, address, remaining)
                        connection = http.client.HTTPConnection(host, port, timeout=remaining)
                        connection.sock = sock
                        break
                    except OSError as exc:
                        last_error = exc
                        if sock is not None:
                            sock.close()
                if connection is None or connection.sock is None:
                    raise HttpFetchDenied("All validated addresses failed to connect") from last_error
                send_headers = dict(request_headers)
                if payload or method in {"POST", "PUT", "PATCH"}:
                    send_headers["Content-Length"] = str(len(payload))
                    send_headers.setdefault("Content-Type", "application/octet-stream")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HttpFetchDenied("HTTP request timed out")
                connection.sock.settimeout(remaining)
                connection.request(method, path, body=payload, headers=send_headers)
                response = connection.getresponse()
                response_headers = {
                    name.lower(): value for name, value in response.getheaders()[:_MAX_HEADERS]
                }
                if sum(len(k) + len(v) + 4 for k, v in response_headers.items()) > _MAX_HEADER_BYTES:
                    raise HttpFetchDenied("Response headers exceed the size limit")
                location = response.getheader("Location")
                if response.status in {301, 302, 303, 307, 308} and location:
                    if redirects >= self.max_redirects:
                        raise HttpFetchDenied("Too many redirects")
                    if len(location) > _MAX_URL_BYTES or any(ord(ch) < 32 for ch in location):
                        raise HttpFetchDenied("Invalid redirect target")
                    next_url = urljoin(current_url, location)
                    if response.status == 303 or (response.status in {301, 302} and method in {"POST", "PUT", "PATCH", "DELETE"}):
                        method = "GET"
                        payload = b""
                        for name in ("content-length", "content-type"):
                            request_headers.pop(name, None)
                    # Never forward plugin credentials to a redirect target,
                    # even when that target is another allowlisted origin.
                    for name in ("authorization", "proxy-authorization", "cookie", "cookie2"):
                        request_headers.pop(name, None)
                    current_url = next_url
                    continue
                total = 0
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise HttpFetchDenied("HTTP request timed out")
                    connection.sock.settimeout(remaining)
                    chunk = response.read1(min(8192, response_limit + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > response_limit:
                        raise HttpFetchDenied("Response body exceeds the size limit")
                    write(chunk)
                if time.monotonic() > deadline:
                    raise HttpFetchDenied("HTTP request timed out")
                if require_success and not 200 <= response.status < 300:
                    raise HttpFetchDenied(f"HTTP request returned status {response.status}")
                return {
                    "status": response.status,
                    "headers": response_headers,
                }
            except HttpFetchDenied:
                raise
            except (OSError, http.client.HTTPException, ValueError) as exc:
                raise HttpFetchDenied("HTTPS request failed") from exc
            finally:
                if connection is not None:
                    connection.close()
        raise HttpFetchDenied("Too many redirects")


__all__ = ["HttpFetchDenied", "SafePluginHttpFetcher"]
