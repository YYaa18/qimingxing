from __future__ import annotations

import json
import math
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from brain.tools.base import ToolTraceStep

HARNESS_PLAN_TOOL_NAME = "harness_plan"
HARNESS_PLAN_ALLOWED_TOOLS = frozenset({"shell_exec", "wiki_search", "wiki_read", "web_search", "web_fetch"})
MAX_HARNESS_PLAN_STEPS = 4
MAX_TEMPLATE_FILES = 20
_MAX_COMMAND_CHARS = 512
_MAX_CWD_CHARS = 4096
_MAX_ARGUMENTS_CHARS = 16 * 1024
_MAX_POINTER_STRING_CHARS = 4096
_FILE_SOURCE_COMMANDS = frozenset({
    "git diff --name-only -- '*.py'",
    "git diff --name-only --cached -- '*.py'",
    "find . -name 'test_*.py'",
})
_PYTEST_FILE_TEMPLATES = frozenset({
    "python3 -m pytest -q -- {files}",
    "python -m pytest -q -- {files}",
    "pytest -q -- {files}",
})
_NODEID_RE = re.compile(r"[A-Za-z0-9_./:=,@%+~\[\]-]+\Z")
_DENIED_PATH_PARTS = frozenset({".git", ".venv", ".build"})
_POINTER_TEMPLATE_RE = re.compile(r"^\{\{\s*(/steps/[1-9]\d*/data(?:/[^\s]*)?)\s*\}\}$")
_TOOL_ARGUMENT_KEYS = {
    "shell_exec": {"command", "cwd"},
    "wiki_search": {"query", "limit"},
    "wiki_read": {"path"},
    "web_search": {"query", "max_results"},
    "web_fetch": {"url"},
}
_FIND_DANGEROUS_FLAGS = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
    "-fprintf", "-fls",
})


def _is_file_source_command(command: str) -> bool:
    if command in _FILE_SOURCE_COMMANDS:
        return True
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if tokens[:2] != ["find", "."]:
        return False
    if any(token in _FIND_DANGEROUS_FLAGS for token in tokens):
        return False
    for index, token in enumerate(tokens[:-1]):
        if token == "-name" and tokens[index + 1] in {"test_*.py", "*.py"}:
            return True
    return False

HARNESS_PLAN_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": HARNESS_PLAN_TOOL_NAME,
        "description": (
            "提交一个最多 4 步的确定性执行计划。仅在步骤之间没有需要模型判断的分支时使用；"
            "每步仍走正常审批、沙箱和危险命令拦截。任一步失败会停止剩余计划并交还模型。"
            "可用 {files} 将之前步骤列出的 Python 文件安全传给 pytest；"
            "只读工具参数可用完整占位符 {{ /steps/1/data/items/0/path }} 引用前序结构化结果，步骤序号从 1 开始。"
            "不要用 && echo 标记成功，exit code 已足够。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cwd": {
                    "type": "string",
                    "description": "可选的工作目录绝对路径；Shell 步骤共用。文件模板必须提供。",
                    "maxLength": _MAX_CWD_CHARS,
                },
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_HARNESS_PLAN_STEPS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {
                                "type": "string",
                                "enum": sorted(HARNESS_PLAN_ALLOWED_TOOLS),
                                "description": "可选工具；与 command 简写二选一。",
                            },
                            "arguments": {
                                "type": "object",
                                "description": "工具参数；字符串可完整引用前序 data JSON Pointer。",
                            },
                            "command": {
                                "type": "string",
                                "description": (
                                    "Shell 简写。不允许管道、重定向、链式执行或命令替换。"
                                    "文件模板仅支持 python3 -m pytest -q -- {files} 等精确白名单形式。"
                                ),
                                "maxLength": _MAX_COMMAND_CHARS,
                            },
                            "files_from": {
                                "type": "object",
                                "description": "从更早的成功 Shell 步骤 data.stdout_lines 提取 Python 文件列表。",
                                "properties": {
                                    "step": {"type": "integer", "minimum": 1, "maximum": 3},
                                    "max_files": {
                                        "type": "integer",
                                        "minimum": 1,
                                        "maximum": MAX_TEMPLATE_FILES,
                                        "default": MAX_TEMPLATE_FILES,
                                    },
                                },
                                "required": ["step"],
                                "additionalProperties": False,
                            },
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
}


HARNESS_PLAN_COMPACT_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": HARNESS_PLAN_TOOL_NAME,
        "description": (
            "最多4步确定性计划，失败回退模型。Shell用单条command，其他用tool+arguments；"
            "Pointer步骤从1开始，如{{ /steps/1/data/items/0/path }}。不要用 && echo 标记成功，exit code 已足够。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string"},
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_HARNESS_PLAN_STEPS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "command": {
                                "type": "string",
                                "description": "单条命令；禁止管道、重定向、链式执行和命令替换。",
                            },
                            "tool": {"type": "string", "enum": sorted(HARNESS_PLAN_ALLOWED_TOOLS)},
                            "arguments": {"type": "object"},
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class HarnessPlanStep:
    tool: str
    arguments: Dict[str, Any]
    files_from_step: int = 0
    max_files: int = MAX_TEMPLATE_FILES

    @property
    def command(self) -> str:
        return str(self.arguments.get("command") or "")


@dataclass(frozen=True)
class HarnessPlan:
    cwd: str
    steps: tuple[HarnessPlanStep, ...]


def _validate_command(command: Any) -> str:
    if not isinstance(command, str) or not command.strip() or len(command) > _MAX_COMMAND_CHARS:
        return ""
    command = command.strip()
    if any(token in command for token in ("$(", "`", "\n", "\r", "\x00")):
        return ""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return ""
    if any(token and all(char in ";&|<>" for char in token) for token in tokens):
        return ""
    return command


def _validate_pointer_template(value: str, current_step: int) -> bool:
    match = _POINTER_TEMPLATE_RE.fullmatch(value)
    if match is None:
        return False
    pointer = match.group(1)
    source_step = int(pointer.split("/")[2])
    return 1 <= source_step < current_step


def _validate_plan_arguments(arguments: Dict[str, Any], *, tool: str, current_step: int) -> str:
    try:
        encoded = json.dumps(arguments, ensure_ascii=False)
    except (TypeError, ValueError):
        return "工具参数不是合法 JSON。"
    if len(encoded) > _MAX_ARGUMENTS_CHARS:
        return "工具参数超过 16 KiB。"
    for key, value in arguments.items():
        if not isinstance(key, str) or len(key) > 128:
            return "工具参数名不合法。"
        values = value if isinstance(value, list) else [value]
        if isinstance(value, list) and len(value) > 20:
            return "工具参数列表超过 20 项。"
        for item in values:
            if isinstance(item, dict) or item is None:
                return "首版计划参数只支持标量或标量列表。"
            if isinstance(item, str):
                if len(item) > _MAX_POINTER_STRING_CHARS:
                    return "工具参数字符串超过 4096 字符。"
                if tool == "shell_exec" and ("{{" in item or "}}" in item):
                    return "Shell 参数不允许 JSON Pointer 插值。"
                if "{{" in item or "}}" in item:
                    if not _validate_pointer_template(item, current_step):
                        return "JSON Pointer 必须完整占位参数值且只能引用更早步骤。"
            elif isinstance(item, float) and not math.isfinite(item):
                return "工具参数包含非有限数值。"
            elif not isinstance(item, (int, float, bool)):
                return "工具参数包含不支持的类型。"
    return ""


def _validate_tool_arguments(tool: str, arguments: Dict[str, Any]) -> str:
    if set(arguments) - _TOOL_ARGUMENT_KEYS[tool]:
        return f"{tool} 包含不支持的参数字段。"
    if tool == "shell_exec":
        if not _validate_command(arguments.get("command")):
            return "Shell arguments.command 不合法。"
        if "cwd" in arguments and not isinstance(arguments["cwd"], str):
            return "Shell cwd 必须是字符串。"
    elif tool == "wiki_search":
        if not isinstance(arguments.get("query"), str) or not arguments["query"].strip():
            return "wiki_search.query 必须是非空字符串。"
        if "limit" in arguments and (
            type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= 50
        ):
            return "wiki_search.limit 必须是 1–50 的整数。"
    elif tool == "wiki_read":
        if not isinstance(arguments.get("path"), str) or not arguments["path"].strip():
            return "wiki_read.path 必须是非空字符串。"
    elif tool == "web_search":
        if not isinstance(arguments.get("query"), str) or not arguments["query"].strip():
            return "web_search.query 必须是非空字符串。"
        if "max_results" in arguments and (
            type(arguments["max_results"]) is not int or not 1 <= arguments["max_results"] <= 10
        ):
            return "web_search.max_results 必须是 1–10 的整数。"
    elif tool == "web_fetch":
        if not isinstance(arguments.get("url"), str) or not arguments["url"].strip():
            return "web_fetch.url 必须是非空字符串。"
    return ""


def parse_harness_plan(arguments: Dict[str, Any]) -> tuple[Optional[HarnessPlan], str]:
    if set(arguments) - {"cwd", "steps"}:
        return None, "计划包含未支持的字段。"
    cwd = arguments.get("cwd")
    if cwd is not None:
        if not isinstance(cwd, str) or not cwd.strip() or len(cwd) > _MAX_CWD_CHARS:
            return None, "计划 cwd 必须是非空字符串。"
        if "\n" in cwd or "\r" in cwd or "\x00" in cwd:
            return None, "计划 cwd 包含非法字符。"
        cwd = cwd.strip()
        if not Path(cwd).is_absolute():
            return None, "计划 cwd 必须是绝对路径。"
    raw_steps = arguments.get("steps")
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= MAX_HARNESS_PLAN_STEPS:
        return None, f"计划必须包含 1–{MAX_HARNESS_PLAN_STEPS} 个步骤。"
    steps: List[HarnessPlanStep] = []
    for index, raw_step in enumerate(raw_steps, start=1):
        if not isinstance(raw_step, dict):
            return None, "计划步骤必须是对象。"
        files_from_step = 0
        max_files = MAX_TEMPLATE_FILES
        if "command" in raw_step:
            if set(raw_step) - {"command", "files_from", "tool"}:
                return None, "Shell 简写只能包含 command、files_from 和可选的 tool=shell_exec。"
            if "tool" in raw_step and raw_step["tool"] != "shell_exec":
                return None, "command 简写只允许 tool=shell_exec。"
            command = _validate_command(raw_step.get("command"))
            if not command:
                return None, "Shell 命令为空、过长或包含非法组合。"
            tool = "shell_exec"
            step_arguments: Dict[str, Any] = {"command": command}
            if "files_from" in raw_step:
                files_from = raw_step["files_from"]
                if not isinstance(files_from, dict) or not {"step"} <= set(files_from) or set(files_from) - {"step", "max_files"}:
                    return None, "files_from 只能包含 step 和 max_files。"
                files_from_step = files_from.get("step")
                max_files = files_from.get("max_files", MAX_TEMPLATE_FILES)
                if type(files_from_step) is not int or not 1 <= files_from_step < index:
                    return None, "files_from.step 必须引用更早的步骤。"
                if type(max_files) is not int or not 1 <= max_files <= MAX_TEMPLATE_FILES:
                    return None, f"max_files 必须在 1–{MAX_TEMPLATE_FILES} 之间。"
                if command not in _PYTEST_FILE_TEMPLATES:
                    return None, "文件模板命令不在 pytest 白名单内。"
                source_step = steps[files_from_step - 1]
                if source_step.tool != "shell_exec" or not _is_file_source_command(source_step.command):
                    return None, "files_from 的来源命令不在文件列表白名单内。"
            elif "{files}" in command:
                return None, "命令包含 {files} 但未声明 files_from。"
        else:
            if set(raw_step) != {"tool", "arguments"}:
                return None, "通用计划步骤必须且只能包含 tool 和 arguments。"
            tool = raw_step.get("tool")
            if tool not in HARNESS_PLAN_ALLOWED_TOOLS:
                return None, "计划工具不在首批 allowlist 内。"
            step_arguments = raw_step.get("arguments")
            if not isinstance(step_arguments, dict):
                return None, "工具 arguments 必须是对象。"
            if tool == "shell_exec":
                command = _validate_command(step_arguments.get("command"))
                if not command:
                    return None, "Shell arguments.command 不合法。"
                if "{files}" in command:
                    return None, "通用 Shell 步骤不支持 {files}，请使用 command/files_from 简写。"
        argument_error = _validate_plan_arguments(step_arguments, tool=tool, current_step=index)
        if argument_error:
            return None, argument_error
        tool_argument_error = _validate_tool_arguments(tool, step_arguments)
        if tool_argument_error:
            return None, tool_argument_error
        steps.append(HarnessPlanStep(tool=tool, arguments=dict(step_arguments), files_from_step=files_from_step, max_files=max_files))
    if any(step.files_from_step for step in steps) and not cwd:
        return None, "文件模板计划必须提供绝对 cwd。"
    return HarnessPlan(cwd=cwd or "", steps=tuple(steps)), ""


def _render_file_line(line: str, root: Path) -> str:
    if not line or line != line.strip():
        return ""
    if any(ord(char) < 32 or ord(char) == 127 for char in line) or "\\" in line or '"' in line:
        return ""
    if re.match(r"^[A-Za-z]:", line):
        return ""
    path_part, separator, nodeid = line.partition("::")
    if separator and _NODEID_RE.fullmatch(nodeid) is None:
        return ""
    normalized = path_part
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith(("-", "@")):
        return ""
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return ""
    if any(part in _DENIED_PATH_PARTS for part in parts):
        return ""
    if not normalized.endswith(".py"):
        return ""
    try:
        resolved = (root / normalized).resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return ""
    if not resolved.is_file():
        return ""
    return "./" + normalized + (separator + nodeid if separator else "")


def _validate_pointer_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value) and len(value) <= _MAX_POINTER_STRING_CHARS
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, bool) or isinstance(value, int):
        return True
    if isinstance(value, list):
        return len(value) <= 20 and all(_validate_pointer_value(item) and not isinstance(item, list) for item in value)
    return False


def _resolve_pointer(pointer: str, results: Sequence[Dict[str, Any]]) -> Any:
    parts = pointer.split("/")
    if len(parts) < 5 or len(parts) > 12 or parts[1] != "steps" or parts[3] != "data":
        raise ValueError("Pointer 必须指向 /steps/<step>/data/...")
    source_step = int(parts[2])
    if not 1 <= source_step <= len(results):
        raise ValueError("Pointer 来源步骤尚未成功执行")
    current: Any = results[source_step - 1]
    for raw_token in parts[4:]:
        if not raw_token or re.search(r"~(?![01])", raw_token):
            raise ValueError("Pointer 片段不合法")
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            current = current[token]
        elif isinstance(current, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                raise ValueError("Pointer 数组索引不合法")
            current = current[int(token)]
        else:
            raise ValueError("Pointer 穿越了标量值")
    if not _validate_pointer_value(current):
        raise ValueError("Pointer 结果类型或大小超限")
    return current


def _render_pointer_arguments(arguments: Dict[str, Any], results: Sequence[Dict[str, Any]]) -> tuple[Dict[str, Any], str]:
    rendered: Dict[str, Any] = {}
    for key, value in arguments.items():
        values = value if isinstance(value, list) else [value]
        rendered_values: List[Any] = []
        for item in values:
            if isinstance(item, str) and ("{{" in item or "}}" in item):
                match = _POINTER_TEMPLATE_RE.fullmatch(item)
                if match is None:
                    return rendered, "参数包含非完整 JSON Pointer 占位符。"
                try:
                    rendered_values.append(_resolve_pointer(match.group(1), results))
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    return rendered, f"JSON Pointer 解析失败：{exc}"
            else:
                rendered_values.append(item)
        rendered[key] = rendered_values if isinstance(value, list) else rendered_values[0]
    return rendered, ""


def render_harness_step(
    step: HarnessPlanStep,
    results: Sequence[Dict[str, Any]],
    cwd: str,
) -> tuple[Dict[str, Any], str]:
    arguments: Dict[str, Any] = dict(step.arguments)
    if step.tool == "shell_exec" and cwd:
        arguments["cwd"] = cwd
    if step.files_from_step:
        if step.files_from_step > len(results):
            return arguments, "模板来源步骤尚未成功执行。"
        source = results[step.files_from_step - 1]
        if source.get("stdout_truncated") is not False:
            return arguments, "来源 stdout 缺失或已截断，拒绝渲染文件模板。"
        lines = source.get("stdout_lines")
        if not isinstance(lines, list) or not lines:
            return arguments, "来源 stdout 为空，拒绝运行无文件 pytest。"
        try:
            root = Path(cwd).resolve(strict=True)
        except OSError:
            return arguments, "计划 cwd 不存在，拒绝渲染文件模板。"
        if not root.is_dir():
            return arguments, "计划 cwd 不是目录，拒绝渲染文件模板。"
        files: List[str] = []
        seen: set[str] = set()
        for line in lines:
            rendered = _render_file_line(line, root) if isinstance(line, str) else ""
            if not rendered:
                return arguments, "来源 stdout 包含非法、越界或不存在的 Python 路径。"
            if rendered not in seen:
                seen.add(rendered)
                files.append(rendered)
        if not files:
            return arguments, "来源 stdout 没有可用 Python 文件。"
        if len(files) > step.max_files:
            return arguments, f"来源文件数超过 max_files={step.max_files}。"
        prefix, suffix = step.command.split("{files}", 1)
        argv = [*shlex.split(prefix), *files, *shlex.split(suffix)]
        command = shlex.join(argv)
        if len(command) > _MAX_COMMAND_CHARS:
            return arguments, "渲染后的命令超过 512 字符。"
        arguments["command"] = command
    if step.tool != "shell_exec":
        arguments, error = _render_pointer_arguments(arguments, results)
        if error:
            return arguments, error
    try:
        encoded = json.dumps(arguments, ensure_ascii=False)
    except (TypeError, ValueError):
        return arguments, "渲染后的工具参数不是合法 JSON。"
    if len(encoded) > _MAX_ARGUMENTS_CHARS:
        return arguments, "渲染后的工具参数超过 16 KiB。"
    tool_argument_error = _validate_tool_arguments(step.tool, arguments)
    if tool_argument_error:
        return arguments, tool_argument_error
    return arguments, ""


def plan_accepted_message(plan: HarnessPlan) -> str:
    return (
        f"PLAN_ACCEPTED: 已接纳 {len(plan.steps)} 个确定性步骤；"
        "将逐步执行，任一步失败或收到纠偏都会停止剩余计划。"
    )


def _plan_trace_steps(
    plan: HarnessPlan,
    trace_steps: Sequence[ToolTraceStep],
) -> List[Optional[ToolTraceStep]]:
    planned = [step for step in trace_steps if step.tool_name != HARNESS_PLAN_TOOL_NAME]
    return [planned[index] if index < len(planned) else None for index in range(len(plan.steps))]


def _step_label(step: HarnessPlanStep, outcome: Optional[ToolTraceStep]) -> str:
    if outcome is None:
        arguments = step.arguments
    else:
        arguments = outcome.arguments
    if step.tool == "shell_exec":
        return str(arguments.get("command") or step.command)
    return f"{step.tool} {json.dumps(arguments, ensure_ascii=False, sort_keys=True)}"


def format_plan_completion(
    plan: HarnessPlan,
    trace_steps: Sequence[ToolTraceStep],
    *,
    outputs: Optional[Sequence[str]] = None,
) -> str:
    outcomes = _plan_trace_steps(plan, trace_steps)
    successful = sum(outcome is not None and outcome.status == "ok" for outcome in outcomes)
    lines = [
        f"确定性计划已完成：{successful}/{len(plan.steps)} 个步骤成功，未请求模型逐步确认或总结。",
        f"工作目录：{plan.cwd or '（未指定）'}",
    ]
    for index, (step, outcome) in enumerate(zip(plan.steps, outcomes), start=1):
        preview = (
            outputs[index - 1]
            if outputs is not None and index <= len(outputs)
            else (outcome.output_preview if outcome is not None else "")
        ).strip()
        if len(preview) > 1200:
            preview = preview[:1200] + "…"
        detail = f"\n{preview}" if preview else ""
        status = "成功" if outcome is not None and outcome.status == "ok" else "未执行"
        lines.append(f"步骤 {index}：`{_step_label(step, outcome)}`\n状态：{status}{detail}")
    return "\n".join(lines)


def format_plan_record(
    plan: HarnessPlan,
    trace_steps: Sequence[ToolTraceStep],
    *,
    plan_call_id: str,
    reason: str,
) -> str:
    outcomes = _plan_trace_steps(plan, trace_steps)
    lines = [
        "[Harness Plan 执行记录]",
        reason,
        "合成工具历史已折叠为本记录；请基于以下事实决定下一步，不要重复已成功步骤。",
    ]
    for index, (step, outcome) in enumerate(zip(plan.steps, outcomes), start=1):
        call_id = f"{plan_call_id}_step_{index}"
        if outcome is None:
            lines.append(f"- 步骤 {index} | {call_id} | SKIPPED | `{_step_label(step, None)}`")
            continue
        preview = outcome.output_preview.strip().replace("\n", " ")
        if len(preview) > 300:
            preview = preview[:300] + "…"
        lines.append(
            f"- 步骤 {index} | {call_id} | {outcome.status} | `{_step_label(step, outcome)}` | {preview}"
        )
    return "\n".join(lines)
