from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Dict, Optional

import pytest

from brain.config_models import AppConfig, WikiConfig
from brain.keychain import is_keychain_sentinel
from brain.model_config_store import ModelConfigStore
from brain.sheet.store import SheetStore
from brain.wiki.store import WikiStore


class _MemoryKeychain:
    def __init__(self) -> None:
        self.items: Dict[str, str] = {}

    def is_available(self) -> bool:
        return True

    def get_secret(self, account: str) -> Optional[str]:
        return self.items.get(account)

    def set_secret(self, account: str, secret: str) -> bool:
        self.items[account] = secret
        return True

    def delete_secret(self, account: str) -> bool:
        return self.items.pop(account, None) is not None


def test_keychain_stores_sentinel_and_migrates_plaintext(tmp_path: Path) -> None:
    db_path = tmp_path / "models.db"
    # 1. Start without Keychain to simulate legacy plaintext SQLite row
    legacy_store = ModelConfigStore(db_path)
    legacy_store.initialize()
    legacy_store.apply_provider_patch({"stepfun": {"api_key": "sk-legacy-plain-123"}})
    assert legacy_store.provider("stepfun")["api_key"] == "sk-legacy-plain-123"

    # 2. Re-initialize with Keychain enabled -> auto-migrates plaintext into Keychain
    kc = _MemoryKeychain()
    kc_store = ModelConfigStore(db_path, keychain_backend=kc)
    kc_store.initialize()

    assert kc.items["stepfun"] == "sk-legacy-plain-123"
    with kc_store._connect() as conn:
        raw_col = conn.execute(
            "SELECT api_key FROM providers WHERE provider_id='stepfun'"
        ).fetchone()[0]
    assert is_keychain_sentinel(raw_col)
    assert "sk-legacy-plain-123" not in raw_col

    # 3. Transparent read & apply_to_config resolves the real secret
    assert kc_store.provider("stepfun")["api_key"] == "sk-legacy-plain-123"
    cfg = kc_store.apply_to_config(AppConfig())
    assert cfg.providers["stepfun"].api_key == "sk-legacy-plain-123"

    # 4. Writing a new custom provider key stores sentinel and deleting removes Keychain item
    kc_store.apply_provider_patch(
        {"custom_demo": {"label": "Demo", "base_url": "https://example.com/v1", "api_key": "sk-custom-999"}}
    )
    assert kc.items["custom_demo"] == "sk-custom-999"
    kc_store.apply_provider_patch({"custom_demo": {"delete": True}})
    assert "custom_demo" not in kc.items


@pytest.mark.asyncio
async def test_wiki_and_sheet_trash_list_restore_and_purge(tmp_path: Path) -> None:
    wiki = WikiStore(WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    created_doc = await wiki.create_page("季度规划", kind="doc", markdown="# 季度规划\n\n核心目标")
    await wiki.delete_page(created_doc["path"])

    trash_docs = wiki.list_trash()
    assert len(trash_docs) == 1
    assert trash_docs[0]["title"] == "季度规划"

    restored_doc = await wiki.restore_from_trash(trash_docs[0]["trash_name"])
    assert restored_doc["restored"] is True
    assert restored_doc["path"].startswith("docs/")
    assert wiki.list_trash() == []

    # Delete again and purge
    await wiki.delete_page(restored_doc["path"])
    assert len(wiki.list_trash()) == 1
    purged = wiki.purge_trash()
    assert purged["purged"] == 1
    assert wiki.list_trash() == []

    # Smart Table trash round-trip
    sheets = SheetStore(tmp_path / "wiki" / "sheets")
    table = sheets.create_empty_table("预算清单")
    sheets.delete_table(table.path)

    trash_sheets = sheets.list_trash()
    assert len(trash_sheets) == 1
    assert trash_sheets[0]["title"] == "预算清单"

    restored_sheet = sheets.restore_from_trash(trash_sheets[0]["trash_name"])
    assert restored_sheet["restored"] is True
    assert restored_sheet["path"].endswith(".qtable.json")
    assert sheets.list_trash() == []

    sheets.delete_table(restored_sheet["path"])
    assert sheets.purge_trash()["purged"] == 1
    assert sheets.list_trash() == []


def test_macos_keychain_delete_secret_is_idempotent_on_item_not_found(monkeypatch) -> None:
    import subprocess
    from brain.keychain import MacOSKeychainBackend

    backend = MacOSKeychainBackend(service="com.qimingxing.plugin-secret")
    monkeypatch.setattr(backend, "is_available", lambda: True)

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "", ""),
    )
    assert backend.delete_secret("demo:api_token") is True

    # Exit code 44 = errSecItemNotFound (unconfigured secret field during plugin uninstall).
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 44, "", "security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain."
        ),
    )
    assert backend.delete_secret("demo:api_token") is True

    # Genuine Keychain errors must still fail closed.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 36, "", "security: Keychain locked"),
    )
    assert backend.delete_secret("demo:api_token") is False
