from __future__ import annotations

import re
import shlex
from typing import Any, Dict, Optional

from brain.tools.base import ToolResult

_PYTHON_EXECUTABLE = re.compile(r"(?:\.venv/bin/)?python(?:3(?:\.\d+)?)?\Z")
_PYTEST_EXECUTABLE = re.compile(r"(?:\.venv/bin/)?pytest\Z")
_SAFE_ARGUMENT = re.compile(r"[A-Za-z0-9_./:=,@%+~-]+\Z")
_MAX_COMMAND_CHARS = 512
_MAX_OUTPUT_CHARS = 1600
_NON_TEST_MODES = frozenset({
    "-h", "--help", "--version", "--collect-only", "--co", "--fixtures", "--markers",
    "--setup-plan", "--setup-only",
})


def _is_pytest_command(command: Any) -> bool:
    if not isinstance(command, str) or not command.strip() or len(command) > _MAX_COMMAND_CHARS:
        return False
    if "\n" in command or "\r" in command:
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not tokens or any(_SAFE_ARGUMENT.fullmatch(token) is None for token in tokens):
        return False
    test_arguments = tokens[1:] if _PYTEST_EXECUTABLE.fullmatch(tokens[0]) else tokens[3:]
    if any(token.split("=", 1)[0] in _NON_TEST_MODES for token in test_arguments):
        return False
    if _PYTEST_EXECUTABLE.fullmatch(tokens[0]):
        return True
    return (
        _PYTHON_EXECUTABLE.fullmatch(tokens[0]) is not None
        and tokens[1:3] == ["-m", "pytest"]
    )


def guarded_pytest_completion(
    *,
    tool_name: str,
    arguments: Dict[str, Any],
    result: ToolResult,
    config: Any,
) -> Optional[str]:
    """Return an auditable summary only for a verified successful pytest run."""
    if not getattr(getattr(config, "experimental", None), "harness_mm_direct_guard", False):
        return None
    if tool_name != "shell_exec" or not result.ok or result.status != "ok":
        return None
    metadata = result.metadata if isinstance(result.metadata, dict) else {}
    exit_code = metadata.get("exit_code")
    if type(exit_code) is not int or exit_code != 0:
        return None
    if not _is_pytest_command(arguments.get("command")):
        return None

    command = str(arguments["command"]).strip()
    output = result.output.strip()
    if len(output) > _MAX_OUTPUT_CHARS:
        output = output[:_MAX_OUTPUT_CHARS] + "\n（测试输出已截断）"
    detail = f"\n\n```text\n{output}\n```" if output else ""
    return (
        "测试已通过（exit code 0）。本次由确定性守卫直接收尾，未再次请求模型总结。\n\n"
        f"命令：`{command}`{detail}"
    )
