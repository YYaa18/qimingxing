"""Trusted full-dataset sheet aggregation (E4.2) and grounded presentation validation (E4.3).

All calculations run over the complete matching row set (never a 50/200-row page)
and share the same currency-precision zero-denominator guard as
``sheet_web/src/views.ts`` (`ABS_ZERO_EPSILON = 1e-6`).
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.sheet.store import (
    SheetStoreError,
    _matches_filter,
    _normalize_filters,
    _resolve_column_key,
    _row_matches_search,
)

ABS_ZERO_EPSILON = 1e-6
_CURRENCY_RE = re.compile(r"^[¥￥$€£]?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*(?:元|万|%)?$")
_FACT_REF_RE = re.compile(r"\{([a-zA-Z0-9_.-]+)\.([a-zA-Z0-9_]+)\}")

ALLOWED_BLOCK_KINDS = frozenset(
    {
        "sentence",
        "callout",
        "metric_strip",
        "table",
        "bar_chart",
        "list",
        "timeline",
        "draft",
        "source",
        "actions",
    }
)


def parse_numeric_value(raw: Any) -> Optional[float]:
    """Parse numeric or currency values strictly; return None for missing/non-numeric."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None
    text = str(raw).strip()
    if not text:
        return None
    cleaned = text.replace(",", "").replace(" ", "")
    for prefix in ("¥", "￥", "$", "€", "£", "CNY", "USD"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
    if cleaned.endswith("元"):
        cleaned = cleaned[:-1].strip()
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def is_effectively_zero(value: float, *, is_currency: bool = False) -> bool:
    """Currency-precision zero guard aligned with sheet_web/src/views.ts (A1)."""
    if not math.isfinite(value):
        return True
    if abs(value) < ABS_ZERO_EPSILON:
        return True
    if is_currency and round(value * 100.0) == 0:
        return True
    return False


def format_percent(ratio: Optional[float], *, decimals: int = 1) -> Optional[str]:
    if ratio is None or not math.isfinite(ratio):
        return None
    pct = ratio * 100.0
    if abs(pct - round(pct)) < 0.05:
        return f"{round(pct)}%"
    return f"{pct:.{decimals}f}%"


def _column_meta(table: Any, key: str) -> Dict[str, Any]:
    for col in getattr(table, "columns", None) or []:
        if isinstance(col, dict) and str(col.get("column_id") or "") == key:
            return col
    return {}


def _is_currency_column(col_meta: Dict[str, Any]) -> bool:
    col_type = str(col_meta.get("type") or "").strip().lower()
    if col_type == "currency":
        return True
    name = str(col_meta.get("name") or "")
    return any(tok in name for tok in ("金额", "预算", "回款", "成本", "费用", "收入", "价格", "营收"))


def _detect_unit(col_meta: Dict[str, Any]) -> str:
    if _is_currency_column(col_meta):
        return str(col_meta.get("currency") or "CNY")
    return ""


def filter_table_rows(
    table: Any,
    *,
    filters: Optional[Sequence[Dict[str, Any]]] = None,
    search: str = "",
    row_ids: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Return all rows matching filters, search, and optional explicit row_ids."""
    rows = [r for r in (getattr(table, "rows", None) or []) if isinstance(r, dict)]
    if row_ids is not None:
        wanted = {str(rid).strip() for rid in row_ids if str(rid).strip()}
        rows = [r for r in rows if str(r.get("row_id") or "") in wanted]
    normalized_filters = _normalize_filters(filters)
    for item in normalized_filters:
        key = _resolve_column_key(table, item["column"])
        op = item["op"]
        value = item["value"]
        rows = [row for row in rows if _matches_filter(row.get(key), op, value)]
    if str(search or "").strip():
        rows = [row for row in rows if _row_matches_search(row, str(search))]
    return rows


def aggregate_table(
    table: Any,
    *,
    filters: Optional[Sequence[Dict[str, Any]]] = None,
    search: str = "",
    row_ids: Optional[Sequence[str]] = None,
    group_by: str = "",
    metric_column: str = "",
    denominator_scope: str = "filtered",
    period_column: str = "",
    top_n: Optional[int] = None,
) -> Dict[str, Any]:
    """Compute trusted full-dataset aggregations with verifiable fact references.

    Always aggregates across ALL matching rows before applying any optional
    ``top_n`` display cap (overflow groups are merged into ``其他``).
    """
    all_rows = [r for r in (getattr(table, "rows", None) or []) if isinstance(r, dict)]
    matched_rows = filter_table_rows(
        table,
        filters=filters,
        search=search,
        row_ids=row_ids,
    )
    denom_rows = all_rows if str(denominator_scope or "filtered").strip().lower() == "all" else matched_rows

    metric_key = _resolve_column_key(table, metric_column) if str(metric_column or "").strip() else ""
    metric_meta = _column_meta(table, metric_key) if metric_key else {}
    is_currency = _is_currency_column(metric_meta) if metric_key else False
    unit = _detect_unit(metric_meta) if metric_key else ""

    group_key = _resolve_column_key(table, group_by) if str(group_by or "").strip() else ""
    period_key = _resolve_column_key(table, period_column) if str(period_column or "").strip() else ""

    matched_row_ids = [str(r.get("row_id") or "") for r in matched_rows if str(r.get("row_id") or "")]
    denom_row_ids = [str(r.get("row_id") or "") for r in denom_rows if str(r.get("row_id") or "")]

    def _summarize_metric(rows_slice: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        vals: List[float] = []
        missing = 0
        for r in rows_slice:
            v = parse_numeric_value(r.get(metric_key)) if metric_key else None
            if v is None:
                missing += 1
            else:
                vals.append(v)
        total = sum(vals) if vals else 0.0
        if is_currency and is_effectively_zero(total, is_currency=True):
            total = 0.0
        return {
            "known_count": len(vals),
            "missing_count": missing,
            "sum": round(total, 6) if vals else None,
            "avg": round(total / len(vals), 6) if vals else None,
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
        }

    overall_metric = _summarize_metric(matched_rows) if metric_key else None
    denom_metric = _summarize_metric(denom_rows) if metric_key else None

    overall_denom_count = len(denom_rows)
    overall_denom_sum = (denom_metric or {}).get("sum")
    count_zero_denom = overall_denom_count == 0
    sum_zero_denom = (
        overall_denom_sum is None
        or is_effectively_zero(float(overall_denom_sum), is_currency=is_currency)
    )

    facts: List[Dict[str, Any]] = []
    # Overall count fact
    count_ratio = None if count_zero_denom else (len(matched_rows) / overall_denom_count)
    facts.append(
        {
            "id": "scope_count",
            "metric": "row_count",
            "label": "匹配记录数",
            "row_ids": matched_row_ids,
            "denominator_row_ids": denom_row_ids,
            "numerator": len(matched_rows),
            "denominator": overall_denom_count,
            "value": len(matched_rows),
            "ratio": round(count_ratio, 6) if count_ratio is not None else None,
            "percent": format_percent(count_ratio),
            "zero_denominator": count_zero_denom,
            "unit": "条",
            "missing_count": 0,
        }
    )

    if metric_key and overall_metric is not None:
        m_sum = overall_metric["sum"]
        m_ratio = (
            None
            if (sum_zero_denom or m_sum is None)
            else (float(m_sum) / float(overall_denom_sum))
        )
        facts.append(
            {
                "id": "scope_sum",
                "metric": "sum",
                "column": metric_meta.get("name") or metric_key,
                "label": f"{metric_meta.get('name') or metric_key}合计",
                "row_ids": matched_row_ids,
                "denominator_row_ids": denom_row_ids,
                "numerator": m_sum,
                "denominator": overall_denom_sum,
                "value": m_sum,
                "ratio": round(m_ratio, 6) if m_ratio is not None else None,
                "percent": format_percent(m_ratio),
                "zero_denominator": sum_zero_denom,
                "unit": unit,
                "known_count": overall_metric["known_count"],
                "missing_count": overall_metric["missing_count"],
            }
        )

    groups_out: List[Dict[str, Any]] = []
    distinct_count: Optional[int] = None
    if group_key:
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for r in matched_rows:
            raw_g = r.get(group_key)
            label = str(raw_g).strip() if raw_g is not None and str(raw_g).strip() else "未填写"
            buckets.setdefault(label, []).append(r)
        distinct_count = len(buckets)

        raw_groups: List[Dict[str, Any]] = []
        for idx, (label, bucket_rows) in enumerate(buckets.items()):
            b_row_ids = [str(r.get("row_id") or "") for r in bucket_rows if str(r.get("row_id") or "")]
            c_ratio = None if count_zero_denom else (len(bucket_rows) / overall_denom_count)
            entry: Dict[str, Any] = {
                "group": label,
                "count": len(bucket_rows),
                "count_ratio": round(c_ratio, 6) if c_ratio is not None else None,
                "count_percent": format_percent(c_ratio),
                "row_ids": b_row_ids,
            }
            if metric_key:
                bm = _summarize_metric(bucket_rows)
                b_sum = bm["sum"]
                s_ratio = (
                    None
                    if (sum_zero_denom or b_sum is None)
                    else (float(b_sum) / float(overall_denom_sum))
                )
                entry.update(
                    {
                        "sum": b_sum,
                        "avg": bm["avg"],
                        "known_count": bm["known_count"],
                        "missing_count": bm["missing_count"],
                        "sum_ratio": round(s_ratio, 6) if s_ratio is not None else None,
                        "sum_percent": format_percent(s_ratio),
                        "zero_denominator": sum_zero_denom,
                        "unit": unit,
                    }
                )
            raw_groups.append(entry)

        # Deterministic sort: by metric sum desc if available (and non-zero), else count desc, then group name
        if metric_key and not sum_zero_denom:
            raw_groups.sort(key=lambda g: (-(g.get("sum") if g.get("sum") is not None else -math.inf), -g["count"], g["group"]))
        else:
            raw_groups.sort(key=lambda g: (-g["count"], g["group"]))

        if top_n is not None and top_n > 0 and len(raw_groups) > top_n:
            head = raw_groups[:top_n]
            tail = raw_groups[top_n:]
            other_row_ids = [rid for g in tail for rid in g["row_ids"]]
            other_count = sum(g["count"] for g in tail)
            other_c_ratio = None if count_zero_denom else (other_count / overall_denom_count)
            other_entry: Dict[str, Any] = {
                "group": "其他",
                "is_other": True,
                "merged_groups": [g["group"] for g in tail],
                "count": other_count,
                "count_ratio": round(other_c_ratio, 6) if other_c_ratio is not None else None,
                "count_percent": format_percent(other_c_ratio),
                "row_ids": other_row_ids,
            }
            if metric_key:
                tail_sums = [g["sum"] for g in tail if g.get("sum") is not None]
                o_sum = round(sum(tail_sums), 6) if tail_sums else None
                if o_sum is not None and is_currency and is_effectively_zero(o_sum, is_currency=True):
                    o_sum = 0.0
                o_s_ratio = (
                    None
                    if (sum_zero_denom or o_sum is None)
                    else (float(o_sum) / float(overall_denom_sum))
                )
                other_entry.update(
                    {
                        "sum": o_sum,
                        "known_count": sum(g.get("known_count", 0) for g in tail),
                        "missing_count": sum(g.get("missing_count", 0) for g in tail),
                        "sum_ratio": round(o_s_ratio, 6) if o_s_ratio is not None else None,
                        "sum_percent": format_percent(o_s_ratio),
                        "zero_denominator": sum_zero_denom,
                        "unit": unit,
                    }
                )
            groups_out = [*head, other_entry]
        else:
            groups_out = raw_groups

        for idx, g in enumerate(groups_out):
            use_sum = bool(metric_key and not sum_zero_denom and g.get("sum") is not None)
            facts.append(
                {
                    "id": f"group_{idx}",
                    "metric": "amount_share" if use_sum else "count_share",
                    "label": g["group"],
                    "row_ids": g["row_ids"],
                    "denominator_row_ids": denom_row_ids,
                    "numerator": g["sum"] if use_sum else g["count"],
                    "denominator": overall_denom_sum if use_sum else overall_denom_count,
                    "value": g["sum"] if use_sum else g["count"],
                    "ratio": g["sum_ratio"] if use_sum else g["count_ratio"],
                    "percent": g["sum_percent"] if use_sum else g["count_percent"],
                    "zero_denominator": sum_zero_denom if metric_key else count_zero_denom,
                    "unit": unit if use_sum else "条",
                    "missing_count": g.get("missing_count", 0),
                }
            )

    periods_out: List[Dict[str, Any]] = []
    if period_key and metric_key:
        period_buckets: Dict[str, List[Dict[str, Any]]] = {}
        for r in matched_rows:
            p_raw = r.get(period_key)
            p_label = str(p_raw).strip() if p_raw is not None and str(p_raw).strip() else ""
            if p_label:
                period_buckets.setdefault(p_label, []).append(r)
        prev_val: Optional[float] = None
        prev_growth: Optional[float] = None
        for idx, p_label in enumerate(sorted(period_buckets.keys(), key=_period_sort_key)):
            p_rows = period_buckets[p_label]
            pm = _summarize_metric(p_rows)
            p_sum = pm["sum"]
            diff_val: Optional[float] = None
            growth_ratio: Optional[float] = None
            growth_pp_delta: Optional[float] = None
            if prev_val is not None and p_sum is not None:
                diff_val = round(p_sum - prev_val, 6)
                if not is_effectively_zero(prev_val, is_currency=is_currency):
                    growth_ratio = round((p_sum - prev_val) / abs(prev_val), 6)
                    if prev_growth is not None:
                        growth_pp_delta = round((growth_ratio - prev_growth) * 100.0, 2)
            p_entry = {
                "period": p_label,
                "count": len(p_rows),
                "sum": p_sum,
                "diff": diff_val,
                "growth_ratio": growth_ratio,
                "growth_percent": format_percent(growth_ratio),
                "growth_pp_delta": growth_pp_delta,
                "row_ids": [str(r.get("row_id") or "") for r in p_rows if str(r.get("row_id") or "")],
                "unit": unit,
            }
            periods_out.append(p_entry)
            if p_sum is not None:
                prev_val = p_sum
            if growth_ratio is not None:
                prev_growth = growth_ratio

    return {
        "path": getattr(table, "path", ""),
        "title": getattr(table, "title", ""),
        "revision": getattr(table, "revision", ""),
        "total_rows": len(all_rows),
        "matched_rows": len(matched_rows),
        "denominator_scope": "all" if str(denominator_scope or "filtered").strip().lower() == "all" else "filtered",
        "denominator_count": overall_denom_count,
        "metric_column": metric_meta.get("name") or metric_key or None,
        "unit": unit,
        "metric_summary": overall_metric,
        "zero_denominator": sum_zero_denom if metric_key else count_zero_denom,
        "group_by": _column_meta(table, group_key).get("name") or group_key if group_key else None,
        "distinct_count": distinct_count,
        "groups": groups_out,
        "periods": periods_out,
        "facts": facts,
    }


_ZH_MONTH_MAP = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
}
_ISO_PERIOD_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})(?:[-/.月](\d{1,2}))?日?$")
_MONTH_NUM_RE = re.compile(r"^(\d{1,2})\s*月$")
_MONTH_ZH_RE = re.compile(r"^(十[一二]|[一二三四五六七八九十])\s*月$")
_QUARTER_RE = re.compile(r"^(?:(\d{4})\s*[-年]?\s*)?[Qq第]([1-4一二三四])(?:季度)?$")
_REVISION_NOISE_RE = re.compile(r"(?:[·•|\s-]*\brevision\s+[0-9a-fA-F]{6,}\b)", re.IGNORECASE)


def _period_sort_key(label: str) -> Tuple[int, int, int, int, str]:
    """Chronological sort key for ISO dates, Chinese months (8月/9月/10月/十二月), and quarters."""
    text = str(label or "").strip()
    m = _ISO_PERIOD_RE.match(text)
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), text)
    m = _MONTH_NUM_RE.match(text)
    if m:
        return (1, 0, int(m.group(1)), 0, text)
    m = _MONTH_ZH_RE.match(text)
    if m:
        return (1, 0, _ZH_MONTH_MAP.get(m.group(1), 99), 0, text)
    m = _QUARTER_RE.match(text)
    if m:
        q_raw = m.group(2)
        q_num = int(q_raw) if q_raw.isdigit() else _ZH_MONTH_MAP.get(q_raw, 9)
        return (2, int(m.group(1) or 0), q_num, 0, text)
    if text.isdigit():
        return (3, int(text), 0, 0, text)
    return (9, 0, 0, 0, text)


def _strip_unsafe_tags(text: str) -> str:
    return re.sub(r"<\s*/?\s*(?:script|iframe|object|embed|style)\b[^>]*>", "", str(text or ""), flags=re.IGNORECASE)


def _clean_scope_label(text: str) -> str:
    cleaned = _REVISION_NOISE_RE.sub("", _strip_unsafe_tags(text)).strip(" ·•|-")
    return cleaned[:160]


def _normalize_block_fields(block: Dict[str, Any], *, index: int = 0) -> Dict[str, Any]:
    """Normalize common real-model field aliases (e.g. bar_chart.data/categories+series, table.columns/{row_id,cells})."""
    kind = block["kind"]
    if not block.get("block_id"):
        block["block_id"] = str(block.get("id") or f"b{index}")
    if kind == "table":
        raw_cols = block.get("headers") if isinstance(block.get("headers"), list) else block.get("columns")
        col_keys: List[str] = []
        headers: List[str] = []
        if isinstance(raw_cols, list):
            for c in raw_cols:
                if isinstance(c, dict):
                    label = str(c.get("label") or c.get("name") or c.get("title") or c.get("key") or "").strip()
                    key = str(c.get("key") or c.get("field") or label).strip()
                    if label or key:
                        headers.append(label or key)
                        col_keys.append(key or label)
                else:
                    s = str(c).strip()
                    if s:
                        headers.append(s)
                        col_keys.append(s)
        raw_rows = block.get("rows") if isinstance(block.get("rows"), list) else (block.get("data") if isinstance(block.get("data"), list) else [])
        block_row_ids = block.get("row_ids") if isinstance(block.get("row_ids"), list) else []
        if not headers and raw_rows and isinstance(raw_rows[0], dict):
            first = raw_rows[0]
            sample_obj = first["cells"] if isinstance(first.get("cells"), dict) else first
            col_keys = [str(k) for k in sample_obj.keys() if k not in ("row_id", "cells")]
            headers = list(col_keys)
        norm_rows: List[List[Any]] = []
        norm_row_ids: List[Optional[str]] = []
        for idx, r in enumerate(raw_rows):
            fallback_rid = str(block_row_ids[idx]) if idx < len(block_row_ids) and block_row_ids[idx] else None
            if isinstance(r, list):
                norm_rows.append(r)
                norm_row_ids.append(fallback_rid)
            elif isinstance(r, dict):
                rid = str(r.get("row_id") or "").strip() or fallback_rid
                norm_row_ids.append(rid)
                if isinstance(r.get("cells"), list):
                    norm_rows.append(list(r["cells"]))
                elif isinstance(r.get("cells"), dict):
                    cmap = r["cells"]
                    keys = col_keys or list(cmap.keys())
                    norm_rows.append([cmap.get(k, cmap.get(h, "—")) for k, h in zip(keys, headers or keys)])
                else:
                    keys = col_keys or [k for k in r.keys() if k != "row_id"]
                    norm_rows.append([r.get(k, r.get(h, "—")) for k, h in zip(keys, headers or keys)])
        block["headers"] = headers
        block["rows"] = norm_rows
        if any(norm_row_ids):
            block["row_ids"] = norm_row_ids
    elif kind == "bar_chart":
        norm_items: List[Dict[str, Any]] = []
        if isinstance(block.get("categories"), list) and isinstance(block.get("series"), list) and block["series"]:
            categories = [str(c or "未填写") for c in block["categories"]]
            series_list = [s for s in block["series"] if isinstance(s, dict)]
            multi = len(series_list) > 1
            for s in series_list:
                s_name = str(s.get("name") or s.get("label") or "").strip()
                vals = s.get("values") if isinstance(s.get("values"), list) else (s.get("data") if isinstance(s.get("data"), list) else [])
                rid_groups = s.get("row_ids") if isinstance(s.get("row_ids"), list) else []
                for idx, cat in enumerate(categories):
                    val = vals[idx] if idx < len(vals) else None
                    rids = rid_groups[idx] if idx < len(rid_groups) and isinstance(rid_groups[idx], list) else None
                    norm_items.append(
                        {
                            "label": f"{cat} · {s_name}" if (multi and s_name) else cat,
                            "value": val,
                            "display_value": val,
                            "percent": None,
                            "row_ids": rids,
                        }
                    )
        else:
            raw_items = (
                block.get("items")
                or block.get("data")
                or block.get("bars")
                or block.get("series")
                or []
            )
            if isinstance(raw_items, list):
                for it in raw_items:
                    if not isinstance(it, dict):
                        continue
                    val = it.get("value")
                    if val is None:
                        for k in ("amount", "y", "count", "score", "metric", "total"):
                            if it.get(k) is not None:
                                val = it.get(k)
                                break
                    norm_items.append(
                        {
                            "label": str(it.get("label") or it.get("name") or it.get("category") or it.get("x") or "未填写"),
                            "value": val,
                            "display_value": it.get("display_value") or it.get("formatted") or it.get("display") or val,
                            "percent": it.get("percent") or it.get("share"),
                            "row_ids": it.get("row_ids") if isinstance(it.get("row_ids"), list) else (it.get("source_rows") if isinstance(it.get("source_rows"), list) else None),
                        }
                    )
        block["items"] = norm_items
    elif kind == "metric_strip":
        raw_items = block.get("items") or block.get("metrics") or block.get("cards") or []
        norm_items = []
        if isinstance(raw_items, list):
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                norm_items.append(
                    {
                        "label": str(it.get("label") or it.get("title") or it.get("name") or "指标"),
                        "value": str(it.get("display_value") or it.get("value") or it.get("number") or "—"),
                        "sublabel": str(it.get("sublabel") or it.get("hint") or it.get("subtitle") or it.get("detail") or it.get("note") or ""),
                    }
                )
        block["items"] = norm_items
    elif kind in ("list", "timeline"):
        raw_items = block.get("items") or block.get("entries") or block.get("events") or []
        norm_items = []
        if isinstance(raw_items, list):
            for it in raw_items:
                if isinstance(it, str):
                    norm_items.append({"text": it})
                elif isinstance(it, dict):
                    norm_items.append(
                        {
                            "label": str(it.get("label") or it.get("title") or it.get("text") or ""),
                            "text": str(it.get("text") or it.get("detail") or it.get("label") or ""),
                            "date": str(it.get("date") or it.get("period") or it.get("time") or ""),
                            "badge": str(it.get("badge") or it.get("status") or ""),
                        }
                    )
        block["items"] = norm_items
    elif kind == "draft":
        if not block.get("text"):
            block["text"] = str(block.get("content") or block.get("body") or "")
    elif kind == "source":
        if not block.get("row_ids") and isinstance(block.get("rows"), list):
            block["row_ids"] = block["rows"]
    return block


def _resolve_fact_template(template: str, facts_by_id: Dict[str, Dict[str, Any]]) -> str:
    def _replace(match: re.Match[str]) -> str:
        fid, field_name = match.group(1), match.group(2)
        fact = facts_by_id.get(fid)
        if not fact:
            return "—"
        val = fact.get(field_name)
        if val is None:
            return "—"
        return str(val)

    return _FACT_REF_RE.sub(_replace, _strip_unsafe_tags(template))


def validate_and_ground_presentation(
    raw: Any,
    *,
    request_id: str = "",
    revision: str = "",
    verified_facts: Optional[Sequence[Dict[str, Any]]] = None,
    valid_row_ids: Optional[Iterable[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Validate and ground an optional model-authored sheet presentation payload (E4.3).

    Server-authoritative ``request_id``, ``revision``, and ``verified_facts`` always win
    over model-supplied values; unverified model facts cannot resolve ``{fact_id.*}``
    templates when ``verified_facts`` is provided (or are marked ``verified: False``).
    """
    if not isinstance(raw, dict):
        return None
    raw_blocks = raw.get("blocks") if isinstance(raw.get("blocks"), list) else raw.get("presentation")
    if not isinstance(raw_blocks, list):
        return None

    verified_by_id: Dict[str, Dict[str, Any]] = {}
    for f in verified_facts or []:
        if isinstance(f, dict) and str(f.get("id") or "").strip():
            entry = dict(f)
            entry["verified"] = True
            verified_by_id[str(f["id"]).strip()] = entry

    # Only server-verified facts may resolve `{fact.*}` templates when server verification
    # is active; if no server aggregation ran, require explicit verified_facts or leave
    # unverified model facts flagged (`verified=False`) and never trust forged numbers.
    resolvable_facts: Dict[str, Dict[str, Any]] = dict(verified_by_id)
    if verified_facts is None:
        # Unit/offline callers that did not pass verified_facts explicitly
        for f in raw.get("facts") or []:
            if isinstance(f, dict) and str(f.get("id") or "").strip():
                fid = str(f["id"]).strip()
                if fid not in resolvable_facts:
                    entry = dict(f)
                    entry["verified"] = False
                    resolvable_facts[fid] = entry

    valid_rid_set = {str(r).strip() for r in valid_row_ids if str(r).strip()} if valid_row_ids is not None else None

    def _filter_rids(rids: Any) -> Optional[List[str]]:
        if not isinstance(rids, list):
            return None
        clean = [str(r).strip() for r in rids if str(r).strip()]
        if valid_rid_set is not None:
            clean = [r for r in clean if r in valid_rid_set]
        return clean

    clean_blocks: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_blocks[:20]):
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ALLOWED_BLOCK_KINDS:
            fallback_text = str(item.get("fallback") or item.get("text") or "").strip()
            if fallback_text:
                clean_blocks.append(
                    {
                        "block_id": f"b{idx}",
                        "kind": "sentence",
                        "text": _resolve_fact_template(fallback_text, resolvable_facts),
                    }
                )
            continue

        block = _normalize_block_fields(dict(item, kind=kind), index=idx)
        if valid_rid_set is not None:
            if isinstance(block.get("row_ids"), list):
                block["row_ids"] = _filter_rids(block["row_ids"])
            if kind == "bar_chart" and isinstance(block.get("items"), list):
                for it in block["items"]:
                    if isinstance(it, dict) and isinstance(it.get("row_ids"), list):
                        it["row_ids"] = _filter_rids(it["row_ids"])
        if isinstance(block.get("template"), str):
            block["text"] = _resolve_fact_template(block["template"], resolvable_facts)
        elif isinstance(block.get("text"), str):
            block["text"] = _resolve_fact_template(block["text"], resolvable_facts)
        if isinstance(block.get("title"), str):
            block["title"] = _strip_unsafe_tags(block["title"])[:160]
        if isinstance(block.get("fact_ref"), str) and block["fact_ref"] in resolvable_facts:
            block["fact"] = resolvable_facts[block["fact_ref"]]
        clean_blocks.append(block)

    if not clean_blocks:
        return None

    return {
        "schema_version": 1,
        "result_id": str(request_id or raw.get("request_id") or ""),
        "request_id": str(request_id or raw.get("request_id") or ""),
        "revision": str(revision or raw.get("revision") or ""),
        "scope_ref": str(raw.get("scope_ref") or "filtered"),
        "scope_label": _clean_scope_label(str(raw.get("scope_label") or "")),
        "facts": list(resolvable_facts.values()),
        "blocks": clean_blocks,
    }
