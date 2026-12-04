/**
 * 前端文案字典（单一真相）。
 *
 * 硬约束：前端一律不得向用户展示代码层标识符（如 PROPOSE_NON_AGGRESSION、
 * war.battle_resolved、manpower_available）。任何来自后端的枚举值 / 事件类型 /
 * 字段名，均必须经本文件的映射函数转为中文后再渲染。
 * 未注册的未知代码也不直接回退为原文，而是由 humanizeCode() 拆词后逐词译成中文。
 */

// ---------------------------------------------------------------- 基础枚举

export const TERRAIN_LABEL: Record<string, string> = {
	PLAINS: "平原",
	FOREST: "森林",
	HILLS: "丘陵",
	MOUNTAINS: "山地",
	URBAN: "城市",
	COASTAL: "沿海",
}

export const MILITARY_ACTION_LABEL: Record<string, string> = {
	MOBILIZE: "全国动员",
	REINFORCE_FRONT: "增援前线",
	FORTIFY: "修筑工事",
	RECON: "前线侦察",
	PROBE: "试探进攻",
	ASSAULT: "全力进攻",
	BREAKTHROUGH: "集中突破",
	HOLD: "原地固守",
	WITHDRAW: "主动后撕",
	RAID_SUPPLY: "突袭补给线",
}

export const DIPLOMATIC_ACTION_LABEL: Record<string, string> = {
	SEND_PUBLIC_MESSAGE: "发表公开声明",
	SEND_SECRET_MESSAGE: "私下传话",
	PROPOSE_ALLIANCE: "提议结盟",
	PROPOSE_NON_AGGRESSION: "提议互不侵犯",
	PROPOSE_TRADE: "提议通商",
	ACCEPT_PROPOSAL: "接受提议",
	REJECT_PROPOSAL: "拒绝提议",
	CALL_TO_ARMS: "呼号盟友参战",
	DECLARE_WAR: "宣战",
	PROPOSE_PEACE: "提议讲和",
	BREAK_TREATY: "毁约",
	NONE: "无外交动作",
}

/** 提议类型：后端存的是 DiplomaticAction 值（PROPOSE_*），也兼容旧的条约类型写法。 */
export const PROPOSAL_TYPE_LABEL: Record<string, string> = {
	PROPOSE_ALLIANCE: "结盟提议",
	PROPOSE_NON_AGGRESSION: "互不侵犯提议",
	PROPOSE_TRADE: "通商提议",
	PROPOSE_PEACE: "讲和提议",
	CALL_TO_ARMS: "参战召集",
	ALLIANCE: "结盟提议",
	NON_AGGRESSION: "互不侵犯提议",
	TRADE: "通商提议",
	PEACE: "讲和提议",
	CEASEFIRE: "停火提议",
	AID: "援助提议",
	SURRENDER: "投降提议",
}

export const PROPOSAL_STATUS_LABEL: Record<string, string> = {
	PENDING: "待对方答复",
	ACCEPTED: "已接受",
	REJECTED: "已拒绝",
	EXPIRED: "已过期作废",
}

export const TREATY_LABEL: Record<string, string> = {
	ALLIANCE: "同盟条约",
	NON_AGGRESSION: "互不侵犯条约",
	TRADE: "通商協定",
	PEACE: "和平条约",
	CEASEFIRE: "停火協定",
}

export const WAR_STATUS_LABEL: Record<string, string> = {
	ACTIVE: "交战中",
	CEASEFIRE: "停火中",
	ENDED: "已结束",
}

export const WAR_GOAL_LABEL: Record<string, string> = {
	TAKE_REGION: "夺取地区",
	DEFEND_ALLY: "保卫盟友",
	REPARATIONS: "索取赔款",
	REGIME_PRESSURE: "施压政权",
}

export const CASUS_BELLI_LABEL: Record<string, string> = {
	SELF_DEFENSE: "自卫",
	LIBERATION: "解放",
	CONQUEST: "征服",
	REVENGE: "复仇",
	AID_ALLY: "援助盟友",
	COUNTER_ATTACK: "反击",
	BORDER_DISPUTE: "边境争端",
	TREATY_VIOLATION: "对方违约",
}

export const BATTLE_OUTCOME_LABEL: Record<string, string> = {
	DECISIVE_ATTACKER_WIN: "进攻方决定性胜利",
	TACTICAL_ATTACKER_WIN: "进攻方战术胜利",
	STALEMATE: "双方僵持",
	ATTACK_FAILED: "进攻失败",
	ATTACK_DISASTER: "进攻惨败",
}

export const REGION_CONTROL_LABEL: Record<string, string> = {
	NORMAL: "正常统治",
	CONTESTED: "争夺中",
	OCCUPIED: "被占领",
}

export const GOVERNMENT_STATUS_LABEL: Record<string, string> = {
	STABLE: "稳定",
	STRAINED: "紧张",
	CRISIS: "危机",
}

export const SIMULATION_STATUS_LABEL: Record<string, string> = {
	CREATED: "待开局",
	RUNNING: "进行中",
	PAUSED: "已暂停",
	COMPLETED: "已结束",
	FAILED: "已中断",
}

export const AGENT_CALL_STATUS_LABEL: Record<string, string> = {
	WAITING: "排队中",
	GENERATING: "思考中",
	PARSED: "已解析",
	REPAIRING: "重试中",
	COMPLETED: "已完成",
	DEGRADED: "已降级处理",
	FAILED: "失败",
}

export const EVENT_DOMAIN_LABEL: Record<string, string> = {
	DIPLOMACY: "外交",
	WAR: "战争",
	ECONOMY: "经济",
	DOMESTIC: "内政",
	INTEL: "情报",
	SYSTEM_ERROR: "系统",
}

export const TURN_PHASE_LABEL: Record<string, string> = {
	UPKEEP: "国内维持",
	OBSERVATION: "情报汇总",
	DECISION: "领导者决策",
	VALIDATION: "命令校验",
	INSUBORDINATION: "阳奉阴违结算",
	DIPLOMACY: "外交结算",
	MOBILIZATION: "动员与调度",
	COMBAT: "战斗结算",
	AFTERMATH: "战后影响",
	NARRATION: "局势叙述",
	SNAPSHOT: "存档",
}

export const GOD_EVENT_LABEL: Record<string, string> = {
	FOOD_SHORTAGE: "粮食短缺",
	FISCAL_AID: "财政援助",
	RESOURCE_DISCOVERY: "发现资源",
	BORDER_INCIDENT: "边境冲突",
	NATURAL_DISASTER: "自然灾害",
	INTEL_LEAK: "情报泄露",
	STABILITY_SHOCK: "内部动荡",
}

export const INTEL_SOURCE_LABEL: Record<string, string> = {
	OWN: "本国自有",
	PUBLIC: "公开信息",
	BORDER: "边境观察",
	RECON: "侦察所得",
	SECRET_MESSAGE: "密信所得",
	BATTLE: "交战所得",
}

/** 事件类型（后端为 domain.action 形式）。 */
export const EVENT_TYPE_LABEL: Record<string, string> = {
	// 战争
	"war.declared": "宣战",
	"war.battle_resolved": "战斗结算",
	"battle.resolved": "战斗结算",
	"war.front_created": "开设前线",
	"war.front_opened": "开设前线",
	"war.front_dissolved": "前线解散",
	"war.ceasefire": "达成停火",
	"war.ended": "战争结束",
	"war.region_control_changed": "地区控制权变更",
	"war.mobilized": "完成动员",
	"war.score_updated": "战争得分变化",
	"war.occupation_cost": "占领区管控消耗",
	"war.reparations_paid": "支付赔款",
	"war.resistance": "占领区抵抗",
	"war.resistance_stability_penalty": "抵抗拖累稳定",
	"war.retreat_extra_losses": "撤退额外损失",
	"war.territory_transferred": "领土易手",
	// 外交
	"diplomacy.proposal_created": "提出外交提议",
	"diplomacy.proposal_accepted": "提议被接受",
	"diplomacy.proposal_rejected": "提议被拒绝",
	"diplomacy.proposal_expired": "提议过期",
	"diplomacy.treaty_signed": "签订条约",
	"diplomacy.treaty_broken": "条约被毁弃",
	"diplomacy.public_message": "公开声明",
	"diplomacy.secret_message": "秘密传话",
	"diplomacy.call_to_arms": "号召盟友参战",
	"diplomacy.call_to_arms_answered": "盟友响应参战",
	"diplomacy.call_to_arms_rejected": "盟友拒绝参战",
	"diplomacy.call_to_arms_unanswered": "盟友未响应参战",
	"diplomacy.peace_invalid": "讲和无效",
	"diplomacy.peace_overreach": "讲和条件过苛",
	"diplomacy.peace_rejected_overreach": "因条件过苛拒绝讲和",
	"diplomacy.reparations_partial": "部分赔款到位",
	// 经济
	"economy.upkeep_settled": "财政与粮食结算",
	"economy.food": "粮食结算",
	"economy.food_shortage": "粮食短缺",
	"economy.famine": "爆发饥荒",
	"economy.fiscal_aid": "获得财政援助",
	"economy.fiscal_crisis": "财政危机",
	"economy.military_upkeep": "军费开支",
	"economy.tax_income": "税收入账",
	"economy.trade_income": "通商收入",
	// 内政
	"domestic.stability_changed": "国内稳定度变化",
	"domestic.government_status_changed": "政府状态变化",
	"domestic.government_crisis": "政府危机",
	"domestic.exhaustion_updated": "战争疲劳变化",
	"domestic.mutiny": "军队哗变",
	"domestic.strike": "国内罢工",
	"domestic.regime_pressure_applied": "政权遭受施压",
	// 军事
	"military.action_downgraded": "军事行动被降级",
	"military.fortification_damaged": "工事受损",
	"military.fortified": "完成筑防",
	"military.fortify_failed": "筑防失败",
	"military.recon": "前线侦察",
	"military.supply_raided": "补给线遭突袭",
	"military.withdrew": "主动后撤",
	// 动员
	"mobilization.mobilized": "完成动员",
	"mobilization.partial": "部分动员",
	"mobilization.failed": "动员失败",
	"mobilization.reinforced": "完成增援",
	"mobilization.border_deployed": "边境部署",
	// 情报 / 系统
	"intel.estimate_updated": "情报估算更新",
	"agent.status_changed": "决策状态变化",
	"turn.started": "回合开始",
	"turn.completed": "回合结束",
	"turn.phase_changed": "阶段推进",
	"simulation.failed": "推演中断",
	"event.created": "事件生成",
	"system.error": "系统异常",
}

/** 数值影响 / 战斗明细的字段名。 */
export const FIELD_LABEL: Record<string, string> = {
	// 国力
	treasury: "国库",
	income_per_turn: "每回合收入",
	food_stock: "粮食库存",
	industry: "工业能力",
	stability: "国内稳定度",
	war_exhaustion: "战争疲劳",
	diplomatic_reputation: "外交信誉",
	manpower_available: "可用预备兵源",
	manpower_mobilized: "已动员兵力",
	military_quality: "军队素质",
	logistics_capacity: "后勤能力",
	readiness: "战备程度",
	morale: "士气",
	fortification_level: "工事等级",
	// 战斗
	committed_troops: "投入兵力（进攻方）",
	defending_troops: "投入兵力（防御方）",
	attack_power: "进攻方有效战力",
	defense_power: "防御方有效战力",
	power_ratio: "战力比",
	combat_score: "战斗得分",
	intelligence_factor: "情报倍率",
	intelligence_factor_reason: "情报倍率说明",
	posture_factor: "姿态倍率",
	posture_factor_reason: "姿态倍率说明",
	surprise_bonus: "突袭加成",
	surprise_bonus_items: "突袭加成明细",
	operation_factor: "行动倍率",
	terrain_factor: "地形倍率",
	fortification_factor: "工事倍率",
	quality_factor: "素质倍率",
	seeded_random: "随机扰动值",
	rng_seed: "随机种子",
	attacker_losses: "进攻方伤亡",
	defender_losses: "防御方伤亡",
	casualties: "伤亡",
	commitment: "投入烈度",
	outcome: "战斗结果",
	action: "军事行动",
	control_changed: "控制权是否变更",
	note: "说明",
	// 关系 / 其他
	war_id: "所属战争",
	region_id: "地区",
	country_id: "国家",
	target_region_id: "目标地区",
	target_country_id: "目标国家",
	trust: "信任度",
	tension: "紧张度",
	war_score: "战争得分",
	negotiation_pressure: "谈判压力",
	supply: "补给率",
	entrenchment: "工事程度",
	troops: "兵力",
	delta: "变化量",
	amount: "数额",
	reason: "原因",
}

// ------------------------------------------------------------ 通用回退翻译

/** 单词级回退词典：未注册的代码也能拼出中文，避免泄露英文字段名。 */
const WORD_LABEL: Record<string, string> = {
	// ---- extra words for better fallback coverage ----
	NATIONS: "国家",
	THEATER: "战场",
	ACTIVITY: "动态",
	REGIME: "政权",
	PRESSURE: "施压",
	TAKE: "夺取",
	DEFEND: "防御",
	ALLY: "盟友",
	REPARATIONS: "赔款",
	SELF: "自",
	DEFENSE: "卫",
	LIBERATION: "解放",
	CONQUEST: "征服",
	REVENGE: "复仇",
	COUNTER: "反",
	ATTACK: "击",
	ACTIVE: "进行中",
	PAUSED: "已暂停",
	FAILED: "已失败",
	COMPLETED: "已完成",
	RUNNING: "进行中",
	DEPLOYED: "已部署",
	RECON: "侦察",
	PROBE: "试探",
	ASSAULT: "强攻",
	BREAKTHROUGH: "突破",
	HOLD: "固守",
	WITHDRAW: "撤退",
	RAID: "突袭",
	SUPPLY: "补给",
	MOBILIZE: "动员",
	REINFORCE: "增援",
	FORTIFY: "筑防",
	FRONT: "前线",
	WAVE: "浪潮",
	SCORE: "战争分",
	GOAL: "目标",
	VICTORY: "胜利",
	DEFEAT: "失败",
	CRISIS: "危机",
	STRAINED: "紧张",
	STABLE: "稳定",
	OCCUPIED: "占领",
	CONTESTED: "争议",
	NORMAL: "正常",
	PLAINS: "平原",
	FOREST: "森林",
	HILLS: "丘陵",
	MOUNTAINS: "山地",
	URBAN: "城市",
	COASTAL: "海岸",
	WAITING: "等待",
	GENERATING: "生成中",
	PARSED: "已解析",
	REPAIRING: "修复中",
	DEGRADED: "已降级",
	// --------------------------------------------------
	PROPOSE: "提议",
	ACCEPT: "接受",
	REJECT: "拒绝",
	SEND: "发送",
	CALL: "召集",
	DECLARE: "宣告",
	BREAK: "毁弃",
	NON: "不",
	AGGRESSION: "侵犯",
	ALLIANCE: "同盟",
	TRADE: "通商",
	PEACE: "和平",
	CEASEFIRE: "停火",
	TREATY: "条约",
	PROPOSAL: "提议",
	WAR: "战争",
	BATTLE: "战斗",
	ARMS: "参战",
	MESSAGE: "消息",
	PUBLIC: "公开",
	SECRET: "秘密",
	REGION: "地区",
	COUNTRY: "国家",
	CONTROL: "控制权",
	CHANGED: "变化",
	RESOLVED: "结算",
	OPENED: "开启",
	CREATED: "新建",
	ACCEPTED: "已接受",
	REJECTED: "已拒绝",
	EXPIRED: "已过期",
	SIGNED: "已签订",
	BROKEN: "已毁弃",
	ENDED: "已结束",
	STARTED: "已开始",
	UPDATED: "已更新",
	ERROR: "异常",
	SYSTEM: "系统",
	INTEL: "情报",
	ECONOMY: "经济",
	DOMESTIC: "内政",
	DIPLOMACY: "外交",
	ESTIMATE: "估算",
	STABILITY: "稳定度",
	GOVERNMENT: "政府",
	STATUS: "状态",
	FOOD: "粮食",
	SHORTAGE: "短缺",
	AID: "援助",
	FISCAL: "财政",
	UPKEEP: "维持",
	SETTLED: "已结算",
	MOBILIZED: "已动员",
	// ---- 事件类型兵底词（防止任何 domain.action 拼不出中文）----
	MILITARY: "军事",
	ACTION: "行动",
	DOWNGRADED: "降级",
	FORTIFICATION: "工事",
	FORTIFIED: "筑防",
	DAMAGED: "受损",
	WITHDREW: "后撤",
	MOBILIZATION: "动员",
	REINFORCED: "增援",
	TURN: "回合",
	PHASE: "阶段",
	AGENT: "决策",
	SIMULATION: "推演",
	TERRITORY: "领土",
	TRANSFERRED: "易手",
	OCCUPATION: "占领",
	COST: "消耗",
	RESISTANCE: "抵抗",
	PENALTY: "惩罚",
	RETREAT: "撤退",
	EXTRA: "额外",
	LOSSES: "损失",
	FAMINE: "饥荒",
	TAX: "税收",
	INCOME: "收入",
	MUTINY: "哗变",
	STRIKE: "罢工",
	APPLIED: "施加",
	EXHAUSTION: "疲劳",
	PARTIAL: "部分",
	ANSWERED: "已响应",
	UNANSWERED: "未响应",
	INVALID: "无效",
	OVERREACH: "过苛",
	REJECTED_OVERREACH: "因过苛被拒",
	DAMAGE: "损伤",
	PAID: "已支付",
	TO: "",
}

/**
 * 将未注册的代码（SCREAMING_SNAKE 或 domain.action）转为尽量可读的中文。
 * 宁可拼出“提议不侵犯”这样的粗糙中文，也不向用户展示英文代码。
 */
export function humanizeCode(code: string): string {
	if (!code) return "—"
	if (/[\u4e00-\u9fa5]/.test(code)) return code
	const words = code.split(/[.\-_\s]+/).filter(Boolean)
	const zh = words.map((w) => WORD_LABEL[w.toUpperCase()] ?? "").join("")
	return zh || "未命名事项"
}

/** 字典优先 + 回退翻译。永不返回原始代码。 */
export function labelOf(dict: Record<string, string>, code: string | undefined | null, empty = "—"): string {
	if (!code) return empty
	return dict[code] ?? humanizeCode(code)
}

export const militaryActionLabel = (c?: string | null) => labelOf(MILITARY_ACTION_LABEL, c)
export const diplomaticActionLabel = (c?: string | null) => labelOf(DIPLOMATIC_ACTION_LABEL, c)
export const proposalTypeLabel = (c?: string | null) => labelOf(PROPOSAL_TYPE_LABEL, c)
export const proposalStatusLabel = (c?: string | null) => labelOf(PROPOSAL_STATUS_LABEL, c)
export const treatyLabel = (c?: string | null) => labelOf(TREATY_LABEL, c)
export const warStatusLabel = (c?: string | null) => labelOf(WAR_STATUS_LABEL, c)
export const warGoalLabel = (c?: string | null) => labelOf(WAR_GOAL_LABEL, c)
export const casusBelliLabel = (c?: string | null) => labelOf(CASUS_BELLI_LABEL, c)
export const battleOutcomeLabel = (c?: string | null) => labelOf(BATTLE_OUTCOME_LABEL, c, "结果未知")
export const regionControlLabel = (c?: string | null) => labelOf(REGION_CONTROL_LABEL, c)
export const terrainLabel = (c?: string | null) => labelOf(TERRAIN_LABEL, c)
export const governmentStatusLabel = (c?: string | null) => labelOf(GOVERNMENT_STATUS_LABEL, c)
export const simulationStatusLabel = (c?: string | null) => labelOf(SIMULATION_STATUS_LABEL, c)
export const agentCallStatusLabel = (c?: string | null) => labelOf(AGENT_CALL_STATUS_LABEL, c, "暂无记录")
export const eventDomainLabel = (c?: string | null) => labelOf(EVENT_DOMAIN_LABEL, c)
export const turnPhaseLabel = (c?: string | null) => labelOf(TURN_PHASE_LABEL, c)
export const godEventLabel = (c?: string | null) => labelOf(GOD_EVENT_LABEL, c)
export const intelSourceLabel = (c?: string | null) => labelOf(INTEL_SOURCE_LABEL, c)
export const eventTypeLabel = (c?: string | null) => labelOf(EVENT_TYPE_LABEL, c)
export const fieldLabel = (c?: string | null) => labelOf(FIELD_LABEL, c)

/** 世界名称：场景 id 也不向用户展示，而是给一个可读标题。 */
export function worldTitle(scenarioId: string | undefined, fallbackIndex?: number): string {
	if (!scenarioId) return fallbackIndex ? `未命名世界 ${fallbackIndex}` : "未命名世界"
	if (/[\u4e00-\u9fa5]/.test(scenarioId)) return scenarioId
	const cleaned = scenarioId.replace(/[._-]+/g, " ").trim()
	return cleaned ? `世界「${cleaned}」` : "未命名世界"
}

/**
 * 地区 / 国家 / 战争 等实体 id 转可读名称。有名字用名字，否则按 id 拼出中文占位。
 */
export function entityName(
	id: string | undefined | null,
	names: Record<string, string> | undefined,
	kind: "国家" | "地区" | "战争" | "前线" = "地区",
): string {
	if (!id) return "—"
	const hit = names?.[id]
	if (hit) return hit
	if (/[\u4e00-\u9fa5]/.test(id)) return id
	const tail = id.replace(/^(region|country|war|front)[._-]?/i, "")
	const num = /^\d+$/.test(tail) ? tail : tail.replace(/[._-]+/g, " ")
	return `${kind} ${num || id}`
}

// ──────────────────────────── Commit 9（court-ui）朝议文案 ──
// 字典键一律是后端枚举码；未注册的新成员由 labelOf → humanizeCode 兜底，
// 不会把英文代码直接扒给玩家（§14.3「未知 enum 安全回退」）。

export const COURT_SEAT_LABEL: Record<string, string> = {
	WAR_MINISTER: "军务大臣",
	FINANCE_MINISTER: "财政大臣",
	FOREIGN_MINISTER: "外务大臣",
	INTERIOR_MINISTER: "内政大臣",
	MONARCH: "君主",
}

export const COURT_WAVE_LABEL: Record<string, string> = {
	LIMITS: "划线",
	REQUESTS: "请命",
	RULING: "裁断",
}

export const SEAT_OUTCOME_LABEL: Record<string, string> = {
	COMPLETED: "已奏",
	REPAIRED: "修复后采用",
	SICK: "称病",
	DEGRADED: "降级采用",
}

export const RULING_DISPOSITION_LABEL: Record<string, string> = {
	ADOPTED: "采纳",
	PARTIAL: "部分采纳",
	REJECTED: "驳回",
	UNSTATED: "未说明",
}

export const PREDICTION_STATUS_LABEL: Record<string, string> = {
	PENDING: "尚未判定",
	HIT: "应验",
	MISS: "落空",
	INDETERMINATE: "无法判定",
	VOIDED: "已失效",
}

export const DEVIATION_KIND_LABEL: Record<string, string> = {
	WAR_OVERCOMMIT: "军务超额投入",
	FINANCE_UNDERFUND: "财政克扣拨付",
	FOREIGN_SOFTEN: "外务软化措辞",
	INTERIOR_UNDERMOBILIZE: "内政少征人力",
}

export const REPLACEMENT_REASON_LABEL: Record<string, string> = {
	LOSS_OF_TRUST: "失信去职",
	TENURE_EXPIRED: "任期届满",
	COUP: "政变去职",
	SUCCESSION: "继位更替",
}

export const ADVISORY_LINE_LABEL: Record<string, string> = {
	FINANCE_GOLD: "财政・金",
	FINANCE_MANPOWER: "财政・人力",
	FINANCE_FOOD: "财政・粮",
	INTERIOR_MANPOWER: "内政・可动员人力",
	INTERIOR_STABILITY: "内政・稳定代价",
}

export const LINE_STATUS_LABEL: Record<string, string> = {
	WITHIN: "线内",
	OVER: "越线",
	UNKNOWN: "未知",
}

export const LIMIT_SOURCE_LABEL: Record<string, string> = {
	MEMO: "大臣所划",
	DEGRADED_STOCK: "退化为真实存量",
	UNKNOWN: "未知",
}

export const courtSeatLabel = (c?: string | null) => labelOf(COURT_SEAT_LABEL, c)
export const courtWaveLabel = (c?: string | null) => labelOf(COURT_WAVE_LABEL, c)
export const seatOutcomeLabel = (c?: string | null) => labelOf(SEAT_OUTCOME_LABEL, c)
export const rulingDispositionLabel = (c?: string | null) =>
	labelOf(RULING_DISPOSITION_LABEL, c, "未说明")
export const predictionStatusLabel = (c?: string | null) =>
	labelOf(PREDICTION_STATUS_LABEL, c, "尚未判定")
export const deviationKindLabel = (c?: string | null) => labelOf(DEVIATION_KIND_LABEL, c)
export const replacementReasonLabel = (c?: string | null) => labelOf(REPLACEMENT_REASON_LABEL, c)
export const advisoryLineLabel = (c?: string | null) => labelOf(ADVISORY_LINE_LABEL, c)
export const lineStatusLabel = (c?: string | null) => labelOf(LINE_STATUS_LABEL, c, "未知")
export const limitSourceLabel = (c?: string | null) => labelOf(LIMIT_SOURCE_LABEL, c, "未知")
