/**
 * 事件时间线筛选 / 分组纯函数。仅对后端已返回的事件列表做客户端二次筛选/排序，不重算业务。
 *
 * v1.40：新增“工程日志式事件”识别、按回合分组、图标与关键数值提取，
 * 使时间线读起来像战报而不是打点日志。
 */
import type { EventFilters, EventProjection } from "../../types"
import { eventDomainLabel as domainLabel, eventTypeLabel, fieldLabel } from "../../i18n/labels"

export function filterEvents(events: EventProjection[], filters: EventFilters): EventProjection[] {
	return events.filter((e) => {
		if (filters.countryId && !e.actorCountryIds.includes(filters.countryId) && !e.subjectIds.includes(filters.countryId)) return false
		if (filters.domain && e.domain !== filters.domain) return false
		if (filters.type && e.type !== filters.type) return false
		if (filters.fromTurn !== undefined && e.turn < filters.fromTurn) return false
		if (filters.toTurn !== undefined && e.turn > filters.toTurn) return false
		if (filters.warId && !e.subjectIds.includes(filters.warId) && e.numericImpact.war_id !== filters.warId) return false
		return true
	})
}

/** 默认按回合升序（§3.3.1 GET /events 默认按回合升序），同回合内保持后端返回顺序稳定排序。 */
export function sortEventsByTurnAscending(events: EventProjection[]): EventProjection[] {
	return [...events].sort((a, b) => a.turn - b.turn || a.sequence - b.sequence)
}

export function sortEventsByTurnDescending(events: EventProjection[]): EventProjection[] {
	return [...events].sort((a, b) => b.turn - a.turn || b.sequence - a.sequence)
}

/** 事件类型的中文名称（仅用于显示，不改变筛选值）。文案统一在 i18n/labels.ts 维护。 */
export function humanizeEventType(type: string): string {
	return eventTypeLabel(type)
}

export function eventDomainLabel(domain: EventProjection["domain"]): string {
	return domainLabel(domain)
}

// ------------------------------------------------------------------ v1.40 新增

/**
 * “运行记账”类事件：回合/阶段推进、估算刷新、逐项结算这类逐回合刷屏、
 * 但对看局势没有叙事价值的条目。默认折叠，可用开关展开（不删数据，只影响展示）。
 */
const ROUTINE_EVENT_TYPES = new Set<string>([
	"turn.started",
	"turn.completed",
	"turn.phase_changed",
	"event.created",
	"agent.status_changed",
	"intel.estimate_updated",
	"economy.upkeep_settled",
	"economy.tax_income",
	"economy.trade_income",
	"economy.military_upkeep",
	"economy.food",
	"war.score_updated",
	"domestic.exhaustion_updated",
	"domestic.stability_changed",
])

export function isRoutineEvent(event: EventProjection): boolean {
	return ROUTINE_EVENT_TYPES.has(event.type)
}

/** 首屏只看“大事”：过滤掉记账类事件（开关关闭时使用）。 */
export function withoutRoutineEvents(events: EventProjection[]): EventProjection[] {
	return events.filter((event) => !isRoutineEvent(event))
}

/** 按回合分组（输入需已排序，本函数不再排）。 */
export function groupEventsByTurn(events: EventProjection[]): Array<{ turn: number; events: EventProjection[] }> {
	const groups: Array<{ turn: number; events: EventProjection[] }> = []
	for (const event of events) {
		const last = groups[groups.length - 1]
		if (last && last.turn === event.turn) last.events.push(event)
		else groups.push({ turn: event.turn, events: [event] })
	}
	return groups
}

/** 事件图标：先按类型精确匹配，再按前缀，最后按域回退。纯展示用。 */
const TYPE_ICON: Array<[string, string]> = [
	["war.declared", "⚔️"],
	["war.battle_resolved", "💥"],
	["battle.resolved", "💥"],
	["war.ceasefire", "🕊️"],
	["war.ended", "🏁"],
	["war.region_control_changed", "🚩"],
	["war.territory_transferred", "🚩"],
	["diplomacy.treaty_signed", "🤝"],
	["diplomacy.treaty_broken", "💔"],
	["diplomacy.public_message", "📣"],
	["diplomacy.secret_message", "🤫"],
	["diplomacy.call_to_arms", "📢"],
	["economy.famine", "🌾"],
	["economy.food_shortage", "🌾"],
	["economy.fiscal_crisis", "💸"],
	["domestic.government_crisis", "🏛️"],
	["domestic.mutiny", "🔥"],
	["domestic.strike", "🔥"],
	["military.fortified", "🧱"],
	["military.recon", "🔍"],
	["military.supply_raided", "🚛"],
	["military.withdrew", "↩️"],
]

const PREFIX_ICON: Array<[string, string]> = [
	["war.", "⚔️"],
	["diplomacy.", "🕊️"],
	["economy.", "💰"],
	["domestic.", "🏛️"],
	["military.", "🎖️"],
	["mobilization.", "🛠️"],
	["intel.", "🔍"],
	["turn.", "⏱️"],
	["system.", "⚠️"],
	["simulation.", "⚠️"],
	["agent.", "🧠"],
]

export function eventIcon(event: EventProjection): string {
	for (const [type, icon] of TYPE_ICON) if (event.type === type) return icon
	for (const [prefix, icon] of PREFIX_ICON) if (event.type.startsWith(prefix)) return icon
	return event.domain === "SYSTEM_ERROR" ? "⚠️" : "•"
}

/**
 * 关键数值芯片：只挑看得懂、看了有用的几项（伤亡 / 变动量 / 结果……），
 * 标识符类（*_id、随机种子、内部说明字段）一概不上卡片，只在“全部明细”里可查。
 */
const CHIP_KEYS = [
	"attacker_losses",
	"defender_losses",
	"casualties",
	"troops",
	"commitment",
	"delta",
	"amount",
	"treasury",
	"food_stock",
	"stability",
	"war_exhaustion",
	"war_score",
	"trust",
	"tension",
	"power_ratio",
] as const

export function isTechnicalImpactKey(key: string): boolean {
	return /_id$|^rng_seed$|^seeded_random$|_items$|_reason$/.test(key)
}

function chipValueText(key: string, value: unknown): string | undefined {
	if (typeof value === "number") {
		if (key === "commitment") return `${Math.round(value * 100)}%`
		if (Number.isInteger(value)) return value.toLocaleString()
		return value.toFixed(2)
	}
	if (typeof value === "string") return value
	return undefined
}

export function impactChips(event: EventProjection, max = 4): Array<{ label: string; text: string }> {
	const chips: Array<{ label: string; text: string }> = []
	for (const key of CHIP_KEYS) {
		if (chips.length >= max) break
		const raw = event.numericImpact[key]
		if (raw === undefined || raw === null) continue
		const text = chipValueText(key, raw)
		if (text === undefined) continue
		chips.push({ label: fieldLabel(key), text })
	}
	return chips
}
