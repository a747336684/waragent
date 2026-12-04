"""Commit B3 · 遗产与国策（机制 14）的行为契约。

为何不拿产品规则包 ``classical`` 测：那份里的数值与冷却年数全是 ``~``
（调参在 A6/B5），没有年数就无法验「冷却几回合才满」。本文件因此用
``backend/tests/fixtures/rulesets/b3_policy_fixture``（数值已填，仅供测试），
并额外留一条测试盯住 classical 仍未定价——防的是「为了让测试跑绿而提前往产品
规则包里填数」这类改法。

这一步的两根主梁：
  1. §7.3 的**双条件**——冷却已满（经 ``turns_for()`` 换算）**且**本回合至少
     一位大臣在 MEMO 里提过这条轴。两条缺一不可，且**不满足时不得发起调用**。
  2. §7.4 的**不改弦是正常结果**——解析失败 / 超时 / 空输出 / 非法轴 / 非法选项
     均**不抛异常**、不重试、不修补。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from app.domain.legacy_policy import (
    SHIFT_REASON_MAX_CHARS,
    WARN_COOLDOWN_UNSET,
    WARN_RULESET_UNPRICED,
    ReignGoal,
    apply_policy_shift,
    award_legacy,
    axis_mentions,
    cooldown_elapsed,
    cooldown_turns,
    declare_reign_goal,
    ensure_policy_state,
    legacy_modifier_specs,
    mentioned_axis_ids,
    parse_policy_rules,
    parse_policy_shift,
    policy_modifier_specs,
    shiftable_axes,
)
from app.domain.ruleset import RulesetError, default_rulesets_root, load_ruleset
from app.engine import civ_court_hooks as hooks

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "rulesets"
FIXTURE_ID = "b3_policy_fixture"
CID = "asteria"
SIM = "sim_civ_policy"
FOUR_SEATS = (
    "WAR_MINISTER",
    "FINANCE_MINISTER",
    "FOREIGN_MINISTER",
    "INTERIOR_MINISTER",
)


@pytest.fixture()
def ruleset():
    return load_ruleset(FIXTURE_ROOT / FIXTURE_ID)


@pytest.fixture()
def rules(ruleset):
    parsed = parse_policy_rules(ruleset.policy)
    # 夹具本身必须是干净的：夹具自己冒告警，后面每一条断言都不可信。
    assert parsed.warnings == ()
    return parsed


@dataclass
class _Sim:
    id: str = SIM


@dataclass
class _StubWorld:
    """只带本步用得到的四个属性的世界替身。

    用替身而不是真 ``WorldState``，是为了把「冷却算得对不对」跟地图、人口、
    场景加载完全隔开：``turns_for()`` 只看 ``turn_span_years``，国策只看
    ``country_policy``。字段名与真 ``WorldState`` 一致，换回真世界不需改测试。
    """

    ruleset_id: str = FIXTURE_ID
    turn_span_years: float = 2.0
    country_policy: dict = field(default_factory=dict)
    simulation: _Sim = field(default_factory=_Sim)


@dataclass
class _Command:
    country_id: str = CID
    turn: int = 1


@dataclass
class _Ctx:
    """``ExecutionContext`` 的极小替身。

    钩子只从 ``ctx.effective_command`` 里取 ``country_id`` 与 ``turn``（D-178 的
    收窄：国家身份不靠寄存，命令集自带），因此替身只需这一个字段。
    """

    effective_command: _Command = field(default_factory=_Command)


@dataclass
class _Result:
    text: str


class _SpyGateway:
    """记下每一次调用的网关替身。``calls == []`` 就是「一个字都没发」的证据。"""

    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[dict] = []

    def call(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return _Result(self.text)


def _opt(option_id: str, gain_kind: str, loss_kind: str) -> dict:
    return {
        "id": option_id,
        "modifiers": [
            {"kind": gain_kind, "scope": "COUNTRY", "add": 0.1, "mul": None},
            {"kind": loss_kind, "scope": "COUNTRY", "add": -0.1, "mul": None},
        ],
    }


def _axis(axis_id: str, seat: str) -> dict:
    return {
        "id": axis_id,
        "seat": seat,
        "default": "alpha",
        "cooldown_years": 10.0,
        "options": [
            _opt("alpha", "TAX_RATE", "POPULATION_GROWTH"),
            _opt("beta", "POPULATION_GROWTH", "TAX_RATE"),
        ],
    }


def _four_axes() -> list[dict]:
    return [_axis(f"ax_{i}", seat) for i, seat in enumerate(FOUR_SEATS)]


def _pack(axes: list[dict]) -> dict:
    return {"axes": axes, "legacies": []}


# ============================================================ B5 产品包已定价
def test_classical_pack_is_priced_at_b5_closeout() -> None:
    """B5 关闭件必须把四轴、冷却与三项遗产全部定价。"""
    classical = load_ruleset(default_rulesets_root() / "classical")
    parsed = parse_policy_rules(classical.policy)
    assert parsed.priced is True
    assert WARN_RULESET_UNPRICED not in parsed.warnings
    assert WARN_COOLDOWN_UNSET not in parsed.warnings
    assert {axis.cooldown_years for axis in parsed.axes} == {10.0}


def test_fixture_pack_is_priced_and_two_years_per_turn(ruleset, rules) -> None:
    assert rules.priced is True
    assert ruleset.turn_span_years == 2.0
    # 年 -> 回合：ceil(10 / 2) = 5。忘了换算的实现会在这里得 10。
    assert ruleset.turns_for(10.0) == 5


# ============================================================ 加载期校验（§7.5）
def test_pack_needs_exactly_four_axes_one_per_seat() -> None:
    """四轴与四席一一对应；三轴即报错（§十五 680）。"""
    with pytest.raises(RulesetError):
        parse_policy_rules(_pack(_four_axes()[:3]))


def test_two_axes_cannot_claim_the_same_seat() -> None:
    axes = _four_axes()
    axes[1]["seat"] = FOUR_SEATS[0]
    with pytest.raises(RulesetError):
        parse_policy_rules(_pack(axes))


def test_every_option_needs_both_a_gain_and_a_loss() -> None:
    """单向受益的选项不是选择，是免费午餐（§7.5）。"""
    axes = _four_axes()
    for modifier in axes[0]["options"][0]["modifiers"]:
        modifier["add"] = 0.1  # 两条都是得
    with pytest.raises(RulesetError):
        parse_policy_rules(_pack(axes))


def test_unwired_kinds_are_refused_at_load_time() -> None:
    """STABILITY_DRIFT / DIPLOMATIC_ACCEPTANCE 本步未接线，出现即报错（§十五 676）。"""
    axes = _four_axes()
    axes[0]["options"][0]["modifiers"][0]["kind"] = "STABILITY_DRIFT"
    with pytest.raises(RulesetError):
        parse_policy_rules(_pack(axes))


# ============================================================ 冷却双条件（§7.3）
def test_cooldown_uses_turns_for_not_per_turn(rules) -> None:
    """``turns_for()`` 而不是 ``per_turn()``（§7.3 明文）。

    ``per_turn()`` 是「每回合摊多少」的除法，会把十年的冷却在一回合一年的局里
    算成十分之一回合——等于没有冷却。
    """
    axis = rules.axis_for_seat("WAR_MINISTER")
    assert axis is not None
    assert cooldown_turns(axis, _StubWorld()) == 5
    assert cooldown_turns(axis, _StubWorld(turn_span_years=1.0)) == 10


def test_shift_needs_cooldown_and_a_minister_who_raised_it(rules) -> None:
    world = _StubWorld()
    state = ensure_policy_state(world, CID, turn=0, rules=rules)
    axis = rules.axis_for_seat("WAR_MINISTER")

    # 冷却未过 + 有人提过 -> 不可改
    assert shiftable_axes(
        rules, state, turn=2, world=world, mentioned_axis_ids={axis.id}
    ) == ()
    # 冷却已过 + 无人提过 -> 不可改（这一半才是「国策变化源于朝议」的担保）
    assert shiftable_axes(rules, state, turn=9, world=world) == ()
    # 双条件齐 -> 可改，且只改那一条轴
    assert shiftable_axes(
        rules, state, turn=9, world=world, mentioned_axis_ids={axis.id}
    ) == (axis,)


def test_classical_cooldown_opens_only_after_ten_years() -> None:
    """B5 产品包冷却为十年：九年不开，十年才开。"""
    classical = parse_policy_rules(
        load_ruleset(default_rulesets_root() / "classical").policy
    )
    world = _StubWorld(ruleset_id="classical", turn_span_years=1.0)
    state = ensure_policy_state(world, CID, turn=0, rules=classical)
    axis = classical.axes[0]
    assert cooldown_turns(axis, world) == 10
    assert cooldown_elapsed(axis, state, 9, world) is False
    assert cooldown_elapsed(axis, state, 10, world) is True
    assert shiftable_axes(
        classical,
        state,
        turn=10,
        world=world,
        mentioned_axis_ids={axis.id},
    ) == (axis,)


def test_d196_reign_goal_selects_all_four_initial_axes() -> None:
    """同规则、同世界，仅本朝之志不同，开局四轴组合即不同。"""
    classical = parse_policy_rules(
        load_ruleset(default_rulesets_root() / "classical").policy
    )
    first = _StubWorld(ruleset_id="classical", turn_span_years=1.0)
    second = _StubWorld(ruleset_id="classical", turn_span_years=1.0)

    a = declare_reign_goal(
        first, CID, "ordered_prosperity", turn=0, rules=classical
    )
    b = declare_reign_goal(second, CID, "learned_peace", turn=0, rules=classical)

    assert a.reign_goal is not None and b.reign_goal is not None
    assert a.reign_goal.goal_id != b.reign_goal.goal_id
    assert set(a.active) == set(classical.axis_ids)
    assert set(b.active) == set(classical.axis_ids)
    assert all(a.active[axis_id] != b.active[axis_id] for axis_id in classical.axis_ids)
    assert a.changed_turn == b.changed_turn == {axis_id: 0 for axis_id in classical.axis_ids}


def test_default_reign_goal_initializes_before_axis_defaults() -> None:
    classical = parse_policy_rules(
        load_ruleset(default_rulesets_root() / "classical").policy
    )
    world = _StubWorld(ruleset_id="classical", turn_span_years=1.0)
    state = ensure_policy_state(world, CID, turn=0, rules=classical)

    assert state.reign_goal is not None
    assert state.reign_goal.goal_id == classical.default_reign_goal
    goal = classical.reign_goal(classical.default_reign_goal)
    assert goal is not None
    assert state.active == {
        axis.id: goal.initial_option(axis.id) for axis in classical.axes
    }


# ============================================================ 改弦解析（§7.4）
def test_shift_parsing_never_raises_on_any_input_class(rules) -> None:
    """§十三 604：合法一行 / 非法轴 / 非法选项 / 空输出 / 垃圾文本，均不抛异常。"""
    axis = rules.axes[0]
    target = axis.option_ids[1]

    parsed = parse_policy_shift(
        f"<POLICY_SHIFT>{axis.id}|{target}|\u517b\u5175\u592a\u8d35</POLICY_SHIFT>", rules
    )
    assert parsed is not None
    assert (parsed.axis_id, parsed.option_id) == (axis.id, target)

    for bad in (
        f"<POLICY_SHIFT>no_such_axis|{target}|x</POLICY_SHIFT>",
        f"<POLICY_SHIFT>{axis.id}|no_such_option|x</POLICY_SHIFT>",
        "",
        "\u81e3\u4ee5\u4e3a\u56fd\u7b56\u5f53\u53d8\uff0c\u7136\u6b64\u4e8b\u4f53\u5927\uff0c\u5bb9\u540e\u518d\u8bae\u3002",
        "<POLICY_SHIFT></POLICY_SHIFT>",
    ):
        assert parse_policy_shift(bad, rules) is None


def test_shift_outside_this_turn_allowed_axes_is_refused(rules) -> None:
    """模型改了一条本回合不得改的轴，算不改弦。"""
    allowed, other = rules.axes[0], rules.axes[1]
    text = (
        f"<POLICY_SHIFT>{other.id}|{other.option_ids[1]}|x</POLICY_SHIFT>"
    )
    assert parse_policy_shift(text, rules, allowed_axis_ids=[allowed.id]) is None


def test_long_reason_is_truncated_not_refused(rules) -> None:
    """理由太长是剪短，不是作废——删一句话不该搭上一条国策。"""
    axis = rules.axes[0]
    reason = "\u957f" * 200
    parsed = parse_policy_shift(
        f"<POLICY_SHIFT>{axis.id}|{axis.option_ids[1]}|{reason}</POLICY_SHIFT>", rules
    )
    assert parsed is not None
    assert len(parsed.reason) == SHIFT_REASON_MAX_CHARS


def test_decision_block_is_not_a_shift_channel(rules) -> None:
    """§十五 661：``<DECISION>`` 结构逐字未改，改弦走独立调用。

    即使裁决块里写满国策字样，也解不出一条改弦：两条通道互不寄生。
    """
    axis = rules.axes[0]
    text = (
        "<DECISION>\n"
        "\u519b\u52a1\uff1a\u51fa\u5175\n"
        f"\u56fd\u7b56\uff1a\u6539\u4e3a {axis.option_ids[1]}\n"
        "</DECISION>"
    )
    assert parse_policy_shift(text, rules) is None


# ============================================================ 提及判定（D-179）
def test_axis_counts_as_mentioned_by_its_id_or_any_option_id(rules) -> None:
    axis = rules.axis_for_seat("WAR_MINISTER")
    by_axis = axis_mentions(
        rules, {"WAR_MINISTER": f"\u81e3\u8bf7\u8bae {axis.id} \u4e4b\u4e8b"}
    )
    assert by_axis == {"WAR_MINISTER": (axis.id,)}

    by_option = axis_mentions(
        rules, {"MONARCH": f"{axis.option_ids[1]} \u6050\u4e0d\u8db3\u6043"}
    )
    assert by_option == {"MONARCH": (axis.id,)}

    assert mentioned_axis_ids(rules, {"WAR_MINISTER": axis.id}) == frozenset({axis.id})


def test_seat_without_free_text_never_counts_as_mentioning(rules) -> None:
    assert axis_mentions(rules, {"FINANCE_MINISTER": "", "FOREIGN_MINISTER": "   "}) == {}
    assert mentioned_axis_ids(rules, {}) == frozenset()


# ============================================================ 修正项
def test_policy_source_id_names_both_axis_and_option(rules) -> None:
    """``source_id`` 写成 ``<\u8f74>:<\u9009\u9879>``，回放时才分得清改弦前后。"""
    world = _StubWorld()
    state = ensure_policy_state(world, CID, turn=1, rules=rules)
    axis = rules.axes[0]

    before = {source_id for source_id, _ in policy_modifier_specs(rules, state)}
    assert f"{axis.id}:{axis.default_option}" in before

    apply_policy_shift(state, axis.id, axis.option_ids[1], 5)
    after = {source_id for source_id, _ in policy_modifier_specs(rules, state)}
    assert f"{axis.id}:{axis.option_ids[1]}" in after
    assert f"{axis.id}:{axis.default_option}" not in after


def test_reign_goal_produces_no_modifiers(rules) -> None:
    """契约 §0.4.3：本朝之志只进提示词，**不产生任何逐回合修正项**。"""
    world = _StubWorld()
    state = ensure_policy_state(world, CID, turn=1, rules=rules)
    before = policy_modifier_specs(rules, state)

    state.reign_goal = ReignGoal(goal_id="restore_the_north", stated_turn=1)

    assert policy_modifier_specs(rules, state) == before
    assert legacy_modifier_specs(rules, state) == ()


def test_awarded_legacy_yields_a_modifier(rules) -> None:
    """遗产一旦获得就永久生效（§7.2），不看时代、不看获得回合。"""
    world = _StubWorld()
    state = ensure_policy_state(world, CID, turn=1, rules=rules)
    assert legacy_modifier_specs(rules, state) == ()

    award_legacy(
        state,
        "long_peace",
        turn=7,
        note="\u4e09\u5341\u5e74\u672a\u542f\u8fb9\u8845",
    )
    assert len(legacy_modifier_specs(rules, state)) == 1


# ============================================================ 钩子行为（§7.4 / D-178）
def _hook_world(rules, monkeypatch, *, changed_turn: int = 0):
    """搭一个能跟钩子对话的世界。

    ``policy_rules`` 要 monkeypatch：它走 ``load_ruleset_by_id()``，只看产品规则包
    目录，找不到 ``tests/fixtures`` 下的夹具包。
    """
    world = _StubWorld()
    monkeypatch.setattr(hooks, "policy_rules", lambda _world: rules)
    state = ensure_policy_state(world, CID, turn=0, rules=rules)
    for axis in rules.axes:
        state.changed_turn[axis.id] = changed_turn
    return world, state


def test_hook_makes_no_call_when_cooldown_has_not_elapsed(rules, monkeypatch) -> None:
    """§十二 B3 DoD：**冷却未过时不发起调用**。不是发了再丢，是一个字也不发。"""
    hooks.reset_policy_shift_log()
    world, state = _hook_world(rules, monkeypatch, changed_turn=8)
    axis = rules.axes[0]
    spy = _SpyGateway(
        text=f"<POLICY_SHIFT>{axis.id}|{axis.option_ids[1]}|x</POLICY_SHIFT>"
    )
    hooks.stash_policy_shift_inputs(
        world=world,
        turn=9,
        country_id=CID,
        gateway=spy,
        texts_by_seat={"WAR_MINISTER": f"\u8bf7\u8bae {axis.id}"},
    )

    hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

    assert spy.calls == []
    assert state.active[axis.id] == axis.default_option
    assert hooks.policy_shift_note(SIM, 9, CID) is None


def test_hook_makes_no_call_when_nobody_raised_the_axis(rules, monkeypatch) -> None:
    hooks.reset_policy_shift_log()
    world, state = _hook_world(rules, monkeypatch, changed_turn=0)
    axis = rules.axes[0]
    spy = _SpyGateway(
        text=f"<POLICY_SHIFT>{axis.id}|{axis.option_ids[1]}|x</POLICY_SHIFT>"
    )
    hooks.stash_policy_shift_inputs(
        world=world,
        turn=9,
        country_id=CID,
        gateway=spy,
        texts_by_seat={"WAR_MINISTER": "\u8fb9\u5883\u65e0\u4e8b\uff0c\u81e3\u65e0\u6240\u8bf7\u3002"},
    )

    hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

    assert spy.calls == []
    assert state.active[axis.id] == axis.default_option


def test_hook_applies_a_legal_shift_and_records_a_note(rules, monkeypatch) -> None:
    hooks.reset_policy_shift_log()
    world, state = _hook_world(rules, monkeypatch, changed_turn=0)
    axis = rules.axes[0]
    target = axis.option_ids[1]
    spy = _SpyGateway(
        text=f"<POLICY_SHIFT>{axis.id}|{target}|\u517b\u5175\u592a\u8d35</POLICY_SHIFT>"
    )
    hooks.stash_policy_shift_inputs(
        world=world,
        turn=9,
        country_id=CID,
        gateway=spy,
        texts_by_seat={"WAR_MINISTER": f"\u8bf7\u8bae {axis.id}"},
    )

    hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

    # 恰好一次调用：不重试、不修补。
    assert len(spy.calls) == 1
    assert state.active[axis.id] == target
    assert state.changed_turn[axis.id] == 9
    assert state.last_shift_turn == 9

    note = hooks.policy_shift_note(SIM, 9, CID)
    assert note is not None
    assert (note.axis_id, note.from_option, note.to_option) == (
        axis.id,
        axis.default_option,
        target,
    )


def test_hook_swallows_gateway_failures(rules, monkeypatch) -> None:
    """超时与传输错误只是「不改弦」——异常往上冒会把一整回合掸翻。"""
    hooks.reset_policy_shift_log()
    world, state = _hook_world(rules, monkeypatch, changed_turn=0)
    axis = rules.axes[0]
    spy = _SpyGateway(error=RuntimeError("boom"))
    hooks.stash_policy_shift_inputs(
        world=world,
        turn=9,
        country_id=CID,
        gateway=spy,
        texts_by_seat={"WAR_MINISTER": f"\u8bf7\u8bae {axis.id}"},
    )

    hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

    assert len(spy.calls) == 1
    assert state.active[axis.id] == axis.default_option
    assert hooks.policy_shift_note(SIM, 9, CID) is None


def test_hook_ignores_unusable_replies(rules, monkeypatch) -> None:
    axis = rules.axes[0]
    for reply in (
        "",
        "\u81e3\u65e0\u5f02\u8bae\u3002",
        f"<POLICY_SHIFT>{axis.id}|no_such_option|x</POLICY_SHIFT>",
        f"<POLICY_SHIFT>{axis.id}|{axis.default_option}|\u7167\u65e7</POLICY_SHIFT>",
    ):
        hooks.reset_policy_shift_log()
        world, state = _hook_world(rules, monkeypatch, changed_turn=0)
        spy = _SpyGateway(text=reply)
        hooks.stash_policy_shift_inputs(
            world=world,
            turn=9,
            country_id=CID,
            gateway=spy,
            texts_by_seat={"WAR_MINISTER": f"\u8bf7\u8bae {axis.id}"},
        )

        hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

        assert state.active[axis.id] == axis.default_option
        assert hooks.policy_shift_note(SIM, 9, CID) is None


def test_hook_without_a_stashed_gateway_does_nothing(rules, monkeypatch) -> None:
    """寄存缺席（例如兵棋模式或只跑世界层）时钩子静默返回，不抛异常。"""
    hooks.reset_policy_shift_log()
    world, state = _hook_world(rules, monkeypatch, changed_turn=0)

    hooks.maybe_run_policy_shift(world, _Ctx(_Command(CID, 9)))

    assert state.active == {axis.id: axis.default_option for axis in rules.axes}


# ============================================================ §7.1 和平类遗产
# 导入写在这里而不在文首：这一段是 §7.1 接线之后补的，跟上面两根主梁（双条件、
# 不抄弦也不报错）不是同一回事，就跟它们分开放。
from app.domain.legacy_policy import (  # noqa: E402
    CountryPolicyState,
    has_legacy,
    note_peace_progress,
    peace_legacies_due,
    peace_legacy_note,
)


@dataclass(frozen=True)
class _Spec:
    """只带 ``peace_legacies_due`` 真正读的三个字段。

    用它而不用真 ``LegacySpec``，是因为要验的两个场景（年数为 ``~``、战事类条件）
    在夹具规则包里造不出来——夹具包的年数是填好的。
    """

    id: str
    condition_type: str
    condition_years: float | None


@dataclass(frozen=True)
class _Legacies:
    legacies: tuple


def test_peace_legacy_waits_for_the_full_span(rules):
    """差一回合也不颁：遗产是「走过的路」，路没走完就不算。"""
    state = CountryPolicyState()  # peace_since_turn 默认 0
    spec = rules.legacy("long_peace")
    assert spec is not None and spec.condition_years == 20.0

    # world=None 时一回合一年，20 年 = 20 回合
    assert peace_legacies_due(rules, state, turn=19, world=None) == ()
    due = peace_legacies_due(rules, state, turn=20, world=None)
    assert tuple(s.id for s in due) == ("long_peace",)


def test_peace_years_convert_by_turn_span(rules, monkeypatch):
    """年数还是得过 ``turns_for()``：夹具包一回合两年，20 年只要 10 回合。

    这条与冷却的那条是同一个陷阱的两个入口：把年当成回合用。
    """
    world, _state = _hook_world(rules, monkeypatch, changed_turn=0)
    state = CountryPolicyState()

    assert peace_legacies_due(rules, state, turn=9, world=world) == ()
    due = peace_legacies_due(rules, state, turn=10, world=world)
    assert tuple(s.id for s in due) == ("long_peace",)


def test_war_pushes_the_peace_clock_to_this_turn(rules):
    """开战即重新计时；无战的回合一个字都不改。"""
    state = CountryPolicyState()

    note_peace_progress(state, turn=12, at_war=True)
    assert state.peace_since_turn == 12

    # 到第 20 回合只攒下 8 年和平，不够 20
    assert peace_legacies_due(rules, state, turn=20, world=None) == ()

    note_peace_progress(state, turn=13, at_war=False)
    assert state.peace_since_turn == 12  # 无战不动

    due = peace_legacies_due(rules, state, turn=32, world=None)
    assert tuple(s.id for s in due) == ("long_peace",)


def test_unpriced_legacy_condition_never_awards():
    """年数为 ``~`` 时一枚不颁——与冷却同一个下限口径（§7.6）。

    反面写法（读不到年数就当作 0）会让未调参的产品规则包开局第一回合就白发一堆遗产。
    """
    state = CountryPolicyState()
    pack = _Legacies((_Spec("long_peace", "peace_years", None),))

    assert peace_legacies_due(pack, state, turn=9999, world=None) == ()


def test_war_legacy_is_left_to_the_aftermath_phase():
    """战事类条件不在 UPKEEP 判（§7.1：那是 AFTERMATH ② 的事，属 B4）。"""
    state = CountryPolicyState()
    pack = _Legacies((_Spec("total_victory", "war_won_outright", 1.0),))

    assert peace_legacies_due(pack, state, turn=9999, world=None) == ()


def test_peace_legacy_is_one_shot(rules):
    """一次性、不可失：得过之后不再出现在待颁名单里。"""
    state = CountryPolicyState()
    spec = rules.legacy("long_peace")

    mark = award_legacy(state, spec.id, turn=20, note=peace_legacy_note(spec))
    assert mark is not None
    assert has_legacy(state, "long_peace")

    assert peace_legacies_due(rules, state, turn=40, world=None) == ()
    assert award_legacy(state, spec.id, turn=40, note="再来一枚") is None
    assert len(state.legacies) == 1


def test_legacy_source_event_is_plain_language(rules):
    """``source_event`` 必须是人话（§7.1）：不能抄 ID，也不能等术语词典。"""
    spec = rules.legacy("long_peace")
    text = peace_legacy_note(spec)

    assert "20" in text and "年" in text
    assert "long_peace" not in text
    assert "_" not in text

    # 年数缺失时仍然是一句话，不是空串也不是 ``None``
    fallback = peace_legacy_note(_Spec("long_peace", "peace_years", None))
    assert fallback and "None" not in fallback
