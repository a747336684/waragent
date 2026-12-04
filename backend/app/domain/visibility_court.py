"""朝廷层字段的可见性登记。**B 方独占文件**。

A1 只建空容器与入口函数，之后 A 一行不再动（冻结契约 §2.3 / §4.5）。

为何拆成两个文件（§4.5）：可见性登记表是**一张表、两半登记**。表本体与
世界层那半住 ``domain/visibility.py``（A 写），朝廷层那半住本文件（B 写）。

B 要做的：在 ``register_court_layer_visibility()`` 里逐个调 ``register_visibility()``，
把朝廷层容器（``country_tech`` / ``country_policy`` / ``relation_ledger``）的每一个
字段路径登记到席位集合。**未登记即不可见**（``visible_to`` 返回 ``False``），
所以漏登不会泄密，只会让席位看不到自己应得的信息——这是有意选的安全侧。

B3 补上 ``country_policy`` 那一段（机制 14）；``relation_ledger`` 留给 B4，
现在仍不占位——登一个还没人写的字段路径，只会让 ``all_registered()``
看起来像已经完工。同理，``axes`` 与 ``last_shift_turn`` 这两个 A1 者字段
本步不进任何提示词，也就不登记（未登记即不可见，是安全侧）。

一条次序纪律（§9.2）：**先登记、再写事实包**。``agents/court_state_compiler.py``
在把科技事实塞进哪一席之前，都要先问 ``visible_to()``；反过来写就等于
把登记表降级成一份注释。
"""
from __future__ import annotations

from app.domain.court import CourtSeat
from app.domain.visibility import register_visibility

_MONARCH = CourtSeat.MONARCH
_WAR = CourtSeat.WAR_MINISTER
_FINANCE = CourtSeat.FINANCE_MINISTER
_FOREIGN = CourtSeat.FOREIGN_MINISTER
_INTERIOR = CourtSeat.INTERIOR_MINISTER

_ALL_SEATS = frozenset({_MONARCH, _WAR, _FINANCE, _FOREIGN, _INTERIOR})
_TECH_DETAIL_SEATS = frozenset({_MONARCH, _INTERIOR})
_TECH_LIST_SEATS = frozenset({_MONARCH, _INTERIOR, _WAR})
_MONARCH_ONLY = frozenset({_MONARCH})
_LEDGER_DETAIL_SEATS = frozenset({_FOREIGN})
_LEDGER_SUMMARY_SEATS = frozenset({_MONARCH, _WAR, _FOREIGN, _INTERIOR})

# B 在此处填朝廷层字段路径 -> 席位集合。格式与世界层那半完全一致：
#     "country_policy.axes": frozenset({CourtSeat.MONARCH, ...}),
# 写成模块级常量而不是函数内局部量，是为了能被测试直接断言。
#
# §9.2 的切分理由：
# * ``era``：时代名五席共见——它是整局的共同背景，藏着只会让五席各说一套时代。
# * ``era_entered_turn`` / ``progress`` / ``research_points``：学政的内部进度，
#   只给内政（主管）与君主（摘要）；财政与外务无需知道钱堆到了哪一道。
# * ``unlocked`` / ``current_focus``：军务要靠它判断手里的兵能不能打，因此多一席；
#   但渲染层只给军务看**带军事标记**的那几项（进一步的行级切分在编译器里）。
COURT_VISIBILITY: dict[str, frozenset[CourtSeat]] = {
    "country_tech.era": _ALL_SEATS,
    "country_tech.era_entered_turn": _TECH_DETAIL_SEATS,
    "country_tech.unlocked": _TECH_LIST_SEATS,
    "country_tech.current_focus": _TECH_LIST_SEATS,
    "country_tech.progress": _TECH_DETAIL_SEATS,
    "country_tech.research_points": _TECH_DETAIL_SEATS,
    # §7.5 的切分理由：
    # * ``active``（当前四轴选项）：四席按位只看自己那条轴、君主看四条。
    #   那一层是**行级**切分，与 ``country_tech.unlocked`` 只给军务看带军事标记
    #   那几项是同一手法，住在编译器里；登记表这一层只回答「这个字段
    #   允不允许进这一席的提示词」。
    # * ``changed_turn``（各轴上次改弦回合）：只给君主。冷却时点是调度信息，
    #   大臣该做的是在 MEMO 里论理，而不是掉着冷却表提请求。
    # * ``legacies``（已获遗产）：五席共见——它是本朝的公共履历，
    #   藏着只会让五席各说一套功业。
    "country_policy.active": _ALL_SEATS,
    "country_policy.changed_turn": _MONARCH_ONLY,
    "country_policy.legacies": _ALL_SEATS,
    # D-196：本朝之志是五席共同的开局约束；四轴行级切分仍在事实编译器完成。
    "country_policy.reign_goal": _ALL_SEATS,
    "relation_ledger.pair_key": _LEDGER_DETAIL_SEATS | _MONARCH_ONLY,
    "relation_ledger.entries": _LEDGER_SUMMARY_SEATS,
}


def register_court_layer_visibility() -> None:
    """把朝廷层字段登记进共用表。幂等，可重复调用。

    ``registry_bootstrap.bootstrap_registries()`` 已经在调它，B 只需填表，
    **不需要再去改 bootstrap**（那是 A 的文件）。
    """
    for field_path, seats in COURT_VISIBILITY.items():
        register_visibility(field_path, seats)


__all__ = ["COURT_VISIBILITY", "register_court_layer_visibility"]
