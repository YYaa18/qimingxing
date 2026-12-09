from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List


def write_report_artifact(
    artifact_dir: Path, record: Any, summary_text: str
) -> str:
    """Write report.md into the task bundle and return its absolute path."""
    artifact_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir = artifact_dir / record.task_id
    bundle_dir.mkdir(parents=True, exist_ok=True)
    report_path = bundle_dir / "report.md"
    content = (
        f"# {record.title}\n\n"
        f"- 任务 ID: `{record.task_id}`\n"
        f"- 原始指令: {record.goal_prompt}\n\n"
        f"---\n\n"
        f"{summary_text}\n"
    )
    report_path.write_text(content, encoding="utf-8")
    return str(report_path.resolve())


def collect_result_files(trace_steps: list) -> List[str]:
    """Deliverable paths produced by successful write-ish tool steps."""
    paths: List[str] = []
    seen: set[str] = set()
    write_tools = {
        "shell_exec",
        "doc_generate",
        "doc_rename",
        "doc_match_rename",
        "pdf_ops",
        "sheet_transform",
        "wiki_create_doc",
        "wiki_update_doc",
    }
    # doc_inspect reports the *input* file as media; never treat read-only
    # inspection as a produced artifact.
    read_only_media_tools = {"doc_inspect"}
    for step in trace_steps:
        if getattr(step, "status", "") != "ok":
            continue
        tool_name = getattr(step, "tool_name", "")
        candidates = (
            []
            if tool_name in read_only_media_tools
            else list(getattr(step, "media_paths", []) or [])
        )
        if tool_name in write_tools:
            args = getattr(step, "arguments", {}) or {}
            for key in ("path", "output_path", "target_path", "artifact_path"):
                value = str(args.get(key) or "").strip()
                if value:
                    candidates.append(value)
        for raw in candidates:
            path = Path(raw).expanduser()
            try:
                path = path.resolve()
            except OSError:
                continue
            key = str(path)
            if key in seen or not path.is_file():
                continue
            # Underscore-prefixed names are Worker scratch files, and an
            # empty file is not a deliverable; neither belongs in the
            # user-facing result bundle.
            name = path.name
            if (
                name.startswith("_")
                or path.stat().st_size <= 0
                or any(tok in name for tok in ("中间", "临时", "中段", "校验", "源表副本"))
                or any(tok in name.lower() for tok in ("temp", "scratch"))
                or re.fullmatch(r"sheet_[0-9a-fA-F]{6,12}\.(csv|xlsx)", name)
            ):
                continue
            seen.add(key)
            paths.append(key)
    return paths


def describe_deliverable_disk_state(trace_steps: list) -> str:
    """Ground-truth artifact list injected into wrap-up/rework prompts.

    Models sometimes deny files they just wrote (or call a freshly rewritten
    file "old"). Give the final turn the actual disk state so it cannot argue
    with the filesystem.
    """
    paths = collect_result_files(trace_steps)
    if not paths:
        return (
            "【磁盘实测产物（Ground Truth）】\n"
            "未检测到任何已落盘的交付文件。严禁声称已生成文件。"
        )
    lines = ["【磁盘实测产物（Ground Truth，以此为准）】"]
    for raw in paths:
        path = Path(raw)
        try:
            stat = path.stat()
            modified = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)
            )
            lines.append(
                f"- {path.name}: 存在，{stat.st_size} 字节，mtime {modified}"
            )
        except OSError:
            lines.append(f"- {path.name}: 已消失/不可读")
    lines.append(
        "收尾与返工必须以本清单为准：严禁否认已落盘文件，"
        "也不要把已覆盖文件说成旧文件。"
    )
    return "\n".join(lines)


_UPDATE_CLAIM_RE = re.compile(
    r"(?:已|成功|完成|重新)\s*(?:修正|更新|重写|覆盖|生成|写入|落盘|改写|修复)"
    r"|(?:修正|更新|重写|覆盖|生成|写入|落盘|改写|修复)(?:了|完成|完毕)"
)
_UNAPPLIED_AUDIT_RE = re.compile(
    r"(?:存在以下需修正|以下需修正的问题|尚待修正|仍需修正|需要修正以下)"
)


def artifact_state(paths: List[str]) -> Dict[str, tuple[int, int]]:
    """Snapshot the fields that prove a file was actually rewritten."""
    state: Dict[str, tuple[int, int]] = {}
    for raw in paths:
        path = Path(raw)
        try:
            stat = path.stat()
        except OSError:
            continue
        state[str(path.resolve())] = (int(stat.st_mtime_ns), int(stat.st_size))
    return state


def verify_rework_disk_change(
    pre_state: Dict[str, tuple[int, int]],
    post_paths: List[str],
    rework_text: str,
) -> tuple[bool, str]:
    """Reject a rework turn that claims an update (or only lists unfixed issues) without touching disk."""
    text = str(rework_text or "")
    claims_update = bool(_UPDATE_CLAIM_RE.search(text))
    only_lists_problems = bool(_UNAPPLIED_AUDIT_RE.search(text))
    if not claims_update and not only_lists_problems:
        return True, ""
    post_state = artifact_state(post_paths)
    changed = [
        path
        for path, state in post_state.items()
        if pre_state.get(path) != state
    ]
    if changed:
        return True, ""
    if only_lists_problems and not claims_update:
        return (
            False,
            "返工轮仅列出了「需修正的问题」而未实际调用写入工具修改磁盘文件；"
            "必须将修正直接写入目标文件后再交付。",
        )
    return (
        False,
        "返工轮声称已修正/更新，但磁盘产物的 mtime 与大小均未变化；"
        "不能把旧文件当成新交付。",
    )


def copy_task_results(bundle_dir: Path, paths: List[str]) -> List[str]:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    for raw in paths:
        source = Path(raw)
        if source.parent == bundle_dir:
            copied.append(str(source))
            continue
        target = bundle_dir / source.name
        counter = 2
        while target.exists():
            target = bundle_dir / f"{source.stem}_{counter}{source.suffix}"
            counter += 1
        shutil.copy2(source, target)
        copied.append(str(target))
    return copied
