#!/usr/bin/env python3
"""CLI entry point for the isolated HarnessMM A/B evaluator."""

from __future__ import annotations

import sys
from pathlib import Path

# Allow both `python scripts/run_harness_plan_ab.py` and direct execution.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from brain.eval_harness_plan_ab import main


if __name__ == "__main__":
    raise SystemExit(main())
