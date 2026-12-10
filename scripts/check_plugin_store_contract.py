#!/usr/bin/env python3
"""Validate the live official DSH plugin store against the current host contract."""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from brain.config_models import PluginStoreConfig
from brain.plugin_store import PluginStore
from brain.plugins.package import inspect_package


class _ContractKernel:
    revision = 0

    async def list_plugins(self) -> list[dict[str, Any]]:
        return []

    async def prepare(self, source: str, *, owner: str) -> Any:
        inspected = inspect_package(source)
        return SimpleNamespace(
            record=SimpleNamespace(
                staging_id="contract-only",
                plugin_id=Path(source).stem,
                digest=inspected.digest,
                total_bytes=inspected.total_bytes,
                permissions={},
                host_version="contract",
                owner=owner,
                trust_tier="sandboxed",
                created_at=0.0,
                expires_at=0.0,
            ),
            challenge="contract-only",
        )


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="qmx-store-contract-") as temporary:
        store = PluginStore(
            PluginStoreConfig(),
            kernel=_ContractKernel(),
            root_dir=Path(temporary),
        )
        catalog = await store.catalog_response(force=True)
        checked: list[dict[str, Any]] = []
        for plugin in catalog["plugins"]:
            internal = next(
                item
                for item in (await store.get_catalog())["catalog"]["plugins"]
                if item["id"] == plugin["id"]
            )
            prepared = await store.prepare(plugin["id"], plugin["version"])
            checked.append({
                "id": plugin["id"],
                "version": plugin["version"],
                "archive_sha256": internal["archive_sha256"],
                "tree_sha256": prepared["staging"]["pkg_sha256"],
            })
        print(json.dumps({
            "status": "ok",
            "catalog_revision": catalog["store"]["catalog_revision"],
            "checked": checked,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
