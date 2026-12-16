from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.plugin_store import build_plugin_store_router
from brain.app.routes.plugins import build_plugins_router
from brain.config_io import load_config, save_settings_to_yaml
from brain.config_models import PluginStoreConfig, ToolsConfig
from brain.plugin_store import (
    OFFICIAL_CATALOG_URL,
    OFFICIAL_REPOSITORY,
    PluginStore,
    PluginStoreError,
    PluginStoreUnavailable,
    parse_catalog,
    validate_official_catalog_url,
    validate_official_release_url,
)
from brain.plugins.http_fetch import HttpFetchDenied, SafePluginHttpFetcher
from brain.plugins.package import inspect_package

PUBLISHED_CATALOG = r"""
{
  "schema_version": 1,
  "store": {
    "id": "qmx-plugin-store",
    "display_name": "QMX Plugin Store",
    "catalog_revision": 2,
    "published_at": "2026-12-10T13:40:40.048527Z"
  },
  "plugins": [{
    "id": "dsh_fs_search",
    "name": "DSH File Search",
    "summary": "DSH-compatible read-only file discovery and content search with glob and grep.",
    "version": "0.1.0",
    "category": "filesystem",
    "tags": ["search", "files", "dsh"],
    "trust_tier": "sandboxed",
    "compatibility": "QMX >=2.4.0 <3.0.0 on macOS; DSH glob/grep argument and result compatibility.",
    "license": "MIT",
    "source": {
      "kind": "dsh-upstream",
      "package": "@deepseek-ai/dsh-tool-fs-search",
      "version": "0.2.3-alpha.4",
      "repository": "https://github.com/deepseek-ai/deepseek-harness",
      "commit": "da0d9842537f4ce472691d53ad9467eaa5a0b0a8",
      "path": "packages/fs/tool-fs-search"
    },
    "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
    "platforms": ["darwin"],
    "icon_url": "",
    "archive_url": "https://github.com/YYaa18/qmx-plugin-store/releases/download/dsh_fs_search-v0.1.0/dsh_fs_search-0.1.0.zip",
    "archive_sha256": "39929771c2869326cdb2a85ed2acd33d8bc3f610d6b6d28c16193b663dfa8cd1",
    "archive_size": 5581,
    "tree_sha256": "d8f25cc896d46ca0be119db1cbcec4b02d3aba54b8564e50872b8a97fb58bbac"
  }]
}
"""

RELEASE_URL = "https://github.com/YYaa18/qmx-plugin-store/releases/download/v1.2.3/demo-1.2.3.zip"


class FakeSocket:
    def __init__(self, response: bytes) -> None:
        self.response = response
        self.sent = bytearray()

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def makefile(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self.response)

    def close(self) -> None:
        pass


def http_response(status: str, *, headers: str = "", body: bytes = b"ok") -> bytes:
    return f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n".encode() + body


def package_bytes(*, plugin_id: str = "demo", version: str = "1.2.3", content: bytes = b"hello") -> bytes:
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "version": version,
        "trust_tier": "declarative",
        "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
        "permissions": {
            "allow_network": False,
            "allowed_domains": [],
            "readable_paths": [],
            "writable_paths": [],
            "host_capabilities": [],
        },
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("qmx-plugin.yaml", yaml.safe_dump(manifest))
        archive.writestr("README.md", content)
    return stream.getvalue()


def catalog_bytes(archive: bytes, *, tree_sha256: str | None = None) -> bytes:
    plugin = {
        "id": "demo",
        "name": "Demo Plugin",
        "summary": "A demo",
        "version": "1.2.3",
        "category": "productivity",
        "tags": ["demo"],
        "trust_tier": "declarative",
        "compatibility": "QMX >=2.4.0 <3.0.0 on macOS",
        "license": "MIT",
        "source": {
            "kind": "dsh-upstream",
            "package": "@deepseek-ai/dsh-tool-fs-search",
            "version": "0.2.3-alpha.4",
            "repository": "https://github.com/deepseek-ai/deepseek-harness",
            "commit": "da0d9842537f4ce472691d53ad9467eaa5a0b0a8",
            "path": "packages/fs/tool-fs-search",
        },
        "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
        "platforms": ["darwin"],
        "icon_url": "",
        "archive_url": RELEASE_URL,
        "archive_size": len(archive),
        "archive_sha256": hashlib.sha256(archive).hexdigest(),
        "tree_sha256": tree_sha256 or "b" * 64,
    }
    return json.dumps({
        "schema_version": 1,
        "store": {"id": "qmx-plugin-store", "display_name": "QMX Plugin Store", "catalog_revision": 2, "published_at": "2026-12-10T13:40:40.048527Z"},
        "plugins": [plugin],
    }).encode()


class FakeFetcher:
    def __init__(self) -> None:
        self.catalog = b""
        self.archive = b""
        self.catalog_error: Exception | None = None
        self.calls: list[str] = []
        self.download_limit = 0

    def fetch(self, url: str, **kwargs: Any) -> dict[str, Any]:
        assert url == OFFICIAL_CATALOG_URL
        self.calls.append("catalog")
        if self.catalog_error:
            raise self.catalog_error
        return {"status": 200, "headers": {}, "body_base64": base64.b64encode(self.catalog).decode()}

    def download_to_file(self, url: str, destination: Path, **kwargs: Any) -> dict[str, Any]:
        assert url == RELEASE_URL
        self.calls.append("package")
        self.download_limit = kwargs["max_body_bytes"]
        destination.write_bytes(self.archive)
        destination.chmod(0o600)
        return {"status": 200, "headers": {}}


@dataclass
class FakeRecord:
    staging_id: str = "stg_1"
    plugin_id: str = "demo"
    digest: str = "c" * 64
    total_bytes: int = 100
    permissions: dict[str, Any] | None = None
    host_version: str = "2.4.0"
    owner: str = "store:demo"
    trust_tier: str = "declarative"
    created_at: float = 1000.0
    expires_at: float = 2000.0

    def __post_init__(self) -> None:
        if self.permissions is None:
            self.permissions = {"allow_network": False}


@dataclass
class FakePreparation:
    record: FakeRecord = field(default_factory=FakeRecord)
    challenge: str = "challenge"


class FakeKernel:
    revision = 7

    def __init__(self) -> None:
        self.prepare_calls: list[tuple[Any, dict[str, Any]]] = []
        self.commit_calls: list[tuple[Any, ...]] = []
        self.plugins = [{"plugin_id": "demo", "version": "1.2.2"}]

    async def list_plugins(self) -> list[dict[str, Any]]:
        return self.plugins

    async def prepare(self, source: Path, **kwargs: Any) -> FakePreparation:
        self.prepare_calls.append((source, kwargs))
        assert source.read_bytes()
        return FakePreparation()

    async def commit(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.commit_calls.append((args, kwargs))
        return {"plugin_id": "demo", "version": "1.2.3"}


class FakeConfig:
    def redact_secrets(self, value: str) -> str:
        return value


def make_store(tmp_path: Path, *, config: PluginStoreConfig | None = None, kernel: FakeKernel | None = None) -> tuple[PluginStore, FakeFetcher, FakeKernel]:
    fetcher = FakeFetcher()
    kernel = kernel or FakeKernel()
    store = PluginStore(config or PluginStoreConfig(), kernel=kernel, root_dir=tmp_path / "cache", fetcher=fetcher, clock=lambda: 1000.0)
    store.archive = package_bytes()
    fetcher.archive = store.archive
    inspected = inspect_package(_write_archive(tmp_path / "inspect.zip", store.archive))
    fetcher.catalog = catalog_bytes(store.archive, tree_sha256=inspected.digest)
    return store, fetcher, kernel


def _write_archive(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def client_for(store: PluginStore, kernel: FakeKernel, *, remote: bool = False) -> TestClient:
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=FakeConfig(),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        plugin_kernel=kernel,
    )
    app.include_router(build_plugin_store_router(deps=deps, store=store))
    app.include_router(build_plugins_router(deps=deps))
    return TestClient(app, client=("203.0.113.1", 1234) if remote else ("testclient", 50000))


@pytest.mark.parametrize("url", [
    "https://evil.test/catalog.json",
    "http://raw.githubusercontent.com/YYaa18/qmx-plugin-store/main/catalog.json",
    OFFICIAL_CATALOG_URL + "?x=1",
])
def test_catalog_url_is_fixed(url: str) -> None:
    with pytest.raises(PluginStoreError):
        validate_official_catalog_url(url)


@pytest.mark.parametrize("url", [
    "http://github.com/YYaa18/qmx-plugin-store/releases/download/v1/demo.zip",
    "https://github.com/YYaa18/other/releases/download/v1/demo.zip",
    "https://github.com/YYaa18/qmx-plugin-store/archive/refs/tags/v1.zip",
    "https://raw.githubusercontent.com/YYaa18/qmx-plugin-store/main/plugin.zip",
    "https://github.com.evil.test/YYaa18/qmx-plugin-store/releases/download/v1/demo.zip",
    "https://user:pass@github.com/YYaa18/qmx-plugin-store/releases/download/v1/demo.zip",
    "https://github.com:8443/YYaa18/qmx-plugin-store/releases/download/v1/demo.zip",
    RELEASE_URL + "?token=x",
    RELEASE_URL + "#fragment",
])
def test_official_release_url_policy(url: str) -> None:
    with pytest.raises(PluginStoreError):
        validate_official_release_url(url)
    assert validate_official_release_url(RELEASE_URL) is None
    assert validate_official_release_url("https://release-assets.githubusercontent.com/github-production-release-asset/123?actor=1&response-content-disposition=attachment%3B%20filename%3Ddemo.zip&signature=abc") is None


def test_published_catalog_fixture_matches_live_schema() -> None:
    catalog = parse_catalog(PUBLISHED_CATALOG.encode(), max_bytes=1024 * 1024)
    plugin = catalog["plugins"][0]
    assert catalog["catalog_revision"] == 2
    assert plugin["source"]["kind"] == "dsh-upstream"
    assert plugin["source"]["version"] == "0.2.3-alpha.4"
    assert plugin["archive_url"].startswith("https://github.com/YYaa18/qmx-plugin-store/releases/download/")
    assert plugin["version"] == "0.1.0"


@pytest.mark.parametrize("mutation", [
    lambda value: value.pop("store"),
    lambda value: value.update(plugins={}),
    lambda value: value["store"].update(catalog_revision=None),
    lambda value: value["plugins"][0].update(archive_sha256="bad"),
    lambda value: value["plugins"][0].update(archive_size=-1),
    lambda value: value["plugins"][0].update(id="../bad"),
    lambda value: value["plugins"][0].update(archive_url="https://evil.test/a.zip"),
    lambda value: value["plugins"].append(dict(value["plugins"][0])),
])
def test_catalog_schema_errors(mutation: Any) -> None:
    value = json.loads(catalog_bytes(b"package"))
    mutation(value)
    with pytest.raises(PluginStoreError):
        parse_catalog(json.dumps(value).encode(), max_bytes=1024 * 1024)


def test_catalog_size_and_json_errors() -> None:
    with pytest.raises(PluginStoreError, match="size"):
        parse_catalog(b"{}", max_bytes=1)
    with pytest.raises(PluginStoreError, match="JSON"):
        parse_catalog(b"not-json", max_bytes=1024)


@pytest.mark.asyncio
async def test_catalog_cache_ttl_private_files_and_offline_fallback(tmp_path: Path) -> None:
    store, fetcher, _ = make_store(tmp_path)
    first = await store.catalog_response()
    (tmp_path / "cache").chmod(0o755)
    cache = tmp_path / "cache" / "catalog.json"
    cache.chmod(0o644)
    second = await store.catalog_response()
    assert first["store"]["from_cache"] is False
    assert first["store"]["fetched_at"] == "1970-01-01T00:16:40Z"
    assert first["store"]["catalog_revision"] == 2
    assert "archive_url" not in first["plugins"][0]
    assert first["plugins"][0]["source"]["kind"] == "dsh-upstream"
    assert first["plugins"][0]["source"]["repository"] == "https://github.com/deepseek-ai/deepseek-harness"
    assert second["store"]["from_cache"] is True
    assert second["store"]["fetched_at"] == "1970-01-01T00:16:40Z"
    assert second["plugins"][0]["installed_version"] == "1.2.2"
    assert second["plugins"][0]["update_available"] is True
    assert len(fetcher.calls) == 1
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "cache").stat().st_mode) == 0o700

    fetcher.catalog_error = HttpFetchDenied("offline")
    stale = await store.catalog_response(force=True)
    assert stale["store"]["from_cache"] is True
    assert stale["store"]["fetched_at"] == "1970-01-01T00:16:40Z"
    assert (await store.get_catalog())["fetched_at"] == 1000.0

    store.config.cache_ttl_sec = 0
    await store.catalog_response()
    assert len(fetcher.calls) == 3


@pytest.mark.asyncio
async def test_offline_without_cache_fails(tmp_path: Path) -> None:
    store, fetcher, _ = make_store(tmp_path)
    fetcher.catalog_error = HttpFetchDenied("offline")
    with pytest.raises(PluginStoreUnavailable):
        await store.get_catalog()


@pytest.mark.asyncio
async def test_corrupt_cache_is_ignored(tmp_path: Path) -> None:
    store, _, _ = make_store(tmp_path)
    root = tmp_path / "cache"
    root.mkdir()
    (root / "catalog.json").write_text("broken")
    result = await store.get_catalog()
    assert result["from_cache"] is False


@pytest.mark.asyncio
async def test_ssrf_dns_rejected_before_connection(tmp_path: Path) -> None:
    store, _, _ = make_store(tmp_path)
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("raw.githubusercontent.com",), allow_network=True,
        resolver=lambda *_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
        connection_factory=lambda *_: pytest.fail("must not connect"),
    )
    store._fetcher = fetcher
    with pytest.raises(PluginStoreUnavailable):
        await store.get_catalog()


@pytest.mark.asyncio
async def test_cross_repository_redirect_rejected_before_second_dns(tmp_path: Path) -> None:
    store, _, _ = make_store(tmp_path)
    await store.get_catalog()  # prime catalog; the policy under test is the package redirect
    dns_calls: list[str] = []

    def resolve(host: str, port: int) -> list[tuple[Any, ...]]:
        dns_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("github.com", "release-assets.githubusercontent.com"), allow_network=True,
        resolver=resolve,
        connection_factory=lambda *_: FakeSocket(http_response("302 Found", headers="Location: https://github.com/YYaa18/other/releases/download/v1/a.zip\r\n")),
        url_policy=validate_official_release_url,
    )
    store._fetcher = fetcher
    with pytest.raises(PluginStoreError):
        await store.prepare("demo", "1.2.3")
    assert dns_calls == ["github.com"]


@pytest.mark.asyncio
async def test_catalog_oversize_rejected(tmp_path: Path) -> None:
    store, _, _ = make_store(tmp_path, config=PluginStoreConfig(max_catalog_bytes=32))
    with pytest.raises(PluginStoreUnavailable):
        await store.get_catalog()


@pytest.mark.asyncio
async def test_streaming_download_oversize_removes_temp_file(tmp_path: Path) -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("github.com",), allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=lambda *_: FakeSocket(http_response("200 OK", body=b"12345")),
    )
    destination = tmp_path / "package.zip"
    with pytest.raises(HttpFetchDenied, match="size"):
        fetcher.download_to_file(RELEASE_URL, destination, max_body_bytes=4)
    assert not destination.exists()


def test_streaming_download_and_official_redirect(tmp_path: Path) -> None:
    sockets: list[FakeSocket] = []

    def connect(host: str, port: int, address: str, timeout: float) -> FakeSocket:
        if host == "github.com":
            response = http_response("302 Found", headers="Location: https://release-assets.githubusercontent.com/github-production-release-asset/123?actor=1&response-content-disposition=attachment%3B%20filename%3Ddemo.zip&signature=abc\r\n")
        else:
            assert host == "release-assets.githubusercontent.com"
            response = http_response("200 OK", body=b"package")
        sock = FakeSocket(response)
        sockets.append(sock)
        return sock

    fetcher = SafePluginHttpFetcher(
        allowed_domains=("github.com", "release-assets.githubusercontent.com"), allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=connect,
        url_policy=validate_official_release_url,
    )
    destination = tmp_path / "package.zip"
    result = fetcher.download_to_file(RELEASE_URL, destination, max_body_bytes=7)
    assert result["status"] == 200
    assert destination.read_bytes() == b"package"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert len(sockets) == 2


def test_fake_ip_opt_in_is_scoped_to_benchmarking_range(tmp_path: Path) -> None:
    def resolver(address: str) -> Any:
        return lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    strict = SafePluginHttpFetcher(
        allowed_domains=("github.com",), allow_network=True,
        resolver=resolver("198.18.0.1"),
        connection_factory=lambda *_: FakeSocket(http_response("200 OK")),
    )
    assert strict.allow_fake_ip is False
    with pytest.raises(HttpFetchDenied, match="non-public"):
        strict.fetch(RELEASE_URL)

    for address in ("198.18.0.0", "198.18.0.1", "198.19.255.255"):
        opted_in = SafePluginHttpFetcher(
            allowed_domains=("github.com",), allow_network=True,
            resolver=resolver(address), allow_fake_ip=True,
            connection_factory=lambda *_: FakeSocket(http_response("200 OK")),
        )
        assert opted_in.fetch(RELEASE_URL)["status"] == 200

    for address in ("192.0.2.1", "10.0.0.1", "127.0.0.1", "169.254.169.254"):
        opted_in = SafePluginHttpFetcher(
            allowed_domains=("github.com",), allow_network=True,
            resolver=resolver(address), allow_fake_ip=True,
            connection_factory=lambda *_: pytest.fail("non-benchmarking addresses must not connect"),
        )
        with pytest.raises(HttpFetchDenied, match="non-public"):
            opted_in.fetch(RELEASE_URL)

    store = PluginStore(PluginStoreConfig(), kernel=FakeKernel(), root_dir=tmp_path / "cache")
    assert store._http().allow_fake_ip is True
    assert store._http(package=True).allow_fake_ip is True


def test_fetch_preserves_error_status_but_download_rejects_it(tmp_path: Path) -> None:
    fetcher = SafePluginHttpFetcher(
        allowed_domains=("github.com",), allow_network=True,
        resolver=lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        connection_factory=lambda *_: FakeSocket(http_response("404 Not Found", body=b"missing")),
    )
    result = fetcher.fetch(RELEASE_URL)
    assert result["status"] == 404
    assert base64.b64decode(result["body_base64"]) == b"missing"
    destination = tmp_path / "package.zip"
    with pytest.raises(HttpFetchDenied, match="404"):
        fetcher.download_to_file(RELEASE_URL, destination, max_body_bytes=100)
    assert not destination.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["size", "hash", "tree"])
async def test_package_integrity_failures(tmp_path: Path, mode: str) -> None:
    store, fetcher, kernel = make_store(tmp_path)
    if mode == "size":
        fetcher.archive += b"extra"
    elif mode == "hash":
        fetcher.archive = package_bytes(content=b"tampered")
        fetcher.catalog = catalog_bytes(store.archive, tree_sha256="b" * 64)
        fetcher.catalog = json.loads(fetcher.catalog)
        fetcher.catalog["plugins"][0]["archive_sha256"] = "0" * 64
        fetcher.catalog = json.dumps(fetcher.catalog).encode()
    else:
        fetcher.catalog = catalog_bytes(store.archive, tree_sha256="0" * 64)
    with pytest.raises(PluginStoreError, match="size|SHA-256"):
        await store.prepare("demo", "1.2.3")
    assert not kernel.prepare_calls
    assert not list((tmp_path / "cache").glob(".download-*"))


@pytest.mark.asyncio
async def test_prepare_allows_expansion_up_to_package_limit(tmp_path: Path) -> None:
    store, fetcher, kernel = make_store(tmp_path)
    content = b"".join(hashlib.sha256(str(index).encode()).digest() for index in range(250)) + b"0123456789abcdef" * 100
    expanded = package_bytes(content=content)
    assert len(expanded) < len(content)
    inspected = inspect_package(_write_archive(tmp_path / "expanded.zip", expanded))
    store.archive = expanded
    fetcher.archive = expanded
    fetcher.catalog = catalog_bytes(expanded, tree_sha256=inspected.digest)
    result = await store.prepare("demo", "1.2.3")
    assert result["staging"]["plugin_id"] == "demo"
    assert len(kernel.prepare_calls) == 1


@pytest.mark.asyncio
async def test_unknown_plugin_or_version_rejected(tmp_path: Path) -> None:
    store, fetcher, _ = make_store(tmp_path)
    with pytest.raises(PluginStoreError):
        await store.prepare("missing", "1.2.3")
    with pytest.raises(PluginStoreError):
        await store.prepare("demo", "9.9.9")
    assert "package" not in fetcher.calls


@pytest.mark.asyncio
async def test_prepare_preserves_manifest_permissions_and_commit_payload(tmp_path: Path) -> None:
    store, _, kernel = make_store(tmp_path)
    client = client_for(store, kernel)
    response = client.post("/api/plugin-store/prepare", json={"plugin_id": "demo", "version": "1.2.3"})
    assert response.status_code == 200, response.text
    payload = response.json()
    source, kwargs = kernel.prepare_calls[0]
    assert not source.exists()  # staging copied the package before cleanup
    assert kwargs == {"owner": "store:demo"}
    assert payload["staging"]["owner"] == "store:demo"
    assert payload["staging"]["permissions"] == {"allow_network": False}
    assert payload["challenge"] == "challenge"
    assert payload["revision"] == 7
    assert payload["store"]["id"] == "qmx-plugin-store"
    assert payload["store"]["source"]["package"] == "@deepseek-ai/dsh-tool-fs-search"
    assert payload["store"]["source"]["version"] == "0.2.3-alpha.4"

    commit = client.post("/api/plugins/commit", json={
        "staging_id": payload["staging"]["staging_id"],
        "challenge": payload["challenge"],
        "digest": payload["staging"]["pkg_sha256"],
        "permissions": payload["staging"]["permissions"],
        "host_version": payload["staging"]["host_version"],
        "owner": payload["staging"]["owner"],
    })
    assert commit.status_code == 200
    assert commit.json()["plugin"]["version"] == "1.2.3"


def test_api_contract_validation_and_loopback(tmp_path: Path) -> None:
    store, _, kernel = make_store(tmp_path)
    client = client_for(store, kernel)
    response = client.get("/api/plugin-store/catalog")
    assert response.status_code == 200
    assert set(response.json()) == {"status", "store", "plugins"}
    assert set(response.json()["plugins"][0]) >= {
        "id", "name", "summary", "version", "category", "tags", "trust_tier", "compatibility", "license", "source",
        "engines", "platforms", "icon_url", "archive_size", "archive_sha256", "tree_sha256", "installed_version", "update_available",
    }
    assert client.post("/api/plugin-store/refresh").status_code == 200
    assert client.post("/api/plugin-store/prepare", json={}).status_code == 422
    assert client.post("/api/plugin-store/prepare", json={"plugin_id": "../bad", "version": "1.2.3"}).status_code == 422
    assert client.post("/api/plugin-store/prepare", json={"plugin_id": "demo", "version": "1.2.3", "url": "https://evil.test"}).status_code == 200
    remote = client_for(store, kernel, remote=True)
    assert remote.get("/api/plugin-store/catalog").status_code == 403
    assert remote.post("/api/plugin-store/refresh").status_code == 403
    assert remote.post("/api/plugin-store/prepare", json={"plugin_id": "demo", "version": "1.2.3"}).status_code == 403


def test_store_config_and_loader(tmp_path: Path) -> None:
    defaults = ToolsConfig().plugin_store
    assert defaults.enabled and defaults.cache_ttl_sec == 3600
    with pytest.raises(ValueError):
        PluginStoreConfig(max_package_bytes=0)
    path = tmp_path / "config.yaml"
    path.write_text("tools:\n  plugin_store:\n    enabled: false\n    cache_ttl_sec: 12\n    max_catalog_bytes: 2048\n    max_package_bytes: 4096\n")
    config = load_config(path)
    assert config.tools.plugin_store == PluginStoreConfig(False, 12, 2048, 4096)
    updated = save_settings_to_yaml({"plugin_store": {"enabled": True, "cache_ttl_sec": 20}}, config_path=path)
    assert updated.tools.plugin_store == PluginStoreConfig(True, 20, 2048, 4096)
