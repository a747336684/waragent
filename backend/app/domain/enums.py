"""领域枚举——严格对应施工文档 3.1.1 / 3.1.5。

字段名、取值、拼写均不得修改（契约）。新增枚举需先提交契约变更申请。
"""
from __future__ import annotations

from enum import Enum


class TurnPhase(str, Enum):
    UPKEEP = "UPKEEP"
    OBSERVATION = "OBSERVATION"
    DECISION = "DECISION"
    VALIDATION = "VALIDATION"
    # §3.1：阳奉阴违（官方命令 → 实际命令）自成一个阶段，夹在校验与外交之间。
    INSUBORDINATION = "INSUBORDINATION"
    DIPLOMACY = "DIPLOMACY"
    MOBILIZATION = "MOBILIZATION"
    COMBAT = "COMBAT"
    AFTERMATH = "AFTERMATH"
    NARRATION = "NARRATION"
    SNAPSHOT = "SNAPSHOT"


class Terrain(str, Enum):
    PLAINS = "PLAINS"
    FOREST = "FOREST"
    HILLS = "HILLS"
    MOUNTAINS = "MOUNTAINS"
    URBAN = "URBAN"
    COASTAL = "COASTAL"


class MilitaryAction(str, Enum):
    MOBILIZE = "MOBILIZE"
    REINFORCE_FRONT = "REINFORCE_FRONT"
    FORTIFY = "FORTIFY"
    RECON = "RECON"
    PROBE = "PROBE"
    ASSAULT = "ASSAULT"
    BREAKTHROUGH = "BREAKTHROUGH"
    HOLD = "HOLD"
    WITHDRAW = "WITHDRAW"
    RAID_SUPPLY = "RAID_SUPPLY"
    # [自行决断 D-125] 冻结契约 §4.1 与 §八.2 的唯一例外：既有枚举新增一个成员
    # （10 -> 11）。target_id 取 route_id。不新增 LIFT_BLOCKADE —— 封锁标记单回合
    # 有效、逐回合复核，停止下达即自动解除，多一个反向动作就是多一处冗余状态源。
    # 它的目标合法性**不进校验器**（§八.1/§八.2）：只产文明层记账，动作记为无效果。
    BLOCKADE = "BLOCKADE"


class DiplomaticAction(str, Enum):
    SEND_PUBLIC_MESSAGE = "SEND_PUBLIC_MESSAGE"
    SEND_SECRET_MESSAGE = "SEND_SECRET_MESSAGE"
    PROPOSE_ALLIANCE = "PROPOSE_ALLIANCE"
    PROPOSE_NON_AGGRESSION = "PROPOSE_NON_AGGRESSION"
    PROPOSE_TRADE = "PROPOSE_TRADE"
    ACCEPT_PROPOSAL = "ACCEPT_PROPOSAL"
    REJECT_PROPOSAL = "REJECT_PROPOSAL"
    CALL_TO_ARMS = "CALL_TO_ARMS"
    DECLARE_WAR = "DECLARE_WAR"
    PROPOSE_PEACE = "PROPOSE_PEACE"
    BREAK_TREATY = "BREAK_TREATY"
    NONE = "NONE"


class WarGoalType(str, Enum):
    TAKE_REGION = "TAKE_REGION"
    DEFEND_ALLY = "DEFEND_ALLY"
    REPARATIONS = "REPARATIONS"
    REGIME_PRESSURE = "REGIME_PRESSURE"


class WarStatus(str, Enum):
    ACTIVE = "ACTIVE"
    CEASEFIRE = "CEASEFIRE"
    ENDED = "ENDED"


class RegionControlStatus(str, Enum):
    NORMAL = "NORMAL"
    CONTESTED = "CONTESTED"
    OCCUPIED = "OCCUPIED"


class SimulationStatus(str, Enum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class AgentCallStatus(str, Enum):
    WAITING = "WAITING"
    GENERATING = "GENERATING"
    PARSED = "PARSED"
    REPAIRING = "REPAIRING"
    COMPLETED = "COMPLETED"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


class Viewpoint(str, Enum):
    GOD_VIEW = "GOD_VIEW"
    COUNTRY_VIEW = "COUNTRY_VIEW"


class EventDomain(str, Enum):
    DIPLOMACY = "DIPLOMACY"
    WAR = "WAR"
    ECONOMY = "ECONOMY"
    DOMESTIC = "DOMESTIC"
    INTEL = "INTEL"
    SYSTEM_ERROR = "SYSTEM_ERROR"


class GodEventTemplate(str, Enum):
    FOOD_SHORTAGE = "FOOD_SHORTAGE"
    FISCAL_AID = "FISCAL_AID"
    RESOURCE_DISCOVERY = "RESOURCE_DISCOVERY"
    BORDER_INCIDENT = "BORDER_INCIDENT"
    NATURAL_DISASTER = "NATURAL_DISASTER"
    INTEL_LEAK = "INTEL_LEAK"
    STABILITY_SHOCK = "STABILITY_SHOCK"


class GovernmentStatus(str, Enum):
    """仅 3 个取值（施工文档 3.1.1 + 裁定 11.16），为派生值。"""
    STABLE = "STABLE"
    STRAINED = "STRAINED"
    CRISIS = "CRISIS"


class ProposalStatus(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class TreatyType(str, Enum):
    ALLIANCE = "ALLIANCE"
    NON_AGGRESSION = "NON_AGGRESSION"
    TRADE = "TRADE"
    PEACE = "PEACE"
    CEASEFIRE = "CEASEFIRE"


class IntelSource(str, Enum):
    OWN = "OWN"
    PUBLIC = "PUBLIC"
    BORDER = "BORDER"
    RECON = "RECON"
    SECRET_MESSAGE = "SECRET_MESSAGE"
    BATTLE = "BATTLE"


class BattleOutcome(str, Enum):
    """施工文档 3.1.5 BattleOutcome 枚举。"""
    DECISIVE_ATTACKER_WIN = "DECISIVE_ATTACKER_WIN"
    TACTICAL_ATTACKER_WIN = "TACTICAL_ATTACKER_WIN"
    STALEMATE = "STALEMATE"
    ATTACK_FAILED = "ATTACK_FAILED"
    ATTACK_DISASTER = "ATTACK_DISASTER"


class CourtStage(str, Enum):
    """v2.0 五席朝廷的回合内部阶段（施工文档 §3.1 契约）。

    它描述的是 DECISION 阶段**内部**的五个子步，与 ``TurnPhase`` 的公开
    回合阶段不是同一层；两者不得混用。
    """
    COMPILE = "COMPILE"
    LIMITS = "LIMITS"
    REQUESTS = "REQUESTS"
    RULING = "RULING"
    READBACK = "READBACK"


class EventVisibility(str, Enum):
    """DomainEvent.visibility 取值容器（施工文档 3.1.7）。仅 GOD/PUBLIC 枚举；
    限国家可见时，visibility 应使用 country_id 列表——该形式在 events.py（步骤 3）实现。
    """
    GOD = "GOD"
    PUBLIC = "PUBLIC"


# ==================================================================
# 第二步 · 文明层新枚举（冻结契约 §4.1，A1 一次性交付，A 与 B 都可引用）
#
# B 侧的枚举一律**不**放进本文件：时代 ID 取 tech.yaml 的 eras[].id、国策轴 ID 取
# policy.yaml 的 axes[].id，LedgerKind 住 domain/relations_ledger.py。理由是本文件
# 属 A 独占，把 policy / legacy 字样写进来与 §2.3 的铁律直接打架；而时代与国策本来
# 就该由规则包定义，做成枚举等于把第三条时间线锁在门外。
#
# Terrain 六个成员一个字不改（§八.2 的「一个字都不动」清单）。战略资源是**独立**
# 枚举、挂在格上；「这个时代哪种资源要紧」写在规则包里，不写在这里。
# ==================================================================
class YieldType(str, Enum):
    """格产出的四类。STRATEGIC 本步只入枚举，资源的深层军事影响属第三步。"""

    FOOD = "FOOD"
    INDUSTRY = "INDUSTRY"
    GOLD = "GOLD"
    STRATEGIC = "STRATEGIC"


class StrategicResource(str, Enum):
    """战略资源是**地理常量**，写在地图上；哪种要紧由规则包按时代表达。"""

    IRON = "IRON"
    HORSE = "HORSE"
    SALT = "SALT"
    TIMBER = "TIMBER"
    COAL = "COAL"
    OIL = "OIL"
    URANIUM = "URANIUM"


class FacilityKind(str, Enum):
    """五类设施。称谓（工坊/工厂）走 lexicon.yaml 的术语键，这里只有中立 id。"""

    GRANARY = "GRANARY"
    WORKSHOP = "WORKSHOP"
    FORTRESS = "FORTRESS"
    ROAD = "ROAD"
    MARKET = "MARKET"


class WorksStatus(str, Enum):
    """建设单状态。BLOCKED 只用于契约 §5.1 的五类拒绝，不表示「本回合没钱推进」。"""

    QUEUED = "QUEUED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"


class RouteStatus(str, Enum):
    """贸易路线状态。**没有 BLOCKED 这一档**——那是 WorksStatus 的成员，别混。"""

    OPEN = "OPEN"
    BLOCKADED = "BLOCKADED"
    SEVERED = "SEVERED"


class MigrationCause(str, Enum):
    """人口变动缘由。CONSCRIPTION 本步只入枚举、不产生任何写入（留第三步）。"""

    GROWTH = "GROWTH"
    STARVATION = "STARVATION"
    WAR_LOSS = "WAR_LOSS"
    FLIGHT = "FLIGHT"
    CONSCRIPTION = "CONSCRIPTION"
