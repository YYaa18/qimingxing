"""Build a new values/formulas-only workbook and recalculate in a private Calc profile."""
import asyncio
import io
import json
import re
import shutil
import sys
from pathlib import Path

from brain.platform.sandbox.macos_seatbelt import MacOSSeatbeltSandbox
from brain.platform.sandbox.policy import SandboxPolicy
from .delivery_check import CELL, SHEET, matches, require

FUNCTIONS = set("SUM SUMIF SUMIFS COUNT COUNTIF COUNTIFS AVERAGE AVERAGEIF MIN MAX IF IFERROR "
                "ROUND ROUNDUP ROUNDDOWN ABS AND OR NOT SUMPRODUCT INDEX MATCH VLOOKUP "
                "XLOOKUP DATE TEXT LEFT RIGHT LEN MEDIAN YEAR MONTH DAY MID TRIM LOWER UPPER".split())


def _formula(value):
    from openpyxl.formula import Tokenizer
    from openpyxl.formula.tokenizer import TokenizerError
    try:
        tokens = Tokenizer(value).items
    except (TokenizerError, IndexError):
        raise ValueError("无法解析公式") from None
    require(0 < len(tokens) <= 128, "公式为空或过长")
    for t in tokens:
        if t.type == "FUNC" and t.subtype == "OPEN":
            if t.value[:-1].upper() in {"XLOOKUP", "_XLFN.XLOOKUP"}:
                # Excel stores post-2007 functions in the OOXML future-function namespace.
                t.value = "_xlfn.XLOOKUP("
            else:
                require(t.value[:-1].upper() in FUNCTIONS, "请使用支持的本地计算函数")
        elif t.type == "OPERAND" and t.subtype == "RANGE":
            ref = t.value.replace("$", "")
            require(re.fullmatch(fr"(?:(?:{SHEET}|'{SHEET}')!)?{CELL}(?::{CELL})?", ref),
                    "仅支持工作簿内有限 A1 引用")
        else:
            require(t.type in ("WHITE-SPACE", "PAREN", "SEP", "OPERATOR-INFIX", "OPERATOR-PREFIX",
                               "OPERATOR-POSTFIX") or (t.type == "FUNC" and t.subtype == "CLOSE")
                    or (t.type == "OPERAND" and t.subtype in ("TEXT", "NUMBER", "LOGICAL")),
                    "不支持的公式表达式")
    return "=" + "".join(t.value for t in tokens)


def _build(code, spec, root):
    from openpyxl import Workbook
    doc = json.loads(code)
    sheets = doc.get("sheets") if isinstance(doc, dict) else None
    require(isinstance(sheets, dict) and 1 <= len(sheets) <= 8, "需要 sheets 对象")
    require(len({k.casefold() for k in sheets}) == len(sheets), "表名重复")
    for i, case in enumerate([spec, *spec.get("variations", [])]):
        book = Workbook()
        book.remove(book.active)
        for name, cells in sheets.items():
            require(re.fullmatch(SHEET, name) and isinstance(cells, dict) and len(cells) <= 512,
                    "表名或单元格数量不合规")
            sheet = book.create_sheet(name)
            for addr, value in cells.items():
                require(re.fullmatch(CELL, addr) and type(value) in (int, float, str, bool)
                        and len(str(value)) <= 512, "需要 A1 地址与标量或公式")
                if str(value).startswith("="):
                    value = _formula(value)
                sheet[addr] = value
        for ref, value in (case["inputs"] if i else {}).items():
            name, addr = ref.split("!")
            require(name in sheets and addr in sheets[name] and book[name][addr].data_type != "f",
                    f"变更输入 {ref} 缺失或为公式")
            book[name][addr] = value
        for ref in spec["expected"]:
            name, addr = ref.split("!")
            require(name in sheets and book[name][addr].data_type == "f", f"{ref} 必须为公式")
        book.save(root / f"case{i}.xlsx")


def _verify(spec, out, checks):
    from openpyxl import load_workbook
    for i, case in enumerate([spec, *spec.get("variations", [])]):
        raw = (out / f"case{i}.xlsx").read_bytes()
        if i == 0:
            original = raw
        book = load_workbook(io.BytesIO(raw), data_only=True)
        formulas = load_workbook(io.BytesIO(raw))
        for sheet in book:
            for cell in sheet._cells.values():
                require(cell.data_type != "e", f"复算 {i} {sheet.title}!{cell.coordinate} {cell.value}")
        for ref, expected in case["expected"].items():
            name, addr = ref.split("!")
            actual = book[name][addr].value
            require(formulas[name][addr].data_type == "f" and matches(actual, expected),
                    f"复算 {i} {ref} 预期 {expected}，得到 {actual}")
            checks.append(f"复算 {i} {ref}")
    return {"workbook.xlsx": original}


async def check_excel(code, spec, root, checks):
    await asyncio.to_thread(_build, code, spec, root)
    out = root / "out"
    out.mkdir()
    executable = shutil.which("soffice") or shutil.which("libreoffice")
    if not executable and sys.platform == "darwin":
        executable = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
    binary = Path(executable) if executable else None
    engine = MacOSSeatbeltSandbox()
    if not engine.is_available() or binary is None or not binary.is_file():
        raise RuntimeError("需要 LibreOffice 与 Seatbelt")
    policy = SandboxPolicy(cwd=str(root), writable_paths=(str(root),), timeout_sec=22,
                           max_memory_mb=2048, env_allowlist=("PATH", "LANG"),
                           env_overrides=(("HOME", str(root)), ("TMPDIR", str(root)))).with_default_denied()
    result = await engine.execute_argv([
        str(binary), "-env:UserInstallation=" + (root / "profile").as_uri(),
        "--headless", "--nolockcheck", "--norestore", "--nodefault", "--convert-to", "xlsx", "--outdir",
        str(out), *map(str, sorted(root.glob("case*.xlsx")))], policy)
    if result.exit_code or result.timed_out:
        raise RuntimeError("Calc 复算失败")
    return await asyncio.to_thread(_verify, spec, out, checks)
