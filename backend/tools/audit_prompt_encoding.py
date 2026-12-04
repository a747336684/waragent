"""审计五席与第二步文明层提示词的字符编码。

用法（项目根目录）：
    PYTHONPATH="$PWD:$PWD/backend" python backend/tools/audit_prompt_encoding.py

检查范围：提示词生产源码、classical 规则包、四臣兼容/文明两种渲染结果、
君主含 COURT_MEMOS 的正式提示，以及文明内政新增的三个结构字段。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.agents.prompt_guardrails import prompt_encoding_issues  # noqa: E402
from app.agents.seat_prompt_renderer import render_seat_prompt  # noqa: E402
from app.domain.civ import CellState  # noqa: E402
from app.domain.court import MINISTER_SEATS, CourtSeat  # noqa: E402
from tests._court_baseline_fixture import (  # noqa: E402
    baseline_country_id,
    build_world,
    minister_prompt,
    monarch_rendered,
    seat_view,
)

SOURCE_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".txt"}


def _source_files() -> list[Path]:
    files = [
        path
        for path in (ROOT / "backend/app/agents").rglob("*")
        if path.is_file() and path.suffix in SOURCE_SUFFIXES
    ]
    files += [
        path
        for path in (ROOT / "scenarios/rulesets/classical").rglob("*")
        if path.is_file() and path.suffix in SOURCE_SUFFIXES
    ]
    return sorted(files)


def _assert_sources_clean() -> int:
    files = _source_files()
    for path in files:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        if "\ufffd" in text:
            raise AssertionError(f"U+FFFD in {path.relative_to(ROOT)}")
        if raw.startswith(b"\xef\xbb\xbf"):
            raise AssertionError(f"UTF-8 BOM in prompt source {path.relative_to(ROOT)}")
    return len(files)


def _assert_prompt(label: str, prompt: str, stats: dict[str, int]) -> None:
    issues = prompt_encoding_issues(prompt)
    if issues:
        raise AssertionError(f"{label}: {issues}")
    stats[label] = len(prompt)


def main() -> int:
    source_count = _assert_sources_clean()
    stats: dict[str, int] = {}

    compatibility = build_world("sim-encoding-compat")
    country_id = baseline_country_id(compatibility)
    for seat in MINISTER_SEATS:
        _system, prompt = minister_prompt(compatibility, seat, country_id)
        _assert_prompt(f"compat.{seat.value}", prompt, stats)
    monarch, memos = monarch_rendered(compatibility, country_id)
    _assert_prompt("compat.MONARCH", monarch.prompt_text, stats)
    _assert_prompt("compat.COURT_MEMOS", memos, stats)

    civilization = build_world("sim-encoding-classical")
    civilization.ruleset_id = "classical"
    country_id = baseline_country_id(civilization)
    for cell in civilization.controlled_hexes(country_id):
        civilization.cell_state[cell.key] = CellState(
            cell_key=cell.key,
            facility_slots=1,
        )
    for seat in MINISTER_SEATS:
        prompt = render_seat_prompt(seat_view(civilization, seat, country_id))[1]
        _assert_prompt(f"classical.{seat.value}", prompt, stats)
    classical_monarch, classical_memos = monarch_rendered(civilization, country_id)
    _assert_prompt("classical.MONARCH", classical_monarch.prompt_text, stats)
    _assert_prompt("classical.COURT_MEMOS", classical_memos, stats)

    interior = render_seat_prompt(
        seat_view(civilization, CourtSeat.INTERIOR_MINISTER, country_id)
    )[1]
    for field in ("BUDGET_REQUEST: gold_works=", "PROPOSED_WORKS:", "RESEARCH_FOCUS:"):
        if field not in interior:
            raise AssertionError(f"classical.INTERIOR_MINISTER missing {field}")

    print(
        json.dumps(
            {
                "verdict": "PASS",
                "source_files": source_count,
                "rendered_prompts": len(stats),
                "replacement_characters": 0,
                "prompts": stats,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
