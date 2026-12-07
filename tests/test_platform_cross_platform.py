from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from brain.keychain import (
    MacOSKeychainBackend,
    NoopKeychainBackend,
    WindowsDPAPICredentialBackend,
    build_default_keychain_backend,
    delete_provider_key,
    is_keychain_sentinel,
    resolve_provider_key,
    store_provider_key,
)
from brain.platform import (
    MacOSLocalAdapter,
    NoopPlatformAdapter,
    WindowsLocalAdapter,
    build_default_local_adapter,
    build_desktop_action_command,
    build_windows_desktop_action_command,
    detached_popen_kwargs,
    get_app_data_dir,
    get_default_credentials_dir,
    get_default_logs_dir,
    get_default_oauth_dir,
    get_default_wiki_dir,
)
from brain.platform.process import (
    WIN_CREATE_NEW_PROCESS_GROUP,
    WIN_CREATE_NO_WINDOW,
    WIN_DETACHED_PROCESS,
)


def test_cross_platform_paths_resolve_per_os(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"

    # macOS
    assert get_app_data_dir(platform="darwin", home=fake_home) == (
        fake_home / "Library" / "Application Support" / "Qimingxing"
    )
    assert get_default_wiki_dir(platform="darwin", env={}) == "~/Library/Application Support/Qimingxing/wiki"
    assert get_default_logs_dir(platform="darwin", home=fake_home) == (
        fake_home / "Library" / "Logs" / "Qimingxing"
    )

    # Windows (%APPDATA% primary, %LOCALAPPDATA% fallback, AppData/Roaming default)
    appdata = tmp_path / "AppData" / "Roaming"
    assert get_app_data_dir(
        platform="win32", env={"APPDATA": str(appdata)}, home=fake_home
    ) == (appdata / "Qimingxing")
    assert get_default_oauth_dir(
        platform="win32", env={"APPDATA": str(appdata)}, home=fake_home
    ) == (appdata / "Qimingxing" / "mcp_oauth")
    assert get_default_credentials_dir(
        platform="win32", env={"APPDATA": str(appdata)}, home=fake_home
    ) == (appdata / "Qimingxing" / "credentials")
    assert get_default_logs_dir(
        platform="win32", env={"APPDATA": str(appdata)}, home=fake_home
    ) == (appdata / "Qimingxing" / "logs")
    assert get_default_wiki_dir(
        platform="win32", env={"APPDATA": str(appdata)}, home=fake_home
    ) == str(appdata / "Qimingxing" / "wiki")
    assert get_app_data_dir(platform="win32", env={}, home=fake_home) == (
        fake_home / "AppData" / "Roaming" / "Qimingxing"
    )

    # Linux (XDG_DATA_HOME)
    xdg = tmp_path / "xdg"
    assert get_app_data_dir(
        platform="linux", env={"XDG_DATA_HOME": str(xdg)}, home=fake_home
    ) == (xdg / "qimingxing")


def test_desktop_action_command_and_adapter_factory_dispatch() -> None:
    assert isinstance(build_default_local_adapter("darwin"), MacOSLocalAdapter)
    assert isinstance(build_default_local_adapter("win32"), WindowsLocalAdapter)
    assert isinstance(build_default_local_adapter("linux"), NoopPlatformAdapter)

    # macOS vs Windows vs Linux command builders
    mac_argv, mac_bg = build_desktop_action_command("reveal", "/tmp/a.txt", platform="darwin")
    assert mac_argv == ["open", "-R", "/tmp/a.txt"]
    assert mac_bg is False

    win_reveal, win_reveal_bg = build_desktop_action_command(
        "reveal", r"C:\Users\demo\report.pdf", platform="win32"
    )
    assert win_reveal == ["explorer.exe", r"/select,C:\Users\demo\report.pdf"]
    assert win_reveal_bg is True

    win_copy, win_copy_bg = build_windows_desktop_action_command(
        "copy_file", r"C:\Users\O'Brien\notes.txt"
    )
    assert win_copy[0] == "powershell.exe"
    assert win_copy_bg is False
    assert "Set-Clipboard -LiteralPath 'C:\\Users\\O''Brien\\notes.txt'" in win_copy[-1]

    linux_argv, linux_bg = build_desktop_action_command(
        "reveal", "/tmp/folder/file.txt", platform="linux"
    )
    assert linux_argv == ["xdg-open", "/tmp/folder"]
    assert linux_bg is True


def test_detached_popen_kwargs_per_os() -> None:
    assert detached_popen_kwargs(platform="darwin") == {"start_new_session": True}
    assert detached_popen_kwargs(platform="linux") == {"start_new_session": True}
    win_kwargs = detached_popen_kwargs(platform="win32")
    assert "start_new_session" not in win_kwargs
    assert win_kwargs["creationflags"] == (
        WIN_CREATE_NEW_PROCESS_GROUP | WIN_DETACHED_PROCESS | WIN_CREATE_NO_WINDOW
    )


@pytest.mark.asyncio
async def test_windows_local_adapter_capabilities_and_isolation() -> None:
    calls: List[Tuple[List[str], float]] = []
    popen_calls: List[Tuple[List[str], Dict[str, Any]]] = []

    async def fake_runner(argv: Sequence[str], timeout_sec: float) -> Tuple[int, str, str]:
        argv_list = list(argv)
        calls.append((argv_list, timeout_sec))
        cmd = argv_list[-1]
        if "Get-Clipboard" in cmd:
            return 0, "hello windows clipboard", ""
        if "Shell.Application" in cmd:
            return 0, '["C:\\\\Users\\\\demo\\\\a.txt","C:\\\\Users\\\\demo\\\\b.pdf"]', ""
        if "Set-Clipboard" in cmd:
            return 0, "", ""
        return 1, "", "unexpected"

    def fake_popen(argv: List[str], **kwargs: Any) -> object:
        popen_calls.append((list(argv), kwargs))
        return object()

    adapter = WindowsLocalAdapter(runner=fake_runner, popen_fn=fake_popen)

    # 1. clipboard.read
    clip = await adapter.invoke("clipboard.read", {})
    assert clip.ok is True
    assert clip.data["text"] == "hello windows clipboard"

    # 2. desktop.get_selection
    sel = await adapter.invoke("desktop.get_selection", {})
    assert sel.ok is True
    assert sel.data["paths"] == [r"C:\Users\demo\a.txt", r"C:\Users\demo\b.pdf"]

    # 3. desktop.action (background reveal + foreground copy_file)
    rev = await adapter.invoke(
        "desktop.action", {"action": "reveal", "path": r"C:\Users\demo\a.txt"}
    )
    assert rev.ok is True
    assert popen_calls[-1][0] == ["explorer.exe", r"/select,C:\Users\demo\a.txt"]
    assert "creationflags" in popen_calls[-1][1]

    cp = await adapter.invoke(
        "desktop.action", {"action": "copy_file", "path": r"C:\Users\demo\a.txt"}
    )
    assert cp.ok is True

    # 4. Unsupported Apple-only capability degrades cleanly
    notes = await adapter.invoke("notes.search", {"query": "test"})
    assert notes.ok is False
    assert notes.error_code == "not_supported"

    # 5. Invalid desktop.action args
    bad = await adapter.invoke("desktop.action", {"action": "delete_all", "path": "x"})
    assert bad.ok is False
    assert bad.error_code == "invalid_args"


def test_windows_dpapi_credential_backend_and_factory(tmp_path: Path) -> None:
    assert isinstance(build_default_keychain_backend("darwin"), MacOSKeychainBackend)
    assert isinstance(build_default_keychain_backend("win32"), WindowsDPAPICredentialBackend)
    assert isinstance(build_default_keychain_backend("linux"), NoopKeychainBackend)

    # Deterministic mock DPAPI transform (XOR 0x5A) verifies blob is never plaintext on disk
    def fake_protect(data: bytes) -> bytes:
        return b"DPAPI:" + bytes(b ^ 0x5A for b in data)

    def fake_unprotect(blob: bytes) -> bytes:
        assert blob.startswith(b"DPAPI:")
        return bytes(b ^ 0x5A for b in blob[6:])

    backend = WindowsDPAPICredentialBackend(
        storage_dir=tmp_path / "creds",
        protect_fn=fake_protect,
        unprotect_fn=fake_unprotect,
    )
    assert backend.is_available() is True

    stored = store_provider_key("deepseek", "sk-secret-win-1234", backend=backend)
    assert is_keychain_sentinel(stored)
    assert stored == "keychain:deepseek"

    # Disk file must NOT contain plaintext secret
    blob_file = tmp_path / "creds" / "deepseek.dpapi"
    assert blob_file.is_file()
    assert b"sk-secret-win-1234" not in blob_file.read_bytes()

    # Round-trip resolve & delete
    assert resolve_provider_key("deepseek", stored, backend=backend) == "sk-secret-win-1234"
    assert delete_provider_key("deepseek", backend=backend) is True
    assert not blob_file.exists()
    assert resolve_provider_key("deepseek", stored, backend=backend) == ""
