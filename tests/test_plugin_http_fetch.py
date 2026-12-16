from __future__ import annotations

import base64
import io
import socket

import pytest

from brain.plugins.http_fetch import HttpFetchDenied, SafePluginHttpFetcher


class FakeSocket:
    def __init__(self, response: bytes) -> None:
        self.response = response
        self.sent = bytearray()
        self.closed = False

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def makefile(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self.response)

    def close(self) -> None:
        self.closed = True


def response(status: str, *, headers: str = "", body: bytes = b"ok") -> bytes:
    return (
        f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n".encode()
        + body
    )


def test_exact_domain_https_and_pinned_public_ip() -> None:
    sockets: list[FakeSocket] = []

    def connect(host: str, port: int, address: str, timeout: float) -> FakeSocket:
        assert (host, port, address) == ("api.example.com", 443, "93.184.216.34")
        sock = FakeSocket(response("200 OK", body=b"hello"))
        sockets.append(sock)
        return sock

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=connect,
    )
    result = fetcher.fetch("https://api.example.com/v1", method="POST", body="x")
    assert result["status"] == 200
    assert base64.b64decode(result["body_base64"]) == b"hello"
    assert b"Host: api.example.com:443\r\n" in sockets[0].sent
    assert b"POST /v1 HTTP/1.1" in sockets[0].sent


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com/",
        "https://evil.example/",
        "https://api.example.com.evil.test/",
        "https://api.example.com:8443/",
        "https://api.example.com@evil.test/",
        "https://user:pass@api.example.com/",
        "https://127.0.0.1/",
        "https://localhost/",
        "https://[::1]/",
    ],
)
def test_rejects_url_policy_violations_before_dns(url: str) -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda *_: pytest.fail("DNS must not run for a policy violation"),
    )
    with pytest.raises(HttpFetchDenied):
        fetcher.fetch(url)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1"],
)
def test_rejects_non_public_dns_answers(address: str) -> None:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda host, port: [(family, socket.SOCK_STREAM, 6, "", (address, port))],
    )
    with pytest.raises(HttpFetchDenied):
        fetcher.fetch("https://api.example.com/")


def test_mixed_dns_answers_fail_closed() -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda host, port: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ],
    )
    with pytest.raises(HttpFetchDenied):
        fetcher.fetch("https://api.example.com/")


def test_no_network_permission_denies_even_with_domains() -> None:
    fetcher = SafePluginHttpFetcher(allowed_domains=("api.example.com",), allow_network=False)
    with pytest.raises(HttpFetchDenied):
        fetcher.fetch("https://api.example.com/")


def test_redirect_is_revalidated_and_credentials_are_not_forwarded() -> None:
    sockets: list[FakeSocket] = []

    def connect(host: str, port: int, address: str, timeout: float) -> FakeSocket:
        sock = FakeSocket(response("302 Found", headers="Location: http://127.0.0.1/admin\r\n"))
        sockets.append(sock)
        return sock

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=connect,
    )
    with pytest.raises(HttpFetchDenied):
        fetcher.fetch("https://api.example.com/", headers={"Authorization": "Bearer plugin-secret"})
    assert len(sockets) == 1


def test_allowed_redirect_revalidates_dns_and_drops_auth() -> None:
    sockets: list[FakeSocket] = []

    def connect(host: str, port: int, address: str, timeout: float) -> FakeSocket:
        body = response("302 Found", headers="Location: https://other.example.com/next\r\n") if host == "api.example.com" else response("200 OK", body=b"next")
        sock = FakeSocket(body)
        sockets.append(sock)
        return sock

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com", "other.example.com"),
        allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=connect,
    )
    result = fetcher.fetch(
        "https://api.example.com/",
        headers={"Authorization": "Bearer plugin-secret", "Cookie": "plugin-cookie"},
    )
    assert base64.b64decode(result["body_base64"]) == b"next"
    assert b"Authorization:" not in sockets[1].sent
    assert b"Cookie:" not in sockets[1].sent


def test_response_body_is_bounded() -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        max_body_bytes=4,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=lambda *_: FakeSocket(response("200 OK", body=b"12345")),
    )
    with pytest.raises(HttpFetchDenied, match="body"):
        fetcher.fetch("https://api.example.com/")


def test_redirect_limit_and_transport_header_policy() -> None:
    sockets: list[FakeSocket] = []

    def connect(*_) -> FakeSocket:
        sock = FakeSocket(response("302 Found", headers="Location: https://api.example.com/again\r\n"))
        sockets.append(sock)
        return sock

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        max_redirects=1,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=connect,
    )
    with pytest.raises(HttpFetchDenied, match="redirects"):
        fetcher.fetch("https://api.example.com/")
    assert len(sockets) == 2
    with pytest.raises(HttpFetchDenied, match="Transport-controlled"):
        fetcher.fetch("https://api.example.com/", headers={"Host": "evil.test"})


def test_explicit_nonstandard_https_port_and_dns_failure() -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        allowed_ports=(8443,),
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=lambda host, port, *_: FakeSocket(response("200 OK")),
    )
    assert fetcher.fetch("https://api.example.com:8443/")["status"] == 200

    failing = SafePluginHttpFetcher(
        allowed_domains=("api.example.com",),
        allow_network=True,
        resolver=lambda *_: (_ for _ in ()).throw(socket.gaierror("no dns")),
    )
    with pytest.raises(HttpFetchDenied, match="DNS"):
        failing.fetch("https://api.example.com/")
