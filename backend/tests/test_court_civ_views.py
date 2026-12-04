"""朝廷层看文明层的契约测试（冻结契约 §可见性 / 施工文档 B · Commit B0）。

本文件是契约指定的 **B 侧测试文件**。B0 只搭脚手架，三组断言：

1. ``agents/lexicon.py``：术语键→词的兜底链与警告计数（机制 15）。
2. ``domain/visibility_court.py``：朝廷层登记表的默认拒结与撞车保护。
3. 长局人事存量：五席候补池的 D-88 / G-6 不变量（B5 e2e 的夹具骨架）。

沙箱无网，只测纯 Python，不导入 fastapi 与任何路由模块。
不写中文字面量当基准，一律以被测模块自己导出的常量为准。

【本文件不得往全局可见性登记表里写哨兵】``domain/visibility.py`` 的 ``_REGISTRY``
是进程级全局，且只能由 ``reset_registries()`` 清空。往里面登一个 ``ZZTEST_`` 哨兵
会让 A 侧「``all_registered()`` 等于 ``CIV_VISIBILITY``」类断言随文件执行顺序时红时绿。
因此下面全部可见性断言都走**只读路径**：要么查未登记路径，要么用已登记路径做
幂等/撞车验证（撞车在写入前就抛，不会污染）。[自行决断 D-153]
"""
from __future__ import annotations

import os

import pytest

from app.agents import lexicon as lx
from app.domain.court import MINISTER_SEATS, CourtSeat
from app.domain.enums import FacilityKind, StrategicResource
from app.domain.visibility import (
    CIV_VISIBILITY,
    register_visibility,
    register_world_layer_visibility,
    visible_to,
)
from app.domain.legacy_policy import CountryPolicyState
from app.domain.relations_ledger import RelationLedger
from app.domain.tech import CountryTechState
from app.domain.visibility_court import (
    COURT_VISIBILITY,
    register_court_layer_visibility,
)
from tests.conftest import DEFAULT_SCENARIO_PATH

ALL_SEATS: tuple[CourtSeat, ...] = (*MINISTER_SEATS, CourtSeat.MONARCH)


# ================================================================ 一、术语词典


def test_key_forms_cover_every_shape_in_the_contract() -> None:
    """契约列了八种键形，构造器必须一个不少且全部自测合法。"""
    built = [
        lx.facility_key(FacilityKind.GRANARY),
        lx.facility_key(FacilityKind.GRANARY, "desc"),
        lx.resource_key(StrategicResource.IRON),
        lx.era_key("bronze"),
        lx.policy_key("taxation"),
        lx.policy_option_key("taxation", "light"),
        lx.tech_key("iron_working"),
        lx.legacy_key("great_wall"),
    ]
    assert len(built) == len(lx.KEY_FORMS)
    for key in built:
        assert lx.is_valid_key(key), key


def test_facility_key_rejects_unknown_field() -> None:
    """只有 name / desc 两种字段；拼错字段名要在调用处就炸。"""
    with pytest.raises(ValueError):
        lx.facility_key(FacilityKind.GRANARY, "title")


def test_malformed_keys_are_rejected_by_validator() -> None:
    """id 段不得含点号，否则 policy.a.b.name 究竟是哪种键形无解。"""
    for bad in (
        "",
        "facility.GRANARY",
        "facility..name",
        "facility.GRA.NARY.name",
        "policy.taxation.option.name",
        "reign_goal.unify.name",
    ):
        assert not lx.is_valid_key(bad), bad


def test_lookup_prefers_lexicon_over_builtin() -> None:
    """``lexicon.yaml`` 说了算：内置表只是兜底，不得盖住规则包。"""
    key = lx.facility_key(FacilityKind.WORKSHOP)
    assert key in lx.BUILTIN_TERMS
    hit = lx.lookup_term(key, lexicon={key: "工厂"})
    assert hit.term == "工厂"
    assert hit.resolved_from == "LEXICON"
    assert hit.warnings == ()
    assert not hit.is_fallback


def test_nested_lexicon_shape_is_accepted() -> None:
    """D-151：整键平铺与逐段嵌套两种写法都认。"""
    nested = {"facility": {"MARKET": {"name": "坑市"}}}
    hit = lx.lookup_term(lx.facility_key(FacilityKind.MARKET), lexicon=nested)
    assert hit.term == "坑市"
    assert hit.resolved_from == "LEXICON"


def test_conflicting_flat_and_nested_writes_warn_instead_of_silent_last_wins() -> None:
    """两种写法都命中且不一致时以平铺为准，但**必须**留下一条警告。"""
    key = lx.facility_key(FacilityKind.ROAD)
    hit = lx.lookup_term(
        key, lexicon={key: "驰道", "facility": {"ROAD": {"name": "官道"}}}
    )
    assert hit.term == "驰道"
    assert lx.WARN_AMBIGUOUS in hit.warnings


def test_missing_key_falls_back_to_builtin_with_warning() -> None:
    """词典未到时设施/资源还能说人话，但不得静默。"""
    hit = lx.lookup_term(lx.resource_key(StrategicResource.HORSE), lexicon={})
    assert hit.resolved_from == "BUILTIN"
    assert hit.warnings == (lx.WARN_MISS_BUILTIN,)
    assert hit.is_fallback


def test_missing_key_without_builtin_falls_back_to_the_key_itself() -> None:
    """时代/国策/技术/功业没有内置词，兜到键本身——丑但真实。"""
    for key in (
        lx.era_key("bronze"),
        lx.policy_key("taxation"),
        lx.tech_key("iron_working"),
        lx.legacy_key("great_wall"),
        lx.policy_option_key("taxation", "light"),
    ):
        hit = lx.lookup_term(key, lexicon={})
        assert hit.term == key
        assert hit.resolved_from == "KEY"
        assert hit.warnings == (lx.WARN_MISS_KEY,)


def test_term_is_never_empty_for_any_input() -> None:
    """铁律一：永不返回空串。空串会把「设施「」已建成」送进模型上下文。"""
    cases = [
        (lx.facility_key(FacilityKind.GRANARY), {}),
        (lx.era_key("bronze"), {}),
        (lx.facility_key(FacilityKind.GRANARY), {lx.facility_key(FacilityKind.GRANARY): ""}),
        (lx.era_key("bronze"), {lx.era_key("bronze"): "   "}),
        (lx.era_key("bronze"), {"era": {"bronze": {"name": None}}}),
        ("totally.bogus", {}),
        ("", {}),
        ("   ", {}),
    ]
    for key, table in cases:
        term = lx.term_for(key, lexicon=table)
        assert isinstance(term, str)
        assert term.strip() != "", f"empty term for key {key!r}"


def test_empty_key_falls_back_to_a_machine_marker_not_an_empty_string() -> None:
    """空键拿键本身兜底正好兜出空串，所以必须改兜机器标记。"""
    hit = lx.lookup_term("", lexicon={})
    assert hit.term == lx.EMPTY_KEY_TERM
    assert lx.WARN_MALFORMED_KEY in hit.warnings
    assert lx.WARN_MISS_KEY in hit.warnings


def test_blank_value_is_distinguished_from_absent_key() -> None:
    """「写错了」与「还没写」是两件事，B2 补词典时靠这两个码分辨。"""
    key = lx.era_key("bronze")
    blank = lx.lookup_term(key, lexicon={key: ""})
    absent = lx.lookup_term(key, lexicon={})
    assert lx.WARN_EMPTY_VALUE in blank.warnings
    assert lx.WARN_EMPTY_VALUE not in absent.warnings
    assert lx.WARN_MISS_KEY in blank.warnings


def test_malformed_key_still_yields_a_term_and_a_warning() -> None:
    """拼错的键不得炸掉整段提示词，但要被数出来。"""
    hit = lx.lookup_term("policy.taxation.option.name", lexicon={})
    assert hit.term == "policy.taxation.option.name"
    assert lx.WARN_MALFORMED_KEY in hit.warnings
    assert lx.WARN_MISS_KEY in hit.warnings


def test_warnings_are_counted_and_attributable() -> None:
    """铁律二：兜底必须可数，且能反查到具体哪个键漏了。"""
    keys = [
        lx.facility_key(FacilityKind.GRANARY),  # BUILTIN
        lx.facility_key(FacilityKind.GRANARY),  # 重复键不重复计数
        lx.resource_key(StrategicResource.SALT),  # BUILTIN
        lx.era_key("bronze"),  # KEY
        lx.tech_key("iron_working"),  # KEY
    ]
    terms, warns = lx.resolve_terms(keys, lexicon={})
    assert len(terms) == 4
    assert warns.total == 4
    assert warns.counts[lx.WARN_MISS_BUILTIN] == 2
    assert warns.counts[lx.WARN_MISS_KEY] == 2
    assert lx.era_key("bronze") in warns.keys_by_code[lx.WARN_MISS_KEY]
    assert len(warns.as_lines()) == 2


def test_full_lexicon_produces_zero_warnings() -> None:
    """词典写齐时警告总数必须是 0——否则这个计数器没有信号价值。"""
    keys = [lx.facility_key(f) for f in FacilityKind] + [
        lx.resource_key(r) for r in StrategicResource
    ]
    table = {k: f"词{i}" for i, k in enumerate(keys)}
    terms, warns = lx.resolve_terms(keys, lexicon=table)
    assert warns.total == 0
    assert warns.as_lines() == []
    assert len(terms) == len(FacilityKind) + len(StrategicResource)


def test_builtin_table_covers_only_the_two_frozen_enums() -> None:
    """铁律三：内置表只能有 A1 冻结的两个枚举，不得替规则包拍板。"""
    expected = {lx.facility_key(f) for f in FacilityKind} | {
        lx.resource_key(r) for r in StrategicResource
    }
    assert set(lx.BUILTIN_TERMS) == expected
    for key, term in lx.BUILTIN_TERMS.items():
        assert lx.is_valid_key(key), key
        assert term.strip() != ""


def test_lexicon_module_does_not_import_a_side_engine_modules() -> None:
    """契约：B 不得 import economy / scoring / mobilization / population / construction / trade。"""
    import inspect

    src = inspect.getsource(lx)
    for forbidden in (
        "app.engine.economy",
        "app.engine.scoring",
        "app.engine.mobilization",
        "app.engine.population",
        "app.engine.construction",
        "app.engine.trade",
    ):
        assert forbidden not in src


# ================================================================ 二、朝廷层可见性


def test_court_visibility_table_registers_only_landed_containers() -> None:
    """登记表随字段本体同步长：Commit B3 有 country_tech 与 country_policy 两个容器。

    提早登记一个还不存在的字段路径，比晚登记更坏：它会让 ``all_registered()``
    看起来已经覆盖了一个没人实现的字段。所以这里两头都卡：这两个容器必须已到，
    ``relation_ledger`` 必须未到（B4）。
    """
    register_court_layer_visibility()  # 幂等：不假设别人已经 bootstrap 过
    register_court_layer_visibility()
    containers = {p.split(".", 1)[0] for p in COURT_VISIBILITY}
    assert containers == {"country_tech", "country_policy", "relation_ledger"}

    def _fields(container: str) -> set[str]:
        prefix = container + "."
        return {
            p.split(".", 1)[1] for p in COURT_VISIBILITY if p.startswith(prefix)
        }

    # 字段名不写字面量：以各自模型声明的字段为准。模型改名而登记表忘了跟，这一条直接红。
    assert _fields("country_tech") == set(CountryTechState.model_fields)
    # 国策容器是**有意只登一部分**：axes / last_shift_turn 是 A1 的老字段；
    # B5 正式登记 reign_goal，供五席共见。
    policy_registered = _fields("country_policy")
    assert policy_registered == {"active", "changed_turn", "legacies", "reign_goal"}
    assert policy_registered < set(CountryPolicyState.model_fields)
    assert _fields("relation_ledger") == set(RelationLedger.model_fields)


def test_court_visibility_gives_cooldown_timing_to_the_monarch_only() -> None:
    """§7.5：当前国策与已获遗产五席共见；改弦冷却的时点只给君主。

    ``active`` 五席共见指的是「这个字段可以进提示词」。四席只看自己那条轴
    是**行级**切分，由渲染层做，不在登记表这一层表达。
    """
    register_court_layer_visibility()
    for path in (
        "country_policy.active",
        "country_policy.legacies",
        "country_policy.reign_goal",
    ):
        for seat in ALL_SEATS:
            assert visible_to(path, seat) is True
    assert visible_to("country_policy.changed_turn", CourtSeat.MONARCH) is True
    for seat in MINISTER_SEATS:
        assert visible_to("country_policy.changed_turn", seat) is False
    # 未登记即不可见：本步不渲染的字段，不得因为容器登记了就跟着漏出去。
    for unregistered in (
        "country_policy.axes",
        "country_policy.last_shift_turn",
    ):
        for seat in ALL_SEATS:
            assert visible_to(unregistered, seat) is False


def test_court_visibility_slices_progress_away_from_money_seats() -> None:
    """时代名五席共见；学政的内部进度只给内政与君主。"""
    register_court_layer_visibility()
    for seat in ALL_SEATS:
        assert visible_to("country_tech.era", seat) is True
    for path in ("country_tech.progress", "country_tech.research_points"):
        assert visible_to(path, CourtSeat.INTERIOR_MINISTER) is True
        assert visible_to(path, CourtSeat.MONARCH) is True
        assert visible_to(path, CourtSeat.FINANCE_MINISTER) is False
        assert visible_to(path, CourtSeat.FOREIGN_MINISTER) is False
        assert visible_to(path, CourtSeat.WAR_MINISTER) is False
    # 军务要靠已成科技判断手里的兵能不能打，所以清单与方向多一席。
    for path in ("country_tech.unlocked", "country_tech.current_focus"):
        assert visible_to(path, CourtSeat.WAR_MINISTER) is True
        assert visible_to(path, CourtSeat.FINANCE_MINISTER) is False


def test_unregistered_field_is_invisible_to_every_seat() -> None:
    """默认拒结：未登记字段对五席全部返回 False，不抛异常也不放行。"""
    ghost = "country_policy.axes"  # B3 才会登记它
    assert ghost not in CIV_VISIBILITY
    assert ghost not in COURT_VISIBILITY
    for seat in ALL_SEATS:
        assert visible_to(ghost, seat) is False


def test_registering_an_existing_path_with_the_same_seats_is_idempotent() -> None:
    """``bootstrap_registries()`` 可重入，所以同值重登必须不报错。"""
    register_world_layer_visibility()  # 不假设别人已经 bootstrap 过
    path, seats = next(iter(sorted(CIV_VISIBILITY.items())))
    register_visibility(path, seats)
    register_visibility(path, seats)
    for seat in seats:
        assert visible_to(path, seat) is True


def test_registering_an_existing_path_with_other_seats_raises() -> None:
    """两层登记表撞名时必须炸，不得后赢——否则情报体系静默漏水。

    本断言走只读路径：``register_visibility`` 在写入前就抛，不会污染全局表。
    但这一点只在该路径**已登记**时成立——否则它会变成一次真实写入，把错误席位集
    留给后面所有测试文件。所以先 bootstrap 世界层，再去撞。
    """
    register_world_layer_visibility()
    path, seats = next(iter(sorted(CIV_VISIBILITY.items())))
    other = frozenset(set(ALL_SEATS) - set(seats)) or frozenset({CourtSeat.MONARCH})
    if other == seats:  # 理论上进不来，但不拿一个恒真断言充数
        pytest.skip("no differing seat set available")
    with pytest.raises(ValueError):
        register_visibility(path, other)


def test_visibility_path_shape_is_container_dot_field() -> None:
    """路形固定为 ``<容器名>.<字段名>``，不含 dict 键。

    两个非法路形都在写入前就被拒，因此不会污染全局登记表。
    """
    with pytest.raises(ValueError):
        register_visibility("", frozenset({CourtSeat.MONARCH}))
    with pytest.raises(ValueError):
        register_visibility("nodots", frozenset({CourtSeat.MONARCH}))


# ================================================================ 三、长局人事存量
# B5 的 e2e（D-209 君主不被替换）靠这组不变量当夹具。全部从情境数据算出来，
# 不把任何具体数字写死（D-121 同精神：基线只能测，不能背）。


def _load_world():
    """局部导入：模块级导入 loader 会把情境解析的代价摊到每个测试文件上。"""
    from app.domain.enums import SimulationStatus
    from app.domain.models import Simulation
    from app.domain.world import WorldState
    from app.scenarios.loader import load_scenario

    lr = load_scenario(os.fspath(DEFAULT_SCENARIO_PATH))
    sim = Simulation(
        id="sim-b0-civ-views",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario), lr


def test_every_country_seats_all_five_and_stocks_at_least_one_understudy() -> None:
    """五席均有在任者，且每席至少一位候补（``domain/court.py`` 的自述要求）。"""
    world, _ = _load_world()
    assert world.courts, "scenario must seed courts"
    for country_id, court in sorted(world.courts.items()):
        for seat in ALL_SEATS:
            assert seat in court.seats, f"{country_id} missing incumbent for {seat.value}"
            pool = court.candidate_pool.get(seat, [])
            assert len(pool) >= 1, f"{country_id}/{seat.value} has no understudy"
            for person in pool:
                assert person.eligible_seat is seat


def test_monarch_keeps_a_deeper_bench_than_the_ministers_need() -> None:
    """D-99 给君主留了三位候补；G-6 又要求一局一朝。

    两者不矛盾：候补是「异常死亡」的兄弟库，不是任期到期的接班表。
    因此候补池必须在，但任期不得在一局内到期（见下一条）。
    """
    world, _ = _load_world()
    for country_id, court in sorted(world.courts.items()):
        monarch_pool = court.candidate_pool.get(CourtSeat.MONARCH, [])
        assert len(monarch_pool) >= 3, f"{country_id} monarch bench too thin"


def test_no_person_is_reused_across_seats_or_incumbency() -> None:
    """D-88：同一人不得既在任又当候补、也不得跨席复用。"""
    world, _ = _load_world()
    for country_id, court in sorted(world.courts.items()):
        seen: dict[str, str] = {}
        for seat, state in sorted(court.seats.items(), key=lambda kv: kv[0].value):
            pid = state.incumbent.person_id
            assert pid not in seen, f"{country_id}: {pid} reused ({seen.get(pid)})"
            seen[pid] = f"incumbent/{seat.value}"
        for seat, pool in sorted(court.candidate_pool.items(), key=lambda kv: kv[0].value):
            for person in pool:
                pid = person.person_id
                assert pid not in seen, f"{country_id}: {pid} reused ({seen.get(pid)})"
                seen[pid] = f"pool/{seat.value}"


def test_monarch_persona_mirror_holds_for_every_court() -> None:
    """君主人物必携 ``monarch_persona``，四臣一律不得携——镜像校验的前提。"""
    world, _ = _load_world()
    for court in world.courts.values():
        for seat, state in court.seats.items():
            has = state.incumbent.monarch_persona is not None
            assert has is (seat is CourtSeat.MONARCH)
        for seat, pool in court.candidate_pool.items():
            for person in pool:
                has = person.monarch_persona is not None
                assert has is (seat is CourtSeat.MONARCH)


def test_g6_one_game_one_reign_holds_in_default_scenario() -> None:
    """A6.1 已落地 G-6：君主任期覆盖完整发行局，四相仍可在局内更替。"""
    world, _ = _load_world()
    tenure = world.court_constants.personnel.tenure_turns_by_seat
    monarch_tenure = tenure[CourtSeat.MONARCH]
    max_turns = world.simulation.max_turns

    assert monarch_tenure > 0
    assert monarch_tenure == max(tenure.values()), "monarch must outlast every minister"
    assert monarch_tenure >= max_turns


def test_minister_tenures_expire_within_a_single_game() -> None:
    """四臣的任期**应该**在一局内到期：换人是机制 12 的主玩法，不是意外。"""
    world, _ = _load_world()
    tenure = world.court_constants.personnel.tenure_turns_by_seat
    for seat in MINISTER_SEATS:
        assert 0 < tenure[seat] < world.simulation.max_turns, seat.value
