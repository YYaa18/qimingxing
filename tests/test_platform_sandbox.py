from __future__ import annotations

import sys
from pathlib import Path

import pytest

from brain.config import AppConfig, ShellToolConfig
from brain.platform.sandbox import (
    MacOSSeatbeltSandbox,
    NoopSandboxProvider,
    SandboxPolicy,
    SandboxUnavailableError,
    WindowsSandboxProvider,
    build_sanitized_env,
    compile_sbpl_profile,
    resolve_sandbox_provider,
)
from brain.tools.base import ToolExecutionContext
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate


def test_build_sanitized_env_strips_host_secrets() -> None:
    policy = SandboxPolicy(
        cwd="/tmp",
        env_overrides=(("QMX_TEST_FLAG", "1"),),
    )
    env = build_sanitized_env(
        policy,
        base_env={
            "PATH": "/usr/bin:/bin",
            "HOME": "/Users/tester",
            "OPENAI_API_KEY": "sk-secret",
            "DEEPSEEK_API_KEY": "ds-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GITHUB_TOKEN": "ghp-secret",
            "CUSTOM_RANDOM": "drop-me",
        },
    )
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/Users/tester"
    assert env["QMX_TEST_FLAG"] == "1"
    for forbidden in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "CUSTOM_RANDOM"):
        assert forbidden not in env


def test_compile_sbpl_profile_shell_and_strict_exec(tmp_path: Path) -> None:
    writable = tmp_path / "out"
    writable.mkdir()
    denied = tmp_path / "secret"
    denied.mkdir()

    shell_policy = SandboxPolicy(
        cwd=str(tmp_path),
        mode="shell",
        writable_paths=(str(writable),),
        denied_paths=(str(denied),),
        allow_network=False,
    )
    sbpl = compile_sbpl_profile(shell_policy)
    assert "(allow default)" in sbpl
    assert "(deny file-write*)" in sbpl
    assert "(deny network*)" in sbpl
    assert f'(allow file-write* (subpath "{writable.resolve()}"))' in sbpl
    assert f'(deny file-read* (subpath "{denied.resolve()}"))' in sbpl

    strict_policy = SandboxPolicy(
        cwd=str(tmp_path),
        mode="strict_exec",
        executable_path=sys.executable,
        readable_paths=(str(tmp_path),),
        writable_paths=(str(writable),),
        allow_network=False,
    )
    strict_sbpl = compile_sbpl_profile(strict_policy)
    assert "(deny default)" in strict_sbpl
    assert "(allow process-exec" in strict_sbpl
    assert "(deny network*)" in strict_sbpl

    bad_policy = SandboxPolicy(cwd=str(tmp_path), mode="shell", writable_paths=("/tmp/bad\npath",))
    with pytest.raises(ValueError, match="control characters"):
        compile_sbpl_profile(bad_policy)


def test_windows_provider_fail_closed_and_fallback() -> None:
    strict_policy = SandboxPolicy(cwd="C:\\work", strict_enforcement=True)
    with pytest.raises(SandboxUnavailableError):
        resolve_sandbox_provider(strict_policy, platform_name="win32")

    win = WindowsSandboxProvider()
    assert win.is_available() is False
    assert win.capabilities().filesystem_write_isolation is False

    relaxed_policy = SandboxPolicy(cwd="C:\\work", strict_enforcement=False)
    fallback = resolve_sandbox_provider(relaxed_policy, platform_name="win32")
    assert isinstance(fallback, NoopSandboxProvider)


@pytest.mark.asyncio
async def test_noop_rejects_strict_enforcement(tmp_path: Path) -> None:
    noop = NoopSandboxProvider()
    strict_policy = SandboxPolicy(cwd=str(tmp_path), strict_enforcement=True)
    with pytest.raises(SandboxUnavailableError):
        await noop.execute_shell("echo hi", strict_policy)


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt integration test requires darwin + /usr/bin/sandbox-exec",
)
async def test_macos_seatbelt_enforces_write_and_network_isolation(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "allowed"
    forbidden_dir = tmp_path / "forbidden"
    allowed_dir.mkdir()
    forbidden_dir.mkdir()

    provider = MacOSSeatbeltSandbox()
    policy = SandboxPolicy(
        cwd=str(allowed_dir),
        mode="shell",
        writable_paths=(str(allowed_dir),),
        allow_network=False,
        timeout_sec=10,
    )

    # 1. Writing inside writable_paths succeeds
    ok_res = await provider.execute_shell("echo sandbox_ok > ok.txt", policy)
    assert ok_res.exit_code == 0
    assert ok_res.backend_name == "macos_seatbelt"
    assert ok_res.enforcement_mode == "os_enforced"
    assert (allowed_dir / "ok.txt").read_text(encoding="utf-8").strip() == "sandbox_ok"

    # 2. Writing outside writable_paths is blocked by kernel
    deny_write = await provider.execute_shell(
        f'echo escape > "{forbidden_dir / "escape.txt"}"', policy
    )
    assert deny_write.exit_code != 0
    assert deny_write.policy_denied_hint is True
    assert not (forbidden_dir / "escape.txt").exists()

    # 3. Outbound network socket is blocked by kernel when allow_network=False
    deny_net = await provider.execute_shell(
        f'"{sys.executable}" -c "import socket; s=socket.socket(); s.settimeout(1); s.connect((\'1.1.1.1\', 80))"',
        policy,
    )
    assert deny_net.exit_code != 0


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt ShellTool integration test requires darwin + /usr/bin/sandbox-exec",
)
async def test_shell_tool_with_worker_mandate_enforces_seatbelt(tmp_path: Path) -> None:
    allowed = tmp_path / "work"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    cfg = AppConfig()
    cfg.tools.shell = ShellToolConfig(timeout_sec=10, default_cwd=str(allowed))
    shell = ShellTool(cfg.tools.shell)
    mandate = WorkerMandate(
        allowed_packs=["dev_ops"],
        writable_paths=[str(allowed)],
        allow_network=False,
        shell_policy="confirm",
    )
    ctx = ToolExecutionContext(
        turn_id="t_sb",
        session_id="s_sb",
        config=cfg,
        worker_mandate=mandate,
    )

    res_ok = await shell.execute({"command": "echo hi > note.txt"}, ctx)
    assert res_ok.ok is True
    assert res_ok.metadata["sandbox_backend"] == "macos_seatbelt"
    assert res_ok.metadata["sandbox_enforcement"] == "os_enforced"
    assert (allowed / "note.txt").read_text(encoding="utf-8").strip() == "hi"

    res_heredoc = await shell.execute(
        {
            "command": (
                f'cat > "{allowed / "buggy_math.py"}" << \'EOF\'\n'
                "def add(a, b):\n"
                "    return a + b\n"
                "EOF"
            )
        },
        ctx,
    )
    assert res_heredoc.ok is True, res_heredoc.output
    assert "return a + b" in (allowed / "buggy_math.py").read_text(encoding="utf-8")

    res_escape = await shell.execute(
        {"command": f'echo bad > "{outside / "bad.txt"}"'}, ctx
    )
    assert res_escape.ok is False
    assert res_escape.metadata["policy_denied_hint"] is True
    assert not (outside / "bad.txt").exists()
