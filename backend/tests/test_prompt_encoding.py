"""提示词 UTF-8/乱码防线：主提示、文明层增量与最终模型网关。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.agents.errors import PromptEncodingError
from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.memo_prompt_contract import memo_output_protocol, memo_reminder
from app.agents.prompt_guardrails import ensure_prompt_text_clean, prompt_encoding_issues
from app.agents.seat_prompt_renderer import _readback_lines, render_seat_prompt
from app.domain.civ import CellState
from app.domain.court import MINISTER_SEATS, CourtSeat
from tests._court_baseline_fixture import baseline_country_id, build_world, seat_view


def test_readback_heading_is_valid_chinese_brackets() -> None:
    readback = SimpleNamespace(
        status=SimpleNamespace(value="FULFILLED"),
        summary="上回判断已应验",
    )
    lines = _readback_lines(readback)
    assert lines[0] == "【上一回合】"
    assert prompt_encoding_issues("\n".join(lines)) == ()


def test_prompt_encoding_guard_rejects_unrecoverable_markers() -> None:
    bad_samples = (
        "前文\ufffd后文",
        "正文\ufeff内嵌 BOM",
        "二次乱码锟斤拷",
        "UTF-8 被当作西文â€™",
        "非法控制\x00字符",
        "C1 控制\u0080字符",
        "Unicode 非字符\uffff",
    )
    for sample in bad_samples:
        try:
            ensure_prompt_text_clean(sample, label="test prompt")
        except PromptEncodingError as exc:
            assert exc.issues
        else:  # pragma: no cover - 防线失效时给出清楚的失败原因
            raise AssertionError(f"乱码样本未被拒绝: {sample!r}")


def test_gateway_refuses_corrupt_prompt_before_transport() -> None:
    calls = {"count": 0}

    def transport(*_args, **_kwargs):
        calls["count"] += 1
        raise AssertionError("含乱码的提示词不得到达传输层")

    gateway = LlmGateway(LlmConfig(), transport=transport)
    try:
        gateway.call(role="minister", user="坏提示\ufffd", country_id="ast")
    except PromptEncodingError:
        pass
    else:  # pragma: no cover
        raise AssertionError("网关没有拒绝乱码提示词")
    assert calls["count"] == 0


def test_second_step_civilization_prompt_contracts_are_clean() -> None:
    chunks: list[str] = []
    for seat in MINISTER_SEATS:
        chunks.append(
            memo_output_protocol(
                seat,
                civ_enabled=seat is CourtSeat.INTERIOR_MINISTER,
            )
        )
        chunks.append(
            memo_reminder(
                seat,
                civ_enabled=seat is CourtSeat.INTERIOR_MINISTER,
            )
        )
    combined = "\n\n".join(chunks)
    assert "BUDGET_REQUEST: gold_works=" in combined
    assert "PROPOSED_WORKS:" in combined
    assert "RESEARCH_FOCUS:" in combined
    assert prompt_encoding_issues(combined) == ()


def test_all_four_rendered_civilization_minister_prompts_are_clean() -> None:
    world = build_world("sim-prompt-encoding-civ")
    world.ruleset_id = "classical"
    country_id = baseline_country_id(world)
    for cell in world.controlled_hexes(country_id):
        world.cell_state[cell.key] = CellState(cell_key=cell.key, facility_slots=1)

    for seat in MINISTER_SEATS:
        _system, user = render_seat_prompt(seat_view(world, seat, country_id))
        assert prompt_encoding_issues(user) == (), seat.value
    interior = render_seat_prompt(
        seat_view(world, CourtSeat.INTERIOR_MINISTER, country_id)
    )[1]
    assert "【营造与学政】" in interior
    assert "PROPOSED_WORKS" in interior
    assert "RESEARCH_FOCUS" in interior


def test_runtime_prompt_sources_and_classical_rules_are_clean_utf8() -> None:
    root = Path(__file__).resolve().parents[2]
    files = sorted((root / "backend/app/agents").rglob("*.py"))
    files += sorted((root / "scenarios/rulesets/classical").rglob("*.yaml"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "\ufffd" not in text, path
        if path.name != "prompt_guardrails.py":
            for marker in ("锟斤拷", "ï»¿", "â€™", "â€œ", "â€", "ðŸ"):
                assert marker not in text, (path, marker)
