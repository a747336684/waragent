/**
 * 前端投影/DTO 类型（§3.4 / §11.28）。
 *
 * 重要：这些是“前端展示投影”类型，字段为 camelCase，供组件消费；
 * 与后端 Pydantic 领域模型（snake_case，见 backend/app/domain/*.py）不是同一形状。
 * 两者之间的转换统一收敛在 src/api/normalize.ts，组件本身不做任何字段名归一化或业务重算。
 *
 * 枚举取值必须与 backend/app/domain/enums.py 保持逐字一致（契约）。
 */

export type Viewpoint = "GOD_VIEW" | "COUNTRY_VIEW"

export type TurnPhase =
	| "UPKEEP"
	| "OBSERVATION"
	| "DECISION"
	| "VALIDATION"
	| "INSUBORDINATION"
	| "DIPLOMACY"
	| "MOBILIZATION"
	| "COMBAT"
	| "AFTERMATH"
	| "NARRATION"
	| "SNAPSHOT"

export const TURN_PHASES: TurnPhase[] = [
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

export type SimulationStatus = "CREATED" | "RUNNING" | "PAUSED" | "COMPLETED" | "FAILED"

export type AgentCallStatus = "WAITING" | "GENERATING" | "PARSED" | "REPAIRING" | "COMPLETED" | "DEGRADED" | "FAILED"
export type CommandProjection = { assessment:string; strategicGoal:string; military:{action:string;targetId?:string;commitment?:number}; diplomatic:Array<{action:string;targetCountryId?:string}>; publicMessage?:string; degraded:boolean }
export type AgentCallProjection = { id:string; turn:number; countryId:string; status:AgentCallStatus; promptTokens:number; completionTokens:number; repairUsed:boolean; latencyMs:number; parseErrors:string[]; command?:CommandProjection; seat?:CourtSeat; wave?:CourtWave; courtSessionId?:string; seatOutcome?:SeatOutcome }

export type EventDomain = "DIPLOMACY" | "WAR" | "ECONOMY" | "DOMESTIC" | "INTEL" | "SYSTEM_ERROR"

export type RegionControlStatus = "NORMAL" | "CONTESTED" | "OCCUPIED"

export type MilitaryAction =
	| "MOBILIZE"
	| "REINFORCE_FRONT"
	| "FORTIFY"
	| "RECON"
	| "PROBE"
	| "ASSAULT"
	| "BREAKTHROUGH"
	| "HOLD"
	| "WITHDRAW"
	| "RAID_SUPPLY"
	| "BLOCKADE"

export type BattleOutcome =
	| "DECISIVE_ATTACKER_WIN"
	| "TACTICAL_ATTACKER_WIN"
	| "STALEMATE"
	| "ATTACK_FAILED"
	| "ATTACK_DISASTER"

export type RegionProjection = {
	id: string
	name: string
	ownerCountryId: string
	controllerCountryId: string
	controlStatus: RegionControlStatus
	terrain: string
	fortificationLevel: number
	/** 量级档位词（§11.25），可选：并非所有视角/接口都会给出。 */
	outputBand?: string
	geometry: Array<[number, number]>
	// ---- v1.1 六边形地图升级（施工规格 §25.4/§25.6）----
	// 三者均可选，向后兼容：旧场景/旧接口不返回这些字段时，前端行为不变（沿用 geometry 多边形渲染）。
	/** Region 质心所在六边形格的轴向坐标 [q, r]。 */
	hexCenter?: [number, number]
	/** 聚合前的全部六边形格子坐标，仅用于前端渲染。 */
	hexCells?: Array<[number, number]>
	/** 邻接地区 ID -> 边界地形标签列表（如“山地屏障”“海岸走廊”），仅用于文案展示。 */
	borderFeatures?: Record<string, string[]>
}

/**
 * 单个六边形格（v1.18）。对应后端 GET /state 的 hex_grid（键为 "q,r"）。
 *
 * 它是真正的格级状态：地形、实控国、驻军、补给、是否首府格都在格上，
 * 不再继承所属 Region 的地形。旧快照没有 hex_grid 时数组为空，地图自动回落到地区级渲染。
 */
export type HexCellProjection = {
	/** "q,r"，与后端 WorldState.hex_grid 的键逐字一致。 */
	key: string
	q: number
	r: number
	regionId: string
	ownerCountryId: string
	controllerCountryId: string
	terrain: string
	/** 精确驻军。COUNTRY_VIEW 下他国格子不返回真值，改用 garrisonBand。 */
	garrison?: number
	/** 他国格子的驻军档位词（§11.25）。 */
	garrisonBand?: string
	supplied: boolean
	isRegionCapital: boolean
	/** B5：仅 GOD_VIEW 或本国实控格下发的文明层最终值。 */
	civ?: CellCivProjection
}

export type FrontMarker = {
	id: string
	warId: string
	borderRegionsA: string[]
	borderRegionsB: string[]
	lastBattleResult?: BattleOutcome
}

export type BattleMarker = {
	id: string
	turn: number
	sequence: number
	frontId: string
	warId: string
	targetRegionId: string
	action: MilitaryAction | string
	outcome: BattleOutcome
}

export type CountryProjection = {
	id: string
	name: string
	color: string
	warCount: number
	primaryActionIcon?: string
	agentCallStatus?: AgentCallStatus
	/** §11.25 量级档位词（充裕/尚可/吃紧/告急） */
	treasuryBand: string
	/** §11.25 归一化档位词（很低/偏低/中等/较高/很高） */
	stabilityBand: string
	exhaustionBand: string
	/** B5：规则包开启时下发；兼容局整体缺省。 */
	civ?: CountryCivProjection
}

export type EventProjection = {
	id: string
	turn: number
	sequence: number
	domain: EventDomain
	type: string
	description: string
	actorCountryIds: string[]
	subjectIds: string[]
	numericImpact: Record<string, unknown>
	sourceCommandId?: string
	/** 仅 type === "war.battle_resolved" 时存在，从 numeric_impact 提取（§11.28 战斗标记来源）。 */
	battleId?: string
	frontId?: string
	targetRegionId?: string
	outcome?: BattleOutcome
	action?: MilitaryAction | string
}

export type EventFilters = {
	domain?: EventDomain
	type?: string
	countryId?: string
	warId?: string
	fromTurn?: number
	toTurn?: number
}

export type BattleDetail = BattleMarker & {
	attackerCountries: string[]
	defenderCountries: string[]
	controlChanged: boolean
	/** COUNTRY_VIEW 下敌方倍率整键缺失（非置空），见后端 project_battle。 */
	inputs?: Record<string, unknown>
}

export type SimulationSummary = {
	id: string
	scenarioId: string
	status: SimulationStatus
	turn: number
	maxTurns: number
	randomSeed: number
	createdAt: string
}

export type ReignGoalResultProjection = {
	countryId: string
	goalId: string
	evaluatedTurn: number
	fulfilled: boolean
	metric: string
	actual: number
	target: number
}

export type ModifierClampEventProjection = {
	eventId: string
	turn: number
	kind: string
	scopePath: string[]
	rawValue: number
	clampedValue: number
	sourceIds: string[]
}

export type StateProjection = {
	turn: number
	maxTurns: number
	/** 第二步：规则包 ID。缺省或 "" = 兼容模式（文明层关闭）。 */
	rulesetId?: string
	status: SimulationStatus
	viewpoint: Viewpoint
	countries: CountryProjection[]
	regions: RegionProjection[]
	/** v1.18：格级快照。旧接口/旧快照为空数组。 */
	hexCells: HexCellProjection[]
	fronts: FrontMarker[]
	battles: BattleMarker[]
	wars: WarSummary[]
	reignGoalResults: ReignGoalResultProjection[]
	modifierClampEvents: ModifierClampEventProjection[]
}

// ──────────────────────────────────────────── 步骤 11（Package J）新增投影类型 ──
// 与 backend/app/domain/enums.py 逐字一致（契约）。

export type WarStatus = "ACTIVE" | "CEASEFIRE" | "ENDED"

export type WarGoalType = "TAKE_REGION" | "DEFEND_ALLY" | "REPARATIONS" | "REGIME_PRESSURE"

export type TreatyType = "ALLIANCE" | "NON_AGGRESSION" | "TRADE" | "PEACE" | "CEASEFIRE"

export type ProposalStatus = "PENDING" | "ACCEPTED" | "REJECTED" | "EXPIRED"

export type GovernmentStatus = "STABLE" | "STRAINED" | "CRISIS"

export type WarGoalProjection = {
	type: WarGoalType
	targetCountryId: string
	targetRegionId?: string
	reparationsAmount?: number
}

export type WarSummary = {
	id: string
	attackers: string[]
	defenders: string[]
	casusBelli: string
	warGoals: WarGoalProjection[]
	startTurn: number
	status: WarStatus
	frontIds: string[]
	totalCasualtiesByCountry: Record<string, number>
	warScoreByCountry: Record<string, number>
	endTurn?: number
}

/** 扩展字段均可选：COUNTRY_VIEW 下后端 project_battle 只保留本方相关数据，其余键整项缺失（非置空）。 */
export type BattleDetailExtras = {
	attackerLosses?: number
	defenderLosses?: number
	combatScore?: number
	powerRatio?: number
	surpriseBonus?: number
	seededRandom?: number
	rngSeed?: number
	commitment?: number
}

export type WarDetail = WarSummary & { battles: Array<BattleDetail & BattleDetailExtras> }

export type FrontDetail = FrontMarker & {
	sideACountries: string[]
	sideBCountries: string[]
	deploymentByCountry: Record<string, number>
	supplyByCountry: Record<string, number>
	entrenchmentByCountry: Record<string, number>
	readinessByCountry: Record<string, number>
	moraleByCountry: Record<string, number>
}

export type AgreementProjection = {
	id: string
	type: TreatyType
	parties: string[]
	startTurn: number
	endTurn?: number
	active: boolean
}

export type ProposalProjection = {
	id: string
	type: string
	sender: string
	recipients: string[]
	status: ProposalStatus
	createdTurn: number
	expiresTurn: number
	isSecret: boolean
}

export type CountryDetail = CountryProjection & {
	incomePerTurn: number
	foodStock: number
	manpowerAvailable: number | string
	manpowerMobilized: number | string
	militaryQuality: number
	logisticsCapacity: number
	capitalRegionId: string
	governmentStatus: GovernmentStatus
	diplomaticReputationBand: string
	personaRiskTolerance: number
	personaDiplomaticStyle: string
	personaAggression: number
	personaHonorCommitments: number
	// v1.14：长期目标 / 红线 → 建议事项 / 不建议的事项（全局统一，每国完整下发）。
	advisories: string[]
	discouragedActions: string[]
	readiness: number
	morale: number
	treasuryExact?: number | string
	agreements: AgreementProjection[]
	proposals: ProposalProjection[]
	fronts: FrontDetail[]
	/** 第二步：文明层投影。兼容模式下**整体缺省**（不是空对象）。 */
	civ?: CountryCivProjection
}

// ──────────────────────────── Commit 9（court-ui）朝议投影类型 ──
// 与 backend/app/domain/court*.py + app/api/_projections.py 逐字一致（契约）。
// 后端 project_court_minute 以 CourtMinute.model_dump(mode="json") 为底，字段为 snake_case；
// 统一在 src/api/normalize.ts 转 camelCase，组件本身不做字段名归一。

export type CourtSeat =
	| "WAR_MINISTER"
	| "FINANCE_MINISTER"
	| "FOREIGN_MINISTER"
	| "INTERIOR_MINISTER"
	| "MONARCH"

/** 五席固定顺序，与后端 COURT_SEAT_ORDER 逐字一致。 */
export const COURT_SEAT_ORDER: CourtSeat[] = [
	"WAR_MINISTER",
	"FINANCE_MINISTER",
	"FOREIGN_MINISTER",
	"INTERIOR_MINISTER",
	"MONARCH",
]

/** 四位大臣（不含君主）。纪要第一段只列这四席。 */
export const MINISTER_SEATS: CourtSeat[] = COURT_SEAT_ORDER.filter((s) => s !== "MONARCH")

export type CourtWave = "LIMITS" | "REQUESTS" | "RULING"
export type SeatOutcome = "COMPLETED" | "REPAIRED" | "SICK" | "DEGRADED"
export type RulingDisposition = "ADOPTED" | "PARTIAL" | "REJECTED" | "UNSTATED"
export type PredictionStatus = "PENDING" | "HIT" | "MISS" | "INDETERMINATE" | "VOIDED"
export type ReplacementReason = "LOSS_OF_TRUST" | "TENURE_EXPIRED" | "COUP" | "SUCCESSION"
export type DeviationKind =
	| "WAR_OVERCOMMIT"
	| "FINANCE_UNDERFUND"
	| "FOREIGN_SOFTEN"
	| "INTERIOR_UNDERMOBILIZE"
export type LimitSource = "MEMO" | "DEGRADED_STOCK" | "UNKNOWN"
export type LineStatus = "WITHIN" | "OVER" | "UNKNOWN"
export type AdvisoryLine =
	| "FINANCE_GOLD"
	| "FINANCE_MANPOWER"
	| "FINANCE_FOOD"
	| "INTERIOR_MANPOWER"
	| "INTERIOR_STABILITY"

/** 纪要第一段：单席奏报摘要。 */
export type MemoSummaryProjection = {
	seat: CourtSeat
	outcome: SeatOutcome
	/** 称病席位没有急迫度，后端给 null，此处为 undefined——不得伪造 0。 */
	urgency?: number
	stance: string
	assessment: string
	requestOrLimitLines: string[]
	riskIfIgnored: string
	toMonarch: string
	normalizationWarnings: string[]
}

/** 纪要第二段：两条线。值缺失表示未知，展示时必须写「未知」而不是 0。 */
export type AdvisoryLimitsProjection = {
	financeGold?: number
	financeManpower?: number
	financeFood?: number
	financeSource: LimitSource
	interiorManpower?: number
	interiorSource: LimitSource
	stabilityCost?: number
	stabilityCostSource: LimitSource
}

/** 纪要第三段：君主裁断。 */
export type CourtRulingSummaryProjection = {
	dispositions: Record<string, RulingDisposition>
	officialCommandId: string
	reason: string
	reasonTruncated: boolean
	validationRepairUsed: boolean
	holdDowngraded: boolean
}

/** 纪要第四段之一：单条额度线的比对结果。 */
export type LineBreachProjection = {
	line: AdvisoryLine
	status: LineStatus
	machineValue: number
	threshold?: number
	thresholdSource: LimitSource
	delta: number
	actionIds: string[]
}

export type AdvisoryLineReportProjection = {
	countryId: string
	turn: number
	projected: LineBreachProjection[]
	actual: LineBreachProjection[]
}

/**
 * 纪要第四段之二：阳奉阴违痕迹。
 *
 * 硬约束：后端 project_court_minute 已剔除 rng_seed / rng_roll（§14.1 / D-84），
 * 因此本类型**不得**声明这两个字段；缺了它们，将来也没人能把骰子点数渲染出去。
 */
export type ExecutionDeviationProjection = {
	seat: CourtSeat
	kind: DeviationKind
	triggered: boolean
	applied: boolean
	reasonCode: string
	before: string
	after: string
}

/** 纪要第五段之一：信任回读（后端已把信任浮点换成档位）。 */
export type TrustReadbackProjection = {
	seat: CourtSeat
	turn: number
	predictionId: string
	status: PredictionStatus
	evidenceEventIds: string[]
	trustBeforeBand: string
	trustAfterBand: string
	trustDirection: string
	summary: string
}

/**
 * 纪要第五段之二：人事更替。
 *
 * 后端载荷里还有一个 trust_after_reset（换人后的信任初值真值），本类型故意不声明：
 * 与 D-83「只给档位不给浮点」同一口径，类型层白名单比注释可靠。
 */
export type ReplacementRecordProjection = {
	seat: CourtSeat
	reason: ReplacementReason
	turn: number
	outgoingPersonId: string
	incomingPersonId: string
	outgoingTenureTurns: number
	invalidatedPredictionIds: string[]
}

/** GET /court-minutes 的单条纪要（§12.1 固定五段）。 */
export type CourtMinuteProjection = {
	id: string
	simulationId: string
	turn: number
	countryId: string
	sessionId: string
	memoSummaries: MemoSummaryProjection[]
	advisoryLines: AdvisoryLimitsProjection
	/** 后端附送的人读行；前端不重写「未知不能写成 0」的规则。 */
	advisoryLineTexts: string[]
	ruling: CourtRulingSummaryProjection
	lineReport: AdvisoryLineReportProjection
	deviations: ExecutionDeviationProjection[]
	/** D-215：终局目标结果属于第四段，不新增第六段。 */
	reignGoalResultLine: string
	readbacks: TrustReadbackProjection[]
	replacements: ReplacementRecordProjection[]
	createdAt: string
}

/** GET /court-state 里单席的玩家安全投影（只有档位，没有信任真值）。 */
export type CourtSeatStateProjection = {
	seat: CourtSeat
	incumbentName: string
	trustBand: string
	tenureTurns: number
	lastReadback?: TrustReadbackProjection
}

export type CourtStateProjection = {
	countryId: string
	schemaVersion: number
	seats: CourtSeatStateProjection[]
}

/** GET /court-state 恒为此形状（D-85：带国家过滤时也不变形，只是列表长度为 1）。 */
export type CourtStateResponse = {
	turn: number
	countries: CourtStateProjection[]
}

// ─────────────────────── 第二步 Commit B0（court-civ-view-scaffold）文明层脚手架 ──
// 与 backend/app/domain/enums.py 的「第二步 · 文明层新枚举」块逐字一致（契约）。
// 校验在 tests/unit/courtCivScaffold.test.ts：它直接读 enums.py 逐字比对。
//
// 【B 侧枚举不在此列】时代 ID 取 tech.yaml 的 eras[].id、国策轴 ID 取 policy.yaml 的
// axes[].id，LedgerKind 住 domain/relations_ledger.py——它们由规则包定义，做成联合类型
// 等于把第三条时间线锁在门外。所以下面的 eraId / rulesetId 一律是 string。

export type YieldType = "FOOD" | "INDUSTRY" | "GOLD" | "STRATEGIC"

export type StrategicResource =
	| "IRON"
	| "HORSE"
	| "SALT"
	| "TIMBER"
	| "COAL"
	| "OIL"
	| "URANIUM"

export type FacilityKind = "GRANARY" | "WORKSHOP" | "FORTRESS" | "ROAD" | "MARKET"

export type WorksStatus =
	| "QUEUED"
	| "IN_PROGRESS"
	| "COMPLETED"
	| "CANCELLED"
	| "BLOCKED"

/** 贸易路线状态。**没有 BLOCKED 这一档**——那是 WorksStatus 的成员，别混。 */
export type RouteStatus = "OPEN" | "BLOCKADED" | "SEVERED"

export type MigrationCause =
	| "GROWTH"
	| "STARVATION"
	| "WAR_LOSS"
	| "FLIGHT"
	| "CONSCRIPTION"

/**
 * 术语投影（机制 15）。
 *
 * `resolvedFrom` 必须上行到前端：兜底不是错误，但也不能静默。当它不是
 * `"LEXICON"` 时，`term` 可能是内置中文名、也可能就是术语键本身。
 * 后端实现见 backend/app/agents/lexicon.py（同一套三档兜底链）。
 */
export type CivTermProjection = {
	key: string
	term: string
	resolvedFrom: "LEXICON" | "BUILTIN" | "KEY"
}

export type CivTechProjection = {
	techId: string
	term: CivTermProjection
	completed: boolean
	isFocus: boolean
	progressPoints: number
	costPoints?: number
}

export type CivWorksProjection = {
	orderId: string
	facility: FacilityKind
	facilityTerm: CivTermProjection
	cellKey: string
	priority: number
	status: WorksStatus
	progress: number
	blockedReason: string
}

export type CivPolicyAxisProjection = {
	axisId: string
	axisTerm: CivTermProjection
	optionId: string
	optionTerm: CivTermProjection
	changedTurn: number
}

export type CivLegacyProjection = {
	legacyId: string
	term: CivTermProjection
	turn: number
	note: string
}

export type CivLedgerEntryProjection = {
	entryId: string
	kind: string
	cause: string
	fromCountryId: string
	toCountryId: string
	openedTurn: number
	dueTurn?: number
	settledTurn?: number
	weight: number
	summary: string
	archived: boolean
}

export type CivTradeRouteProjection = {
	routeId: string
	pairKey: string
	status: RouteStatus
	pathCellKeys: string[]
	baseValue: number
	blockedBy: string[]
}

export type CivBlockadeProjection = {
	routeId?: string
	cellKey: string
	byCountryId: string
	turn: number
}

export type CivCellSummaryProjection = {
	cellCount: number
	population: number
	facilityCount: number
}

export type CellCivProjection = {
	baseYields: { food: number; industry: number; gold: number }
	resource?: StrategicResource
	facilitySlots: number
	facilities: FacilityKind[]
	facilityTerms: CivTermProjection[]
	population: number
	unrest: number
}

/**
 * 国级文明层投影。**全字段可缺省**：兼容模式（rulesetId 为空）下后端不下发
 * 任何一项，前端必须能在全部缺失时正常渲染。
 *
 * B0 只声明形状，**不**动 src/api/normalize.ts：那里不加字段，缺失就保持
 * `undefined`，兼容模式的输出才能保持逐字不变。字段由 B2–B4 逐个接线。
 */
export type CountryCivProjection = {
	rulesetId?: string
	/** 时代 ID（规则包 tech.yaml 的 eras[].id，不做枚举）。B2 接线。 */
	eraId?: string
	/** 时代的可读称谓，走 lexicon 兜底链。B2 接线。 */
	eraTerm?: CivTermProjection
	/** 待建队列长度。B 不重算进度，只展示后端给的数。 */
	worksQueuedCount?: number
	/** 研发占比 0.00–1.00（T 回合定、T+1 生效）。B2 接线。 */
	researchShare?: number
	/** 国策各轴当前选项的称谓。B3 接线。 */
	policyAxisTerms?: CivTermProjection[]
	/** 邦交账条目数（账从不删，上限只是警告阀值）。B4 接线。 */
	ledgerEntryCount?: number
	techs?: CivTechProjection[]
	worksQueue?: CivWorksProjection[]
	policyAxes?: CivPolicyAxisProjection[]
	legacies?: CivLegacyProjection[]
	ledgerEntries?: CivLedgerEntryProjection[]
	tradeRoutes?: CivTradeRouteProjection[]
	blockades?: CivBlockadeProjection[]
	cellSummary?: CivCellSummaryProjection
	reignGoal?: { goalId: string; statedTurn: number; fulfilled?: boolean }
	reignGoalResult?: ReignGoalResultProjection
}
