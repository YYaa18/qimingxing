"""Bounded, synthetic SQLite acceptance for paired apply/undo deliverables."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}")
_FENCE = re.compile(r"^\s*```(?:sql|sqlite)\s*$", re.I)
_MAX_BYTES = 48 * 1024


def freeze_fixture(raw: object) -> dict:
    """Only values and names, never setup SQL, paths or executable assertions."""
    if type(raw) is not dict or set(raw) != {"table", "columns", "before", "after"}:
        raise ValueError("需要 table、columns、before、after")
    columns = raw["columns"]
    if type(columns) is not list or not 2 <= len(columns) <= 16:
        raise ValueError("需要 2–16 列，第一列为唯一键")
    for name in [raw["table"], *columns]:
        if (type(name) is not str or not _IDENTIFIER.fullmatch(name)
                or name.lower().startswith("sqlite_")):
            raise ValueError("表名与列名须为简单标识符")
    if len(set(c.lower() for c in columns)) != len(columns):
        raise ValueError("列名重复")
    for rows in (raw["before"], raw["after"]):
        if type(rows) is not list or not 1 <= len(rows) <= 8:
            raise ValueError("需提供 1–8 行模拟数据")
        for row in rows:
            if type(row) is not list or len(row) != len(columns) or row[0] is None:
                raise ValueError("列数不匹配或主键为空")
            for value in row:
                if value is None or (type(value) is int and -(2**63) <= value < 2**63):
                    continue
                if type(value) is not str or len(value) > 128 or "\0" in value:
                    raise ValueError("只接受短文本、整数和 null")
        if len(set(r[0] for r in rows)) != len(rows):
            raise ValueError("样本主键重复")
    if ([r[0] for r in raw["before"]] != [r[0] for r in raw["after"]]
            or raw["before"] == raw["after"]):
        raise ValueError("调整前后主键及顺序须相同，至少一行发生变化")
    payload = json.dumps(raw, ensure_ascii=False)
    if len(payload.encode()) > 8192:
        raise ValueError("样本超过 8 KiB")
    return json.loads(payload)


def _blocks(text: str) -> list[str]:
    blocks = []
    current = None
    for line in text.splitlines():
        if current is None:
            if _FENCE.fullmatch(line):
                current = []
        elif line.strip() == "```":
            blocks.append("\n".join(current))
            current = None
        else:
            current.append(line)
    return blocks if current is None else []


async def replay_sqlite(text: str, raw: dict, timeout: float = 4.0) -> dict:
    try:
        fixture = freeze_fixture(raw)
    except ValueError:
        return {"status": "unverified", "issue": "隔离验收样本无效"}
    if len(text.encode()) > _MAX_BYTES:
        return {"status": "unverified", "issue": "隔离验收文本超过 48 KiB"}
    scripts = _blocks(text)
    if len(scripts) != 2 or not all(s.strip() for s in scripts):
        return {"status": "rejected", "issue": "须提供两个完整 sql 代码块，依次为正向、撤销"}
    if timeout <= 0:
        return {"status": "unverified", "issue": "隔离验收时间预算不足"}
    data = json.dumps([fixture, scripts], ensure_ascii=False).encode()
    entry = Path(__file__).resolve().parents[1] / "memory" / "sqlite_store.py"
    try:
        with tempfile.TemporaryDirectory(prefix="qmx-check-") as cwd:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-S", "-B", str(entry), "--replay",
                cwd=cwd, env={"TMPDIR": cwd}, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(data), timeout)
            finally:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
        if proc.returncode:
            raise RuntimeError
        result = json.loads(out)
        if not isinstance(result, dict) or result.get("status") not in ("passed", "rejected"):
            raise RuntimeError
        return {**result, "sha256": hashlib.sha256(data).hexdigest()}
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
        return {"status": "unverified", "issue": "隔离验收超时或进程不可用，未确认交付"}
