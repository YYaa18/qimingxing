from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

MAX_AI_FILL_ROWS = 50
DEFAULT_AI_FILL_LIMIT = 20
MAX_AI_FILL_VALUE_CHARS = 1200
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def ai_column_instruction(column: Dict[str, Any]) -> str:
    config = column.get("ai")
    if isinstance(config, str):
        return config.strip()
    if isinstance(config, dict):
        for key in ("prompt", "instruction", "rule", "description"):
            value = config.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return f"根据每行已有信息，为「{column.get('name') or column.get('column_id')}」生成简短、具体的内容。"


def _cell_text(value: Any, limit: int = 220) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
    else:
        text = str(value)
    text = text.strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def is_empty_ai_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def select_ai_fill_rows(
    table: Any,
    *,
    target_column_id: str,
    row_ids: Sequence[str] = (),
    limit: int = DEFAULT_AI_FILL_LIMIT,
    overwrite: bool = False,
) -> List[Dict[str, Any]]:
    wanted = {str(row_id).strip() for row_id in row_ids if str(row_id).strip()}
    selected: List[Dict[str, Any]] = []
    for row in getattr(table, "rows", None) or []:
        if not isinstance(row, dict):
            continue
        row_id = str(row.get("row_id") or "").strip()
        if wanted and row_id not in wanted:
            continue
        if not wanted and not overwrite and not is_empty_ai_value(row.get(target_column_id)):
            continue
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected


def build_ai_fill_messages(
    table: Any,
    column: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
    *,
    redact: Any = None,
) -> List[Dict[str, str]]:
    columns = [
        item
        for item in (getattr(table, "columns", None) or [])
        if isinstance(item, dict)
    ]
    target_id = str(column.get("column_id") or "")
    source_columns = [
        item
        for item in columns
        if str(item.get("column_id") or "") != target_id
        and str(item.get("type") or "") not in {"formula", "ai"}
    ][:8]
    schema_lines = [
        f"- {item.get('column_id')} | {item.get('name')} | {item.get('type')}"
        for item in columns
    ]
    row_payload = []
    for row in rows:
        values = {"row_id": str(row.get("row_id") or "")}
        for item in source_columns:
            column_id = str(item.get("column_id") or "")
            value = _cell_text(row.get(column_id))
            if value:
                values[column_id] = value
        row_payload.append(values)
    instruction = ai_column_instruction(column)
    system = (
        "你是 AI 智能表的列填充器。只输出严格 JSON 数组，不要 Markdown 代码块、解释或前后缀。"
        "数组项必须是 {\"row_id\": \"...\", \"value\": ...}；row_id 必须来自输入。"
        "value 要简洁、可直接放入单元格；不确定时用空字符串。"
    )
    user = (
        f"表：{getattr(table, 'title', '')}\n"
        f"目标 AI 列：{column.get('name') or target_id}（{target_id}）\n"
        f"生成规则：{instruction}\n\n"
        "列定义（column_id | name | type）：\n"
        + "\n".join(schema_lines)
        + "\n\n待处理行（JSON）：\n"
        + json.dumps(row_payload, ensure_ascii=False, separators=(",", ":"))
    )
    if callable(redact):
        system = redact(system)
        user = redact(user)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user[:24000]},
    ]


def parse_ai_fill_response(
    text: str,
    *,
    allowed_row_ids: Iterable[str],
) -> Dict[str, Any]:
    raw = _FENCE_RE.sub("", str(text or "").strip()).strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("[")
        end = raw.rfind("]")
        if start < 0 or end <= start:
            return {}
        try:
            parsed = json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return {}
    entries: List[Any]
    if isinstance(parsed, list):
        entries = parsed
    elif isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
        entries = parsed["items"]
    elif isinstance(parsed, dict):
        entries = [{"row_id": key, "value": value} for key, value in parsed.items()]
    else:
        return {}
    allowed = {str(row_id) for row_id in allowed_row_ids}
    result: Dict[str, Any] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        row_id = str(entry.get("row_id") or "").strip()
        if not row_id or row_id not in allowed:
            continue
        value = entry.get("value")
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            try:
                text_value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            except (TypeError, ValueError):
                continue
            value = text_value
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
            if len(value) > MAX_AI_FILL_VALUE_CHARS:
                value = value[:MAX_AI_FILL_VALUE_CHARS]
            result[row_id] = value
        elif isinstance(value, (int, float, bool)):
            result[row_id] = value
    return result
