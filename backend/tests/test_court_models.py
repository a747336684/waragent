"""Commit 1 验收：契约层与模型边界（施工文档 §4 / §5.5 / §8 / §9 / §13.4 / §17.1）。

本文件只测「第一步」落地的东西：枚举取值、模型约束、开关默认值、
旧 payload 向后兼容、场景种子校验。不测编排、提示词、修复、执行——那些属于
后续提交，本步不得提前实现。
"""
from __future__ import annotations

import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.domain.commands import TurnCommandSet
from app.domain.constants import CourtConstants
from app.domain.court import (
    COURT_SCHEMA_VERSION,
    COURT_SEAT_ORDER,
    MINISTER_SEATS,
    CourtBelief,
    CourtPerson,
    CourtRuling,
    CourtSeat,
    CourtSeatState,
    CourtState,
    CourtWave,
    DeviationKind,
    PredictionStatus,
    ReplacementReason,
    RulingDisposition,
    SeatOutcome,
    SeatPersona,
)
from app.domain.court_memos import InteriorMemo, LimitSource
from app.domain.enums import CourtStage, TurnPhase
from app.domain.execution import (
    AdvisoryLine,
    DeviationKind as _ExecutionReexportGuard,  # noqa: F401  (仅确认未重复定义)
)
from app.domain.execution import (
    DeliveryTone,
    DiplomaticDelivery,
    ExecutionDeviation,
    LineBreach,
    LineStatus,
    ResourceEnvelope,
)
from app.domain.world import WorldState
from app.scenarios.loader import ScenarioSchemaError, load_scenario, load_scenario_dict

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scenarios",
    "default_world.yaml",
)


# ------------------------------------------------------------------ §4.1 枚举
def test_court_seat_enum_matches_contract() -> None:
    """§4.1：五席取值与书写顺序都是契约，不得重命名或重排。"""
    assert [s.value for s in CourtSeat] == [
        "WAR_MINISTER",
        "FINANCE_MINISTER",
        "FOREIGN_MINISTER",
        "INTERIOR_MINISTER",
        "MONARCH",
    ]
    assert COURT_SEAT_ORDER == tuple(CourtSeat)
    assert CourtSeat.MONARCH not in MINISTER_SEATS
    assert len(MINISTER_SEATS) == 4


def test_court_enums_match_contract() -> None:
    """§4.1：其余六个朝廷枚举逐条对契约。"""
    assert [e.value for e in CourtWave] == ["LIMITS", "REQUESTS", "RULING"]
    assert [e.value for e in SeatOutcome] == [
        "COMPLETED",
        "REPAIRED",
        "SICK",
        "DEGRADED",
    ]
    assert [e.value for e in RulingDisposition] == [
        "ADOPTED",
        "PARTIAL",
        "REJECTED",
        "UNSTATED",
    ]
    # [自行决断 D-06] §4.1 只列四态，但 §11.2 要求换人后把未决预测置为「失效」。
    # 复用 INDETERMINATE 会让「人走了所以不算」与「无法机械判定」不可分辨，
    # 故在契约四态之后追加 VOIDED。详见 docs/DECISIONS.md D-06。
    assert [e.value for e in PredictionStatus] == [
        "PENDING",
        "HIT",
        "MISS",
        "INDETERMINATE",
        "VOIDED",
    ]
    assert [e.value for e in ReplacementReason] == [
        "LOSS_OF_TRUST",
        "TENURE_EXPIRED",
        "COUP",
        "SUCCESSION",
    ]
    assert [e.value for e in DeviationKind] == [
        "WAR_OVERCOMMIT",
        "FINANCE_UNDERFUND",
        "FOREIGN_SOFTEN",
        "INTERIOR_UNDERMOBILIZE",
    ]
    assert [e.value for e in CourtStage] == [
        "COMPILE",
        "LIMITS",
        "REQUESTS",
        "RULING",
        "READBACK",
    ]


def test_turn_phase_contract_gains_only_insubordination() -> None:
    """§2.1 + §3.1：旧回合阶段契约不被推倒，只允许新增一个阶段。

    Commit 1 时 INSUBORDINATION 还是待确认问题 #1，故故意未加；附录 A.4 把它
    排到 Commit 8，现已按 §3.1 插在 VALIDATION 与 DIPLOMACY 之间。
    本用例继续固定住完整顺序：既防再加阶段，也防旧阶段被改名或重排。
    一旦再变，这里与 SSE 的 phase_index 断言会同时报错。
    """
    assert [p.value for p in TurnPhase] == [
        "UPKEEP",
        "OBSERVATION",
        "DECISION",
        "VALIDATION",
        "INSUBORDINATION",
        "DIPLOMACY",
        "MOBILIZATION",
        "COMBAT",
        "AFTERMATH",
        "NARRATION",
        "SNAPSHOT",
    ]


# ------------------------------------------------------- §5.5 君主裁断归一结果
def _full_dispositions() -> dict[CourtSeat, RulingDisposition]:
    return {
        CourtSeat.WAR_MINISTER: RulingDisposition.ADOPTED,
        CourtSeat.FINANCE_MINISTER: RulingDisposition.REJECTED,
        CourtSeat.FOREIGN_MINISTER: RulingDisposition.UNSTATED,
        CourtSeat.INTERIOR_MINISTER: RulingDisposition.REJECTED,
    }


def test_court_ruling_covers_four_ministers() -> None:
    """§5.5：四位大臣每位恰好出现一次；按席位映射存放天然去重。"""
    ruling = CourtRuling(dispositions=_full_dispositions(), reason="先打仗再算钱")
    assert ruling.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.ADOPTED
    # 未记录的席位按 §5.5 回 UNSTATED，而不是报错。
    assert ruling.disposition_of(CourtSeat.MONARCH) is RulingDisposition.UNSTATED


def test_court_ruling_rejects_missing_minister() -> None:
    """缺席位不得静默通过。"""
    partial = _full_dispositions()
    del partial[CourtSeat.INTERIOR_MINISTER]
    with pytest.raises(ValidationError):
        CourtRuling(dispositions=partial)


def test_court_ruling_rejects_monarch_disposition() -> None:
    """君主不对自己做采纳/驳回的处置。"""
    bad = _full_dispositions()
    bad[CourtSeat.MONARCH] = RulingDisposition.ADOPTED
    with pytest.raises(ValidationError):
        CourtRuling(dispositions=bad)


# --------------------------------------------- §2.1 / §13.4 旧 payload 向后兼容
def test_turn_command_set_defaults_court_ruling_to_none() -> None:
    """§2.1：旧 TurnCommandSet 不被推倒，新字段默认缺省。"""
    cmd = TurnCommandSet.hold_stub(turn=1, country_id="asteria")
    assert cmd.court_ruling is None


def test_turn_command_set_parses_legacy_payload_without_court_ruling() -> None:
    """§13.4：旧存档里没有 court_ruling 键，仍须能反序列化。

    TurnCommandSet 是 ``extra="forbid"``，所以只有「可缺省」才能保住兼容。
    """
    payload = TurnCommandSet.hold_stub(turn=2, country_id="borealis").model_dump(
        mode="json"
    )
    payload.pop("court_ruling", None)
    restored = TurnCommandSet.model_validate(payload)
    assert restored.court_ruling is None
    assert restored.turn == 2
    assert restored.country_id == "borealis"


def test_turn_command_set_round_trips_a_court_ruling() -> None:
    """带裁断的命令集序列化后可原样读回。"""
    cmd = TurnCommandSet.hold_stub(turn=3, country_id="draken")
    with_ruling = cmd.model_copy(
        update={"court_ruling": CourtRuling(dispositions=_full_dispositions())}
    )
    restored = TurnCommandSet.model_validate(with_ruling.model_dump(mode="json"))
    assert restored.court_ruling is not None
    assert (
        restored.court_ruling.disposition_of(CourtSeat.FINANCE_MINISTER)
        is RulingDisposition.REJECTED
    )


# ------------------------------------------------------ §4.2 / §13.4 WorldState
def test_world_state_court_fields_default_for_legacy_snapshots() -> None:
    """§13.4：旧快照缺朝廷字段时补 {} / [] / 0，且开关默认关闭。"""
    fields = WorldState.model_fields
    assert fields["courts"].default_factory is dict
    assert fields["deferred_domestic_effects"].default_factory is list
    assert fields["court_schema_version"].default == 0
    assert fields["court_enabled"].default is False
    assert fields["court_constants"].default is None


def test_court_state_requires_exactly_five_seats() -> None:
    """§4.2：一国朝廷恰好五席，缺一不可。"""
    persona = SeatPersona(
        persona_id="p-war",
        beliefs=(
            CourtBelief(key="force_settles_disputes", value=0.8),
            CourtBelief(key="delay_invites_invasion", value=0.6),
        ),
        temperament_tags=("blunt", "impatient"),
        obsession_belief_key="force_settles_disputes",
        obsession_strength=0.7,
    )
    person = CourtPerson(
        person_id="person-war",
        display_name="傅将军",
        eligible_seat=CourtSeat.WAR_MINISTER,
        persona=persona,
    )
    seat_state = CourtSeatState(incumbent=person, trust=0.5, tenure_turns=0)
    with pytest.raises(ValidationError):
        CourtState(
            country_id="asteria",
            seats={CourtSeat.WAR_MINISTER: seat_state},
        )


def test_court_person_monarch_persona_rule() -> None:
    """§4.3：君主必携 monarch_persona，四臣必不携。"""
    persona = SeatPersona(
        persona_id="p-monarch",
        beliefs=(
            CourtBelief(key="legitimacy_is_fragile", value=0.5),
            CourtBelief(key="court_must_fear_me", value=0.4),
        ),
        temperament_tags=("aloof", "suspicious"),
        obsession_belief_key="court_must_fear_me",
        obsession_strength=0.6,
    )
    with pytest.raises(ValidationError):
        CourtPerson(
            person_id="person-monarch",
            display_name="君主",
            eligible_seat=CourtSeat.MONARCH,
            persona=persona,
        )


def test_seat_persona_obsession_must_point_at_own_belief() -> None:
    """§9.2 以「本席执念强度」为触发条件，执念必须落在本席信念内。"""
    with pytest.raises(ValidationError):
        SeatPersona(
            persona_id="p-bad",
            beliefs=(
                CourtBelief(key="a", value=0.5),
                CourtBelief(key="b", value=0.5),
            ),
            temperament_tags=("x", "y"),
            obsession_belief_key="c",
            obsession_strength=0.5,
        )


# ----------------------------------------------------------- §8 额度线与执行层
def test_advisory_line_enum_has_five_lines() -> None:
    """§8.1：财政三条线 + 内政两条线；军务与外务不设线。"""
    assert [e.value for e in AdvisoryLine] == [
        "FINANCE_GOLD",
        "FINANCE_MANPOWER",
        "FINANCE_FOOD",
        "INTERIOR_MANPOWER",
        "INTERIOR_STABILITY",
    ]


def test_unknown_limit_must_not_be_faked_as_zero() -> None:
    """§8.2：额度未知时不得拿 0 充阈值（否则每一步都在越线）。"""
    ok = LineBreach(
        line=AdvisoryLine.FINANCE_GOLD,
        status=LineStatus.UNKNOWN,
        machine_value=120.0,
    )
    assert ok.threshold is None
    assert ok.threshold_source is LimitSource.UNKNOWN
    with pytest.raises(ValidationError):
        LineBreach(
            line=AdvisoryLine.FINANCE_GOLD,
            status=LineStatus.UNKNOWN,
            machine_value=120.0,
            threshold=0.0,
        )


def test_line_breach_over_requires_positive_delta() -> None:
    """§8.2：越线必须有正的超额，否则痕迹自相矛盾。"""
    with pytest.raises(ValidationError):
        LineBreach(
            line=AdvisoryLine.INTERIOR_MANPOWER,
            status=LineStatus.OVER,
            machine_value=10.0,
            threshold=10.0,
            threshold_source=LimitSource.MEMO,
            delta=0.0,
        )


def test_resource_envelope_allocation_cannot_exceed_stock() -> None:
    """§8.3：超过大臣的线只留痕，超过库存才是真的不可能。"""
    with pytest.raises(ValidationError):
        ResourceEnvelope(
            gold_available=100.0,
            gold_allocated=101.0,
            manpower_available=0,
            food_available=0.0,
        )


def test_execution_deviation_applied_implies_triggered() -> None:
    """§2.4：所有降级与偏离留痕；没触发就不可能被应用。"""
    with pytest.raises(ValidationError):
        ExecutionDeviation(
            seat=CourtSeat.WAR_MINISTER,
            kind=DeviationKind.WAR_OVERCOMMIT,
            triggered=False,
            applied=True,
            reason_code="OBSESSION",
        )


def test_normal_delivery_tone_carries_no_penalty() -> None:
    """§9.3：外务偏离只改语气；语气正常就不得悄悄加惩罚。"""
    with pytest.raises(ValidationError):
        DiplomaticDelivery(
            target_country_id="kaltan",
            delivery_tone=DeliveryTone.NORMAL,
            acceptance_penalty=0.2,
        )


def test_interior_memo_has_no_budget_request() -> None:
    """提示词文档附录 D：内政不提预算请求，这是故意的缺席。"""
    assert "budget_request_gold" not in InteriorMemo.model_fields
    assert "budget_request_manpower" not in InteriorMemo.model_fields


# ------------------------------------------------------------ §4.3 / §17.1 场景
def test_default_world_enables_court() -> None:
    """§17.3 放量：第一步验收通过后，默认世界已把 court_enabled 置为 true，
    且八国五席种子与朝廷常量齐备。"""
    scenario = load_scenario(SCENARIO_PATH).scenario
    assert scenario.court_enabled is True
    assert len(scenario.courts) == 8
    assert scenario.court_constants is not None


def test_legacy_scenario_without_court_keys_still_loads() -> None:
    """§2.10：旧场景 YAML 一字不改仍能加载。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    for key in ("court_enabled", "courts", "court_constants"):
        raw.pop(key, None)
    scenario = load_scenario_dict(raw).scenario
    assert scenario.court_enabled is False
    assert scenario.courts == {}


def test_court_enabled_without_seeds_names_country_and_seat() -> None:
    """§4.3：开关打开但种子缺失时，错误必须指出国家（并要求常量）。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = True
    raw["courts"] = {}
    raw.pop("court_constants", None)
    with pytest.raises(ScenarioSchemaError) as exc:
        load_scenario_dict(raw)
    errors = exc.value.errors
    assert any("court_constants" in e for e in errors)
    assert any("asteria" in e and "court seed" in e for e in errors)


def test_court_seed_for_unknown_country_is_rejected() -> None:
    """场景写了不存在的国家，不论开关开没开都是硬错。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["courts"] = {"nowhere": {"seats": {}, "candidate_pool": {}}}
    with pytest.raises(ScenarioSchemaError) as exc:
        load_scenario_dict(raw)
    assert any("nowhere" in e for e in exc.value.errors)


# ---------------------------------------------------------------- §2.9 常量
def test_court_constants_have_no_invented_defaults() -> None:
    """§2.9：新数值不得写死在引擎；施工文档缺值就不能自己编一个。"""
    with pytest.raises(ValidationError):
        CourtConstants()


def test_court_schema_version_is_one() -> None:
    """§13.4：本次朝廷结构版本号为 1（旧快照按 0 处理）。"""
    assert COURT_SCHEMA_VERSION == 1
