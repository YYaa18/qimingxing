"""Frozen examples and isolated validators for tool-free Worker deliveries."""
import ast
import asyncio
import hashlib
import json
import math
import re
import sys
import tempfile
from pathlib import Path

from brain.platform.sandbox.macos_seatbelt import MacOSSeatbeltSandbox
from brain.platform.sandbox.policy import SandboxPolicy

FORMATS = {
    "python": "一个 python 围栏，定义纯函数 solve(data)，返回 JSON 值，不打印、不读写。仅用 math、statistics、decimal、collections、itertools、functools、re、datetime、fractions。",
    "excel": '一个 xlsx 围栏，内容为 JSON，例如 {"sheets":{"Data":{"A1":2,"B1":"=A1*2"}}}。预期单元格必须是公式，使用英文函数和 A1 引用，系统生成工作簿并复算。',
    "html": "一个 html 围栏，完整静态 HTML，内联 CSS/SVG，无脚本、外链或表单。适配 375、1280 像素及明暗主题，避免溢出、裁字、重叠和低对比度。",
}
CELL = r"[A-Z][A-Z]?[1-9][0-9]{0,2}"
SHEET = r"[\w -]{1,31}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def freeze_delivery(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    require(len(raw) <= 16000 and isinstance(value, dict), "验收样本须为小型 JSON 对象")
    obj = json.loads(raw)
    kind = obj.get("kind")
    fields = {"python": {"cases"}, "excel": {"expected", "variations"}, "html": {"required_text", "interactions", "explore"}}
    require(isinstance(kind, str) and kind in fields, "kind 只接受 python、excel、html")
    require(set(obj) <= fields[kind] | {"kind"},
            f"验收样本含未知字段，{kind} 仅允许 kind、{'、'.join(sorted(fields[kind]))}")
    if kind == "python":
        cases = obj.get("cases")
        require(isinstance(cases, list) and 1 <= len(cases) <= 8 and
                all(isinstance(c, dict) and set(c) == {"input", "expected"} for c in cases),
                "需要 1–8 组 input、expected")
    elif kind == "excel":
        variants = obj.get("variations", [])
        require(isinstance(variants, list) and len(variants) <= 3, "最多三组变更")
        for i, case in enumerate([obj, *variants]):
            require(isinstance(case, dict), "变更须为对象")
            for key in (["inputs", "expected"] if i else ["expected"]):
                cells = case.get(key)
                require(isinstance(cells, dict) and 0 < len(cells) <= 64 and all(
                    re.fullmatch(f"{SHEET}!{CELL}", ref) and
                    type(v) in (float, int, bool, str) and not str(v).startswith("=")
                    for ref, v in cells.items()), "需要 Sheet!A1 与常量值")
            if i:
                require(case["expected"].keys() == obj["expected"].keys()
                        and not case["inputs"].keys() & obj["expected"].keys(), "变更必须复核原目标且仅改输入")
    elif kind == "html":
        if "explore" in obj:
            require(type(obj["explore"]) is bool and "interactions" in obj, "探索测试需要交互验收步骤和布尔开关")
        if "interactions" in obj:
            from .interaction import validate_steps
            validate_steps(obj["interactions"])
        texts = obj.get("required_text")
        require(isinstance(texts, list) and 1 <= len(texts) <= 20 and
                all(isinstance(t, str) and t.strip() and len(t) <= 120 for t in texts),
                "需要 1–20 个必显文本")
    return obj


def matches(actual, expected):
    if type(actual) in (float, int) and type(expected) in (float, int):
        return actual == expected or (float in (type(actual), type(expected)) and
                                      math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9))
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(map(matches, actual, expected))
    if isinstance(actual, dict):
        return actual.keys() == expected.keys() and all(matches(actual[k], v) for k, v in expected.items())
    return actual == expected


async def check_python(code, spec, root, checks):
    from brain.tools.python_sandbox import _sandbox_python, scan_python_code

    engine = MacOSSeatbeltSandbox()
    if not engine.is_available() or getattr(sys, "frozen", False):
        raise RuntimeError("缺少独立 Python 或 Seatbelt")
    issues = scan_python_code(code)
    if issues:
        raise ValueError(issues[0])
    allowed = "math statistics decimal collections itertools functools re datetime fractions".split()
    tree = ast.parse(code)
    require(any(isinstance(n, ast.FunctionDef) and n.name == "solve" for n in tree.body),
            "缺少 solve(data) 函数" if not tree.body else "禁止仅提交脚本，请定义 solve(data)")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [node.module] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
            require(all(n in allowed for n in names), "禁止使用未开放的模块")
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            require(not name.startswith("__") and name not in
                    {"open", "eval", "exec", "compile", "globals", "locals", "getattr", "vars", "print", "exit", "quit"},
                    "请只使用纯计算")
    exe = str(_sandbox_python().resolve())
    # Keep code and input out of process listings. Reuse one read-only input slot,
    # never put expected answers or other samples in the child's read scope.
    payload = root / "sample.json"
    policy = SandboxPolicy(cwd=str(root), executable_path=exe, mode="strict_exec",
                           readable_paths=(sys.base_prefix, "/usr/lib", "/System/Library", str(payload)),
                           env_allowlist=(), timeout_sec=3, merge_stderr=False,
                           max_output_bytes=32768, max_memory_mb=512)
    program = ("import json\nnamespace = {}\n"
               "with open('sample.json', encoding='utf-8') as f: code, data = json.load(f)\n"
               "try:\n"
               "    exec(code, namespace)\n"
               "    result = json.dumps({'value': namespace['solve'](data)}, allow_nan=False)\n"
               "except Exception as exc:\n"
               "    result = json.dumps({'error': type(exc).__name__})\n"
               "print(result)")
    outputs = []
    for i, case in enumerate(spec["cases"], 1):
        await asyncio.to_thread(payload.write_text, json.dumps([code, case["input"]]), encoding="utf-8")
        run = await engine.execute_argv([exe, "-I", "-B", "-S", "-c", program], policy)
        if run.timed_out:
            raise TimeoutError
        if run.exit_code:
            raise RuntimeError("Python 启动或资源限制")
        try:
            reply = json.loads(run.stdout)
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("Python 执行回执损坏") from exc
        if isinstance(reply, dict) and set(reply) == {"error"}:
            raise ValueError(f"样本 {i} 执行失败 {str(reply['error'])[:180]}")
        if not isinstance(reply, dict) or set(reply) != {"value"}:
            raise RuntimeError("Python 执行回执无效")
        actual = reply["value"]
        require(matches(actual, case["expected"]),
                f"样本 {i} 预期 {str(case['expected'])[:100]}，得到 {str(actual)[:100]}")
        outputs.append({"case": i, "actual": actual})
        checks.append(f"Python 样本 {i}")
    receipt = {"source_sha256": hashlib.sha256(code.encode()).hexdigest(), "outputs": outputs}
    return {"solution.py": code.encode(),
            "execution.json": json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode()}


async def check_delivery(text, fixture, *, timeout=30, inventory=None):
    checks = []
    try:
        try:
            spec = freeze_delivery(fixture)
        except ValueError:
            return {"status": "unverified", "issue": "任务验收数据无效"}
        kind = spec["kind"]
        blocks = re.findall(r"(?ms)^\x60{3}" + ("xlsx" if kind == "excel" else kind)
                            + r"[ \t]*\r?\n(.*?)^\x60{3}[ \t]*\r?$", text)
        require(len(blocks) == 1 and 0 < len(blocks[0].strip()) <= 30000,
                "请按指定格式提交一个完整代码块，最多 30000 字")
        from .delivery_excel import check_excel
        from .delivery_html import check_html
        validator = {"python": check_python, "excel": check_excel, "html": check_html}[kind]
        with tempfile.TemporaryDirectory(prefix="qmx-check-") as folder:
            kwargs = {"inventory": inventory} if kind == "html" else {}
            files = await asyncio.wait_for(validator(blocks[0], spec, Path(folder).resolve(), checks, **kwargs), timeout)
        return {"status": "passed", "kind": kind, "checks": checks, "_files": files,
                "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    except (ValueError, SyntaxError) as exc:
        return {"status": "rejected", "checks": checks, "issue": str(exc)[:320]}
    except Exception as exc:
        return {"status": "unverified", "checks": checks,
                "issue": f"隔离验收环境不可用或超时 ({type(exc).__name__})"}
