/**
 * 五席朝廷的前端场景种子（v2.0 第一步）。
 *
 * 六边形世界在浏览器中直接生成并提交给后端；若这里遗漏朝廷种子，后端会按
 * `court_enabled=false` 走旧的单领袖路径。因此随机世界与离线快照都必须在此处
 * 材料化完整五席、候补池与 CourtConstants，而不是依赖后端偷偷补造状态。
 *
 * `COURT_CONSTANTS_V1` 与 backend/app/domain/constants.py::court_constants_v1()
 * 逐字段对齐；材料化场景时只把君主任期提高到 `max_turns + 1`，以适配引擎
 * “先增任期、再以 >= 检查更替”的既有边界，并满足 D-209 一局一朝。
 * 对同一 random_seed / 国家列表 / max_turns，输出完全确定；不会消费地图生成器的
 * RNG 序列，因此这次接入不会改变既有六边形地形、国力或 Country.persona 的结果。
 */

export const COURT_SEAT_ORDER = [
	"WAR_MINISTER",
	"FINANCE_MINISTER",
	"FOREIGN_MINISTER",
	"INTERIOR_MINISTER",
	"MONARCH",
] as const

export type CourtSeat = (typeof COURT_SEAT_ORDER)[number]

type JsonObject = Record<string, unknown>

type CountryPersona = {
	risk_tolerance: number
	diplomatic_style: string
	aggression: number
	honor_commitments: number
}

type GeneratedCountry = {
	id: string
	name: string
	persona: CountryPersona
}

type SeatDefinition = {
	idPrefix: string
	titles: readonly string[]
	beliefPairs: ReadonlyArray<readonly [string, string]>
	temperamentPairs: ReadonlyArray<readonly [string, string]>
}

/** Must stay byte-for-byte semantically aligned with court_constants_v1(). */
export const COURT_CONSTANTS_V1 = {
	trust: {
		initial: 0.5,
		minimum: 0.0,
		maximum: 1.0,
		hit_increment: 0.05,
		miss_decrement: 0.05,
		forgetting_rate: 0.1,
		band_edges: [0.3, 0.7],
		dereliction_threshold: 0.15,
	},
	insubordination: {
		low_trust_threshold: 0.4,
		high_obsession_threshold: 0.6,
		probability: 0.35,
	},
	deviation: {
		war_commitment_step: 0.1,
		finance_allocation_step_down: 0.3,
		foreign_acceptance_penalty: 0.2,
		interior_undermobilize_ratio: 0.5,
		interior_deferred_stability_cost: 0.02,
	},
	personnel: {
		tenure_turns_by_seat: {
			WAR_MINISTER: 12,
			FINANCE_MINISTER: 14,
			FOREIGN_MINISTER: 12,
			INTERIOR_MINISTER: 14,
			MONARCH: 24,
		},
		candidate_selection_strategy: "seeded",
		trust_on_replacement: 0.5,
	},
	prediction: {
		tolerance: 0.05,
		observation_window_turns: 3,
		overdue_turns: 5,
	},
	call_budget: {
		input_tokens_by_seat: {
			WAR_MINISTER: 1200,
			FINANCE_MINISTER: 1200,
			FOREIGN_MINISTER: 1200,
			INTERIOR_MINISTER: 1200,
			MONARCH: 1200,
		},
		output_tokens_by_seat: {
			WAR_MINISTER: 600,
			FINANCE_MINISTER: 600,
			FOREIGN_MINISTER: 600,
			INTERIOR_MINISTER: 600,
			MONARCH: 600,
		},
		max_structural_repairs_per_seat: 1,
	},
} as const

const SEAT_DEFINITIONS: Record<CourtSeat, SeatDefinition> = {
	WAR_MINISTER: {
		idPrefix: "war",
		titles: ["General", "Marshal", "Commander", "Admiral", "Strategist", "Warden"],
		beliefPairs: [
			["military_supremacy", "aggressive_expansion"],
			["aggressive_expansion", "defense_priority"],
			["defense_priority", "rapid_strike"],
			["rapid_strike", "attrition_doctrine"],
			["attrition_doctrine", "force_projection"],
			["force_projection", "military_supremacy"],
		],
		temperamentPairs: [
			["bold", "decisive"],
			["cautious", "methodical"],
			["aggressive", "ruthless"],
			["patient", "strategic"],
			["reckless", "passionate"],
			["steady", "professional"],
		],
	},
	FINANCE_MINISTER: {
		idPrefix: "fin",
		titles: ["Treasurer", "Chancellor", "Auditor", "Steward", "Comptroller", "Minister"],
		beliefPairs: [
			["fiscal_stability", "revenue_maximization"],
			["revenue_maximization", "austerity_discipline"],
			["austerity_discipline", "trade_priority"],
			["trade_priority", "reserve_building"],
			["reserve_building", "debt_avoidance"],
			["debt_avoidance", "fiscal_stability"],
		],
		temperamentPairs: [
			["prudent", "analytical"],
			["frugal", "cautious"],
			["ambitious", "risk_aware"],
			["meticulous", "conservative"],
			["pragmatic", "data_driven"],
			["steady", "professional"],
		],
	},
	FOREIGN_MINISTER: {
		idPrefix: "fgn",
		titles: ["Ambassador", "Envoy", "Consul", "Secretary", "Diplomat", "Negotiator"],
		beliefPairs: [
			["diplomatic_balance", "alliance_value"],
			["alliance_value", "reputation_priority"],
			["reputation_priority", "isolation_safety"],
			["isolation_safety", "deterrence_focus"],
			["deterrence_focus", "negotiation_first"],
			["negotiation_first", "diplomatic_balance"],
		],
		temperamentPairs: [
			["diplomatic", "nuanced"],
			["cunning", "opportunistic"],
			["principled", "firm"],
			["flexible", "pragmatic"],
			["cautious", "measured"],
			["bold", "charismatic"],
		],
	},
	INTERIOR_MINISTER: {
		idPrefix: "int",
		titles: ["Prefect", "Governor", "Minister", "Steward", "Magistrate", "Reformer"],
		beliefPairs: [
			["stability_priority", "manpower_conservation"],
			["manpower_conservation", "welfare_focus"],
			["welfare_focus", "order_discipline"],
			["order_discipline", "infrastructure_growth"],
			["infrastructure_growth", "census_accuracy"],
			["census_accuracy", "stability_priority"],
		],
		temperamentPairs: [
			["compassionate", "steady"],
			["strict", "efficient"],
			["reformist", "progressive"],
			["patient", "methodical"],
			["conservative", "stable"],
			["pragmatic", "adaptive"],
		],
	},
	MONARCH: {
		idPrefix: "mon",
		titles: ["Sovereign", "Regent", "Crown Heir", "High Ruler", "Archon", "Steward"],
		beliefPairs: [
			["sovereign_will", "legacy_building"],
			["legacy_building", "national_glory"],
			["national_glory", "strategic_patience"],
			["strategic_patience", "divine_mandate"],
			["divine_mandate", "sovereign_will"],
		],
		temperamentPairs: [
			["visionary", "decisive"],
			["patient", "wise"],
			["pragmatic", "strategic"],
			["bold", "measured"],
			["reflective", "charismatic"],
			["cautious", "firm"],
		],
	},
}

function isRecord(value: unknown): value is JsonObject {
	return typeof value === "object" && value !== null && !Array.isArray(value)
}

function requiredString(source: JsonObject, key: string, label: string): string {
	const value = source[key]
	if (typeof value !== "string" || value.trim().length === 0) {
		throw new Error(`${label}.${key} must be a non-empty string`)
	}
	return value
}

function requiredUnit(source: JsonObject, key: string, label: string): number {
	const value = source[key]
	if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1) {
		throw new Error(`${label}.${key} must be a normalized number in [0, 1]`)
	}
	return value
}

function requiredPositiveInteger(source: JsonObject, key: string, label: string): number {
	const value = source[key]
	if (typeof value !== "number" || !Number.isInteger(value) || value < 1) {
		throw new Error(`${label}.${key} must be a positive integer`)
	}
	return value
}

function generatedCountry(raw: unknown, index: number): GeneratedCountry {
	if (!isRecord(raw)) throw new Error(`countries[${index}] must be an object`)
	const persona = raw.persona
	if (!isRecord(persona)) throw new Error(`countries[${index}].persona must be an object`)
	return {
		id: requiredString(raw, "id", `countries[${index}]`),
		name: requiredString(raw, "name", `countries[${index}]`),
		persona: {
			risk_tolerance: requiredUnit(persona, "risk_tolerance", `countries[${index}].persona`),
			diplomatic_style: requiredString(persona, "diplomatic_style", `countries[${index}].persona`),
			aggression: requiredUnit(persona, "aggression", `countries[${index}].persona`),
			honor_commitments: requiredUnit(persona, "honor_commitments", `countries[${index}].persona`),
		},
	}
}

function cloneJson<T>(value: T): T {
	return JSON.parse(JSON.stringify(value)) as T
}

/** Scenario-data implementation of D-209: no natural succession inside the horizon. */
export function courtConstantsForHorizon(maxTurns: number): JsonObject {
	if (!Number.isInteger(maxTurns) || maxTurns < 1) {
		throw new Error("maxTurns must be a positive integer")
	}
	const constants = cloneJson(COURT_CONSTANTS_V1) as unknown as JsonObject & {
		personnel: { tenure_turns_by_seat: Record<CourtSeat, number> }
	}
	// PersonnelService advances tenure before checking `tenure >= limit`. Equality
	// therefore replaces the monarch on the final playable turn; +1 keeps one reign.
	constants.personnel.tenure_turns_by_seat.MONARCH = maxTurns + 1
	return constants
}

/** Independent Mulberry32 stream: it must never perturb hex geography RNG. */
function courtRng(seed: number): () => number {
	let state = (seed >>> 0) ^ 0x9e3779b9
	return () => {
		state += 0x6d2b79f5
		let mixed = state
		mixed = Math.imul(mixed ^ (mixed >>> 15), mixed | 1)
		mixed ^= mixed + Math.imul(mixed ^ (mixed >>> 7), mixed | 61)
		return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296
	}
}

function clampUnit(value: number): number {
	return Math.min(1, Math.max(0, value))
}

function roundUnit(value: number): number {
	return Math.round(clampUnit(value) * 100) / 100
}

function twoDigits(index: number): string {
	return String(index).padStart(2, "0")
}

/**
 * Incumbent plus enough candidates for all normal tenure replacements in the
 * requested game horizon, with one additional loss-of-trust cushion.
 */
export function candidatePoolSize(maxTurns: number, seat: CourtSeat): number {
	const tenure = COURT_CONSTANTS_V1.personnel.tenure_turns_by_seat[seat]
	return Math.max(1, Math.floor(maxTurns / tenure) + 1)
}

function shiftedMonarchPersona(persona: CountryPersona, rng: () => number): CountryPersona {
	const shift = () => (rng() - 0.5) * 0.16
	return {
		risk_tolerance: roundUnit(persona.risk_tolerance + shift()),
		diplomatic_style: persona.diplomatic_style,
		aggression: roundUnit(persona.aggression + shift()),
		honor_commitments: roundUnit(persona.honor_commitments + shift()),
	}
}

function buildCourtPerson(
	country: GeneratedCountry,
	countryIndex: number,
	seat: CourtSeat,
	ordinal: number,
	rng: () => number,
): JsonObject {
	const definition = SEAT_DEFINITIONS[seat]
	const profileIndex = (countryIndex + ordinal) % definition.beliefPairs.length
	const beliefPair = definition.beliefPairs[profileIndex]!
	const temperamentPair = definition.temperamentPairs[profileIndex % definition.temperamentPairs.length]!
	const personId = `${country.id}_${definition.idPrefix}_${twoDigits(ordinal)}`
	const beliefs = [
		{ key: beliefPair[0], value: roundUnit(0.55 + rng() * 0.35) },
		{ key: beliefPair[1], value: roundUnit(0.45 + rng() * 0.4) },
	]
	const person: JsonObject = {
		person_id: personId,
		display_name: `${definition.titles[profileIndex % definition.titles.length]!} ${ordinal + 1} of ${country.name}`,
		eligible_seat: seat,
		persona: {
			persona_id: `${personId}_p`,
			beliefs,
			temperament_tags: [...temperamentPair],
			obsession_belief_key: beliefPair[(countryIndex + ordinal) % 2]!,
			obsession_strength: roundUnit(0.5 + rng() * 0.4),
		},
	}
	if (seat === "MONARCH") {
		// Loader requires the incumbent to mirror Country.persona exactly. A successor
		// gets a deterministic, valid persona so succession can still change leadership.
		person.monarch_persona = ordinal === 0 ? cloneJson(country.persona) : shiftedMonarchPersona(country.persona, rng)
	}
	return person
}

function hasCompleteCourtSeed(seed: unknown): boolean {
	if (!isRecord(seed)) return false
	const seats = seed.seats
	const candidatePool = seed.candidate_pool
	if (!isRecord(seats) || !isRecord(candidatePool)) return false
	return COURT_SEAT_ORDER.every(
		(seat) => isRecord(seats[seat]) && Array.isArray(candidatePool[seat]) && candidatePool[seat].length > 0,
	)
}

function hasCompleteCourtBundle(
	scenario: JsonObject,
	countries: GeneratedCountry[],
	maxTurns: number,
): boolean {
	const courts = scenario.courts
	const constants = scenario.court_constants
	if (scenario.court_enabled !== true || !isRecord(constants) || !isRecord(courts)) return false
	const personnel = constants.personnel
	if (!isRecord(personnel)) return false
	const tenureBySeat = personnel.tenure_turns_by_seat
	if (!isRecord(tenureBySeat)) return false
	const monarchTenure = tenureBySeat.MONARCH
	if (typeof monarchTenure !== "number" || monarchTenure <= maxTurns) return false
	return countries.every((country) => hasCompleteCourtSeed(courts[country.id]))
}

/**
 * Enable and materialize v2.0 Step 1 for an in-browser generated scenario.
 * The function is intentionally idempotent so it also safeguards pre-existing
 * preset snapshots compiled before courts were added.
 */
export function attachCourtStep1ToGeneratedScenario(scenario: Record<string, unknown>): Record<string, unknown> {
	const countriesRaw = scenario.countries
	if (!Array.isArray(countriesRaw) || countriesRaw.length === 0) {
		throw new Error("generated scenario requires at least one country before court seeds can be built")
	}
	const countries = countriesRaw.map(generatedCountry)
	const randomSeed = requiredPositiveInteger(scenario, "random_seed", "scenario")
	const maxTurns = requiredPositiveInteger(scenario, "max_turns", "scenario")
	if (hasCompleteCourtBundle(scenario, countries, maxTurns)) return scenario

	const rng = courtRng(randomSeed)
	const courts: JsonObject = {}

	for (const [countryIndex, country] of countries.entries()) {
		const seats = {} as Record<CourtSeat, JsonObject>
		const candidatePool = {} as Record<CourtSeat, JsonObject[]>
		for (const seat of COURT_SEAT_ORDER) {
			seats[seat] = buildCourtPerson(country, countryIndex, seat, 0, rng)
			candidatePool[seat] = Array.from({ length: candidatePoolSize(maxTurns, seat) }, (_, index) =>
				buildCourtPerson(country, countryIndex, seat, index + 1, rng),
			)
		}
		courts[country.id] = { seats, candidate_pool: candidatePool }
	}

	return {
		...scenario,
		court_enabled: true,
		court_constants: courtConstantsForHorizon(maxTurns),
		courts,
	}
}
