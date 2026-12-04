/**
 * 后端 snake_case Pydantic 投影（GET /state, /events, /simulations/*）-> 前端 camelCase
 * 展示投影（types.ts）的归一化层。不在组件内做字段名转换，统一收敛于此处。
 *
 * §11.25 档位词映射表与后端 app/api/_projections.py 的 _unit_band 保持逐字一致（契约）。
 * treasury 为量级字段，需要 baseline 才能映射到充裕/尚可/吃紧/告急；当前 GET /state 尚未返回
 * baseline 字段，故本模块在首次看到某国家时缓存其初始国库作为 baseline（仅存在于内存，刷新页面后重置）。
 * 后续步骤建议后端直接返回 treasury_band 以消除这个前端启帏式假设（见 STEP_10_REPORT.md 遗留项）。
 */
import type {
	AgentCallProjection,
	BattleMarker,
	CellCivProjection,
	CountryCivProjection,
	CountryProjection,
	EventDomain,
	EventProjection,
	FrontMarker,
	HexCellProjection,
	RegionProjection,
	SimulationStatus,
	SimulationSummary,
	StateProjection,
	Viewpoint,
} from "../types"

type RawRecord = Record<string, unknown>

function str(v: unknown, fallback = ""): string {
	return typeof v === "string" ? v : fallback
}
function num(v: unknown, fallback = 0): number {
	return typeof v === "number" ? v : fallback
}
function arr<T = unknown>(v: unknown): T[] {
	return Array.isArray(v) ? (v as T[]) : []
}

function normalizeCivTerm(raw: unknown): import("../types").CivTermProjection {
	const value = (raw && typeof raw === "object" ? raw : {}) as RawRecord
	return {
		key: str(value.key),
		term: str(value.term, str(value.key)),
		resolvedFrom: str(value.resolved_from, "KEY") as import("../types").CivTermProjection["resolvedFrom"],
	}
}

function normalizeCountryCiv(raw: RawRecord): CountryCivProjection {
	const eraTerm = raw.era_term && typeof raw.era_term === "object"
		? normalizeCivTerm(raw.era_term)
		: undefined
	const goal = raw.reign_goal && typeof raw.reign_goal === "object"
		? raw.reign_goal as RawRecord
		: undefined
	const goalResult = raw.reign_goal_result && typeof raw.reign_goal_result === "object"
		? raw.reign_goal_result as RawRecord
		: undefined
	return {
		rulesetId: raw.ruleset_id ? str(raw.ruleset_id) : undefined,
		eraId: raw.era_id ? str(raw.era_id) : undefined,
		eraTerm,
		worksQueuedCount: typeof raw.works_queued_count === "number" ? raw.works_queued_count : undefined,
		researchShare: typeof raw.research_share === "number" ? raw.research_share : undefined,
		policyAxisTerms: arr<RawRecord>(raw.policy_axis_terms).map(normalizeCivTerm),
		ledgerEntryCount: typeof raw.ledger_entry_count === "number" ? raw.ledger_entry_count : undefined,
		techs: arr<RawRecord>(raw.techs).map((item) => ({
			techId: str(item.tech_id),
			term: normalizeCivTerm(item.term),
			completed: item.completed === true,
			isFocus: item.is_focus === true,
			progressPoints: num(item.progress_points),
			costPoints: typeof item.cost_points === "number" ? item.cost_points : undefined,
		})),
		worksQueue: arr<RawRecord>(raw.works_queue).map((item) => ({
			orderId: str(item.order_id),
			facility: str(item.facility) as import("../types").FacilityKind,
			facilityTerm: normalizeCivTerm(item.facility_term),
			cellKey: str(item.cell_key),
			priority: num(item.priority),
			status: str(item.status) as import("../types").WorksStatus,
			progress: num(item.progress),
			blockedReason: str(item.blocked_reason),
		})),
		policyAxes: arr<RawRecord>(raw.policy_axes).map((item) => ({
			axisId: str(item.axis_id),
			axisTerm: normalizeCivTerm(item.axis_term),
			optionId: str(item.option_id),
			optionTerm: normalizeCivTerm(item.option_term),
			changedTurn: num(item.changed_turn),
		})),
		legacies: arr<RawRecord>(raw.legacies).map((item) => ({
			legacyId: str(item.legacy_id),
			term: normalizeCivTerm(item.term),
			turn: num(item.turn),
			note: str(item.note),
		})),
		ledgerEntries: arr<RawRecord>(raw.ledger_entries).map((item) => ({
			entryId: str(item.entry_id),
			kind: str(item.kind),
			cause: str(item.cause),
			fromCountryId: str(item.from_country_id),
			toCountryId: str(item.to_country_id),
			openedTurn: num(item.opened_turn),
			dueTurn: typeof item.due_turn === "number" ? item.due_turn : undefined,
			settledTurn: typeof item.settled_turn === "number" ? item.settled_turn : undefined,
			weight: num(item.weight),
			summary: str(item.summary),
			archived: item.archived === true,
		})),
		tradeRoutes: arr<RawRecord>(raw.trade_routes).map((item) => ({
			routeId: str(item.route_id),
			pairKey: str(item.pair_key),
			status: str(item.status) as import("../types").RouteStatus,
			pathCellKeys: arr<string>(item.path_cell_keys),
			baseValue: num(item.base_value),
			blockedBy: arr<string>(item.blocked_by),
		})),
		blockades: arr<RawRecord>(raw.blockades).map((item) => ({
			routeId: item.route_id ? str(item.route_id) : undefined,
			cellKey: str(item.cell_key),
			byCountryId: str(item.by_country_id),
			turn: num(item.turn),
		})),
		cellSummary: raw.cell_summary && typeof raw.cell_summary === "object" ? {
			cellCount: num((raw.cell_summary as RawRecord).cell_count),
			population: num((raw.cell_summary as RawRecord).population),
			facilityCount: num((raw.cell_summary as RawRecord).facility_count),
		} : undefined,
		reignGoal: goal ? {
			goalId: str(goal.goal_id),
			statedTurn: num(goal.stated_turn),
			fulfilled: typeof goal.fulfilled === "boolean" ? goal.fulfilled : undefined,
		} : undefined,
		reignGoalResult: goalResult ? {
			countryId: str(goalResult.country_id),
			goalId: str(goalResult.goal_id),
			evaluatedTurn: num(goalResult.evaluated_turn),
			fulfilled: goalResult.fulfilled === true,
			metric: str(goalResult.metric),
			actual: num(goalResult.actual),
			target: num(goalResult.target),
		} : undefined,
	}
}

function normalizeCellCiv(raw: RawRecord): CellCivProjection {
	const yields = (raw.base_yields ?? {}) as RawRecord
	return {
		baseYields: { food: num(yields.food), industry: num(yields.industry), gold: num(yields.gold) },
		resource: raw.resource ? str(raw.resource) as import("../types").StrategicResource : undefined,
		facilitySlots: num(raw.facility_slots),
		facilities: arr<string>(raw.facilities) as import("../types").FacilityKind[],
		facilityTerms: arr<RawRecord>(raw.facility_terms).map(normalizeCivTerm),
		population: num(raw.population),
		unrest: num(raw.unrest),
	}
}

// ──────────────────────────────────────────── §11.25 档位词映射（与后端 _unit_band 逐字一致） ──
export function unitBand(v: number): string {
	if (v < 0.25) return "很低"
	if (v < 0.45) return "偏低"
	if (v < 0.65) return "中等"
	if (v < 0.85) return "较高"
	return "很高"
}

// 与后端 _magnitude_band 逐字一致：需要 baseline（本模块存在时使用首次观测值作为近似 baseline）。
export function magnitudeBand(v: number, baseline: number): string {
	if (baseline <= 0) return "未知"
	const ratio = v / baseline
	if (ratio >= 1.5) return "充裕"
	if (ratio >= 0.8) return "尚可"
	if (ratio >= 0.4) return "吃紧"
	return "告急"
}

// simId -> countryId -> baseline treasury value.
const _treasuryCache = new Map<string, Map<string, number>>()

/** 切换模拟时清除旧缓存，避免跨模拟 baseline 污染。 */
export function clearTreasuryBaselineCache(simId: string): void {
	_treasuryCache.delete(simId)
}

function treasuryBandFor(countryId: string, treasury: number, simId = "default"): string {
	if (!_treasuryCache.has(simId)) _treasuryCache.set(simId, new Map())
	const m = _treasuryCache.get(simId)!
	if (!m.has(countryId)) m.set(countryId, treasury > 0 ? treasury : 1)
	return magnitudeBand(treasury, m.get(countryId)!)
}

const ACTION_ICON: Record<string, string> = {
	MOBILIZE: "\u{1F4E3}",
	REINFORCE_FRONT: "\u{1F6E1}\uFE0F",
	FORTIFY: "\u{1F3F0}",
	RECON: "\u{1F50D}",
	PROBE: "\u2694\uFE0F",
	ASSAULT: "\u{1F4A5}",
	BREAKTHROUGH: "\u{1F680}",
	HOLD: "\u{1F6E1}",
	WITHDRAW: "\u21A9\uFE0F",
	RAID_SUPPLY: "\u{1F525}",
}

function normalizeCountry(raw: RawRecord, warCountByCountry: Map<string, number>): CountryProjection {
	const id = str(raw.id)
	const stability = num(raw.stability)
	const warExhaustion = num(raw.war_exhaustion)
	const treasury = num(raw.treasury)
	const civ = raw.civ && typeof raw.civ === "object"
		? normalizeCountryCiv(raw.civ as RawRecord)
		: undefined
	return {
		id,
		name: str(raw.name, id),
		color: str(raw.color, "#999999"),
		warCount: warCountByCountry.get(id) ?? 0,
		primaryActionIcon: undefined,
		agentCallStatus: undefined,
		treasuryBand: treasuryBandFor(id, treasury),
		stabilityBand: unitBand(stability),
		exhaustionBand: unitBand(warExhaustion),
		civ,
	}
}

function isBorderFeaturesRecord(v: unknown): v is Record<string, string[]> {
	return typeof v === "object" && v !== null && !Array.isArray(v)
}

function normalizeRegion(raw: RawRecord): RegionProjection {
	const geometryRaw = arr<number[]>(raw.geometry)
	const hexCenterRaw = arr<number>(raw.hex_center)
	const hexCellsRaw = arr<number[]>(raw.hex_cells)
	return {
		id: str(raw.id),
		name: str(raw.name, str(raw.id)),
		ownerCountryId: str(raw.owner_country_id),
		controllerCountryId: str(raw.controller_country_id, str(raw.owner_country_id)),
		controlStatus: str(raw.control_status, "NORMAL") as RegionProjection["controlStatus"],
		terrain: str(raw.terrain),
		fortificationLevel: num(raw.fortification_level),
		outputBand: undefined,
		geometry: geometryRaw.map((pt) => [num(pt?.[0]), num(pt?.[1])] as [number, number]),
		// v1.1 六边形地图升级（§25.4/§25.6）：三者均可选，旧接口不返回时恒为 undefined，不影响现有字段。
		hexCenter: hexCenterRaw.length === 2 ? ([num(hexCenterRaw[0]), num(hexCenterRaw[1])] as [number, number]) : undefined,
		hexCells: hexCellsRaw.length > 0
			? hexCellsRaw.map((c) => [num(c?.[0]), num(c?.[1])] as [number, number])
			: undefined,
		borderFeatures: isBorderFeaturesRecord(raw.border_features) ? raw.border_features : undefined,
	}
}

/**
 * v1.18：格级快照。后端 hex_grid 是 "q,r" -> HexCell 的字典，这里展平为数组并把键带上。
 * COUNTRY_VIEW 下他国格子无 garrison 只有 garrison_band，两者均为可选。
 */
function normalizeHexCell(key: string, raw: RawRecord): HexCellProjection {
	return {
		key,
		q: num(raw.q),
		r: num(raw.r),
		regionId: str(raw.region_id),
		ownerCountryId: str(raw.owner_country_id),
		controllerCountryId: str(raw.controller_country_id, str(raw.owner_country_id)),
		terrain: str(raw.terrain),
		garrison: typeof raw.garrison === "number" ? raw.garrison : undefined,
		garrisonBand: typeof raw.garrison_band === "string" ? raw.garrison_band : undefined,
		supplied: raw.supplied !== false,
		isRegionCapital: raw.is_region_capital === true,
		civ: raw.civ && typeof raw.civ === "object"
			? normalizeCellCiv(raw.civ as RawRecord)
			: undefined,
	}
}

function normalizeFront(raw: RawRecord): FrontMarker {
	return {
		id: str(raw.id),
		warId: str(raw.war_id),
		borderRegionsA: arr<string>(raw.border_regions_a),
		borderRegionsB: arr<string>(raw.border_regions_b),
		lastBattleResult: raw.last_battle_result ? (str(raw.last_battle_result) as FrontMarker["lastBattleResult"]) : undefined,
	}
}

/** type === "war.battle_resolved" 时，从 numeric_impact 中提取战斗相关字段（§11.28 战斗标记来源）。 */
export function normalizeEvent(raw: RawRecord): EventProjection {
	const type = str(raw.type)
	const isBattle = type === "war.battle_resolved"
	const impact = (raw.numeric_impact ?? {}) as RawRecord
	return {
		id: str(raw.id),
		turn: num(raw.turn),
		sequence: num(raw.sequence),
		domain: str(raw.domain) as EventDomain,
		type,
		description: str(raw.description),
		actorCountryIds: arr<string>(raw.actor_country_ids),
		subjectIds: arr<string>(raw.subject_ids),
		numericImpact: impact,
		sourceCommandId: raw.source_command_id ? str(raw.source_command_id) : undefined,
		battleId: isBattle ? str(impact.battle_id, str(raw.id)) : undefined,
		frontId: isBattle ? str(impact.front_id) : undefined,
		targetRegionId: isBattle ? str(impact.region_id) : undefined,
		outcome: isBattle ? (str(impact.outcome) as EventProjection["outcome"]) : undefined,
		action: isBattle ? str(impact.action) : undefined,
	}
}

/** 从已归一化的事件列表中提取本回合的战斗标记，供 WorldMap 使用。 */
export function deriveBattlesFromEvents(events: EventProjection[], turn: number): BattleMarker[] {
	return events
		.filter((e) => e.type === "war.battle_resolved" && e.turn === turn && e.battleId)
		.map((e) => ({
			id: e.battleId!,
			turn: e.turn,
			sequence: e.sequence,
			frontId: e.frontId ?? "",
			warId: e.subjectIds.find((s) => s.startsWith("war_")) ?? "",
			targetRegionId: e.targetRegionId ?? "",
			action: e.action ?? "",
			outcome: (e.outcome ?? "STALEMATE") as BattleMarker["outcome"],
		}))
}

export function normalizeEvents(rawEvents: unknown): EventProjection[] {
	return arr<RawRecord>(rawEvents).map(normalizeEvent)
}

export function normalizeSimulationSummary(raw: RawRecord): SimulationSummary {
	return {
		id: str(raw.id),
		scenarioId: str(raw.scenario_id),
		status: str(raw.status, "CREATED") as SimulationStatus,
		turn: num(raw.current_turn),
		maxTurns: num(raw.max_turns, 50),
		randomSeed: num(raw.random_seed),
		createdAt: str(raw.created_at),
	}
}

/**
 * 将 GET /state 原始返回体（{simulation, countries, regions, wars, fronts, viewpoint}）
 * 转为 StateProjection。battles 由调用方传入同步获取到的事件列表推导（battlesFromEvents），
 * 因为后端当前未在 /state 中直接返回战斗列表。
 */
export function normalizeState(raw: RawRecord, eventsForBattles: EventProjection[] = []): StateProjection {
	const sim = (raw.simulation ?? {}) as RawRecord
	const warsRaw = (raw.wars ?? {}) as Record<string, RawRecord>
	const warCountByCountry = new Map<string, number>()
	for (const war of Object.values(warsRaw)) {
		const participants = [...arr<string>(war.attackers), ...arr<string>(war.defenders)]
		for (const cid of participants) {
			warCountByCountry.set(cid, (warCountByCountry.get(cid) ?? 0) + 1)
		}
	}
	const countriesRaw = (raw.countries ?? {}) as Record<string, RawRecord>
	const regionsRaw = (raw.regions ?? {}) as Record<string, RawRecord>
	const frontsRaw = (raw.fronts ?? {}) as Record<string, RawRecord>
	const hexGridRaw = (raw.hex_grid ?? {}) as Record<string, RawRecord>
	const goalResults = arr<RawRecord>(raw.reign_goal_results).map((item) => ({
		countryId: str(item.country_id), goalId: str(item.goal_id),
		evaluatedTurn: num(item.evaluated_turn), fulfilled: item.fulfilled === true,
		metric: str(item.metric), actual: num(item.actual), target: num(item.target),
	}))
	const clampEvents = arr<RawRecord>(raw.modifier_clamp_events).map((item) => ({
		eventId: str(item.event_id), turn: num(item.turn), kind: str(item.kind),
		scopePath: arr<string>(item.scope_path), rawValue: num(item.raw_value),
		clampedValue: num(item.clamped_value), sourceIds: arr<string>(item.source_ids),
	}))
	return {
		turn: num(sim.current_turn),
		maxTurns: num(sim.max_turns, 50),
		status: str(sim.status, "CREATED") as SimulationStatus,
		viewpoint: str(raw.viewpoint, "GOD_VIEW") as Viewpoint,
		countries: Object.values(countriesRaw).map((c) => normalizeCountry(c, warCountByCountry)),
		regions: Object.values(regionsRaw).map(normalizeRegion),
		hexCells: Object.entries(hexGridRaw).map(([key, cell]) => normalizeHexCell(key, cell)),
		fronts: Object.values(frontsRaw).map(normalizeFront),
		battles: deriveBattlesFromEvents(eventsForBattles, num(sim.current_turn)),
		wars: Object.values(warsRaw).map(normalizeWarSummary),
		reignGoalResults: goalResults,
		modifierClampEvents: clampEvents,
	}
}

/**
 * v1.35.2：主军事动作现在是 1~3 个的数组。展示用图标取第一组（主动作），
 * 同时兼容旧存档里的单对象写法；两者都取不到时返回 undefined（而不是默认 HOLD），
 * 避免所有国家都被画成同一个盾。
 */
export function primaryMilitaryAction(military: unknown): string | undefined {
	const first = Array.isArray(military) ? military[0] : military
	if (!first || typeof first !== "object") return undefined
	const action = (first as RawRecord).action
	return typeof action === "string" && action !== "" ? action : undefined
}

export function actionIconForRaw(action: string | undefined): string | undefined {
	return action ? ACTION_ICON[action] : undefined
}
export function normalizeAgentCall(raw: RawRecord): AgentCallProjection {
	const c = raw.command && typeof raw.command === "object" ? raw.command as RawRecord : undefined
	// v1.35.2：主军事动作已改为数组（每回合 1~3 个）。旧代码直接把 c.military 当对象读，
	// 数组上取 .action 永远是 undefined，于是全部回退成默认值 HOLD，前端图标就全变成了一个盾。
	// 这里取第一组作为展示用的“主动作”，同时保留对旧存档（单对象）的兼容。
	const mList = Array.isArray(c?.military) ? (c!.military as RawRecord[]) : undefined
	const m: RawRecord = mList
		? ((mList[0] && typeof mList[0] === "object" ? mList[0] : {}) as RawRecord)
		: (c?.military && typeof c.military === "object" ? c.military as RawRecord : {})
	return { id:str(raw.id), turn:num(raw.turn), countryId:str(raw.country_id), status:str(raw.status,"WAITING") as AgentCallProjection["status"], promptTokens:num(raw.prompt_tokens), completionTokens:num(raw.completion_tokens), repairUsed:raw.repair_used===true, latencyMs:num(raw.latency_ms), parseErrors:arr<string>(raw.parse_errors), seat:optCode<CourtSeat>(raw.seat), wave:optCode<CourtWave>(raw.wave), courtSessionId:raw.court_session_id?str(raw.court_session_id):undefined, seatOutcome:optCode<SeatOutcome>(raw.seat_outcome), command:c?{assessment:str(c.assessment),strategicGoal:str(c.strategic_goal),military:{action:str(m.action,"HOLD"),targetId:m.target_id?str(m.target_id):undefined,commitment:typeof m.commitment==="number"?m.commitment:undefined},diplomatic:arr<RawRecord>(c.diplomatic).map(d=>({action:str(d.action),targetCountryId:d.target_country_id?str(d.target_country_id):undefined})),publicMessage:c.public_message?str(c.public_message):undefined,degraded:c.degraded===true}:undefined }
}

// ──────────────────────────────────────────── 步骤 11（Package J）新增归一化函数 ──
import type {
	AgreementProjection,
	BattleDetail,
	CountryDetail,
	FrontDetail,
	GovernmentStatus,
	ProposalProjection,
	ProposalStatus,
	TreatyType,
	WarDetail,
	WarGoalProjection,
	WarGoalType,
	WarStatus,
	WarSummary,
} from "../types"

export function normalizeWarGoal(raw: RawRecord): WarGoalProjection {
	return {
		type: str(raw.type) as WarGoalType,
		targetCountryId: str(raw.target_country_id),
		targetRegionId: raw.target_region_id ? str(raw.target_region_id) : undefined,
		reparationsAmount: typeof raw.reparations_amount === "number" ? raw.reparations_amount : undefined,
	}
}

export function normalizeWarSummary(raw: RawRecord): WarSummary {
	return {
		id: str(raw.id),
		attackers: arr<string>(raw.attackers),
		defenders: arr<string>(raw.defenders),
		casusBelli: str(raw.casus_belli),
		warGoals: arr<RawRecord>(raw.war_goals).map(normalizeWarGoal),
		startTurn: num(raw.start_turn),
		status: str(raw.status, "ACTIVE") as WarStatus,
		frontIds: arr<string>(raw.front_ids),
		totalCasualtiesByCountry: (raw.total_casualties_by_country ?? {}) as Record<string, number>,
		warScoreByCountry: (raw.war_score_by_country ?? {}) as Record<string, number>,
		endTurn: typeof raw.end_turn === "number" ? raw.end_turn : undefined,
	}
}

/**
 * 战斗完整投影。inputs 键名保留与后端 BattleInputs 一致的 snake_case（不重命名），由
 * BattleBreakdown 自行查表显示名。COUNTRY_VIEW 下后端 project_battle 只保留本方键，缺失的键不会出现在 raw.inputs 中，
 * 本函数不补全任何缺失键（硬约束：整项隐藏而非置空）。
 */
export function normalizeBattleFull(raw: RawRecord): BattleDetail {
	const inputsRaw = raw.inputs
	return {
		id: str(raw.id),
		turn: num(raw.turn),
		sequence: num(raw.sequence),
		frontId: str(raw.front_id),
		warId: str(raw.war_id),
		targetRegionId: str(raw.target_region_id),
		action: str(raw.action) as BattleDetail["action"],
		outcome: str(raw.outcome, "STALEMATE") as BattleDetail["outcome"],
		attackerCountries: arr<string>(raw.attacker_countries),
		defenderCountries: arr<string>(raw.defender_countries),
		controlChanged: raw.control_changed === true,
		attackerLosses: typeof raw.attacker_losses === "number" ? raw.attacker_losses : undefined,
		defenderLosses: typeof raw.defender_losses === "number" ? raw.defender_losses : undefined,
		combatScore: typeof raw.combat_score === "number" ? raw.combat_score : undefined,
		powerRatio: typeof raw.power_ratio === "number" ? raw.power_ratio : undefined,
		surpriseBonus: typeof raw.surprise_bonus === "number" ? raw.surprise_bonus : undefined,
		seededRandom: typeof raw.seeded_random === "number" ? raw.seeded_random : undefined,
		rngSeed: typeof raw.rng_seed === "number" ? raw.rng_seed : undefined,
		commitment: typeof raw.commitment === "number" ? raw.commitment : undefined,
		inputs: inputsRaw && typeof inputsRaw === "object" ? (inputsRaw as Record<string, unknown>) : undefined,
	} as BattleDetail
}

export function normalizeWarDetail(raw: RawRecord): WarDetail {
	const summary = normalizeWarSummary(raw)
	return { ...summary, battles: arr<RawRecord>(raw.battles).map(normalizeBattleFull) as WarDetail["battles"] }
}

export function normalizeAgreement(raw: RawRecord): AgreementProjection {
	return {
		id: str(raw.id),
		type: str(raw.type) as TreatyType,
		parties: arr<string>(raw.parties),
		startTurn: num(raw.start_turn),
		endTurn: typeof raw.end_turn === "number" ? raw.end_turn : undefined,
		active: raw.active !== false,
	}
}

export function normalizeProposal(raw: RawRecord): ProposalProjection {
	return {
		id: str(raw.id),
		type: str(raw.type),
		sender: str(raw.sender),
		recipients: arr<string>(raw.recipients),
		status: str(raw.status, "PENDING") as ProposalStatus,
		createdTurn: num(raw.created_turn),
		expiresTurn: num(raw.expires_turn),
		isSecret: raw.is_secret === true,
	}
}

export function normalizeFrontDetail(raw: RawRecord): FrontDetail {
	return {
		id: str(raw.id),
		warId: str(raw.war_id),
		borderRegionsA: arr<string>(raw.border_regions_a),
		borderRegionsB: arr<string>(raw.border_regions_b),
		lastBattleResult: raw.last_battle_result ? (str(raw.last_battle_result) as FrontDetail["lastBattleResult"]) : undefined,
		sideACountries: arr<string>(raw.side_a_countries),
		sideBCountries: arr<string>(raw.side_b_countries),
		deploymentByCountry: (raw.deployment_by_country ?? {}) as Record<string, number>,
		supplyByCountry: (raw.supply_by_country ?? {}) as Record<string, number>,
		entrenchmentByCountry: (raw.entrenchment_by_country ?? {}) as Record<string, number>,
		readinessByCountry: (raw.readiness_by_country ?? {}) as Record<string, number>,
		moraleByCountry: (raw.morale_by_country ?? {}) as Record<string, number>,
	}
}

/**
 * 国家详情完整投影（CountryDrawer 五标签）。独立于 normalizeCountry 实现（warCount 改由
 * fronts 中不重复 war_id 数量推导，避免需要全局 wars 映射表）。
 */
export function normalizeCountryDetail(raw: RawRecord): CountryDetail {
	const id = str(raw.id)
	const stability = num(raw.stability)
	const warExhaustion = num(raw.war_exhaustion)
	const diplomaticReputation = num(raw.diplomatic_reputation)
	const treasury = raw.treasury
	const fronts = arr<RawRecord>(raw.fronts).map(normalizeFrontDetail)
	const warCount = new Set(fronts.map((f) => f.warId)).size
	const persona = (raw.persona ?? {}) as RawRecord
	return {
		id,
		name: str(raw.name, id),
		color: str(raw.color, "#999999"),
		warCount,
		primaryActionIcon: undefined,
		agentCallStatus: undefined,
		treasuryBand: typeof treasury === "number" ? treasuryBandFor(id, treasury) : "未知",
		stabilityBand: unitBand(stability),
		exhaustionBand: unitBand(warExhaustion),
		incomePerTurn: num(raw.income_per_turn),
		foodStock: num(raw.food_stock),
		manpowerAvailable: typeof raw.manpower_available === "number" ? raw.manpower_available : str(raw.manpower_available),
		manpowerMobilized: typeof raw.manpower_mobilized === "number" ? raw.manpower_mobilized : str(raw.manpower_mobilized),
		militaryQuality: num(raw.military_quality),
		logisticsCapacity: num(raw.logistics_capacity),
		capitalRegionId: str(raw.capital_region_id),
		governmentStatus: str(raw.government_status, "STABLE") as GovernmentStatus,
		diplomaticReputationBand: unitBand(diplomaticReputation),
		personaRiskTolerance: num(persona.risk_tolerance),
		personaDiplomaticStyle: str(persona.diplomatic_style),
		personaAggression: num(persona.aggression),
		personaHonorCommitments: num(persona.honor_commitments),
		advisories: arr<string>(raw.advisories),
		discouragedActions: arr<string>(raw.discouraged_actions),
		readiness: num(raw.readiness),
		morale: num(raw.morale),
		treasuryExact: typeof treasury === "number" ? treasury : str(treasury),
		agreements: arr<RawRecord>(raw.agreements).map(normalizeAgreement),
		proposals: arr<RawRecord>(raw.proposals).map(normalizeProposal),
		fronts,
	}
}

// ──────────────────────────── Commit 9（court-ui）朝议归一化 ──
// 后端一律输出 snake_case（CourtMinute.model_dump(mode="json")），本段负责转 camelCase，
// 并在这里一次性完成「未知 enum 安全回退」与「不伪造零」两条规则（§8.2 / §14.3）。
import type {
	AdvisoryLimitsProjection,
	AdvisoryLine,
	CourtMinuteProjection,
	CourtRulingSummaryProjection,
	CourtSeat,
	CourtSeatStateProjection,
	CourtStateProjection,
	CourtStateResponse,
	CourtWave,
	DeviationKind,
	ExecutionDeviationProjection,
	LimitSource,
	LineBreachProjection,
	LineStatus,
	MemoSummaryProjection,
	PredictionStatus,
	ReplacementReason,
	ReplacementRecordProjection,
	RulingDisposition,
	SeatOutcome,
	TrustReadbackProjection,
} from "../types"

const LIMIT_SOURCES: LimitSource[] = ["MEMO", "DEGRADED_STOCK", "UNKNOWN"]
const LINE_STATUSES: LineStatus[] = ["WITHIN", "OVER", "UNKNOWN"]

/**
 * 显示用枚举码归一化。
 *
 * 未知成员既不抛异常，也不被悄悄映射成某个合法值，而是原样透传，
 * 交给 i18n/labels.ts 的 humanizeCode 兜底显示（§14.3「未知 enum 安全回退」）。
 *
 * @param raw 后端原始值。
 * @returns 修剪后的枚举码；缺失时为空串，label 层会显示「—」。
 */
function codeOf<T extends string>(raw: unknown): T {
	return (typeof raw === "string" ? raw.trim() : "") as T
}

/**
 * 可空枚举码。
 *
 * @param raw 后端原始值。
 * @returns 缺失/空串返回 undefined；否则原样透传。未知席位不得变成 undefined，
 *   否则会被 monarchCallOf 当成旧单领袖记录而误升为国家主状态。
 */
function optCode<T extends string>(raw: unknown): T | undefined {
	const v = typeof raw === "string" ? raw.trim() : ""
	return v === "" ? undefined : (v as T)
}

/**
 * 严格白名单枚举：只在「未知值会破坏不变量」的字段上使用。
 *
 * 例如额度来源与越线状态：不认识就必须回落成 UNKNOWN，
 * 而不能被当成 MEMO / WITHIN（§8.2）。
 *
 * @param raw 后端原始值。
 * @param allowed 允许的成员。
 * @param fallback 未命中时的回退值。
 * @returns 白名单内的枚举值，或 fallback。
 */
function enumOr<T extends string>(raw: unknown, allowed: readonly T[], fallback: T): T {
	const v = typeof raw === "string" ? raw.trim() : ""
	return (allowed as readonly string[]).includes(v) ? (v as T) : fallback
}

/**
 * 可空数值。
 *
 * @param raw 后端原始值。
 * @returns 有限数值；后端给 null / 缺失 / NaN 一律返回 undefined——绝不落成 0（§2.5）。
 */
function optNum(raw: unknown): number | undefined {
	return typeof raw === "number" && Number.isFinite(raw) ? raw : undefined
}

/** 纪要第一段：单席奏报摘要。称病席位的 urgency 保持 undefined。 */
export function normalizeMemoSummary(raw: RawRecord): MemoSummaryProjection {
	return {
		seat: codeOf<CourtSeat>(raw.seat),
		outcome: codeOf<SeatOutcome>(raw.outcome),
		urgency: optNum(raw.urgency),
		stance: str(raw.stance),
		assessment: str(raw.assessment),
		requestOrLimitLines: arr<string>(raw.request_or_limit_lines),
		riskIfIgnored: str(raw.risk_if_ignored),
		toMonarch: str(raw.to_monarch),
		normalizationWarnings: arr<string>(raw.normalization_warnings),
	}
}

/** 纪要第二段：两条咨询线。 */
export function normalizeAdvisoryLimits(raw: RawRecord): AdvisoryLimitsProjection {
	return {
		financeGold: optNum(raw.finance_gold),
		financeManpower: optNum(raw.finance_manpower),
		financeFood: optNum(raw.finance_food),
		financeSource: enumOr<LimitSource>(raw.finance_source, LIMIT_SOURCES, "UNKNOWN"),
		interiorManpower: optNum(raw.interior_manpower),
		interiorSource: enumOr<LimitSource>(raw.interior_source, LIMIT_SOURCES, "UNKNOWN"),
		stabilityCost: optNum(raw.stability_cost),
		stabilityCostSource: enumOr<LimitSource>(raw.stability_cost_source, LIMIT_SOURCES, "UNKNOWN"),
	}
}

/** 纪要第三段：君主裁断。未记载的席位一律归 UNSTATED，不得默认成采纳。 */
export function normalizeCourtRuling(raw: RawRecord): CourtRulingSummaryProjection {
	const rawDisp =
		raw.dispositions && typeof raw.dispositions === "object" ? (raw.dispositions as RawRecord) : {}
	const dispositions: Record<string, RulingDisposition> = {}
	for (const [seat, value] of Object.entries(rawDisp)) {
		const code = codeOf<RulingDisposition>(value)
		dispositions[seat] = code === ("" as RulingDisposition) ? "UNSTATED" : code
	}
	return {
		dispositions,
		officialCommandId: str(raw.official_command_id),
		reason: str(raw.reason),
		reasonTruncated: raw.reason_truncated === true,
		validationRepairUsed: raw.validation_repair_used === true,
		holdDowngraded: raw.hold_downgraded === true,
	}
}

/** 纪要第四段：单条额度线。threshold 缺失即未知，不得归 0。 */
export function normalizeLineBreach(raw: RawRecord): LineBreachProjection {
	return {
		line: codeOf<AdvisoryLine>(raw.line),
		status: enumOr<LineStatus>(raw.status, LINE_STATUSES, "UNKNOWN"),
		machineValue: num(raw.machine_value),
		threshold: optNum(raw.threshold),
		thresholdSource: enumOr<LimitSource>(raw.threshold_source, LIMIT_SOURCES, "UNKNOWN"),
		delta: num(raw.delta),
		actionIds: arr<string>(raw.action_ids),
	}
}

/**
 * 纪要第四段：阳奉阴违痕迹。
 *
 * 硬约束（§14.1 / D-84）：后端已在输出边界剔除 rng_seed / rng_roll；
 * 这里显式只挑七个字段，即便后端将来漏删，前端也不会把骰子点数带进视图。
 */
export function normalizeExecutionDeviation(raw: RawRecord): ExecutionDeviationProjection {
	return {
		seat: codeOf<CourtSeat>(raw.seat),
		kind: codeOf<DeviationKind>(raw.kind),
		triggered: raw.triggered === true,
		applied: raw.applied === true,
		reasonCode: str(raw.reason_code),
		before: str(raw.before),
		after: str(raw.after),
	}
}

/** 纪要第五段：信任回读。后端给的已经是档位，前端不再反推浮点。 */
export function normalizeTrustReadback(raw: RawRecord): TrustReadbackProjection {
	return {
		seat: codeOf<CourtSeat>(raw.seat),
		turn: num(raw.turn),
		predictionId: str(raw.prediction_id),
		status: codeOf<PredictionStatus>(raw.status),
		evidenceEventIds: arr<string>(raw.evidence_event_ids),
		trustBeforeBand: str(raw.trust_before_band),
		trustAfterBand: str(raw.trust_after_band),
		trustDirection: str(raw.trust_direction),
		summary: str(raw.summary),
	}
}

/**
 * 纪要第五段：人事更替。
 *
 * 后端载荷里的 trust_after_reset 故意不取：与 D-83「只给档位不给浮点」同口径。
 */
export function normalizeReplacementRecord(raw: RawRecord): ReplacementRecordProjection {
	return {
		seat: codeOf<CourtSeat>(raw.seat),
		reason: codeOf<ReplacementReason>(raw.reason),
		turn: num(raw.turn),
		outgoingPersonId: str(raw.outgoing_person_id),
		incomingPersonId: str(raw.incoming_person_id),
		outgoingTenureTurns: num(raw.outgoing_tenure_turns),
		invalidatedPredictionIds: arr<string>(raw.invalidated_prediction_ids),
	}
}

/** 一份完整纪要（§12.1 固定五段）。 */
export function normalizeCourtMinute(raw: RawRecord): CourtMinuteProjection {
	const report =
		raw.line_report && typeof raw.line_report === "object" ? (raw.line_report as RawRecord) : {}
	const limits =
		raw.advisory_lines && typeof raw.advisory_lines === "object"
			? (raw.advisory_lines as RawRecord)
			: {}
	const ruling = raw.ruling && typeof raw.ruling === "object" ? (raw.ruling as RawRecord) : {}
	return {
		id: str(raw.id),
		simulationId: str(raw.simulation_id),
		turn: num(raw.turn),
		countryId: str(raw.country_id),
		sessionId: str(raw.session_id),
		memoSummaries: arr<RawRecord>(raw.memo_summaries).map(normalizeMemoSummary),
		advisoryLines: normalizeAdvisoryLimits(limits),
		advisoryLineTexts: arr<string>(raw.advisory_line_texts),
		ruling: normalizeCourtRuling(ruling),
		lineReport: {
			countryId: str(report.country_id, str(raw.country_id)),
			turn: num(report.turn, num(raw.turn)),
			projected: arr<RawRecord>(report.projected).map(normalizeLineBreach),
			actual: arr<RawRecord>(report.actual).map(normalizeLineBreach),
		},
		deviations: arr<RawRecord>(raw.deviations).map(normalizeExecutionDeviation),
		reignGoalResultLine: str(raw.reign_goal_result_line),
		readbacks: arr<RawRecord>(raw.readbacks).map(normalizeTrustReadback),
		replacements: arr<RawRecord>(raw.replacements).map(normalizeReplacementRecord),
		createdAt: str(raw.created_at),
	}
}

/** GET /court-minutes 的列表归一化。 */
export function normalizeCourtMinutes(raw: unknown): CourtMinuteProjection[] {
	return arr<RawRecord>(raw).map(normalizeCourtMinute)
}

/** court-state 单席投影（只有档位，没有信任真值）。 */
export function normalizeCourtSeatState(raw: RawRecord): CourtSeatStateProjection {
	const last = raw.last_readback
	return {
		seat: codeOf<CourtSeat>(raw.seat),
		incumbentName: str(raw.incumbent_name),
		trustBand: str(raw.trust_band),
		tenureTurns: num(raw.tenure_turns),
		lastReadback:
			last && typeof last === "object" ? normalizeTrustReadback(last as RawRecord) : undefined,
	}
}

/** court-state 单国投影。 */
export function normalizeCourtState(raw: RawRecord): CourtStateProjection {
	return {
		countryId: str(raw.country_id),
		schemaVersion: num(raw.schema_version, 1),
		seats: arr<RawRecord>(raw.seats).map(normalizeCourtSeatState),
	}
}

/** GET /court-state 的整体响应（D-85：带国家过滤时形状不变）。 */
export function normalizeCourtStateResponse(raw: RawRecord): CourtStateResponse {
	return {
		turn: num(raw.turn),
		countries: arr<RawRecord>(raw.countries).map(normalizeCourtState),
	}
}
