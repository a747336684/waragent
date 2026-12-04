/**
 * 前端世界生成器（原本需要在后端手写 scenarios/*.yaml 才能建世界，现已移到前端）。
 *
 * 输出一份完整、合法的场景对象（snake_case，与后端 Scenario 模型逐字对应），
 * 直接 POST /api/simulations { scenario } 即可创建世界，服务端只负责校验与持久化。
 *
 * 硬约束（与后端场景校验一致，否则会被 400 拒绝）：
 * - ID 唯一；邻接必须双向对称；地图必须联通；
 * - 首都 owner 必为本国；仅首都可有 fortification_level=1；
 * - 初始 war_exhaustion 必为 0；geometry 顶点数 ≥ 3。
 *
 * 规则改动：除“回合上限”外，国家数 / 每国地区数 / 侵略倾向三个参数改为区间输入，
 * 生成时用种子 RNG 在区间内随机取一个具体值（同种子仍确定性地得到同一组取值与同一个世界）。
 * v1.14：长期目标 / 红线及其挑选算法已删除，改为全局统一的建议事项 / 不建议的事项，每国完整下发。
 */

import {
	DEFAULT_LAND_FILL_RATIO,
	MAX_LAND_FILL_RATIO,
	MIN_LAND_FILL_RATIO,
	WORLD_SHAPES,
	type WorldShape,
} from "./worldMask"

export type WorldBuilderParams = {
	/** 场景名（展示用） */
	name: string
	/** 国家数区间下限（2–8），生成时在 [countryCountMin, countryCountMax] 内随机取值 */
	countryCountMin: number
	/** 国家数区间上限（2–8） */
	countryCountMax: number
	/** 每国地区数区间下限（2–6），生成时在 [regionsPerCountryMin, regionsPerCountryMax] 内随机取值 */
	regionsPerCountryMin: number
	/** 每国地区数区间上限（2–6） */
	regionsPerCountryMax: number
	/** 最大回合数（1–50）——唯一保留单值的参数 */
	maxTurns: number
	/** 随机种子（同种子同世界） */
	seed: number
	/** 侵略倾向区间下限（0–1），生成时在 [aggressionMin, aggressionMax] 内随机取值 */
	aggressionMin: number
	/** 侵略倾向区间上限（0–1） */
	aggressionMax: number
	/**
	 * v1.37：风险偏好区间下限（0–1）。旧版本没有这对参数，
	 * risk_tolerance 由世界级侵略基调的公式算出（还会溢出侵略区间）；
	 * 现在它是一条独立的区间条，生成时逐国在本区间内随机取值。
	 */
	riskToleranceMin: number
	/** v1.37：风险偏好区间上限（0–1） */
	riskToleranceMax: number
	/**
	 * v1.37：守诺倾向区间下限（0–1）。旧版本 honor_commitments 完全由
	 * 0.9 - aggression * 0.5 算出，根本没有随机性；现在同样是独立区间条。
	 */
	honorCommitmentsMin: number
	/** v1.37：守诺倾向区间上限（0–1） */
	honorCommitmentsMax: number
	/** v1.28：世界外形风格（单块大陆 / 带内海 / 多瓣半岛） */
	worldShape: WorldShape
	/** v1.28：陆地占包围盒的比例（0.4–0.9），越小海洋越多、陆地越碎 */
	landFillRatio: number
	/**
	 * v1.36：幕僚建言开关。false 时场景写 advisories_enabled: false，
	 * 提示词里【幕僚建言】与【幕僚告诫】两段整体不下发（连标题一起省）。
	 * 新建世界默认关闭；后端字段默认为 true，以保住旧存档行为不变。
	 */
	advisoriesEnabled: boolean
	/** v2.0 第一步：五席朝廷。第二步必须依赖此开关。 */
	v2Step1Enabled: boolean
	/** v2.0 第二步：完整文明层（classical 规则包）。 */
	v2Step2Enabled: boolean
}

export const DEFAULT_BUILDER_PARAMS: WorldBuilderParams = {
	name: "自定义世界",
	countryCountMin: 3,
	countryCountMax: 6,
	regionsPerCountryMin: 2,
	regionsPerCountryMax: 4,
	// 完整第二步的长期科技、时代与朝愿链路按 50 回合验收。
	maxTurns: 50,
	seed: 20260729,
	aggressionMin: 0.3,
	aggressionMax: 0.7,
	// v1.37：三项人格数值各自一条区间条，互不推导。
	riskToleranceMin: 0.3,
	riskToleranceMax: 0.7,
	honorCommitmentsMin: 0.35,
	honorCommitmentsMax: 0.8,
	worldShape: "continent",
	landFillRatio: DEFAULT_LAND_FILL_RATIO,
	advisoriesEnabled: false,
	// 新建世界默认全开，避免漏传 ruleset_id 后静默落回兼容模式。
	v2Step1Enabled: true,
	v2Step2Enabled: true,
}

export const COUNTRY_PRESETS = [
	{ id: "asteria", name: "Asteria", color: "#4A6FA5", style: "cooperative" },
	{ id: "borealis", name: "Borealis", color: "#8B5CF6", style: "opportunistic" },
	{ id: "calidor", name: "Calidor", color: "#F59E0B", style: "pragmatic" },
	{ id: "draken", name: "Draken", color: "#DC2626", style: "aggressive" },
	{ id: "eirath", name: "Eirath", color: "#10B981", style: "assertive" },
	{ id: "fjordur", name: "Fjordur", color: "#0EA5E9", style: "cautious" },
	{ id: "galantis", name: "Galantis", color: "#EC4899", style: "principled" },
	{ id: "harakan", name: "Harakan", color: "#84CC16", style: "isolationist" },
] as const

export const TERRAINS = ["PLAINS", "FOREST", "HILLS", "MOUNTAINS", "COASTAL"] as const

/**
 * v1.14 规则改动：删除“长期目标 / 红线”及其全部挑选算法
 * （原 pickLongTermGoal 按侵略倾向加权抽 1 条，原 pickRedLine 按国力分池抽 1 条），
 * 改为两份**全局统一**的清单：建议事项 / 不建议的事项。
 *
 * 两份清单对所有国家完全一致，且**完整**写入每个国家（不抽取、不截断），
 * 最终逐条出现在每个国家提示词的 [ROLE] 段中。内容与后端
 * app/domain/advisories.py 的 DEFAULT_ADVISORIES / DEFAULT_DISCOURAGED_ACTIONS 逐字一致。
 */
export const ADVISORIES = [
	"优先保障首都与核心地区的安全，任何行动都不应让本土防线出现空档",
	"国力不足时先积累资源、修整军队，避免过早卷入全面战争",
	"当收益明确且代价可以承受时，果断夺取相邻的高价值地区",
	"联合其他国家制衡持续扩张的强国，不要独自面对最强对手",
	"用同盟、互不侵犯与和约降低被单独攻击的风险",
	"战争目标一旦达成就及时议和，不要把有限战争拖成无止境消耗",
	"持续关注终局计分：领土格数与国库/粮食都会折算成分数",
] as const

export const DISCOURAGED_ACTIONS = [
	"不建议放弃首都，或接受任何使本国沦为附庸的条件",
	"不建议在没有对等补偿的情况下割让核心地区",
	"不建议同时与两个及以上国家开战",
	"不建议在缺乏明确战略收益时发动战争",
	"不建议背弃已签署的条约与同盟义务",
	"不建议在国库或粮食濒临枯竭时维持全面动员",
	"不建议在战争已明显无法取胜时拒绝一切和谈",
] as const

/** 确定论伪随机（mulberry32）：同种子必得同世界。 */
export function makeRng(seed: number): () => number {
	let a = (seed >>> 0) || 1
	return () => {
		a = (a + 0x6d2b79f5) >>> 0
		let t = Math.imul(a ^ (a >>> 15), 1 | a)
		t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
		return ((t ^ (t >>> 14)) >>> 0) / 4294967296
	}
}

export function clamp01(v: number): number {
	return Math.min(1, Math.max(0, Math.round(v * 100) / 100))
}

/** 取整区间 [lo, hi] 内裁剪一对 (min, max)，并保证 min <= max。 */
function clampIntRange(min: number, max: number, lo: number, hi: number): [number, number] {
	let a = Math.min(hi, Math.max(lo, Math.round(min)))
	let b = Math.min(hi, Math.max(lo, Math.round(max)))
	if (a > b) [a, b] = [b, a]
	return [a, b]
}

/** 取浮点区间 [0, 1] 内裁剪一对 (min, max)，并保证 min <= max。 */
function clampUnitRange(min: number, max: number): [number, number] {
	let a = clamp01(min)
	let b = clamp01(max)
	if (a > b) [a, b] = [b, a]
	return [a, b]
}

export function clampBuilderParams(p: WorldBuilderParams): WorldBuilderParams {
	const [countryCountMin, countryCountMax] = clampIntRange(p.countryCountMin, p.countryCountMax, 2, 8)
	const [regionsPerCountryMin, regionsPerCountryMax] = clampIntRange(p.regionsPerCountryMin, p.regionsPerCountryMax, 2, 6)
	const [aggressionMin, aggressionMax] = clampUnitRange(p.aggressionMin, p.aggressionMax)
	// v1.37：风险偏好 / 守诺倾向现在是各自独立的区间参数。本地缓存的旧参数
	// 没有这两对字段（会是 undefined → NaN），因此逐个回退到默认区间，
	// 而不是像旧版本那样从侵略倾向反推。
	const _unit = (v: number, fallback: number): number => (Number.isFinite(v) ? v : fallback)
	const [riskToleranceMin, riskToleranceMax] = clampUnitRange(
		_unit(p.riskToleranceMin, DEFAULT_BUILDER_PARAMS.riskToleranceMin),
		_unit(p.riskToleranceMax, DEFAULT_BUILDER_PARAMS.riskToleranceMax),
	)
	const [honorCommitmentsMin, honorCommitmentsMax] = clampUnitRange(
		_unit(p.honorCommitmentsMin, DEFAULT_BUILDER_PARAMS.honorCommitmentsMin),
		_unit(p.honorCommitmentsMax, DEFAULT_BUILDER_PARAMS.honorCommitmentsMax),
	)
	// v1.28：未知外形一律退回“单块大陆”；陆地占比限在 [MIN, MAX] 并对齐到 0.05，避免滑块传出脏值。
	const worldShape: WorldShape = WORLD_SHAPES.some((sh) => sh.id === p.worldShape) ? p.worldShape : "continent"
	const landFillRatio =
		Math.round(
			Math.min(MAX_LAND_FILL_RATIO, Math.max(MIN_LAND_FILL_RATIO, Number(p.landFillRatio) || DEFAULT_LAND_FILL_RATIO)) *
				20,
		) / 20
	// 第二步只允许在第一步开启时生效。旧调用方缺字段时回退到“默认全开”，
	// 但显式关闭第一步一定会同时关闭第二步。
	const v2Step1Enabled = p.v2Step1Enabled === undefined ? true : p.v2Step1Enabled === true
	const v2Step2Enabled = v2Step1Enabled && (p.v2Step2Enabled === undefined ? true : p.v2Step2Enabled === true)
	return {
		name: p.name.trim() || DEFAULT_BUILDER_PARAMS.name,
		countryCountMin,
		countryCountMax,
		regionsPerCountryMin,
		regionsPerCountryMax,
		maxTurns: Math.min(50, Math.max(1, Math.round(p.maxTurns))),
		seed: Math.abs(Math.round(p.seed)) || 1,
		aggressionMin,
		aggressionMax,
		riskToleranceMin,
		riskToleranceMax,
		honorCommitmentsMin,
		honorCommitmentsMax,
		worldShape,
		landFillRatio,
		// 只有显式 true 才算开；旧本地参数缺该字段时自然落到“关”。
		advisoriesEnabled: p.advisoriesEnabled === true,
		v2Step1Enabled,
		v2Step2Enabled,
	}
}

/**
 * 引擎常量块（§25.8）：由六边形世界生成器（hexWorldGen.ts）写入场景，
 * 与后端默认值保持一致，不重复维护同一份数值。
 */
export const ENGINE_CONSTANTS = {
	economy_constants: {
		occupied_yield: 0.35,
		tax_industry_weight: 0.4,
		tax_stability_weight: 0.3,
		tax_exhaustion_penalty: 0.3,
		food_per_pop: 0.01,
		food_per_troop: 0.05,
		upkeep_per_troop: 0.02,
		upkeep_front_multiplier: 1.5,
		trade_bonus_rate: 0.05,
		trade_bonus_max_treaties: 3,
	},
	military_constants: {
		mobilize_ratio_default: 0.1,
		mobilize_ratio_min: 0.05,
		mobilize_ratio_max: 0.3,
		mobilize_cost_per_troop: 0.05,
		mobilize_stability_cost: 0.03,
		logistics_troop_unit: 5000,
		move_cost_per_troop: 0.01,
		fortify_cost_base: 200,
		raid_supply_factor: 0.85,
		raid_supply_factor_with_recon: 0.75,
	},
	politics_constants: {
		exhaustion_per_1k_losses: 0.01,
		exhaustion_per_lost_region: 0.03,
		exhaustion_decay_no_combat: 0.02,
		strained_stability: 0.5,
		crisis_stability: 0.3,
		strained_exhaustion: 0.6,
		crisis_exhaustion: 0.8,
		occupation_cost_per_pop: 0.004,
		occupation_unrest_interval: 5,
	},
	peace_constants: {
		reparations_max_ratio: 0.5,
		overreach_extra_regions: 1,
		overreach_reputation_penalty: 0.05,
		overreach_reputation_penalty_max: 0.15,
		regime_pressure_stability_cost: 0.15,
		break_treaty_reputation_penalty: 0.08,
		call_to_arms_reject_reputation_penalty: 0.05,
	},
} as const

/** 生成前的规模预览（不真建世界，供表单实时回显）。区间两端相同时即为确定值。 */
export function previewSummary(p: WorldBuilderParams): {
	countriesMin: number
	countriesMax: number
	regionsMin: number
	regionsMax: number
} {
	const c = clampBuilderParams(p)
	return {
		countriesMin: c.countryCountMin,
		countriesMax: c.countryCountMax,
		regionsMin: c.countryCountMin * c.regionsPerCountryMin,
		regionsMax: c.countryCountMax * c.regionsPerCountryMax,
	}
}
