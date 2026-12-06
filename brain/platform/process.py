"""Cross-platform subprocess detachment and process-tree termination helpers."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any, Dict, Optional

# Windows process creation flags (defined as constants so they remain testable on macOS/Linux)
WIN_DETACHED_PROCESS = 0x00000008
WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200
WIN_CREATE_NO_WINDOW = 0x08000000


def detached_popen_kwargs(*, platform: Optional[str] = None) -> Dict[str, Any]:
    """Return OS-appropriate subprocess.Popen kwargs for detaching background launchers."""
    plat = (platform or sys.platform).strip().lower()
    if plat.startswith("win") or plat == "nt":
        return {
            "creationflags": (
                WIN_CREATE_NEW_PROCESS_GROUP
                | WIN_DETACHED_PROCESS
                | WIN_CREATE_NO_WINDOW
            )
        }
    return {"start_new_session": True}


def terminate_process_tree(
    pid: int,
    *,
    platform: Optional[str] = None,
    force: bool = False,
) -> bool:
    """Best-effort cross-platform termination of a process and its child tree."""
    if pid <= 0:
        return False
    plat = (platform or sys.platform).strip().lower()
    if plat.startswith("win") or plat == "nt":
        cmd = ["taskkill", "/T", "/PID", str(pid)]
        if force:
            cmd.insert(1, "/F")
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    except OSError:
        pass

    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False
