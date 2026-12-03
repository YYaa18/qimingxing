from __future__ import annotations

import ast
import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

MAX_FORMULA_LENGTH = 2000
FORMULA_ERROR = "#ERROR"

_BRACE_RE = re.compile(r"\{([^{}]+)\}")
_ALLOWED_NODES = (
    ast.Expression,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Call,
    ast.List,
    ast.Tuple,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
    ast.expr_context,
)


class FormulaError(ValueError):
    """Raised when a formula is invalid, unsafe, or cannot be evaluated."""


def _normalize_number(value: float) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FormulaError("公式结果不是有限数字")
        if value.is_integer():
            return int(value)
    return value


def _to_number(value: Any) -> float:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if value is None:
        return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    percent = text.endswith("%")
    if percent:
        text = text[:-1]
    for token in ("¥", "￥", "$", ",", "，"):
        text = text.replace(token, "")
    text = text.strip()
    if not text:
        return 0.0
    try:
        number = float(text)
    except ValueError as exc:
        raise FormulaError(f"不是数字: {value}") from exc
    return number / 100.0 if percent else number


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        normalized = _normalize_number(value)
        return str(normalized)
    if isinstance(value, list):
        return "、".join(_to_text(item) for item in value)
    return str(value)


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "false", "0", "no", "否", "未完成"}
    return bool(value)


def _text_like(value: Any) -> bool:
    return isinstance(value, str)


def _numeric_like(value: Any) -> bool:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return True
    if isinstance(value, str):
        try:
            _to_number(value)
            return True
        except FormulaError:
            return False
    return False


class _ColumnIndex:
    def __init__(self, columns: Sequence[Dict[str, Any]]) -> None:
        self.by_id: Dict[str, str] = {}
        self.by_name: Dict[str, str] = {}
        for column in columns:
            if not isinstance(column, dict):
                continue
            column_id = str(column.get("column_id") or "").strip()
            if not column_id:
                continue
            self.by_id[column_id] = column_id
            name = str(column.get("name") or "").strip()
            if name:
                self.by_name[name.casefold()] = column_id


class _FormulaContext:
    def __init__(self, row: Dict[str, Any], index: _ColumnIndex) -> None:
        self.row = row
        self.index = index

    def resolve(self, name: str) -> Any:
        key = str(name or "").strip()
        if key in self.index.by_id:
            return self.row.get(key)
        column_id = self.index.by_name.get(key.casefold())
        if column_id:
            return self.row.get(column_id)
        raise FormulaError(f"未知列: {key}")

    def resolve_name(self, name: str) -> Any:
        upper = name.upper()
        if upper in {"NULL", "NONE"}:
            return None
        if upper in {"TRUE", "FALSE"}:
            return upper == "TRUE"
        return self.resolve(name)


def _preprocess(expression: str) -> str:
    def replace(match: re.Match[str]) -> str:
        return f"__col__({json.dumps(match.group(1).strip(), ensure_ascii=False)})"

    return _BRACE_RE.sub(replace, expression)


def _call_function(
    name: str,
    args: List[ast.AST],
    evaluate: Callable[[ast.AST], Any],
) -> Any:
    upper = name.upper()
    if upper == "IF":
        if len(args) != 3:
            raise FormulaError("IF 需要 3 个参数")
        return evaluate(args[1]) if _truthy(evaluate(args[0])) else evaluate(args[2])
    if upper == "IFERROR":
        if len(args) != 2:
            raise FormulaError("IFERROR 需要 2 个参数")
        try:
            return evaluate(args[0])
        except FormulaError:
            return evaluate(args[1])
    if upper == "COALESCE":
        for arg in args:
            value = evaluate(arg)
            if value is not None and _to_text(value).strip():
                return value
        return None

    values = [evaluate(arg) for arg in args]
    if upper == "SUM":
        return _normalize_number(sum(_to_number(value) for value in values))
    if upper == "AVG":
        numbers = [_to_number(value) for value in values]
        return _normalize_number(sum(numbers) / len(numbers)) if numbers else None
    if upper == "MIN":
        numbers = [_to_number(value) for value in values]
        return _normalize_number(min(numbers)) if numbers else None
    if upper == "MAX":
        numbers = [_to_number(value) for value in values]
        return _normalize_number(max(numbers)) if numbers else None
    if upper == "ROUND":
        if not 1 <= len(values) <= 2:
            raise FormulaError("ROUND 需要 1–2 个参数")
        digits = int(_to_number(values[1])) if len(values) == 2 else 0
        return _normalize_number(round(_to_number(values[0]), digits))
    if upper == "ABS":
        if len(values) != 1:
            raise FormulaError("ABS 需要 1 个参数")
        return _normalize_number(abs(_to_number(values[0])))
    if upper == "CONCAT":
        return "".join(_to_text(value) for value in values)
    if upper == "LEN":
        if len(values) != 1:
            raise FormulaError("LEN 需要 1 个参数")
        return len(_to_text(values[0]))
    if upper == "UPPER":
        if len(values) != 1:
            raise FormulaError("UPPER 需要 1 个参数")
        return _to_text(values[0]).upper()
    if upper == "LOWER":
        if len(values) != 1:
            raise FormulaError("LOWER 需要 1 个参数")
        return _to_text(values[0]).lower()
    if upper == "CONTAINS":
        if len(values) != 2:
            raise FormulaError("CONTAINS 需要 2 个参数")
        return _to_text(values[1]) in _to_text(values[0])
    if upper == "ISEMPTY":
        if len(values) != 1:
            raise FormulaError("ISEMPTY 需要 1 个参数")
        return not _to_text(values[0]).strip()
    raise FormulaError(f"不支持的函数: {name}")


def _compare(left: Any, op: ast.cmpop, right: Any) -> bool:
    if isinstance(op, (ast.Eq, ast.NotEq)):
        if _numeric_like(left) and _numeric_like(right):
            equal = _to_number(left) == _to_number(right)
        else:
            equal = _to_text(left) == _to_text(right)
        return equal if isinstance(op, ast.Eq) else not equal
    if isinstance(op, (ast.In, ast.NotIn)):
        needle = _to_text(left)
        haystack = right if isinstance(right, (list, tuple)) else [_to_text(right)]
        found = any(needle == _to_text(item) for item in haystack)
        return found if isinstance(op, ast.In) else not found
    if _numeric_like(left) and _numeric_like(right):
        left_value: Any = _to_number(left)
        right_value: Any = _to_number(right)
    else:
        left_value = _to_text(left)
        right_value = _to_text(right)
    if isinstance(op, ast.Gt):
        return left_value > right_value
    if isinstance(op, ast.GtE):
        return left_value >= right_value
    if isinstance(op, ast.Lt):
        return left_value < right_value
    if isinstance(op, ast.LtE):
        return left_value <= right_value
    raise FormulaError("不支持的比较运算")


def _validate(node: ast.AST) -> None:
    if not isinstance(node, _ALLOWED_NODES):
        raise FormulaError(f"公式包含不允许的语法: {type(node).__name__}")
    for child in ast.iter_child_nodes(node):
        _validate(child)


def _eval_node(node: ast.AST, context: _FormulaContext) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, context)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (str, int, float, bool)) or node.value is None:
            return node.value
        raise FormulaError("公式常量类型不支持")
    if isinstance(node, ast.Name):
        return context.resolve_name(node.id)
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, context)
        right = _eval_node(node.right, context)
        if isinstance(node.op, ast.Add) and (_text_like(left) or _text_like(right)):
            return _to_text(left) + _to_text(right)
        left_number = _to_number(left)
        right_number = _to_number(right)
        if isinstance(node.op, ast.Add):
            return _normalize_number(left_number + right_number)
        if isinstance(node.op, ast.Sub):
            return _normalize_number(left_number - right_number)
        if isinstance(node.op, ast.Mult):
            return _normalize_number(left_number * right_number)
        if isinstance(node.op, ast.Div):
            if right_number == 0:
                raise FormulaError("不能除以 0")
            return _normalize_number(left_number / right_number)
        if isinstance(node.op, ast.FloorDiv):
            if right_number == 0:
                raise FormulaError("不能除以 0")
            return _normalize_number(left_number // right_number)
        if isinstance(node.op, ast.Mod):
            if right_number == 0:
                raise FormulaError("不能除以 0")
            return _normalize_number(left_number % right_number)
        raise FormulaError("不支持的运算符")
    if isinstance(node, ast.UnaryOp):
        value = _eval_node(node.operand, context)
        if isinstance(node.op, ast.Not):
            return not _truthy(value)
        number = _to_number(value)
        return _normalize_number(number if isinstance(node.op, ast.UAdd) else -number)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for value_node in node.values:
                result = _eval_node(value_node, context)
                if not _truthy(result):
                    return result
            return result
        result = False
        for value_node in node.values:
            result = _eval_node(value_node, context)
            if _truthy(result):
                return result
        return result
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, context)
        for index, op in enumerate(node.ops):
            right = _eval_node(node.comparators[index], context)
            if not _compare(left, op, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval_node(node.body, context) if _truthy(_eval_node(node.test, context)) else _eval_node(node.orelse, context)
    if isinstance(node, ast.List):
        return [_eval_node(item, context) for item in node.elts]
    if isinstance(node, ast.Tuple):
        return [_eval_node(item, context) for item in node.elts]
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise FormulaError("公式只支持简单函数调用")
        if node.func.id == "__col__":
            if len(node.args) != 1:
                raise FormulaError("列引用格式错误")
            name = _eval_node(node.args[0], context)
            return context.resolve(str(name))
        return _call_function(node.func.id, list(node.args), lambda item: _eval_node(item, context))
    raise FormulaError(f"不支持的公式语法: {type(node).__name__}")


def compile_formula(expression: str) -> Optional[ast.Expression]:
    text = str(expression or "").strip()
    if text.startswith("="):
        text = text[1:].strip()
    if not text:
        return None
    if len(text) > MAX_FORMULA_LENGTH:
        raise FormulaError("公式过长")
    try:
        tree = ast.parse(_preprocess(text), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"公式语法错误: {exc.msg}") from exc
    _validate(tree)
    return tree


def evaluate_compiled(
    tree: ast.Expression,
    row: Dict[str, Any],
    index: _ColumnIndex,
) -> Any:
    return _eval_node(tree, _FormulaContext(row, index))


def evaluate_formula(
    expression: str,
    row: Dict[str, Any],
    columns: Sequence[Dict[str, Any]],
) -> Any:
    tree = compile_formula(expression)
    if tree is None:
        return None
    return evaluate_compiled(tree, row, _ColumnIndex(columns))


def evaluate_formulas(
    columns: Sequence[Dict[str, Any]],
    rows: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return copied rows with formula columns recomputed; never mutates canonical rows."""
    formula_columns: List[tuple[str, Optional[ast.Expression]]] = []
    formula_ids: set[str] = set()
    for column in columns:
        if not isinstance(column, dict) or str(column.get("type")) != "formula":
            continue
        column_id = str(column.get("column_id") or "").strip()
        if not column_id:
            continue
        formula_ids.add(column_id)
        expression = str(column.get("formula") or "").strip()
        if not expression:
            continue
        try:
            tree = compile_formula(expression)
        except FormulaError:
            tree = None
        formula_columns.append((column_id, tree))
    if not formula_ids:
        return [dict(row) for row in rows]

    index = _ColumnIndex(columns)

    def referenced_columns(tree: Optional[ast.Expression]) -> set[str]:
        if tree is None:
            return set()
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "__col__" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        key = arg.value.strip()
                        found.add(index.by_name.get(key.casefold(), key))
            elif isinstance(node, ast.Name):
                found.add(index.by_name.get(node.id.casefold(), node.id))
        return found & formula_ids

    has_formula_dependencies = any(
        referenced_columns(tree) for _, tree in formula_columns
    )
    passes = len(formula_columns) + 1 if has_formula_dependencies else 1

    computed = [dict(row) for row in rows]
    for row in computed:
        for column_id in formula_ids:
            row.pop(column_id, None)

    # Formula columns may depend on other formula columns; iterate until stable.
    for _ in range(passes):
        changed = False
        for row in computed:
            context = _FormulaContext(row, index)
            for column_id, tree in formula_columns:
                try:
                    value = (
                        FORMULA_ERROR
                        if tree is None
                        else _eval_node(tree, context)
                    )
                except FormulaError:
                    value = FORMULA_ERROR
                if row.get(column_id) != value:
                    row[column_id] = value
                    changed = True
        if not changed:
            break
    return computed
