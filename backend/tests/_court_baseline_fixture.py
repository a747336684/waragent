"""五席提示词基线的**唯一**夹具（Commit B0）。

为何单独成模块
------------
``tests/test_seat_prompt_baseline.py`` 把体量数字钉成了断言，而
``tools/smoke_seat_prompt.py`` 是重测这些数字的官方手段。若两边各自搭一份奏报夹具，
它们早晚会错位：那时工具说「重测得 4900」、测试说「基线是 4788」，而两边都没错。
基线护欄最惡劣的失败模式就是「重测步骤本身不可重现」。所以夹具只允许有一份。

[自行决断 D-155] 夹具放在 ``tests/`` 而不是 ``app/``：它是测试数据，不得进生产包。
``tools/`` 下的开发脚本反向引用 ``tests/`` 是可接受的（两者都不进运行时），
反之把假奏报写进 ``app/`` 则不可接受。

奏报为何写满
----------
测基线必须用**四臣均有奏报且字段写满**的一回合，即 ``COURT_MEMOS`` 段的写实上限。
用四人称病的号好看（只几十 token），但那会把预算余量算得比真实情况宽一千多
token——等于把护欄调成常绿。
"""
from __future__ import annotations

import os
from pathlib import Path

from app.agents.court_state_compiler import compile_court_view, compile_state_facts
from app.agents.memories import MemoryStore
from app.agents.prompt_builder import render_prompt
from app.agents.seat_prompt_renderer import render_court_memos_block, render_seat_prompt
from app.agents.state_compiler import compile_decision_package
from app.domain.court import MINISTER_SEATS, CourtSeat
from app.domain.court_memos import (
    AdvisoryLimits,
    DeficitVerdict,
    FactionAttitude,
    FactionMood,
    FinanceMemo,
    ForeignMemo,
    ForeignMemoProposal,
    InteriorMemo,
    LimitSource,
    WarMemo,
    WarMemoProposal,
)
from app.domain.enums import GovernmentStatus, SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"

BASELINE_TURN = 1
"""基线回合。固定为 1：第一回合没有往回记忆、没有变动行，是可重现的最小环境。"""


def advisory_limits() -> AdvisoryLimits:
    """财政与内政划下的两条线（均为 MEMO 来源，不伪造 UNKNOWN）。"""
    return AdvisoryLimits(
        finance_gold=1000,
        finance_manpower=2000,
        finance_food=1500,
        finance_source=LimitSource.MEMO,
        interior_manpower=1800,
        interior_source=LimitSource.MEMO,
        stability_cost=0.10,
        stability_cost_source=LimitSource.MEMO,
    )


def unknown_limits() -> AdvisoryLimits:
    """全线未知：用于验证「不把未知伪造成 0」。"""
    return AdvisoryLimits(
        finance_gold=None,
        finance_manpower=None,
        finance_food=None,
        finance_source=LimitSource.UNKNOWN,
        interior_manpower=None,
        interior_source=LimitSource.UNKNOWN,
        stability_cost=None,
        stability_cost_source=LimitSource.UNKNOWN,
    )


class SeatResult:
    """鸭子类型的席位结果：``render_court_memos_block`` 只读这四个属性。"""

    def __init__(self, seat: CourtSeat, memo: object) -> None:
        self.seat = seat
        self.memo = memo
        self.outcome = None
        self.reason = ""


def full_minister_memos(target_country_id: str) -> list[SeatResult]:
    """四臣均奏报、字段写满的一回合。"""
    return [
        SeatResult(
            CourtSeat.WAR_MINISTER,
            WarMemo(
                stance="不宜先动，当先固垒",
                assessment="边境三格均未接战，备战尚可；若此时出兵，后勤容量不足以支持两道前线。",
                urgency=3,
                risk_if_ignored="若不筑垒，下回合敷敌逐格推进时无工事可依。",
                to_monarch="臣请先筑垒一回合，待备战升至可用之数再论出兵。",
                proposals=[
                    WarMemoProposal(action="FORTIFY", target=None, commitment=None),
                    WarMemoProposal(action="MOBILIZE", target=None, commitment=0.12),
                ],
                budget_request_gold=300,
                budget_request_manpower=0,
                estimated_mobilization_gold=120,
                estimated_mobilization_stability_cost=0.03,
            ),
        ),
        SeatResult(
            CourtSeat.FINANCE_MINISTER,
            FinanceMemo(
                stance="今日可给之数已到顶",
                assessment="存金尚可，但每回合进项正在转轻；若再开一道前线，国库不到十回合就要见底。",
                urgency=4,
                risk_if_ignored="破此上限则军费无着，下回合得向民间加征。",
                to_monarch="臣只请陋下今日不要同时允准筑垒与遣使，二者只能选一。",
                ceiling_gold=1000,
                ceiling_manpower=2000,
                ceiling_food=1500,
                deficit_forecast_turns=12,
                deficit_verdict=DeficitVerdict.STRAINED,
                cut_seat=CourtSeat.FOREIGN_MINISTER,
                cut_gold=100,
                cut_reason="遣使之费可缓一回合",
                revenue_note="商路未断，但税基随民心下行而缩。",
            ),
        ),
        SeatResult(
            CourtSeat.FOREIGN_MINISTER,
            ForeignMemo(
                stance="先稳一家，再论其余",
                assessment="列国尚无对我结盟之迹，但我国声誉尚可；此时遣使比下回合再遣便宜得多。",
                urgency=3,
                risk_if_ignored="若今日不遣使，对方恰好先与他国缔约。",
                to_monarch="臣请先遣一使，不必开价，只求不到那一面去。",
                threat_ranking=[target_country_id],
                proposals=[
                    ForeignMemoProposal(
                        action="SEND_PUBLIC_MESSAGE",
                        target_country_id=target_country_id,
                        content="两国边境宜各自收兵，不必因一格之地开战。",
                    )
                ],
                reputation_cost="若后日自破此语，声誉得跌一档。",
                budget_request_gold=100,
            ),
        ),
        SeatResult(
            CourtSeat.INTERIOR_MINISTER,
            InteriorMemo(
                stance="今日可征之人已到顶",
                assessment="民心尚在中档，但人口增长跟不上征发；若再多征，下回合就要跌档。",
                urgency=3,
                risk_if_ignored="破此上限则军中哪日哗变无人能保。",
                to_monarch="陋下今日看不见、十回合后却躲不开的是：征发已在吃明年的粮。",
                mobilization_limit_manpower=1800,
                mobilization_stability_cost=0.10,
                stability_forecast_turns=8,
                stability_verdict=GovernmentStatus.STRAINED,
                faction_mood=[FactionMood(faction="豪族", attitude=FactionAttitude.UNEASY)],
                long_term_note="今日多征一千，十回合后粮产就少一成。",
            ),
        ),
    ]


def build_world(sim_id: str = "sim-b0-baseline") -> WorldState:
    lr = load_scenario(os.fspath(SCENARIO_PATH))
    sim = Simulation(
        id=sim_id,
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def baseline_country_id(world: WorldState) -> str:
    """固定取排序后的第一国（asteria），与 smoke 工具一致。"""
    return sorted(world.countries)[0]


SEATS_UNDER_LIMITS = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
    CourtSeat.MONARCH,
)
"""要求携 ``advisory_limits`` 的席位。

财政与内政是**划线的人**，自己不收线（第一波）。战、外与君主是**用线的人**：
``compile_court_view`` 对 MONARCH 缺线时直接抛「MONARCH 属于第二/第三波，
必须先有 advisory_limits」。
"""


def seat_view(world: WorldState, seat: CourtSeat, country_id: str):
    """编译任一席位的 view（包括君主）。"""
    facts = compile_state_facts(country_id=country_id, world=world)
    limits = advisory_limits() if seat in SEATS_UNDER_LIMITS else None
    return compile_court_view(
        seat=seat,
        facts=facts,
        world=world,
        court_state=world.courts[country_id],
        advisory_limits=limits,
    )


def minister_prompt(world: WorldState, seat: CourtSeat, country_id: str) -> tuple[str, str]:
    """返回 ``(system, user)``。system 必须是空串（无 system 角色）。

    仅适用于四臣；传 MONARCH 会在 ``render_seat_prompt`` 里抛 ``ValueError``。
    """
    return render_seat_prompt(seat_view(world, seat, country_id))


def court_memos_block(world: WorldState, country_id: str) -> str:
    other = sorted(k for k in world.countries if k != country_id)[0]
    return render_court_memos_block(
        full_minister_memos(other),
        limits=advisory_limits(),
        trust_bands={seat: "中等" for seat in MINISTER_SEATS},
    )


def monarch_rendered(world: WorldState, country_id: str):
    """君主走的是另一条路。

    ``render_seat_prompt`` 对 MONARCH 直接抛 ``ValueError``；君主提示词由
    ``compile_decision_package`` + ``render_prompt`` 生成，并把四臣奏报作为
    ``court_memos_block`` 注入。把 MONARCH 直接加进四臣循环会立即炸。
    """
    pkg = compile_decision_package(
        country_id=country_id,
        world=world,
        memory_store=MemoryStore(),
        turn=BASELINE_TURN,
    )
    block = court_memos_block(world, country_id)
    return render_prompt(pkg, court_memos_block=block), block


__all__ = [
    "BASELINE_TURN",
    "SCENARIO_PATH",
    "SeatResult",
    "advisory_limits",
    "baseline_country_id",
    "build_world",
    "court_memos_block",
    "full_minister_memos",
    "SEATS_UNDER_LIMITS",
    "minister_prompt",
    "monarch_rendered",
    "seat_view",
    "unknown_limits",
]
