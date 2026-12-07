from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest

from brain.config import AppConfig
from brain.config_models import PythonSandboxConfig
from brain.tools.base import ToolExecutionContext
import brain.tools.python_sandbox as sandbox_module
from brain.tools.python_sandbox import (
    PythonSandboxTool,
    _seatbelt_profile,
    scan_python_code,
)
from brain.worker import (
    ROUTER_TOOL_NAMES,
    WORKER_PACK_TOOLS,
    WorkerMandate,
)
from brain.worker_verifier import verify_file_paths


def _ctx(
    cfg: AppConfig,
    *,
    writable_paths: Optional[list[str]] = None,
) -> ToolExecutionContext:
    mandate = (
        WorkerMandate(writable_paths=list(writable_paths or []))
        if writable_paths is not None
        else None
    )
    return ToolExecutionContext(
        turn_id="sandbox",
        session_id="s1",
        config=cfg,
        worker_mandate=mandate,
    )


async def test_sandbox_reads_inputs_writes_xlsx_json_and_returns_media(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "sales.csv"
    source.write_text("amount\n10\n32\n", encoding="utf-8")
    code = """
import csv, json, os
from pathlib import Path
import openpyxl

inputs = json.loads(os.environ["QMX_INPUT_PATHS"])
rows = list(csv.DictReader(open(inputs[0], encoding="utf-8")))
total = sum(float(row["amount"]) for row in rows)
out = Path(os.environ["QMX_OUT_DIR"])
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["total"])
ws.append([total])
wb.save(out / "summary.xlsx")
(out / "summary.json").write_text(json.dumps({"total": total}), encoding="utf-8")
print("total", total)
"""
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    result = await tool.execute(
        {
            "code": code,
            "input_paths": [str(source)],
            "output_dir": str(workspace),
        },
        _ctx(cfg),
    )
    assert result.ok is True
    assert "total 42" in result.output
    files = result.metadata["output_files"]
    assert any(path.endswith("summary.xlsx") for path in files)
    assert any(path.endswith("summary.json") for path in files)
    assert set(result.metadata["media_paths"]) == set(files)
    ok, issues = verify_file_paths(files)
    assert ok is True, issues


async def test_sandbox_chart_png_flows_to_media_paths(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    cfg = AppConfig()
    out = tmp_path / "chart_out"
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    code = """
import os
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

out = Path(os.environ["QMX_OUT_DIR"])
plt.figure()
plt.plot([1, 2, 3], [1, 4, 9])
plt.savefig(out / "chart.png")
"""
    result = await tool.execute(
        {"code": code, "output_dir": str(out)}, _ctx(cfg)
    )
    assert result.ok is True
    assert any(
        path.endswith("chart.png") for path in result.metadata["output_files"]
    )
    assert any(
        path.endswith("chart.png") for path in result.metadata["media_paths"]
    )


def test_sandbox_static_ast_and_sensitive_path_redlines(tmp_path: Path) -> None:
    cfg = AppConfig()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    assert tool.classify_risk({"code": "import socket\nprint(1)"}) == "blocked"
    assert tool.classify_risk({"code": "import subprocess\nprint(1)"}) == "blocked"
    assert tool.classify_risk({"code": "import os\nos.system('ls')"}) == "blocked"
    assert tool.classify_risk({"code": "eval('1+1')"}) == "blocked"
    assert (
        tool.classify_risk(
            {"code": "print(open('/tmp/.env').read())"}
        )
        == "blocked"
    )
    assert (
        tool.classify_risk(
            {
                "code": "print('ok')",
                "input_paths": [str(Path.home() / ".ssh" / "id_rsa")],
            }
        )
        == "blocked"
    )
    assert scan_python_code("import os\nprint(os.getcwd())") == []


async def test_sandbox_rejects_output_dir_outside_mandate(tmp_path: Path) -> None:
    cfg = AppConfig()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    result = await tool.execute(
        {
            "code": "print('x')",
            "output_dir": str(outside),
        },
        _ctx(cfg, writable_paths=[str(workspace)]),
    )
    assert result.ok is False
    assert result.status == "blocked"
    assert "writable_paths" in result.output


async def test_sandbox_timeout_clean_env_and_stdout_pointer(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cfg = AppConfig()
    tool = PythonSandboxTool(
        PythonSandboxConfig(
            use_seatbelt=False,
            timeout_sec=1,
            max_timeout_sec=2,
            max_stdout_chars=20,
        )
    )
    out = tmp_path / "out"
    timeout_result = await tool.execute(
        {"code": "while True:\n    pass", "output_dir": str(out), "timeout_sec": 1},
        _ctx(cfg),
    )
    assert timeout_result.ok is False
    assert "超时" in timeout_result.output

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-must-not-leak")
    env_result = await tool.execute(
        {
            "code": (
                "import os\n"
                "print('KEY=', os.environ.get('DEEPSEEK_API_KEY'))\n"
                "print('OUT=', os.environ.get('QMX_OUT_DIR'))\n"
                "print('x' * 100)\n"
            ),
            "output_dir": str(out),
        },
        _ctx(cfg),
    )
    assert env_result.ok is True
    assert "sk-must-not-leak" not in env_result.output
    assert "KEY= None" in env_result.output
    assert "stdout 已落盘" in env_result.output
    assert env_result.metadata["stdout_path"]
    full_stdout = Path(env_result.metadata["stdout_path"]).read_text(
        encoding="utf-8"
    )
    assert str(out) in full_stdout


@pytest.mark.skipif(
    platform.system() != "Darwin"
    or not Path("/usr/bin/sandbox-exec").exists(),
    reason="macOS sandbox-exec required",
)
async def test_sandbox_seatbelt_denies_forbidden_reads_and_network(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=True))
    out = tmp_path / "out"
    result = await tool.execute(
        {
            "code": (
                "from pathlib import Path\n"
                "try:\n"
                "    print('READ', Path('/etc/hosts').read_text()[:10])\n"
                "except Exception as exc:\n"
                "    print('DENIED', type(exc).__name__)\n"
            ),
            "output_dir": str(out),
        },
        _ctx(cfg),
    )
    assert result.ok is True
    assert "DENIED PermissionError" in result.output

    work = tmp_path / "sandbox"
    work.mkdir()
    profile = _seatbelt_profile(
        work_dir=work, output_dir=out, input_paths=[]
    )
    assert "(deny network*)" in profile
    script = work / "network.py"
    script.write_text(
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), 1)\n"
        "    print('NETWORK_OK')\n"
        "except Exception as exc:\n"
        "    print('NETWORK_DENIED', type(exc).__name__)\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            profile,
            sys.executable,
            "-I",
            str(script),
        ],
        cwd=str(work),
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(work),
            "TMPDIR": str(work),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert "NETWORK_OK" not in proc.stdout


async def test_sandbox_rejects_output_symlink_escape(tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symlink unavailable")
    cfg = AppConfig()
    out = tmp_path / "out"
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    result = await tool.execute(
        {
            "code": (
                "import os\n"
                "from pathlib import Path\n"
                "out = Path(os.environ['QMX_OUT_DIR'])\n"
                "os.symlink('/etc/hosts', out / 'leak.txt')\n"
            ),
            "output_dir": str(out),
        },
        _ctx(cfg),
    )
    assert result.ok is False
    assert result.status == "blocked"
    assert "符号链接" in result.output


async def test_sandbox_fails_closed_when_seatbelt_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    if platform.system() != "Darwin":
        pytest.skip("Seatbelt fail-closed is macOS-specific")
    monkeypatch.setattr(
        sandbox_module, "_SANDBOX_EXEC", tmp_path / "missing-sandbox-exec"
    )
    cfg = AppConfig()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=True))
    result = await tool.execute(
        {"code": "print('should not run')", "output_dir": str(tmp_path / "out")},
        _ctx(cfg),
    )
    assert result.ok is False
    assert result.status == "blocked"
    assert "sandbox-exec" in result.output


def test_python_sandbox_pack_placement() -> None:
    assert "python_sandbox" in WORKER_PACK_TOOLS["doc_office"]
    assert "python_sandbox" in WORKER_PACK_TOOLS["dev_ops"]
    assert "python_sandbox" not in ROUTER_TOOL_NAMES


async def test_sandbox_cleans_temp_work_dir_after_success(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import tempfile

    captured: dict[str, Path] = {}
    real_mkdtemp = tempfile.mkdtemp

    def _fake_mkdtemp(*args, **kwargs):
        path = Path(real_mkdtemp(*args, **kwargs))
        captured["work_dir"] = path
        return str(path)

    monkeypatch.setattr(sandbox_module.tempfile, "mkdtemp", _fake_mkdtemp)
    cfg = AppConfig()
    out = tmp_path / "out"
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    result = await tool.execute(
        {
            "code": (
                "import os\n"
                "from pathlib import Path\n"
                "Path(os.environ['QMX_OUT_DIR'], 'result.txt').write_text('ok')\n"
                "print('done')\n"
            ),
            "output_dir": str(out),
        },
        _ctx(cfg),
    )
    assert result.ok is True
    assert captured["work_dir"].exists() is False
    assert (out / "result.txt").read_text(encoding="utf-8") == "ok"


async def test_sandbox_default_output_dir_survives_cleanup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import tempfile

    captured: dict[str, Path] = {}
    real_mkdtemp = tempfile.mkdtemp

    def _fake_mkdtemp(*args, **kwargs):
        path = Path(real_mkdtemp(*args, **kwargs))
        captured["work_dir"] = path
        return str(path)

    monkeypatch.setattr(sandbox_module.tempfile, "mkdtemp", _fake_mkdtemp)
    cfg = AppConfig()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=False))
    result = await tool.execute(
        {
            "code": (
                "import os\n"
                "from pathlib import Path\n"
                "Path(os.environ['QMX_OUT_DIR'], 'result.txt').write_text('ok')\n"
            )
        },
        _ctx(cfg),
    )
    assert result.ok is True
    output_dir = Path(result.metadata["output_dir"])
    assert (output_dir / "result.txt").read_text(encoding="utf-8") == "ok"
    assert captured["work_dir"].exists() is True
    assert not (captured["work_dir"] / "analysis.py").exists()


@pytest.mark.skipif(
    platform.system() != "Darwin"
    or not Path("/usr/bin/sandbox-exec").exists(),
    reason="macOS sandbox-exec required",
)
async def test_sandbox_allows_openpyxl_mimetypes_read(tmp_path: Path) -> None:
    cfg = AppConfig()
    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=True))
    out = tmp_path / "out"
    result = await tool.execute(
        {
            "code": (
                "import openpyxl\n"
                "from openpyxl import Workbook\n"
                "wb = Workbook()\n"
                "wb.active.append(['ok'])\n"
                "print('openpyxl-ok')\n"
            ),
            "output_dir": str(out),
        },
        _ctx(cfg),
    )
    assert result.ok is True, result.output
    assert "openpyxl-ok" in result.output


@pytest.mark.skipif(
    platform.system() != "Darwin"
    or not Path("/usr/bin/sandbox-exec").exists(),
    reason="macOS sandbox-exec required",
)
async def test_sandbox_defaults_output_dir_to_mandated_workspace(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "buggy_math.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    tool = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=True))
    result = await tool.execute(
        {
            "code": (
                f"p = {str(target)!r}\n"
                "text = open(p, encoding='utf-8').read().replace('a - b', 'a + b')\n"
                "open(p, 'w', encoding='utf-8').write(text)\n"
                "print('fixed')\n"
            )
        },
        _ctx(cfg, writable_paths=[str(workspace)]),
    )
    assert result.ok is True, result.output
    assert Path(result.metadata["output_dir"]) == workspace.resolve()
    assert "return a + b" in target.read_text(encoding="utf-8")
