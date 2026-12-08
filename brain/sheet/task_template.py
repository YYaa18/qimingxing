from __future__ import annotations

from typing import Any, Dict, List, Optional

TASK_SHEET_PRESET = "autonomous_tasks"

TASK_STATUS_OPTIONS = [
    "待办",
    "排队中",
    "执行中",
    "待审阅",
    "已完成",
    "失败",
]

TASK_EXEC_MODE_OPTIONS = [
    "AI 自主",
    "定时自主",
    "人工",
]

TASK_APPROVAL_POLICY_OPTIONS = [
    "审阅后完成",
    "自主完成",
]

STANDARD_TASK_COLUMNS: List[Dict[str, Any]] = [
    {"column_id": "title", "name": "任务名称", "type": "text", "width": 220},
    {
        "column_id": "exec_mode",
        "name": "执行方式",
        "type": "select",
        "options": list(TASK_EXEC_MODE_OPTIONS),
        "width": 110,
    },
    {
        "column_id": "status",
        "name": "状态",
        "type": "select",
        "options": list(TASK_STATUS_OPTIONS),
        "width": 148,
    },
    {"column_id": "prompt", "name": "执行指令", "type": "long_text", "width": 280},
    {"column_id": "schedule_expr", "name": "定时规则", "type": "text", "width": 148},
    {"column_id": "schedule_enabled", "name": "启用定时", "type": "checkbox", "width": 108},
    {
        "column_id": "approval_policy",
        "name": "交付策略",
        "type": "select",
        "options": list(TASK_APPROVAL_POLICY_OPTIONS),
        "width": 118,
    },
    {"column_id": "output_doc", "name": "产出文档", "type": "wikilink", "width": 180},
    {"column_id": "last_run_at", "name": "上次执行", "type": "text", "width": 146},
    {"column_id": "last_summary", "name": "执行摘要", "type": "text", "width": 240},
]

_SEMANTIC_ALIASES: Dict[str, tuple[str, ...]] = {
    "title": ("title", "任务名称", "任务", "标题", "名称"),
    "exec_mode": ("exec_mode", "执行方式", "模式"),
    "status": ("status", "状态", "进度"),
    "prompt": ("prompt", "执行指令", "指令", "目标", "任务说明"),
    "schedule_expr": ("schedule_expr", "定时规则", "定时", "周期", "调度规则"),
    "schedule_enabled": ("schedule_enabled", "启用定时", "开启定时", "自动调度"),
    "approval_policy": ("approval_policy", "交付策略", "审阅策略"),
    "output_doc": ("output_doc", "产出文档", "报告文档", "交付文档"),
    "last_run_at": ("last_run_at", "上次执行", "最近执行"),
    "last_summary": ("last_summary", "执行摘要", "结果摘要", "摘要"),
}


def build_autonomous_task_table_payload(
    title: str = "AI 自主任务总控表",
    *,
    include_samples: bool = True,
) -> Dict[str, Any]:
    """Construct a complete `.qtable.json` payload for an Autonomous Task Sheet."""
    clean_title = (title or "AI 自主任务总控表").strip()[:80]
    rows: List[Dict[str, Any]] = []
    if include_samples:
        rows = [
            {
                "row_id": "row_1",
                "title": "每日工作区进展简报",
                "exec_mode": "定时自主",
                "status": "待办",
                "prompt": "梳理近期工作区活文档与任务进展，提炼 3 条关键进展与待办风险，输出结构化 Markdown 简报。",
                "schedule_expr": "工作日 09:00",
                "schedule_enabled": False,
                "approval_policy": "审阅后完成",
                "output_doc": "",
                "last_run_at": "",
                "last_summary": "",
            },
            {
                "row_id": "row_2",
                "title": "整理本周灵感与待办清单",
                "exec_mode": "AI 自主",
                "status": "待办",
                "prompt": "根据当前知识库笔记归纳本周高优先级待办，按轻重缓急给出行动建议。",
                "schedule_expr": "",
                "schedule_enabled": False,
                "approval_policy": "审阅后完成",
                "output_doc": "",
                "last_run_at": "",
                "last_summary": "",
            },
        ]

    return {
        "schema_version": 1,
        "title": clean_title,
        "metadata": {
            "preset": TASK_SHEET_PRESET,
        },
        "schema": {
            "columns": [dict(col) for col in STANDARD_TASK_COLUMNS],
        },
        "views": [
            {
                "view_id": "v_all",
                "name": "全部任务",
                "type": "table",
                "filters": [],
            },
            {
                "view_id": "v_kanban",
                "name": "状态看板",
                "type": "kanban",
                "group_by": "status",
                "title_column": "title",
                "card_fields": ["exec_mode", "schedule_expr", "last_summary"],
                "filters": [],
            },
            {
                "view_id": "v_review",
                "name": "待审阅交付",
                "type": "table",
                "filters": [{"column": "status", "op": "eq", "value": "待审阅"}],
            },
        ],
        "rows": rows,
    }


def resolve_task_columns(columns: List[Dict[str, Any]]) -> Dict[str, str]:
    """Map canonical task field keys to actual `column_id`s in the table."""
    resolved: Dict[str, str] = {}
    for key, aliases in _SEMANTIC_ALIASES.items():
        lowered = {a.lower() for a in aliases}
        for col in columns:
            cid = str(col.get("column_id") or "").strip()
            name = str(col.get("name") or "").strip()
            if cid.lower() in lowered or name.lower() in lowered:
                resolved[key] = cid
                break
    return resolved


def is_autonomous_task_table(table_or_raw: Any) -> bool:
    """Detect whether a table is an Autonomous Task Sheet by preset or schema."""
    raw = getattr(table_or_raw, "raw", table_or_raw)
    if isinstance(raw, dict):
        meta = raw.get("metadata")
        if isinstance(meta, dict) and str(meta.get("preset") or "").strip() == TASK_SHEET_PRESET:
            return True
    columns: Optional[List[Dict[str, Any]]] = getattr(table_or_raw, "columns", None)
    if columns is None and isinstance(raw, dict):
        schema = raw.get("schema")
        if isinstance(schema, dict) and isinstance(schema.get("columns"), list):
            columns = schema["columns"]
    if not columns:
        return False
    col_map = resolve_task_columns(columns)
    return "prompt" in col_map and "status" in col_map
