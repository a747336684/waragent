#!/usr/bin/env python3
"""默认场景经济平衡自检 CLI（施工文档 11.13）。

用法：
    python scripts/balance_check.py [scenario.yaml] [--turns 50]

退出码：0 = 全部约束满足；1 = 存在违约项（需调场景数值）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.scenarios.balance import (  # noqa: E402
    DEFAULT_TURNS,
    format_report,
    run_balance_check,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="场景经济平衡自检（11.13）")
    parser.add_argument("scenario", nargs="?", default=None,
                        help="场景 YAML 路径（缺省为 scenarios/default_world.yaml）")
    parser.add_argument("--turns", type=int, default=DEFAULT_TURNS,
                        help=f"推进回合数（默认 {DEFAULT_TURNS}）")
    args = parser.parse_args(argv)

    report = run_balance_check(args.scenario, turns=args.turns)
    print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
