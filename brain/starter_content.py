from __future__ import annotations

import logging
import time
from pathlib import Path

from brain.sheet.store import SheetStore
from brain.wiki.store import WikiStore

logger = logging.getLogger("qimingxing.starter")

_STARTER_DOC_PATH = "docs/welcome-qimingxing.md"
_STARTER_DOC_MARKDOWN = """# 欢迎使用启明星

启明星是运行在你本机 macOS 上的桌面 AI 工作台。所有文档、表格与记忆均以标准文件存储在本地目录中。

## 60 秒上手清单

- [ ] 按 `⌥Space` 呼出快速对话面板，随时提问或用 `@` 引用工作台文档与表格
- [ ] 按 `⌥W` 打开主工作台，使用 `⌘1`–`⌘5` 在 **今天 / 文档 / 表格 / 对话 / 产物** 间秒切
- [ ] 按 `⌘K` 呼出全局命令面板，搜索全部文档、表格或直接执行新建指令
- [ ] 在本页任意空行输入 `/ai` 或按 `⌘J`，体验行内 AI 协作与 Diff 审阅

## 常用工作流

1. **快速问答沉淀**：在 QuickEntry 聊出结论后，一键转存为活文档或智能表格。
2. **结构化跟踪**：切换到左侧「表格」（`⌘3`）查看开箱示例 **项目推进看板（示例）**，支持表格 / 看板多视图切换。
3. **本地隐私优先**：删除的文档与表格会自动移入本地 `.trash` 回收站，随时可恢复。
"""

_STARTER_SHEET_PATH = "project-tracker-starter.qtable.json"
_STARTER_SHEET_RAW = {
    "schema_version": 1,
    "title": "项目推进看板（示例）",
    "origin": "user",
    "linked_docs": ["docs/welcome-qimingxing.md"],
    "schema": {
        "columns": [
            {"column_id": "name", "name": "事项名称", "type": "text", "width": 220},
            {
                "column_id": "status",
                "name": "状态",
                "type": "select",
                "width": 120,
                "options": ["待开始", "进行中", "已完成"],
            },
            {
                "column_id": "priority",
                "name": "优先级",
                "type": "select",
                "width": 96,
                "options": ["P0", "P1", "P2"],
            },
            {"column_id": "owner", "name": "负责人", "type": "text", "width": 110},
            {"column_id": "budget", "name": "预算(万)", "type": "number", "width": 110},
        ]
    },
    "views": [
        {"view_id": "all", "name": "全部事项", "type": "table"},
        {
            "view_id": "board",
            "name": "按状态看板",
            "type": "kanban",
            "group_by": "status",
        },
    ],
    "rows": [
        {
            "row_id": "row_1",
            "name": "配置主力大模型（推荐 Step Router V1）",
            "status": "进行中",
            "priority": "P0",
            "owner": "我",
            "budget": 0,
        },
        {
            "row_id": "row_2",
            "name": "试用 /ai 行内改写与 Diff 审阅",
            "status": "待开始",
            "priority": "P0",
            "owner": "我",
            "budget": 0,
        },
        {
            "row_id": "row_3",
            "name": "导入一份 CSV / XLSX 体验智能表格",
            "status": "待开始",
            "priority": "P1",
            "owner": "我",
            "budget": 2.5,
        },
        {
            "row_id": "row_4",
            "name": "体验 ⌘K 全局命令面板与多标签切换",
            "status": "已完成",
            "priority": "P2",
            "owner": "我",
            "budget": 0,
        },
    ],
}


async def seed_starter_workspace_if_empty(
    wiki_store: WikiStore,
    sheet_store: SheetStore,
) -> bool:
    """Seed one starter LiveDoc and one starter Smart Table on first launch.

    Runs at most once per workspace root (guarded by `.qimingxing/starter_seeded`)
    and only when both `docs/` and `sheets/` are completely empty, so user-deleted
    starter items are never recreated.
    """
    wiki_store.ensure()
    sheet_store.ensure()
    marker = wiki_store.root / ".qimingxing" / "starter_seeded"
    if marker.exists():
        return False

    existing_docs = list((wiki_store.root / "docs").rglob("*.md"))
    existing_sheets = sheet_store.list_tables(limit=1)
    if existing_docs or existing_sheets:
        try:
            marker.write_text(f"skipped:{int(time.time())}\n", encoding="utf-8")
        except OSError:
            pass
        return False

    seeded = False
    try:
        await wiki_store.write_page(
            _STARTER_DOC_PATH,
            _STARTER_DOC_MARKDOWN,
            frontmatter={
                "title": "欢迎使用启明星",
                "origin": "user",
                "tags": ["入门指南"],
            },
        )
        seeded = True
    except Exception as exc:
        logger.warning("Failed seeding starter LiveDoc: %s", exc)

    try:
        sheet_store.save_table(_STARTER_SHEET_PATH, dict(_STARTER_SHEET_RAW), base_revision="")
        seeded = True
    except Exception as exc:
        logger.warning("Failed seeding starter Smart Table: %s", exc)

    if seeded:
        try:
            marker.write_text(f"seeded:{int(time.time())}\n", encoding="utf-8")
        except OSError:
            pass
    return seeded
