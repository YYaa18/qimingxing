#!/usr/bin/env python3
"""Run the isolated Freehand-inspired Harness A/B experiment.

Usage:
    python scripts/run_harness_ab.py --dry-run
    python scripts/run_harness_ab.py --execute
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brain.eval_harness_ab import (  # noqa: E402
    HarnessAbReport,
    HarnessRunResult,
    build_run_plan,
    load_harness_matrix,
    render_harness_markdown,
    select_cases,
    summarize_arm,
)
from brain.eval_l2_runner import (  # noqa: E402
    _model_label as l2_model_label,
    load_eval_config,
    load_l2_cases,
    run_l2_case,
)
from brain.llm_router import LLMRouter  # noqa: E402


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Qimingxing Harness A/B benchmark")
    parser.add_argument(
        "--matrix",
        default=str(ROOT / "evals" / "harness_ab_matrix.yaml"),
        help="A/B matrix YAML",
    )
    parser.add_argument(
        "--cases",
        default=str(ROOT / "evals" / "l2_task_cases.yaml"),
        help="Source L2 cases YAML",
    )
    parser.add_argument("--config", default="", help="Config YAML (default: config.yaml)")
    parser.add_argument("--models-db", default="", help="Override models.db path")
    parser.add_argument(
        "--no-models-db",
        action="store_true",
        help="Use YAML config only",
    )
    parser.add_argument("--judge-profile", default="", help="Judge profile / slot")
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "evals" / "reports"),
        help="Report root",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the plan without calling a model",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly allow real-model task runs plus judging",
    )
    return parser.parse_args(argv)


def _model_label(cfg) -> str:
    router = LLMRouter(cfg)
    try:
        return l2_model_label(cfg, router)
    finally:
        try:
            asyncio.run(router.aclose())
        except Exception:
            pass


def _write_report(report: HarnessAbReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "matrix": {
            "arms": [asdict(arm) for arm in report.matrix.arms],
            "case_ids": list(report.matrix.case_ids),
            "repeats": report.matrix.repeats,
            "run_count": report.matrix.run_count,
        },
        "model": report.model,
        "judge_profile": report.judge_profile,
        "config_source": report.config_source,
        "summary": {
            arm.name: summarize_arm(report.results, arm.name)
            for arm in report.matrix.arms
        },
        "results": [
            {"variant": item.variant, "repeat_index": item.repeat_index, "case": asdict(item.case)}
            for item in report.results
        ],
    }
    json_path = output_dir / "harness-ab.json"
    md_path = output_dir / "harness-ab.md"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_path.write_text(render_harness_markdown(report), encoding="utf-8")
    return json_path, md_path


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    if not args.dry_run and not args.execute:
        print("请选择 --dry-run 或 --execute；默认不消耗模型额度。", file=sys.stderr)
        return 2

    matrix = load_harness_matrix(Path(args.matrix))
    cases = select_cases(load_l2_cases(Path(args.cases)), matrix)
    plan = build_run_plan(cases, matrix)
    if matrix.run_count <= 0 or len(plan) != matrix.run_count:
        print("Harness A/B 计划数量与矩阵定义不一致。", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"Harness A/B dry-run: {len(plan)} runs, 0 model calls")
        print(f"Cases: {', '.join(matrix.case_ids)}")
        for arm in matrix.arms:
            rows = [case for _, planned_arm, case in plan if planned_arm.name == arm.name]
            first = rows[0]
            print(
                f"  {arm.name}: minimal_tools={arm.minimal_tools}, "
                f"no_skills={arm.no_skills}, profile={first.worker_profile_id}"
            )
        print("Execution order:")
        for index, (repeat_index, arm, case) in enumerate(plan, start=1):
            print(f"  {index:02d}. repeat={repeat_index} {arm.name:18} {case.case_id}")
        return 0

    cfg, config_source = load_eval_config(
        config_path=Path(args.config) if args.config else None,
        models_db_path=Path(args.models_db) if args.models_db else None,
        use_models_db=not args.no_models_db,
    )
    judge_profile = args.judge_profile or "@slot:worker_critic"
    output_dir = Path(args.output_dir) / time.strftime("harness-ab-%Y%m%d-%H%M%S")
    report = HarnessAbReport(
        matrix=matrix,
        model=_model_label(cfg),
        judge_profile=judge_profile,
        config_source=config_source,
    )

    async def _run() -> None:
        for index, (repeat_index, arm, case) in enumerate(plan, start=1):
            print(
                f"[{index:02d}/{len(plan)}] repeat={repeat_index} "
                f"{arm.name} {case.case_id}",
                file=sys.stderr,
            )
            result = await run_l2_case(
                case,
                cfg,
                output_root=output_dir / "runs" / f"repeat-{repeat_index}" / arm.name,
                judge_profile=judge_profile,
                approve_writes=True,
                harness_arm=arm,
                repeat_index=repeat_index,
            )
            report.results.append(HarnessRunResult(arm.name, repeat_index, result))
            _write_report(report, output_dir)
            print(
                f"  -> {result.status} steps={result.step_count} "
                f"exec=¥{result.execution_cost_cny:.4f} "
                f"judge=¥{result.judge_cost_cny:.4f}",
                file=sys.stderr,
            )
            if result.error:
                print(f"  error: {result.error}", file=sys.stderr)

    asyncio.run(_run())
    json_path, md_path = _write_report(report, output_dir)
    print(render_harness_markdown(report))
    print(f"\nJSON: {json_path}")
    print(f"Markdown: {md_path}")
    return 0 if report.passed == report.total else 1


if __name__ == "__main__":
    raise SystemExit(main())
