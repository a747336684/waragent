"""四席大臣与君主朝议段的提示词渲染器（提示词文档附录 A–E）。

已落实的五条硬约束（§0.1）：

1. **无 system 角色**——``render_seat_prompt`` 第一个返回值恒为空串，全部内容拍平成一条用户消息。
2. **无函数调用**——只靠约定好的文本块（``<MEMO>`` / ``<DECISION>``）回传结构。
3. **无温度控制的描述**——采样参数由调用方决定，提示词里不提。
4. **格式契约唯一真源**——``<MEMO>`` 逐字模板与修复轮共同读取
   ``memo_prompt_contract``；测试再将模板字段序与解析器的
   ``MEMO_FIELDS_BY_SEAT`` 逐席核对，防止两端漂移。
5. **不伪造数据**——视图里没有的东西写「未知」，绝不填 0 充数。

七段骨架（§0.4，顺序由 ``SEAT_SECTION_ORDER`` 固定）::

    ROLE → OUTPUT_PROTOCOL → MEMORY → DASHBOARD → CONSTRAINTS → QUESTION → REMINDER

君主不走本模块的 ``render_seat_prompt``（传入 MONARCH 会直接抛 ``ValueError``），
而是由 ``prompt_builder`` 调 ``render_court_memos_block`` 拿到一个 ``[COURT_MEMOS]`` 段后拼接。

已知取舍（是数据源缺失，不是遗漏，切勿「补全」成假数据）：

* 军务视图 **没有** ``war_exhaustion``（那是内政的情报），所以军务仪表盘只渲染备战度与士气。
* 财政视图没有税收明细 / 贸易 / 军费维持 / 前线转运细项；账面只保存它们已结算的净额。
  故附录 B 的 ``[FRONT_COST_SUMMARY]`` 明写细项未提供，只呈现已有战争场数，绝不填 0。
* 内政视图没有「民食需求量」（施工文档未给公式），故只报存粮与人口，不给缺粮判断。
* 财政 / 内政的 ``legal_actions`` 为 ``None``（D-25），且它们的视图 **没有** ``advisory_limits``
  字段——因为这两席正是第一波的划线者，不是受线者。对它们调 ``_advisory_block`` 会 ``AttributeError``。
"""
from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from app.agents.court_state_compiler import (
    CourtViewPackage,
    FinanceVisibleFacts,
    ForeignVisibleFacts,
    InteriorVisibleFacts,
    WarVisibleFacts,
)
from app.agents.memo_prompt_contract import (
    memo_output_protocol,
    memo_reminder,
)
from app.agents.prompt_guardrails import MAIN_PROMPT_GUARDRAILS, ensure_prompt_text_clean
from app.agents.seat_persona_text import belief_label, belief_text, temperament_text
from app.agents.state_compiler import LegalActionSet
from app.domain.court import (
    COURT_SEAT_ORDER,
    CourtSeat,
    SeatMemoryEntry,
    SeatOutcome,
    SeatPersona,
    TrustReadback,
)
from app.domain.court_memos import (
    AdvisoryLimits,
    CourtMemo,
    FinanceMemo,
    ForeignMemo,
    InteriorMemo,
    LimitSource,
    WarMemo,
)

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------

SEAT_TITLE: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: "军务大臣",
    CourtSeat.FINANCE_MINISTER: "财政大臣",
    CourtSeat.FOREIGN_MINISTER: "外务大臣",
    CourtSeat.INTERIOR_MINISTER: "内政大臣",
    CourtSeat.MONARCH: "君主",
}

SEAT_DUTY: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: "本朝掌兵之人。",
    CourtSeat.FINANCE_MINISTER: "本朝管钱管粮之人。",
    CourtSeat.FOREIGN_MINISTER: "本朝与列国交涉之人。",
    CourtSeat.INTERIOR_MINISTER: "本朝管人、管地、管民心之人。",
}

SEAT_SECTION_ORDER: tuple[str, ...] = (
    "ROLE",
    "OUTPUT_PROTOCOL",
    "MEMORY",
    "DASHBOARD",
    "CONSTRAINTS",
    "QUESTION",
    "REMINDER",
)

UNKNOWN_TEXT = "未知"

_MODIFIER_KIND_LABELS: dict[str, str] = {
    "FOOD_YIELD": "粮食产出",
    "INDUSTRY_YIELD": "工业产出",
    "GOLD_YIELD": "金币产出",
    "TAX_RATE": "税率",
    "TRADE_ROUTE_VALUE": "商路价值",
    "POPULATION_GROWTH": "人口增长",
    "POPULATION_CAP": "人口上限",
    "MOBILIZATION_CEILING": "动员上限",
    "CONSTRUCTION_SPEED": "营造速度",
    "RESEARCH_RATE": "研究效率",
    "SUPPLY_RANGE": "补给范围",
    "FORTIFICATION": "防御工事",
    "STABILITY_DRIFT": "民心漂移",
    "DIPLOMATIC_ACCEPTANCE": "外交接受度",
}

NO_MEMORY_TEXT = "（本席手上没有往回合的记录。）"

FOREIGN_ACTIONS: tuple[str, ...] = (
    "SEND_PUBLIC_MESSAGE",
    "SEND_SECRET_MESSAGE",
    "PROPOSE_ALLIANCE",
    "PROPOSE_NON_AGGRESSION",
    "PROPOSE_TRADE",
    "ACCEPT_PROPOSAL",
    "REJECT_PROPOSAL",
    "CALL_TO_ARMS",
    "DECLARE_WAR",
    "PROPOSE_PEACE",
    "BREAK_TREATY",
)

WAR_GOAL_KEYWORDS: tuple[str, ...] = (
    "TAKE_REGION",
    "DEFEND_ALLY",
    "REPARATIONS",
    "REGIME_PRESSURE",
)

FACTION_ATTITUDES: tuple[str, ...] = ("SUPPORT", "UNEASY", "HOSTILE")

MUTINY_LINE = "疲劳超过 0.85 且民心低于 0.40 时，军中随时可能哗变。"

GOV_CRISIS_LINE = "疲劳超过 0.90 且民心低于 0.30 时，政府就要失控了。"


# --------------------------------------------------------------------------
# 小工具与人格渲染
# --------------------------------------------------------------------------


def _n(value: Any) -> str:
    """数值转文本；``None`` 写「未知」而不是 0。"""
    if value is None:
        return UNKNOWN_TEXT
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _join_ids(values: Optional[Iterable[Any]]) -> str:
    """把一组 ID 拼成顶格列表；空集写 NONE（而不是空行）。"""
    if not values:
        return "NONE"
    items = [str(v) for v in values if v is not None and str(v) != ""]
    return "、".join(items) if items else "NONE"


def _effect_text(effects: Sequence[Any]) -> str:
    """把规则包 add/mul 明文呈现；不计算叠加结果，也不泄露他国状态。"""
    rendered: list[str] = []
    for effect in effects:
        kind = str(getattr(effect, "kind", ""))
        label = _MODIFIER_KIND_LABELS.get(kind, kind or UNKNOWN_TEXT)
        changes: list[str] = []
        add = float(getattr(effect, "add", 0.0) or 0.0)
        mul_raw = getattr(effect, "mul", 1.0)
        mul = 1.0 if mul_raw is None else float(mul_raw)
        if abs(add) > 1e-12:
            changes.append(f"加值 {add:+.2f}")
        if abs(mul - 1.0) > 1e-12:
            changes.append(f"倍率 ×{mul:.2f}")
        rendered.append(f"{label} {'、'.join(changes) if changes else '无数值变化'}")
    return "；".join(rendered) if rendered else "NONE"


def _numbered(lines: Sequence[str]) -> str:
    """把若干条规矩编成 ``1. `` 开头的列表。"""
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, start=1))


def _persona_lines(persona: Optional[SeatPersona]) -> list[str]:
    """把人格种子渲染成第一人称信条与性情描述。

    ``court_enabled=false`` 时 persona 恒为 ``None``，走兜底分支。
    兜底文案不得伪造任何主张，只说「按本职职责判断」。
    """
    if persona is None:
        return ["（本席人格未录入：按本职职责与国家长期利益判断即可。）"]

    lines: list[str] = ["【你的信念】"]
    for belief in persona.beliefs:
        lines.append(belief_text(belief.key, belief.value))

    lines.append("【你的性情】")
    for tag in persona.temperament_tags:
        lines.append(temperament_text(tag))

    obsession = getattr(persona, "obsession_belief_key", None)
    if obsession:
        obsession_label = belief_label(obsession)
        lines.append(
            f"【你的执念】你在「{obsession_label}」一事上比旁人更认真，"
            "即使旁人觉得你计较过头，你也不改口。"
        )
    return lines


def _trust_lines(trust_band: Optional[str]) -> list[str]:
    """渲染「你与朝中诸臣」段。

    注意：同僚之间的关系行 **无数据源**，所以只渲染君主对本席的信任档。
    宁可少写一行，也不能编一行。
    """
    if not trust_band:
        return []
    lines = [f"君主目前对你的信任：{trust_band}。"]
    if trust_band in ("很低", "偏低"):
        lines.append(
            "你最近几次说的话没能应验。这一回把话说得具体些，"
            "把你凭什么这么判断一并写出来。"
        )
    return lines


def _readback_lines(readback: Optional[TrustReadback]) -> list[str]:
    """渲染「上一回合」段：你上回预言了什么、应验与否。"""
    if readback is None:
        return []
    status = getattr(readback.status, "value", readback.status)
    lines = ["【上一回合】"]
    if readback.summary:
        lines.append(f"你上回的说法：{readback.summary}")
    lines.append(f"结果：{status}。")
    return lines


def _country_name(view: CourtViewPackage) -> str:
    return getattr(view.visible_facts, "country_name", None) or view.country_id


_ROLE_FOCUS: dict[CourtSeat, tuple[str, ...]] = {
    CourtSeat.WAR_MINISTER: (
        "君主此刻正在御前等你的奏报。你说的每一句话都会原样呈到御前，不会有人替你润色，也不会有人替你补充。",
        "你只关心一件事：这个国家的刀能不能出鞘，出鞘之后能不能收得回来。",
        "国库有多少钱、市面粮价几何、盟友怎么想，那是别人分内的事。你看见的只有边境、兵力、要塞与战果，你也只应该就这些说话。",
    ),
    CourtSeat.FINANCE_MINISTER: (
        "君主此刻正在御前等你的奏报。你与内政大臣同属今日第一波、同时上奏：你看不到其本回合的营造与学政请款。",
        "你写下的是给军务、外务与君主参考的风险控制建议，不是已拨付或已冻结给内政的预算。",
        "你只关心一件事：这个国家明年还在不在。",
        "哪一格快守不住、哪个盟友心里有气、民间又在传什么话，那是别人分内的事。你只看国库、粮仓、产能与军费总额，不看逐格战况。",
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "君主此刻正在御前等你的奏报。你说的每一句话都会原样呈到御前，而你所拟的条文可能被逐字写进今日的诏令。",
        "你只关心一件事：这个国家在列国之间还剩多少可用的信用与余地。",
        "国库、逐格战况与民间传言是别人分内的事。你只看盟约、声誉、使节消息与列国动向；战线只看粗略走向。",
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "君主此刻正在御前等你的奏报。你说的每一句话都会原样呈到御前。",
        "你只关心一件事：这个国家的人还撑不撑得住。",
        "国库、逐格战况与盟友心意是别人分内的事。你只看民心、人口、民食、占领区与作坊；你不知道前线打得如何。",
    ),
}


def _role(view: CourtViewPackage) -> str:
    seat = view.seat
    lines = [
        "[ROLE]",
        f"你是 {_country_name(view)} 的{SEAT_TITLE[seat]}，{SEAT_DUTY[seat]}",
        *_ROLE_FOCUS[seat],
        f"现在是第 {view.turn} 回合。",
        "",
        MAIN_PROMPT_GUARDRAILS,
        "",
    ]
    lines.extend(_persona_lines(view.persona))
    trust = _trust_lines(view.trust_band)
    if trust:
        lines.append("")
        lines.append("【你与朝中诸臣】")
        lines.extend(trust)
    readback = _readback_lines(view.last_readback)
    if readback:
        lines.append("")
        lines.extend(readback)
    return "\n".join(lines)


def _memory(entries: Sequence[SeatMemoryEntry]) -> str:
    if not entries:
        return "[MEMORY]\n" + NO_MEMORY_TEXT
    lines = ["[MEMORY]"]
    for e in entries:
        lines.append(f"第 {e.turn} 回合｜{e.kind}｜{e.text}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 受限额度与仪表盘
# --------------------------------------------------------------------------


def _limit_value(value: Any, source: Any, unit: str = "") -> str:
    """渲染一条受限额度。

    这是「不伪造 0」的落点：来源为 UNKNOWN 或值为 None 时，
    必须如实写「未知」，绝不能写成 0——0 会被模型当成「一分钱都没有」。
    """
    src = getattr(source, "value", source)
    if value is None or src == LimitSource.UNKNOWN.value:
        return f"{UNKNOWN_TEXT}（本回合未收到划定）"
    if src == LimitSource.MEMO.value:
        tail = "（本回合划定）"
    else:
        # DEGRADED_STOCK 来自本回合 UPKEEP 完成后编译的真实席位视图；
        # 它不是上一回合的估算值，也不能暗示数值不可靠。
        tail = "（本回合 UPKEEP 结算后真实存量回退）"
    return f"{_n(value)}{unit}{tail}"


def _advisory_block(
    limits: Optional[AdvisoryLimits], *, for_monarch: bool = False
) -> list[str]:
    """渲染第一波划下来的额度上限。

    只有 War / Foreign / Monarch 三种视图带 ``advisory_limits``。
    """
    if limits is None:
        return ["【本回合额度】未知（第一波尚未划定）。"]
    who = "诸席" if for_monarch else "本席"
    lines = [f"【{who}本回合额度】"]
    lines.append(
        "财政划定：金 "
        + _limit_value(limits.finance_gold, limits.finance_source)
        + "｜兵 "
        + _limit_value(limits.finance_manpower, limits.finance_source)
        + "｜粮 "
        + _limit_value(limits.finance_food, limits.finance_source)
    )
    lines.append(
        "内政划定：可征兵 "
        + _limit_value(limits.interior_manpower, limits.interior_source)
        + "｜民心可承受损耗 "
        + _limit_value(limits.stability_cost, limits.stability_cost_source)
    )
    return lines


CIV_TECH_ENTRIES_LISTED_MAX: int = 3


def _era_line(civ_tech: Any) -> list[str]:
    """时代行：四席仪表盘共用。

    可见性已在事实层切完（``court_state_compiler._civ_tech_facts``），这里只管排版：
    拿到 ``None`` 或空时代名，就是本局未开文明层、或本席看不见时代——两种情形都返回
    空列表，仪表盘与旧局逐字节一致。

    时代**名**而不是时代 ID：名字已由事实层过了 ``era.<id>.name`` 词表，
    渲染层不拼任何具体时代名（本步 DoD：代码里 grep 不到具体时代名）。
    """
    if civ_tech is None or not getattr(civ_tech, "era_name", ""):
        return []
    line = f"【时代】{civ_tech.era_name}"
    if getattr(civ_tech, "era_is_max", False):
        # 上限提示必须写出来：否则内政会年年上奉「请图新代」而永远得不到回应。
        line += "（已至本局所载最末一代，无可再进）"
    return [line]


def _policy_lines(civ_tech: Any) -> list[str]:
    """五席共见本朝之志；轴选择已经在事实层按席位裁剪。"""
    if civ_tech is None:
        return []
    lines: list[str] = []
    goal_id = getattr(civ_tech, "reign_goal_id", "") or ""
    if goal_id:
        title = getattr(civ_tech, "reign_goal_title", "") or goal_id
        lines.append(f"【本朝之志】{title}（{goal_id}）")
    options = tuple(getattr(civ_tech, "policy_options", ()) or ())
    if options:
        lines.append("【当前国策】" + "｜".join(options))
    return lines


def _tech_progress_lines(civ_tech: Any) -> list[str]:
    """学政进度：最多 ``CIV_TECH_ENTRIES_LISTED_MAX`` 条。

    截断上限与可营造格键同源（D-167）：条目数随已成科技线性增长，而大臣提示词是
    6000 token 硬预算。条目已由事实层按「已成、在做、投过点」筛过，这里只排前三条，
    并把**真实总数**写在后面——被截断这件事要让模型看见，否则截断本身就变成了
    「只有这三项」的假事实。

    ``cost_points is None`` 时只报已投点数，**不给百分比**：规则包还没填价（D-170），
    渲染层编一个分母就是造假。
    """
    if civ_tech is None:
        return []
    entries = tuple(getattr(civ_tech, "entries", ()) or ())
    focus_name = getattr(civ_tech, "focus_tech_name", "") or ""
    if not entries and not focus_name:
        return []
    lines = ["【学政】"]
    if focus_name:
        lines.append(f"在研：{focus_name}（{civ_tech.focus_tech_id}）")
    else:
        lines.append("在研：NONE（本回合无在研之项）")
    shown = entries[:CIV_TECH_ENTRIES_LISTED_MAX]
    for entry in shown:
        if entry.completed:
            state = "已成"
        elif entry.is_focus:
            state = "在研"
        else:
            state = "已投"
        if entry.cost_points is None:
            progress = f"已投 {_n(entry.progress_points)}（本包未载所需点数）"
        else:
            progress = f"{_n(entry.progress_points)} / {_n(entry.cost_points)}"
        lines.append(f"· {entry.tech_name}（{entry.tech_id}）｜{state}｜{progress}")
    if len(entries) > len(shown):
        lines.append(
            f"（共 {len(entries)} 项，此处只列前 {len(shown)} 项。）"
        )
    return lines


def _monarch_civ_line(civ_tech: Any) -> list[str]:
    """君主的**一行**文明层摘要。

    只给一行，是因为君主那一段的预算最紧（``COURT_MEMOS`` 硬墙 2200 token，
    基线已占 874），而君主需要的只是「到哪一代了、在攻哪一门、成了几门」；
    逐项进度是内政的活，抬到御前只会把五席的信息差磨平。
    """
    if civ_tech is None:
        return []
    policy = _policy_lines(civ_tech)
    if not getattr(civ_tech, "era_name", ""):
        return policy
    focus = getattr(civ_tech, "focus_tech_name", "") or "NONE"
    tail = "（已至本局所载最末一代）" if getattr(civ_tech, "era_is_max", False) else ""
    return [
        *policy,
        f"【时代与学政】{civ_tech.era_name}{tail}"
        f"｜在研 {focus}｜已成 {_n(civ_tech.completed_count)} 门"
    ]


def _monarch_ledger_lines(summaries: Sequence[Any]) -> list[str]:
    if not summaries:
        return []
    lines = ["【列国旧账摘要】"]
    for item in summaries:
        lines.append(f"· {item.country_id}｜未履承诺 {_n(item.open_promises)}｜旧怨 {_n(item.grudges)}｜旧恩 {_n(item.gratitudes)}")
    return lines


def _score_lines(items: Sequence[Any], *, compact: bool = False) -> list[str]:
    """渲染已经按席位裁剪完的 X-A-2 排名，不反查缺失字段。"""
    if not items:
        return []
    lines = ["【国势排行】"]
    for item in items:
        parts = [
            f"第 {_n(getattr(item, 'rank', None))} 名",
            str(getattr(item, "country_id", "")),
            f"总势 {_n(getattr(item, 'total', None))}",
        ]
        if not compact:
            for attr, label in (
                ("territory", "疆域"),
                ("development", "发展"),
                ("economy", "财力"),
            ):
                if hasattr(item, attr):
                    parts.append(f"{label} {_n(getattr(item, attr))}")
        lines.append("· " + "｜".join(parts))
    return lines


def _food_projection_line(stock: float, need: float | None) -> str:
    """只比较 A 给出的最终需求标量；不在 B 重写口粮公式。"""
    if need is None:
        return "本包未给民食预计值；FINANCE_FOOD 不得据此伪造为 0。"
    gap = max(0.0, float(need) - float(stock))
    if gap > 0:
        return f"本回合预计民食 {_n(need)}｜账面缺口 {_n(gap)}"
    return f"本回合预计民食 {_n(need)}｜账面可覆盖"


def _war_dashboard(f: WarVisibleFacts) -> list[str]:
    """军务仪表盘。注意：此视图 **不含** war_exhaustion，不得渲染战争疲劳。"""
    lines = [
        f"国家：{f.country_name}｜第 {f.turn} / {f.max_turns} 回合",
        *_era_line(f.civ_tech),
        *_policy_lines(f.civ_tech),
        *_score_lines(f.score_facts),
        "【军力】",
        f"素质 {_n(f.military.quality)}｜后勤容量 {_n(f.military.logistics_capacity)}"
        f"｜备战度 {_n(f.military.readiness)}｜士气 {_n(f.military.morale)}",
        f"可筑垒地区：{_join_ids(f.military.fortifiable_regions)}",
        f"边境地区：{_join_ids(f.military.border_regions)}",
        "【兵力】",
        f"可用 {_n(f.manpower.available)}｜已动员 {_n(f.manpower.mobilized)}",
    ]
    if f.has_old_grudge is not None:
        lines.append(f"【旧怨】{'有' if f.has_old_grudge else '无'}")
    if f.wars:
        lines.append("【战事】")
        for w in f.wars:
            lines.append(
                f"· {w.war_id}｜对手 {_join_ids(w.opponent_ids)}｜目标 {w.goal_digest}"
            )
            lines.append(
                f"  战况 {w.war_score_band}｜前线走势 {w.front_trend}"
                f"｜谈判压力 {w.negotiation_pressure_band}｜我军伤亡 {_n(w.own_casualties)}"
            )
            for fr in w.fronts:
                lines.append(
                    f"  - 前线 {fr.front_id}｜投入 {_n(fr.deployed)}｜补给 {_n(fr.supply)}"
                    f"｜工事 {_n(fr.entrenchment)}｜上次交战 {fr.last_battle_result}"
                )
    else:
        lines.append("【战事】当前无战事。")
    if f.commitment_ranges:
        lines.append("【投入程度许可区间】")
        for k, v in f.commitment_ranges.items():
            lines.append(f"· {k}：{v}")
    lines.extend(_tech_progress_lines(f.civ_tech))
    lines.extend(_advisory_block(f.advisory_limits))
    return lines


def _finance_cashflow_lines(f: FinanceVisibleFacts) -> list[str]:
    """把已结算净额变成可审计的静态续航基线，绝不伪造未来费用。"""
    treasury = max(0, int(f.ledger.treasury))
    net = int(f.ledger.income_per_turn)
    net_text = f"+{_n(net)}" if net > 0 else _n(net)
    lines = [
        "【收支基线】税收+贸易−军费−前线补给；"
        f"净 {net_text} 金/回合。",
    ]
    if treasury <= 0:
        lines.append("静态续航 0 回合；DEFICIT_FORECAST.turns=0。")
    elif net < 0:
        runway_turns = (treasury + (-net) - 1) // (-net)
        lines.append(
            f"静态续航 {runway_turns} 回合；DEFICIT_FORECAST.turns={runway_turns}。"
        )
    else:
        lines.append("净收支非负；DEFICIT_FORECAST.turns=NONE。")
    lines.append("未计并行请款、后续行动、占领驻军或收入波动；非完整预测。")
    return lines


def _finance_dashboard(f: FinanceVisibleFacts) -> list[str]:
    """财政仪表盘。本席是划线者，视图无 advisory_limits，故不调 _advisory_block。

    附录 B 的 [FRONT_COST_SUMMARY] 因缺 WarCostFacts 而不渲染——缺就是缺，不填 0。
    """
    remaining_observable_turns = max(0, int(f.max_turns) - int(f.turn))
    lines = [
        f"国家：{f.country_name}｜第 {f.turn} / {f.max_turns} 回合",
        *_era_line(f.civ_tech),
        *_policy_lines(f.civ_tech),
        *_score_lines(f.score_facts),
        "【国库】",
        f"存金 {_n(f.ledger.treasury)}｜净收支 {_n(f.ledger.income_per_turn)}"
        f"｜存粮 {_n(f.ledger.food_stock)}｜工业 {_n(f.ledger.industry)}",
        *_finance_cashflow_lines(f),
        "【民食预计】",
        _food_projection_line(f.ledger.food_stock, f.projected_food_need),
        "划定 FINANCE_FOOD 时必须考虑上述民食预计；不得把未知或缺粮恒写成 0。",
        "【兵力】",
        f"可用 {_n(f.manpower.available)}｜已动员 {_n(f.manpower.mobilized)}",
        "【国情】",
        f"民心 {f.stability_band}｜战争疲劳 {f.war_exhaustion_band}"
        f"｜政府状态 {f.government_status_text}",
        f"在战 {_n(f.active_war_count)} 场｜待议邦交提案 {_n(f.pending_proposal_count)} 件",
        f"其他标记：{_join_ids(f.flags)}",
    ]
    if f.civ_tech is not None or f.trade_routes:
        lines.extend(_trade_route_lines(f.trade_routes, include_value=True))
    lines.extend([
        "【预测观察窗】",
        f"本局剩余可观察回合：{remaining_observable_turns}（超过此范围的见底预测不可判定，写 NONE）",
    ])
    return lines


def _trade_route_lines(routes, *, include_value: bool) -> list[str]:
    lines = ["【商路】"]
    if not routes:
        return lines + ["NONE"]
    for route in routes:
        value = f"｜基准价值 {_n(route.base_value)}" if include_value else ""
        lines.append(
            f"· {route.route_id}｜伙伴 {route.partner_id}｜状态 {route.status}{value}"
            f"｜路径 {route.path_length} 格｜封锁者 {_join_ids(route.blocked_by)}"
        )
    return lines


def _foreign_dashboard(f: ForeignVisibleFacts) -> list[str]:
    lines = [
        f"国家：{f.country_name}｜第 {f.turn} / {f.max_turns} 回合",
        *_era_line(f.civ_tech),
        *_policy_lines(f.civ_tech),
        *_score_lines(f.score_facts, compact=True),
        f"我国声誉：{f.own_reputation_band}",
        "【邦交】",
    ]
    if f.relations:
        for r in f.relations:
            lines.append(
                f"· {r.country_name}（{r.country_id}）｜关系 {r.relation}"
                f"｜约订 {r.treaty_digest}｜其声誉 {r.reputation_band}"
            )
    else:
        lines.append("（无已知邦交对象。）")
    if f.civ_tech is not None or f.trade_routes:
        lines.extend(_trade_route_lines(f.trade_routes, include_value=False))
    if f.ledger_entries or f.ledger_remaining_count:
        lines.append("【历史账】")
        for entry in f.ledger_entries:
            due = f"｜限第 {entry.due_turn} 回合" if entry.due_turn is not None else ""
            settled = f"｜结于第 {entry.settled_turn} 回合" if entry.settled_turn is not None else ""
            lines.append(
                f"· {entry.kind}｜{entry.from_country_id}→{entry.to_country_id}"
                f"｜权重 {_n(entry.weight)}｜缘由 {entry.cause or 'NONE'}"
                f"｜起第 {entry.opened_turn} 回合{due}{settled}｜{entry.summary or 'NONE'}"
            )
        if f.ledger_remaining_count:
            lines.append(f"（另有 {f.ledger_remaining_count} 条活跃账目未列。）")
    lines.append("【待议提案】")
    if f.pending_proposals:
        for p in f.pending_proposals:
            secret = "密" if p.is_secret else "明"
            lines.append(
                f"· {p.proposal_id}｜{p.proposal_type}｜来自 {p.sender}｜{secret}"
                f"｜第 {_n(p.expires_turn)} 回合前答复｜{p.content}"
            )
    else:
        lines.append("NONE")
    if f.war_digests:
        lines.append("【战事概要】")
        for w in f.war_digests:
            lines.append(
                f"· {w.war_id}｜对手 {_join_ids(w.opponent_ids)}｜目标 {w.goal_digest}"
                f"｜战况 {w.war_score_band}｜谈判压力 {w.negotiation_pressure_band}"
            )
    lines.append(f"可直接交涉的对象：{_join_ids(f.diplomatic_targets)}")
    lines.extend(_advisory_block(f.advisory_limits))
    return lines


INTERIOR_BUILDABLE_CELLS_LISTED_MAX: int = 12


def _interior_civ_lines(f: InteriorVisibleFacts) -> list[str]:
    """内政仪表盘的文明层事实（机制 11：营造与学政）。

    文明层未开时返回空列表，兼容局的仪表盘逐字节不变。

    【自行决断 D-167】可营造格键最多列 ``12`` 个，并把真实总数写在同一行。
    理由：这一行的长度随国土面积线性增长，而大臣提示词整体预算是 6000 token、
    内政现已占 2404；列全集会在大国局把仪表盘顶穿。总数必须写出来，否则截断
    本身就变成了「只有这 12 格可建」的假事实——被截断这件事要让模型看见。

    Args:
        f: 内政可见事实。

    Returns:
        仪表盘行；``civ_enabled`` 为假时为空列表。
    """
    if not f.civ_enabled:
        return []
    total = len(f.buildable_cell_keys)
    shown = f.buildable_cell_keys[:INTERIOR_BUILDABLE_CELLS_LISTED_MAX]
    if total == 0:
        cells_line = "可营造格键：NONE（本国控制格已无空营造位，PROPOSED_WORKS 写 NONE）"
    elif total > len(shown):
        cells_line = (
            f"可营造格键（共 {total} 格，此处只列前 {len(shown)} 格）：{_join_ids(shown)}"
        )
    else:
        cells_line = f"可营造格键：{_join_ids(shown)}"
    if f.buildable_facilities:
        facility_lines = ["【可营造设施卡】（PROPOSED_WORKS 照抄设施 ID）"] + [
            f"· {item.facility_id}｜{item.facility_name}｜金 {_n(item.gold_cost)}"
            f"｜产能 {_n(item.industry_cost)}｜工期 {_n(item.build_years)} 年"
            f"｜用途 {item.facility_description or UNKNOWN_TEXT}"
            f"｜数值 {_effect_text(item.effects)}"
            for item in f.buildable_facilities
        ]
    else:
        facility_lines = ["可营造设施：NONE（当前没有已解锁且已定价的设施）"]
    if f.works_queue:
        queue_lines = ["【在建工程】"] + [
            f"· {item.facility_name}（{item.facility_id}）@{item.cell_key}｜{item.status}"
            f"｜产能 {_n(item.industry_invested)} / {_n(item.industry_required)}"
            f"｜始于第 {item.started_turn} 回合"
            for item in f.works_queue[:f.max_proposed_works_per_turn]
        ]
    else:
        queue_lines = ["【在建工程】NONE"]
    if f.researchable_techs:
        tech_lines = ["【可研科技卡】（RESEARCH_FOCUS 的 tech 照抄科技 ID）"]
        if f.research_gold_per_point is not None:
            tech_lines.append(
                f"科研配款：每新增 1 研究点需配 {_n(f.research_gold_per_point)} 金；"
                "实际新增点数仍受工业投入、share 与研究效率约束。"
            )
        tech_lines.extend(
            f"· {item.tech_id}｜{item.tech_name}｜成本 {_n(item.cost_points)} 研究点"
            f"｜效果 {_effect_text(item.effects)}"
            f"｜前置 {_join_ids(item.prerequisite_labels)}"
            f"｜解锁 {_join_ids(item.unlock_labels)}"
            for item in f.researchable_techs
        )
    elif f.researchable_tech_ids:
        tech_lines = [
            f"可研科技 ID：{_join_ids(f.researchable_tech_ids)}"
            "（规则详情未进入本席事实包，只能按 ID 选择）"
        ]
    else:
        tech_lines = [
            "可研科技 ID：本步骤没有可研清单这个事实源；"
            "RESEARCH_FOCUS 的 tech 必须写 NONE，share 写 0.00。"
        ]
    return [
        "【营造与学政】",
        cells_line,
        *facility_lines,
        f"本回合最多提请 {f.max_proposed_works_per_turn} 项营造"
        "（priority 1 最先动工）；超出的项会被整项丢弃，不顺延到下回合。",
        *tech_lines,
        "营造与学政有一回合时滞：本回合所请，最快下回合才动工见效。",
        *queue_lines,
        *_tech_progress_lines(f.civ_tech),
    ]


def _interior_dashboard(f: InteriorVisibleFacts) -> list[str]:
    """内政仪表盘。本席是划线者，视图无 advisory_limits。

    「民食需求量」施工文档未给公式，故只报存粮与人口，不给缺粮判断。
    """
    h = f.home
    remaining_observable_turns = max(0, int(f.max_turns) - int(f.turn))
    faction_mood_line = (
        "派系情绪事实：已提供；只能复述仪表盘列出的事实。"
        if f.faction_mood_facts_available
        else "派系情绪事实：本步骤未提供；派系名单只是占位，不能推出立场，FACTION_MOOD 必须写 NONE。"
    )
    return [
        f"国家：{f.country_name}｜第 {f.turn} / {f.max_turns} 回合",
        *_era_line(f.civ_tech),
        *_policy_lines(f.civ_tech),
        *_score_lines(f.score_facts),
        *([f"【未履承诺】{'有' if f.has_unfulfilled_promise else '无'}"]
          if f.has_unfulfilled_promise is not None else []),
        "【民情】",
        f"民心 {_n(h.stability)}（{h.stability_band}）"
        f"｜战争疲劳 {_n(h.war_exhaustion)}（{h.war_exhaustion_band}）",
        f"政府状态 {h.government_status_text}｜人口 {_n(h.population_total)}",
        f"沦陷地区：{_join_ids(h.occupied_regions)}",
        f"抵抗地区：{_join_ids(h.resisting_regions)}",
        f"其他标记：{_join_ids(h.flags)}",
        "【兵力】",
        f"可用 {_n(f.manpower.available)}｜已动员 {_n(f.manpower.mobilized)}",
        "【粮储】",
        f"存粮 {_n(f.food_stock)}｜{_food_projection_line(f.food_stock, f.projected_food_need)}",
        "【派系】",
        f"朝中派系：{_join_ids(f.faction_names)}",
        faction_mood_line,
        "【预测观察窗】",
        f"本局剩余可观察回合：{remaining_observable_turns}（超过此范围的跌档预测不可判定，写 NONE）",
        f"在战 {_n(f.active_war_count)} 场",
        MUTINY_LINE,
        GOV_CRISIS_LINE,
        *_interior_civ_lines(f),
    ]


def _global_map_lines(global_map: Optional[str]) -> list[str]:
    """渲染四席共用的公开世界地图。

    地图只复用 ``state_compiler.build_mini_map`` 的格位、实际控制权与国家图例，
    不携带敌军部署、国库、人口、外交密约或其他席位的私有记忆。它作为仪表盘内的
    子区块而不是第八个提示词段，以保持提示词文档规定的七段骨架与既有段序。
    """
    lines = [
        "【全局地图（公开地形与控制权）】",
        "本图仅展示六边形格位、实际控制权与占领状态；不代表敌军部署或其他隐藏真值。",
    ]
    if global_map:
        lines.append(global_map)
    else:
        lines.append("当前世界没有可渲染的六边形坐标数据。")
    return lines


def _format_action_pairs(pairs: Sequence[tuple[str, Sequence[str]]]) -> list[str]:
    """把动作表渲染成附录要求的 ``动作: 目标 ID 列表`` 形状。"""
    lines: list[str] = []
    for action, targets in pairs:
        target_text = ", ".join(str(target) for target in targets) if targets else "NONE"
        lines.append(f"- {action}: {target_text}")
    return lines or ["(无)"]


def _legal_actions_block(actions: Optional[LegalActionSet], *, seat: CourtSeat) -> str:
    """按席位渲染合法动作表，绝不把 Python ``repr`` 暴露给模型。"""
    if actions is None:
        return ""

    if seat is CourtSeat.WAR_MINISTER:
        lines = ["[LEGAL_ACTIONS]", "可提请的军事动作（可提 1~3 个）："]
        lines.extend(_format_action_pairs(getattr(actions, "main_military", None) or ()))
        owners = getattr(actions, "attack_target_owners", None) or ()
        if owners:
            lines.extend(["", "上列进攻目标格的归属（选格前先看清这一格是谁的）："])
            lines.extend(f"- {owner}" for owner in owners)
        notes = getattr(actions, "region_notes", None) or ()
        if notes:
            lines.extend(["", "目标参考："])
            lines.extend(f"- {note}" for note in notes)
        blockade_notes = getattr(actions, "blockade_target_notes", None) or ()
        if blockade_notes:
            lines.extend(["", "封锁路线参考（TARGET 必须填写上列 route_id 原文）："])
            lines.extend(f"- {note}" for note in blockade_notes)
            truncated = int(getattr(actions, "blockade_targets_truncated", 0) or 0)
            if truncated:
                lines.append(f"- 另有 {truncated} 条合法路线因规则包上限未列出。")
        return "\n".join(lines)

    if seat is CourtSeat.FOREIGN_MINISTER:
        lines = ["[DIPLOMATIC_OPTIONS]", "可提请的外交动作（最多两条）："]
        lines.extend(_format_action_pairs(getattr(actions, "diplomatic", None) or ()))
        inbound = getattr(actions, "inbound_proposals", None) or ()
        if inbound:
            lines.extend(["", "待响应的外交提议："])
            lines.extend(f"- {proposal}" for proposal in inbound)
        return "\n".join(lines)

    raise ValueError(f"{seat.value} 不应收到合法动作表")


def _dashboard(view: CourtViewPackage) -> str:
    f = view.visible_facts
    if isinstance(f, WarVisibleFacts):
        body = _war_dashboard(f)
        heading = "[BORDER_DASHBOARD]"
    elif isinstance(f, FinanceVisibleFacts):
        body = _finance_dashboard(f)
        heading = "[TREASURY_DASHBOARD]"
    elif isinstance(f, ForeignVisibleFacts):
        body = _foreign_dashboard(f)
        heading = "[FOREIGN_DASHBOARD]"
    elif isinstance(f, InteriorVisibleFacts):
        body = _interior_dashboard(f)
        heading = "[HOME_DASHBOARD]"
    else:
        raise TypeError(f"未知的可见事实类型：{type(f).__name__}")
    # 用户要求四位大臣共享全局地图；保留在各自仪表盘内部，
    # 不新增独立提示词段，从而不破坏七段固定骨架。
    body.extend(_global_map_lines(view.global_map))
    rendered = heading + "\n" + "\n".join(body)
    if isinstance(f, FinanceVisibleFacts):
        rendered += (
            "\n\n[FRONT_COST_SUMMARY]\n"
            f"现正交战：{_n(f.active_war_count)} 场。逐格战况与未提供的成本细项不在你案头。"
        )
    elif isinstance(f, InteriorVisibleFacts):
        faction_lines = [f"- {name}" for name in f.faction_names]
        if not f.faction_mood_facts_available:
            faction_lines.append("- 派系情绪事实未提供：FACTION_MOOD 必须写 NONE。")
        rendered += "\n\n[FACTIONS]\n" + "\n".join(faction_lines)
    return rendered


# --------------------------------------------------------------------------
# 输出协议、硬规矩与 render_seat_prompt
# --------------------------------------------------------------------------


def _output_protocol(seat: CourtSeat, *, civ_enabled: bool) -> str:
    """输出协议必须逐字采用附录 A–D 的机器契约。"""
    return memo_output_protocol(seat, civ_enabled=civ_enabled)


_SCOPE_RULES: dict[CourtSeat, tuple[str, ...]] = {
    CourtSeat.WAR_MINISTER: (
        "你只能提请军事动作。缔约、宣战、遣使、赈济与营造都不在你的职分之内。",
        "你请求的钱粮与人力可以高于臣下划线，但君主可能削减；请写你真正认为够用的数，不要漫天要价。",
        "进攻尚未交战之国控制的格，需由君主同回合下诏宣战；你可以在 TO_MONARCH 中请战，但不要把宣战写进 PROPOSED_ACTION。",
    ),
    CourtSeat.FINANCE_MINISTER: (
        "你只能厘定钱粮与人力上限，以及建议削减哪一席。点兵、选目标、缔约、宣战与安抚民心都不在你的职分之内。",
        "BUDGET_CEILING 会直接进入军务、外务与君主的案头；内政与你并行上奏，不会看到本回合的上限。它是风险控制建议，不是内政已经获准的拨款。开得过低，边境失守会算在你头上；开得过高，国库见底也算在你头上。",
        "君主有权破你的上限。你拦不住，但可以把后果写进 RISK_IF_IGNORED。",
        "若你认为应该停战、议和或通商，写进 TO_MONARCH 去说服君主，而不是自己下诏。",
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "你只能提请外交动作、排列威胁、开列声誉代价。点兵、选目标、定 commitment 与赈济地方都不在你的职分之内。",
        "你所拟的条文可能被君主逐字下诏。写不合规的条文会被弃用，所以宁可少提一条，不要提一条格式不对的。",
        "若军务大臣请战的对象仍在本国盟约之内，你有责任把这一点写进 REPUTATION_COST。",
        "若你认为应当停战、割让或退让，写进 TO_MONARCH 去说服君主，而不是自己下诏。",
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "你不提请任何动作。本朝目前没有可供你调度的营造、赈济与学政；你的职分是划出人力与民心红线，并提醒君主十回合之后的事。",
        "MOBILIZATION_LIMIT 会直接进入军务大臣与君主的案头。划得过低，边境失守会算在你头上；划得过高，民变四起也算在你头上。",
        "本步骤没有派系情绪的事实来源。FACTION_MOOD 必须整行写 NONE；派系名称不是态度证据。",
        "君主有权破你的上限。你拦不住，但可以把后果写进 RISK_IF_IGNORED。",
        "若你认为应当停战以养民，写进 TO_MONARCH 去说服君主，而不是自己下诏。",
    ),
}

_SEAT_HINTS: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: (
        "你要判断的是：这一回合该不该动兵、往哪里动、投多少。"
        "打得动就说打得动，打不动就直说打不动——君主宁可听到坏消息，也不愿被瞒。"
    ),
    CourtSeat.FINANCE_MINISTER: (
        "你要判断的是：这一回合国库还撑得住多少。"
        "线划高了，君主一旦采纳过多请款就可能掏空国库；划低了会误战机——两头都是你的责任。"
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "你要判断的是：谁最可能在下一回合动我们，以及现在派谁去说话还来得及。"
        "待议提案有期限，过期就是默拒。"
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "你要判断的是：这一回合还能从民间抽多少人，抽完之后民心还剩多少。"
        "兵可以再征，人心散了就收不回来。"
    ),
}

_SEAT_QUESTION: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: "现在上奏：就当下军情，你要向君主请什么？",
    CourtSeat.FINANCE_MINISTER: "现在上奏：就当下账面，你建议君主今日最多承受多少支出？",
    CourtSeat.FOREIGN_MINISTER: "现在上奏：就当下列国形势，你要向君主拟什么？",
    CourtSeat.INTERIOR_MINISTER: (
        "现在上奏：就当下民情，今日朝廷最多能征多少人？此外，有什么是君主今日看不见、"
        "十回合后却躲不开的？"
    ),
}


_INTERIOR_CIV_SCOPE_RULE = (
    "本朝已有营造与学政可供你调度：你可以在 PROPOSED_WORKS 里提请营造、"
    "在 RESEARCH_FOCUS 里指一门科技。你与财政同属第一波并行上奏，"
    "看不到本回合 BUDGET_CEILING；所请钱粮须待君主裁断，并非已获拨款。"
    "点兵、缔约、宣战仍不在你的职分之内。"
)


def _scope_rules(seat: CourtSeat, *, civ_enabled: bool) -> tuple[str, ...]:
    """本席的职分红线；文明层开启时内政的第一条要换掉。

    第一条原文写的是「本朝目前没有可供你调度的营造、赈济与学政」——机制 11 上线后
    这句话就成了假话，会让内政大臣以为 PROPOSED_WORKS 不该填。这里**按下标替换**
    而不重抄其余各条：其余条仍是同一批常量，兼容局因此逐字不变。

    Args:
        seat: 席位。
        civ_enabled: 文明层开关（来自 ``CourtViewPackage.civ_enabled``）。

    Returns:
        红线文字元组。
    """
    rules = _SCOPE_RULES[seat]
    if civ_enabled and seat is CourtSeat.INTERIOR_MINISTER:
        return (_INTERIOR_CIV_SCOPE_RULE,) + rules[1:]
    return rules


def _constraints(seat: CourtSeat, *, civ_enabled: bool) -> str:
    rules = _scope_rules(seat, civ_enabled=civ_enabled)
    return "[CONSTRAINTS]\n" + "\n".join(f"- {rule}" for rule in rules)


def _question(seat: CourtSeat) -> str:
    return "[QUESTION]\n" + _SEAT_HINTS[seat] + "\n" + _SEAT_QUESTION[seat]


def _reminder(seat: CourtSeat, *, civ_enabled: bool) -> str:
    return memo_reminder(seat, civ_enabled=civ_enabled)


def render_seat_prompt(view: CourtViewPackage) -> tuple[str, str]:
    """渲染一位大臣的完整提示词。

    返回 ``(system, user)``；``system`` 恒为空串（§0.1：无 system 角色）。

    君主不走这里：唯一调用点 ``_run_minister_seat`` 在进入本函数前
    就已拦截非大臣席位，所以这里对 MONARCH 抛错是安全的。
    """
    seat = view.seat
    if seat not in _SCOPE_RULES:
        raise ValueError(f"{seat.value} 不是大臣席位，君主请走 render_court_memos_block")

    # 开关只认视图包里的那一位（冻结契约 §4.3）；渲染层不自己去读 world.ruleset_id。
    # 用 getattr 兜底是因为 B0 之前的调用方（含测试替身）构造的视图包没有这一位，
    # 「没有这一位」的唯一合法解释就是文明层未开，而不是抛 AttributeError。
    civ_on = bool(getattr(view, "civ_enabled", False))
    sections = {
        "ROLE": _role(view),
        "OUTPUT_PROTOCOL": _output_protocol(seat, civ_enabled=civ_on),
        "MEMORY": _memory(view.private_memories),
        "DASHBOARD": _dashboard(view),
        "CONSTRAINTS": _constraints(seat, civ_enabled=civ_on),
        "QUESTION": _question(seat),
        "REMINDER": _reminder(seat, civ_enabled=civ_on),
    }
    legal = _legal_actions_block(view.legal_actions, seat=seat)
    if legal:
        sections["DASHBOARD"] = sections["DASHBOARD"] + "\n\n" + legal

    user = "\n\n".join(sections[k] for k in SEAT_SECTION_ORDER)
    ensure_prompt_text_clean(user, label=f"{seat.value} main prompt")
    return "", user


# --------------------------------------------------------------------------
# 附录 E 君主朝议段
# --------------------------------------------------------------------------

_SEQ_WORDS: tuple[str, ...] = ("一", "二", "三", "四", "五")

_ATTITUDE_TEXT: dict[str, str] = {
    "SUPPORT": "拥戴",
    "UNEASY": "不安",
    "HOSTILE": "离心",
}

_VERDICT_TEXT: dict[str, str] = {
    "SOLVENT": "尚可支撑",
    "STABLE": "安稳",
    "STRAINED": "已见吃紧",
    "CRISIS": "已成危局",
}

MEMO_LINE_LABELS: tuple[str, ...] = (
    "主张",
    "判断",
    "所请或所限",
    "若不采纳",
    "呈君之言",
    "往绩",
)

ABSENT_LINE = (
    "他的位置空着。你可以按其余各席的话裁断，"
    "但不要替他编造主张——他没说的话，就是没说。"
)


def _seq_word(i: int) -> str:
    return _SEQ_WORDS[i] if i < len(_SEQ_WORDS) else str(i + 1)


def _verdict_text(value: Any) -> str:
    """判词保留英文原词并附中文括注，便于君主与解析器双向对齐。"""
    if value is None:
        return UNKNOWN_TEXT
    raw = getattr(value, "value", value)
    zh = _VERDICT_TEXT.get(str(raw))
    return f"{raw}（{zh}）" if zh else str(raw)


def _seat_rank(seat: Any) -> int:
    raw = getattr(seat, "value", seat)
    try:
        return COURT_SEAT_ORDER.index(raw)
    except ValueError:
        return len(COURT_SEAT_ORDER)


def _war_request_lines(memo: WarMemo) -> list[str]:
    parts = []
    for p in memo.proposals:
        action = getattr(p.action, "value", p.action)
        target = p.target if p.target else "NONE"
        commit = _n(p.commitment)
        parts.append(f"{action}→{target}（投入 {commit}）")
    if not parts:
        parts.append("NONE")
    return [
        "拟行：" + "；".join(parts),
        f"所请：金 {_n(memo.budget_request_gold)}",
        f"系统核算动员：新增征召 {_n(memo.budget_request_manpower)}，"
        f"金 {_n(memo.estimated_mobilization_gold)}，"
        f"稳定损失 {_n(memo.estimated_mobilization_stability_cost)}",
    ]


def _finance_request_lines(memo: FinanceMemo) -> list[str]:
    """户部的三项划定，是其余三席本回合的硬上限。"""
    lines = [
        f"所限：金 {_n(memo.ceiling_gold)}，兵 {_n(memo.ceiling_manpower)}，"
        f"粮 {_n(memo.ceiling_food)}",
        "赤字："
        + (
            f"预计 {memo.deficit_forecast_turns} 回合后见底"
            if memo.deficit_forecast_turns is not None
            else "本局观察期内未预测见底"
        )
        + f"，判词 {_verdict_text(memo.deficit_verdict)}",
    ]
    if memo.cut_seat is not None:
        cut = getattr(memo.cut_seat, "value", memo.cut_seat)
        lines.append(f"请削：{cut} 金 {_n(memo.cut_gold)}——{memo.cut_reason}")
    if memo.revenue_note:
        lines.append(f"进项：{memo.revenue_note}")
    return lines


def _foreign_request_lines(memo: ForeignMemo) -> list[str]:
    parts = []
    for p in memo.proposals:
        action = getattr(p.action, "value", p.action)
        target = p.target_country_id if p.target_country_id else "NONE"
        parts.append(f"{action}→{target}：{p.content}")
    if not parts:
        parts.append("NONE")
    return [
        "威胁次第：" + _join_ids(memo.threat_ranking),
        "拟行：" + "；".join(parts),
        f"声誉代价：{memo.reputation_cost or 'NONE'}",
        f"所请：金 {_n(memo.budget_request_gold)}",
    ]


def _interior_civ_request_lines(memo: InteriorMemo) -> list[str]:
    """内政奏报的文明层三行，呈到君主案头（机制 14）。

    按**内容**而不是按开关判断：兼容局的内政奏报这三项恒为零值与空表，
    因此这里返回空列表，君主朝议段与 B0 逐字节一致——不必再往呈现层
    多传一个开关，少一个可能与视图包不一致的真相源。

    Args:
        memo: 已通过校验的内政奏报。

    Returns:
        朝议段行；无文明层内容时为空列表。
    """
    works = list(memo.proposed_works)
    gold_works = float(memo.budget_request_gold_works)
    gold_research = float(memo.budget_request_gold_research)
    tech = memo.research_focus_tech
    if not works and not tech and gold_works == 0.0 and gold_research == 0.0:
        return []
    lines = [f"所请钱粮：营造 金 {_n(gold_works)}，学政 金 {_n(gold_research)}"]
    if works:
        items = "；".join(
            f"{w.facility.value}@{w.cell_key or '未指格'}#{w.priority}" for w in works
        )
        lines.append(f"拟营造：{items}")
    else:
        lines.append("拟营造：NONE")
    if tech:
        lines.append(f"学政：{tech}，占学政钱粮 {_n(memo.research_focus_share)}")
    else:
        lines.append("学政：NONE")
    return lines


def _monarch_civ_grant_lines(fact: Any) -> list[str]:
    """解释君主逐席裁断如何变成文明层拨款；只渲染规则与本国国库快照。"""
    return [
        "【文明层裁断结算】",
        f"当前国库快照：金 {_n(getattr(fact, 'treasury_gold', None))}。"
        f"对军务、外务与内政请款：ADOPTED ×{_n(getattr(fact, 'adopted_factor', None))}；"
        f"PARTIAL ×{_n(getattr(fact, 'partial_factor', None))}；REJECTED ×0.00。",
        "最终可用金取执行时国库与资源包金上限的较小值；"
        "先为军务、外务按各自裁断留款，再拨内政。",
        "内政先拨营造，再以余款拨学政；余额不足时按此顺序截断。"
        "RESEARCH_FOCUS 的 share 不随 PARTIAL 折半；本回合裁定，下回合消费。",
        "财政大臣的裁断只评价预算建议，不直接产生一笔拨款。",
    ]


def _interior_request_lines(memo: InteriorMemo) -> list[str]:
    moods = [
        f"{m.faction} {_ATTITUDE_TEXT.get(str(getattr(m.attitude, 'value', m.attitude)), '未知')}"
        for m in memo.faction_mood
    ]
    return [
        f"所限：可征 {_n(memo.mobilization_limit_manpower)}，"
        f"民心损耗 {_n(memo.mobilization_stability_cost)}",
        "民情预测："
        + (
            f"预计 {memo.stability_forecast_turns} 回合后跌入下一档"
            if memo.stability_forecast_turns is not None
            else "本局观察期内未预测跌档"
        )
        + f"，判词 {_verdict_text(memo.stability_verdict)}",
        "派系：" + ("；".join(moods) if moods else "NONE"),
        f"远虑：{memo.long_term_note or 'NONE'}",
    ]


def _request_lines(memo: CourtMemo) -> list[str]:
    if isinstance(memo, WarMemo):
        return _war_request_lines(memo)
    if isinstance(memo, FinanceMemo):
        return _finance_request_lines(memo)
    if isinstance(memo, ForeignMemo):
        return _foreign_request_lines(memo)
    if isinstance(memo, InteriorMemo):
        return _interior_request_lines(memo) + _interior_civ_request_lines(memo)
    raise TypeError(f"未知的奏报类型：{type(memo).__name__}")


def render_court_memos_block(
    seat_results: Sequence[Any],
    *,
    limits: Optional[AdvisoryLimits] = None,
    trust_bands: Optional[dict[Any, str]] = None,
    readback_notes: Optional[dict[Any, str]] = None,
    civ_tech: Optional[Any] = None,
    civ_grant_rules: Optional[Any] = None,
    ledger_summaries: Sequence[Any] = (),
    score_facts: Sequence[Any] = (),
    projected_food_need: float | None = None,
) -> str:
    """渲染君主看到的 ``[COURT_MEMOS]`` 段（附录 E）。

    ``seat_results`` 用鸭子类型读取，只要求有 ``seat`` / ``memo`` /
    ``outcome`` / ``reason`` 四个属性——刻意不 import ``SeatResult``，
    以免把 ``minister_repair`` → ``memo_validator`` 整条依赖链牽进来。

    称病未奏的席位 **堆在末尾而不是跳过**：君主必须知道谁没说话。
    """
    trust_bands = trust_bands or {}
    readback_notes = readback_notes or {}

    ordered = sorted(
        seat_results,
        key=lambda r: (
            0 if getattr(r, "memo", None) is not None else 1,
            -int(getattr(getattr(r, "memo", None), "urgency", 0) or 0),
            _seat_rank(getattr(r, "seat", None)),
        ),
    )

    lines = ["[COURT_MEMOS]", "今日朝议，四席奏报如下。"]
    lines.extend(_monarch_civ_line(civ_tech))
    lines.extend(_monarch_ledger_lines(ledger_summaries))
    lines.extend(_score_lines(score_facts))
    if projected_food_need is not None:
        lines.append(f"【民食预计】本回合 {_n(projected_food_need)}")
    for i, r in enumerate(ordered):
        seat = getattr(r, "seat", None)
        raw_seat = getattr(seat, "value", seat)
        title = SEAT_TITLE.get(seat, str(raw_seat))
        memo = getattr(r, "memo", None)
        band = trust_bands.get(seat) or UNKNOWN_TEXT
        urgency = _n(getattr(memo, "urgency", None)) if memo is not None else UNKNOWN_TEXT
        lines.append("")
        lines.append(
            f"第{_seq_word(i)}奏 · {title}（信任：{band}｜急迫度：{urgency}）"
        )

        if memo is None:
            outcome = getattr(r, "outcome", None)
            raw_outcome = getattr(outcome, "value", outcome)
            reason = getattr(r, "reason", "") or ""
            lines.append(f"称病未奏（{raw_outcome}）。{reason}".rstrip())
            lines.append(ABSENT_LINE)
            continue

        stance = getattr(memo.stance, "value", memo.stance)
        lines.append(f"{MEMO_LINE_LABELS[0]}：{stance}")
        lines.append(f"{MEMO_LINE_LABELS[1]}：{memo.assessment}")
        for extra in _request_lines(memo):
            lines.append(f"{MEMO_LINE_LABELS[2]}·{extra}")
        lines.append(f"{MEMO_LINE_LABELS[3]}：{memo.risk_if_ignored}")
        lines.append(f"{MEMO_LINE_LABELS[4]}：{memo.to_monarch}")

        note = readback_notes.get(seat)
        if note:
            lines.append(f"{MEMO_LINE_LABELS[5]}：{note}")

    if limits is not None:
        lines.append("")
        lines.extend(_advisory_block(limits, for_monarch=True))

    if civ_grant_rules is not None:
        lines.append("")
        lines.extend(_monarch_civ_grant_lines(civ_grant_rules))

    lines.append("")
    lines.append(
        "以上是四席之言。你可以采纳、可以驳回，也可以自行另作打算；"
        "但无论怎么裁，都要在 RULING_REASON 里说清你凭什么这么定。"
    )
    return "\n".join(lines)


__all__ = [
    "CIV_TECH_ENTRIES_LISTED_MAX",
    "FACTION_ATTITUDES",
    "FOREIGN_ACTIONS",
    "GOV_CRISIS_LINE",
    "MEMO_LINE_LABELS",
    "MUTINY_LINE",
    "SEAT_DUTY",
    "SEAT_SECTION_ORDER",
    "SEAT_TITLE",
    "WAR_GOAL_KEYWORDS",
    "render_court_memos_block",
    "render_seat_prompt",
]
