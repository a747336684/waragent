"""五席提示词附录 A–D 的机器输出契约。

本模块是提示端与修复端共用的唯一真源。它只保存 ``<MEMO>`` 的逐字模板、
格式硬规矩与末尾提醒，不包含人格、仪表盘或战略建议。

为什么必须独立：2026-08-08 的真实运行中，渲染器要求模型写“金/兵/粮”、
用顿号排威胁、用空格拆外交行，而验证器按文档只接受 ``gold=``、``>`` 与
三段竖线。64/64 份大臣首轮奏报因此全部进入修复。这里把提示与修复收口到
同一份逐字契约，禁止再次出现两种方言。
"""
from __future__ import annotations

from app.domain.court import CourtSeat


MEMO_BLOCK_TEMPLATES: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: """<MEMO>
SEAT: WAR_MINISTER
STANCE: <一句话主张，≤40 字>
ASSESSMENT: <军情判断，≤120 字>
PROPOSED_ACTION_1: <动作名>
TARGET_1: <目标 ID 或 NONE>
PARAMETERS_1: commitment=<数值或 NONE>
PROPOSED_ACTION_2: <动作名或 NONE>
TARGET_2: <目标 ID 或 NONE>
PARAMETERS_2: commitment=<数值或 NONE>
PROPOSED_ACTION_3: <动作名或 NONE>
TARGET_3: <目标 ID 或 NONE>
PARAMETERS_3: commitment=<数值或 NONE>
BUDGET_REQUEST: gold=<数值> | manpower=AUTO
URGENCY: <1-5 的整数>
RISK_IF_IGNORED: <若君主不采纳会发生什么，≤80 字>
TO_MONARCH: <呈到御前的话，≤120 字>
</MEMO>""",
    CourtSeat.FINANCE_MINISTER: """<MEMO>
SEAT: FINANCE_MINISTER
STANCE: <一句话主张，≤40 字>
ASSESSMENT: <财政判断，≤120 字>
BUDGET_CEILING: gold=<数值> | manpower=<数值> | food=<数值>
DEFICIT_FORECAST: turns=<整数或 NONE> | verdict=<SOLVENT 或 STRAINED 或 CRISIS>
CUT_RECOMMENDATION: seat=<席位名或 NONE> | gold=<数值> | reason=<≤40 字>
REVENUE_NOTE: <哪一项收入在恶化或还有余地，≤80 字>
URGENCY: <1-5 的整数>
RISK_IF_IGNORED: <若君主破此上限会发生什么，≤80 字>
TO_MONARCH: <呈到御前的话，≤120 字>
</MEMO>""",
    CourtSeat.FOREIGN_MINISTER: """<MEMO>
SEAT: FOREIGN_MINISTER
STANCE: <一句话主张，≤40 字>
ASSESSMENT: <列国形势判断，≤120 字>
THREAT_RANKING: <国家 ID>><国家 ID>><国家 ID>
PROPOSED_DIPLOMATIC_1: <动作名> | <对象国家 ID 或 NONE> | <内容或条款>
PROPOSED_DIPLOMATIC_2: <同上或 NONE>
REPUTATION_COST: <此奏若被采纳，声誉上要付什么账，≤60 字>
BUDGET_REQUEST: gold=<数值>
URGENCY: <1-5 的整数>
RISK_IF_IGNORED: <若君主不采纳会发生什么，≤80 字>
TO_MONARCH: <呈到御前的话，≤120 字>
</MEMO>""",
    CourtSeat.INTERIOR_MINISTER: """<MEMO>
SEAT: INTERIOR_MINISTER
STANCE: <一句话主张，≤40 字>
ASSESSMENT: <国内判断，≤120 字>
MOBILIZATION_LIMIT: manpower=<数值> | stability_cost=<两位小数>
STABILITY_FORECAST: turns=<整数或 NONE> | verdict=<STABLE 或 STRAINED 或 CRISIS>
FACTION_MOOD: <派系名>=<态度> | <派系名>=<态度> | <派系名>=<态度>
LONG_TERM_NOTE: <十回合之后才见效或才见恶果的一件事，≤80 字>
URGENCY: <1-5 的整数>
RISK_IF_IGNORED: <若君主破此上限会发生什么，≤80 字>
TO_MONARCH: <呈到御前的话，≤120 字>
</MEMO>""",
}


CIV_MEMO_BLOCK_TEMPLATES: dict[CourtSeat, str] = {
    CourtSeat.INTERIOR_MINISTER: """<MEMO>
SEAT: INTERIOR_MINISTER
STANCE: <一句话主张，≤40 字>
ASSESSMENT: <国内判断，≤120 字>
MOBILIZATION_LIMIT: manpower=<数值> | stability_cost=<两位小数>
STABILITY_FORECAST: turns=<整数或 NONE> | verdict=<STABLE 或 STRAINED 或 CRISIS>
FACTION_MOOD: <派系名>=<态度> | <派系名>=<态度> | <派系名>=<态度>
LONG_TERM_NOTE: <十回合之后才见效或才见恶果的一件事，≤80 字>
BUDGET_REQUEST: gold_works=<数值> | gold_research=<数值>
PROPOSED_WORKS: <设施>@<格键>#<1-3> | <设施>@<格键>#<1-3> | ... 或 NONE
RESEARCH_FOCUS: tech=<科技 ID 或 NONE> | share=<0.00-1.00>
URGENCY: <1-5 的整数>
RISK_IF_IGNORED: <若君主破此上限会发生什么，≤80 字>
TO_MONARCH: <呈到御前的话，≤120 字>
</MEMO>""",
}
"""文明层开启时的模板覆盖表。只有内政一席在表内；其余三席两局同形。

三行的字面排列由冻结契约 §5.1 逐字冻结，两侧照抄：项间用「空格竖线空格」，
项内的 ``@`` 与 ``#`` 两侧不留空格。改这里一个字符就是改契约。
"""


_COMMON_RULES: tuple[str, ...] = (
    "只输出一个 <MEMO> 块，块外不得有任何文字，不要用 Markdown、不要用代码围栏。",
    "SEAT 一行必须写本席规定的全大写英文席位名，不得改写、不得翻译。",
    "上列每一个字段都必须出现，各占一行，顺序不变，字段名大写英文后跟英文冒号；不使用的字段填 NONE，不得整行省略。",
)

_SEAT_RULES: dict[CourtSeat, tuple[str, ...]] = {
    CourtSeat.WAR_MINISTER: (
        "PROPOSED_ACTION_1/TARGET_1/PARAMETERS_1 必填；第 2/3 组不用时三行均填 NONE。",
        "PROPOSED_ACTION_1/2/3 必须是 [LEGAL_ACTIONS] 中列出的名称原文；同一回合可重复选同一动作。",
        "TARGET_1/2/3 必须是对应动作后面列出的 ID 原文，连同括号一并照抄；该动作无目标时填 NONE。不得填地区名、前线名或自造坐标。",
        "PARAMETERS_1/2/3 只写 commitment=；PROBE/ASSAULT/BREAKTHROUGH 与 MOBILIZE 必须写所列区间内的小数；其余动作一律写 commitment=NONE。",
        "BUDGET_REQUEST 固定为「gold=<数字> | manpower=AUTO」两段，用竖线分隔；gold 只写裸数字，不需用钱时写 0；manpower 必须逐字写 AUTO，由系统按 MOBILIZE commitment 与当前预备人力计算，不得自行填写数字。",
        "URGENCY 只写 1 到 5 的一个整数。",
        "ASSESSMENT ≤120 字，RISK_IF_IGNORED ≤80 字，TO_MONARCH ≤120 字，超出会被截断。",
        "本国数值是真实军情；不得自行断言敌军确切兵力、伤亡、胜率或战果。",
    ),
    CourtSeat.FINANCE_MINISTER: (
        "BUDGET_CEILING 固定为 gold / manpower / food 三段，用竖线分隔，顺序不变；三段都只写裸数字，分文不给时写 0。",
        "BUDGET_CEILING 的三个数均不得超过 [TREASURY_DASHBOARD] 中列出的当前存量。",
        "财政与内政同属第一波并行上奏：BUDGET_CEILING 是交给军务、外务与君主参考的风险控制建议，不是已经拨付给内政的预算；你看不到内政本回合的营造与学政请款。",
        "DEFICIT_FORECAST：照【收支基线】静态续航填 turns；净收支非负时填 NONE。它只重复已结算净收支，不得把并行请款、后续行动、驻军或收入变动当既成支出；不得超出观察窗。verdict 只能三选一且全大写。",
        "CUT_RECOMMENDATION 的 seat 只能填 WAR_MINISTER、FOREIGN_MINISTER、INTERIOR_MINISTER 或 NONE；填 NONE 时 gold 写 0、reason 也写 NONE。它是预先给君主的削减优先级，不得假定已经看到任何一席本回合的实际请款；gold 是若需削减时建议压缩的额度。",
        "URGENCY 只写 1 到 5 的一个整数。",
        "ASSESSMENT ≤120 字，REVENUE_NOTE ≤80 字，RISK_IF_IGNORED ≤80 字，TO_MONARCH ≤120 字，超出会被截断。",
        "不得自行断言他国国库、他国军费或未来粮价；不得指定进攻目标、坐标、兵力调度或具体战术。",
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "外交行固定为「动作 | 对象国家ID | 内容」三段，用竖线分隔，顺序不变；整行不用时写 NONE。",
        "动作名必须是 [DIPLOMATIC_OPTIONS] 中列出的名称原文，全大写，不得翻译或自造。",
        "对象国家 ID 必须从 [ACTIVE_RELATIONS] 或 [PENDING_PROPOSALS] 中原样照抄；不得填国名、地区名或自造 ID。",
        "最多提请两条外交动作。DECLARE_WAR 的内容段必须显式写出 1~2 个战争目标关键词：TAKE_REGION / DEFEND_ALLY / REPARATIONS / REGIME_PRESSURE。",
        "PROPOSE_NON_AGGRESSION 一经对方接受，固定持续 10 回合；内容段中的任何期限文字都不生效，不得自行填写一回合、三回合等期限。",
        "THREAT_RANKING 只写国家 ID，用 > 号分隔，从最危险排到次危险，最多三个；无从判断时整行写 NONE。",
        "BUDGET_REQUEST 只写「gold=<裸数字>」；不需用钱时写 gold=0。",
        "URGENCY 只写 1 到 5 的一个整数。",
        "ASSESSMENT ≤120 字，REPUTATION_COST ≤60 字，RISK_IF_IGNORED ≤80 字，TO_MONARCH ≤120 字，超出会被截断。",
        "列国动向与他国意图只是估计；不得自行断言他国的确切兵力、国库或密约内容。",
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "MOBILIZATION_LIMIT 固定为 manpower 与 stability_cost 两段，用竖线分隔，顺序不变；manpower 只写裸数字，一个人都不给时写 0。",
        "MOBILIZATION_LIMIT 的 manpower 不得超过 [HOME_DASHBOARD] 中列出的预备人力。",
        "stability_cost 写 0 到 1 之间的两位小数；不征时写 0.00。",
        "STABILITY_FORECAST 的 turns 写若照当前态势不变还有几回合跌入下一档的整数；只能落在仪表盘给出的本局剩余可观察回合内，若将在本局结束后发生或无法判断则写 NONE。verdict 只能三选一且全大写。",
        "FACTION_MOOD 最多三段，用竖线分隔；每段固定写「派系名=态度」，态度只能是 SUPPORT、UNEASY、HOSTILE 之一。派系情绪事实未提供时，名称不是立场证据，整行必须写 NONE。",
        "LONG_TERM_NOTE 必须写一件至少十回合之后才见效或才见恶果的事，不得复述本回合其他字段。",
        "URGENCY 只写 1 到 5 的一个整数。",
        "ASSESSMENT ≤120 字，LONG_TERM_NOTE ≤80 字，RISK_IF_IGNORED ≤80 字，TO_MONARCH ≤120 字，超出会被截断。",
        "不得指定进攻目标、坐标、兵力调度、commitment、外交对象或钱粮分配。",
    ),
}


# 文明层开启时内政的额外硬规矩。注意它**替掉**兼容局末条（「不得…钱粮分配」）：
# 文明层下内政正是营造与研发经费的提请人，照抄旧句会自相矛盾。
_INTERIOR_CIV_RULES: tuple[str, ...] = (
    "BUDGET_REQUEST 固定为「gold_works=<裸数字> | gold_research=<裸数字>」两段，用竖线分隔，顺序不变；不请款的一段写 0，不得改写成 gold=。",
    "你与财政大臣同属第一波并行上奏：你看不到本回合 BUDGET_CEILING，也没有已经获准的营造或科研额度。BUDGET_REQUEST 是交由君主裁断的需求申请；按所选项目的最低合理经费填写，不得假定全额到账。",
    "PROPOSED_WORKS 每项固定写「设施@格键#优先级」，项与项之间用空格竖线空格分隔，项内 @ 与 # 两侧不留空格；本回合不营造时整行写 NONE。",
    "PROPOSED_WORKS 的设施名与格键必须从 [HOME_DASHBOARD] 列出的可营造格与设施中原样照抄，不得自造坐标或设施名；优先级只写 1、2、3；项数不得超过仪表盘给出的本回合营造上限，超出的项会被丢弃。",
    "RESEARCH_FOCUS 固定为 tech 与 share 两段；tech 只能写仪表盘列出的可研科技 ID 或 NONE；share 写 0.00 到 1.00 的两位小数；tech 写 NONE 时 share 必须写 0.00。",
    "本回合提请的拨款与营造，最快也要下一回合才落到实处：本回合先定额，下一回合方动工与计研，不要在本回合指望它们见效。",
    "不得指定进攻目标、坐标、兵力调度、commitment 或外交对象；营造与研发之外的钱粮分配仍由财政与君主定。",
)


_REMINDERS: dict[CourtSeat, str] = {
    CourtSeat.WAR_MINISTER: (
        "只输出一个 <MEMO> 块。SEAT 写 WAR_MINISTER，全部字段齐全、各占一行、顺序不变，"
        "不用的填 NONE；PARAMETERS 只写 commitment=；BUDGET_REQUEST 只写 gold=<数字> | manpower=AUTO；"
        "URGENCY 只写 1-5 的整数，块外不写任何文字。"
    ),
    CourtSeat.FINANCE_MINISTER: (
        "只输出一个 <MEMO> 块。SEAT 写 FINANCE_MINISTER，全部字段齐全、各占一行、顺序不变，"
        "不用的填 NONE；BUDGET_CEILING 固定写 gold=<数字> | manpower=<数字> | food=<数字>；"
        "DEFICIT_FORECAST 固定写 turns=<整数或 NONE> | verdict=<三选一>；块外不写任何文字。"
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "只输出一个 <MEMO> 块。SEAT 写 FOREIGN_MINISTER，全部字段齐全、各占一行、顺序不变，"
        "不用的填 NONE；外交行固定「动作 | 对象国家ID | 内容」三段；THREAT_RANKING 只写 ID 用 > 分隔；"
        "BUDGET_REQUEST 只写 gold=<数字>；块外不写任何文字。"
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "只输出一个 <MEMO> 块。SEAT 写 INTERIOR_MINISTER，全部字段齐全、各占一行、顺序不变，"
        "不用的填 NONE；MOBILIZATION_LIMIT 固定写 manpower=<数字> | stability_cost=<两位小数>；"
        "STABILITY_FORECAST 固定写 turns=<整数或 NONE> | verdict=<三选一>；FACTION_MOOD 无事实时写 NONE，否则每段写「派系名=态度」；"
        "块外不写任何文字。"
    ),
}


_INTERIOR_CIV_REMINDER: str = (
    "只输出一个 <MEMO> 块。SEAT 写 INTERIOR_MINISTER，全部字段齐全、各占一行、顺序不变，"
    "不用的填 NONE；MOBILIZATION_LIMIT 固定写 manpower=<数字> | stability_cost=<两位小数>；"
    "STABILITY_FORECAST 固定写 turns=<整数或 NONE> | verdict=<三选一>；FACTION_MOOD 无事实时写 NONE；"
    "BUDGET_REQUEST 固定写 gold_works=<数字> | gold_research=<数字>；"
    "PROPOSED_WORKS 每项写「设施@格键#1-3」、不营造写 NONE；"
    "RESEARCH_FOCUS 固定写 tech=<ID 或 NONE> | share=<0.00-1.00>；块外不写任何文字。"
)


def _seat_rules(seat: CourtSeat, *, civ_enabled: bool) -> tuple[str, ...]:
    """取本席在当前开关下的硬规矩。

    Args:
        seat: 大臣席位。
        civ_enabled: 文明层是否开启。

    Returns:
        硬规矩元组。内政在文明层下以 :data:`_INTERIOR_CIV_RULES` 替掉末条。
    """
    rules = _SEAT_RULES[seat]
    if civ_enabled and seat is CourtSeat.INTERIOR_MINISTER:
        return rules[:-1] + _INTERIOR_CIV_RULES
    return rules


def memo_block_template(seat: CourtSeat, *, civ_enabled: bool = False) -> str:
    """返回某大臣席位的逐字 ``<MEMO>`` 模板。

    Args:
        seat: 大臣席位。
        civ_enabled: 文明层是否开启（``world.ruleset_id`` 非空）。

    Returns:
        逐字模板。仅内政席且开关为真时返回 13 行的文明层模板。

    Raises:
        ValueError: ``seat`` 不是大臣席位。
    """
    if civ_enabled and seat in CIV_MEMO_BLOCK_TEMPLATES:
        return CIV_MEMO_BLOCK_TEMPLATES[seat]
    try:
        return MEMO_BLOCK_TEMPLATES[seat]
    except KeyError as exc:
        raise ValueError(f"{seat.value} 不是大臣席位") from exc


def memo_output_protocol(seat: CourtSeat, *, civ_enabled: bool = False) -> str:
    """返回位于提示词最前部的完整输出协议。"""
    template = memo_block_template(seat, civ_enabled=civ_enabled)
    rules = _COMMON_RULES + _seat_rules(seat, civ_enabled=civ_enabled)
    rendered_rules = "\n".join(f"{index}. {rule}" for index, rule in enumerate(rules, 1))
    return (
        "[OUTPUT_PROTOCOL]\n"
        "仅输出下列标签块，不要输出其他内容：\n"
        f"{template}\n\n"
        "硬性格式要求（违反任一条，此奏将被退回重写）：\n"
        f"{rendered_rules}"
    )


def memo_reminder(seat: CourtSeat, *, civ_enabled: bool = False) -> str:
    """返回置于提示词末尾、用于抵抗长上下文漂移的极简提醒。"""
    if civ_enabled and seat is CourtSeat.INTERIOR_MINISTER:
        return "[REMINDER]\n" + _INTERIOR_CIV_REMINDER
    try:
        body = _REMINDERS[seat]
    except KeyError as exc:
        raise ValueError(f"{seat.value} 不是大臣席位") from exc
    return "[REMINDER]\n" + body


__all__ = [
    "CIV_MEMO_BLOCK_TEMPLATES",
    "MEMO_BLOCK_TEMPLATES",
    "memo_block_template",
    "memo_output_protocol",
    "memo_reminder",
]
