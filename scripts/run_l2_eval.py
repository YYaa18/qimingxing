#!/usr/bin/env python3
"""Run the L2 real-model Worker benchmark and compare it with a baseline.

Usage:
    python scripts/run_l2_eval.py --dry-run
    python scripts/run_l2_eval.py --category office_verify
    python scripts/run_l2_eval.py --case l2_code_01 --baseline evals/reports/l2-20261130-120000.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brain.eval_l2_runner import (  # noqa: E402
    dry_run_report,
    load_eval_config,
    load_l2_cases,
    render_markdown,
    run_l2_suite,
    save_report,
)
from brain.skills.promotion import compare_regression  # noqa: E402


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Qimingxing L2 Worker benchmark")
    parser.add_argument(
        "--cases",
        default=str(ROOT / "evals" / "l2_task_cases.yaml"),
        help="L2 case YAML path",
    )
    parser.add_argument("--category", action="append", default=[], help="Filter by category")
    parser.add_argument("--case", action="append", default=[], help="Filter by case id")
    parser.add_argument("--config", default="", help="Config YAML path (default: config.yaml)")
    parser.add_argument(
        "--models-db",
        default="",
        help="models.db path (default: next to config YAML)",
    )
    parser.add_argument(
        "--no-models-db",
        action="store_true",
        help="Ignore models.db and use the YAML config only",
    )
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "evals" / "reports"),
        help="Report output directory",
    )
    parser.add_argument("--judge-profile", default="", help="Judge profile / slot, e.g. @slot:worker_critic")
    parser.add_argument("--baseline", default="", help="Previous L2 JSON snapshot")
    parser.add_argument(
        "--gate",
        action="store_true",
        help=(
            "Use --baseline as a no-regression gate: fail the run if pass rate "
            "drops, or steps/cost increase beyond tolerance"
        ),
    )
    parser.add_argument(
        "--no-auto-approve",
        action="store_true",
        help="Deny every CONFIRM tool instead of auto-approving workspace writes",
    )
    parser.add_argument(
        "--allow-mock",
        action="store_true",
        help="Allow a mock router and grade deterministic checks only",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate cases and fixtures without calling a model",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    cases = load_l2_cases(Path(args.cases))
    if args.category:
        wanted = {item.strip() for item in args.category if item.strip()}
        cases = [case for case in cases if case.category in wanted]
    if args.case:
        wanted = {item.strip() for item in args.case if item.strip()}
        cases = [case for case in cases if case.case_id in wanted]
    if not cases:
        print("没有匹配的 L2 用例。", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    if args.dry_run:
        print(dry_run_report(cases, output_dir))
        return 0

    cfg, config_source = load_eval_config(
        config_path=Path(args.config) if args.config else None,
        models_db_path=Path(args.models_db) if args.models_db else None,
        use_models_db=not args.no_models_db,
    )
    print(f"配置来源: {config_source}", file=sys.stderr)
    baseline = None
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))

    async def _run():
        async def _on_done(result) -> None:
            score = "-" if result.rubric_score is None else f"{result.rubric_score:.2f}"
            print(
                f"[{result.status:6}] {result.case_id:20} score={score} "
                f"steps={result.step_count} {result.elapsed_sec:.1f}s",
                file=sys.stderr,
            )

        return await run_l2_suite(
            cases,
            cfg,
            output_root=output_dir / "runs",
            judge_profile=args.judge_profile,
            approve_writes=not args.no_auto_approve,
            allow_mock=args.allow_mock,
            config_source=config_source,
            on_case_done=_on_done,
        )

    report = asyncio.run(_run())
    json_path, md_path = save_report(report, output_dir, baseline=baseline)
    print(render_markdown(report, baseline))
    print(f"\nJSON: {json_path}")
    print(f"Markdown: {md_path}")

    gate_failed = False
    if args.gate:
        if baseline is None:
            print("--gate 需要同时提供 --baseline。", file=sys.stderr)
            return 2
        candidate = json.loads(Path(json_path).read_text(encoding="utf-8"))
        baseline_ids = {
            str(case.get("case_id"))
            for case in (baseline.get("cases") or [])
            if isinstance(case, dict) and case.get("case_id")
        }
        candidate_ids = {
            str(case.get("case_id"))
            for case in (candidate.get("cases") or [])
            if isinstance(case, dict) and case.get("case_id")
        }
        if baseline_ids and candidate_ids and baseline_ids != candidate_ids:
            print(
                "L2 门禁拒绝：基线与本次用例集合不一致，不能直接比较。",
                file=sys.stderr,
            )
            print(
                f"  仅基线有: {sorted(baseline_ids - candidate_ids)}",
                file=sys.stderr,
            )
            print(
                f"  仅本次有: {sorted(candidate_ids - baseline_ids)}",
                file=sys.stderr,
            )
            return 2
        verdict = compare_regression(baseline, candidate)
        print("\n## L2 回归门禁\n")
        print(f"- 结果: {'PASS' if verdict.passed else 'FAIL'}")
        for item in verdict.regressions:
            print(f"- 退化: {item}")
        for item in verdict.improvements:
            print(f"- 改善: {item}")
        gate_failed = not verdict.passed
    return 0 if report.passed == report.total and not gate_failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
