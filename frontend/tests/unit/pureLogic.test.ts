/**
 * 轻量级纯逻辑回归测试（无 vitest 可用时的替代方案——与后端 run_tests.py 同样思路）。
 * 用 `node --import tsx --test tests/unit/pureLogic.test.ts` 直接运行，不依赖 vitest/@testing-library。
 * 只覆盖不涉及 DOM 渲染的纯函数（bandColors/regionGeometry/bands/filters/useSelection/normalize）。
 */
import { test } from "node:test"
import assert from "node:assert/strict"
import {
	countryAbbreviation,
	occupationPatternId,
	relativeLuminance,
	textColorFor,
} from "../../src/features/map/bandColors"
import {
	geometryToPoints,
	geometryCentroid,
	computeViewBox,
	isFrontBorderRegion,
	battlesForRegion,
} from "../../src/features/map/regionGeometry"
import { boundarySegments, boundaryPath, mergeCells, cellKey } from "../../src/features/map/hexOutline"
import { hexNeighbors } from "../../src/features/map/hexLayout"
import { normalizedBandVisual, magnitudeBandVisual, actionIconFor } from "../../src/features/countries/bands"
import { filterEvents, sortEventsByTurnAscending, sortEventsByTurnDescending, eventDomainLabel } from "../../src/features/timeline/filters"
import { selectionReducer, initialSelectionState } from "../../src/hooks/useSelection"
import { unitBand, magnitudeBand, normalizeEvent, deriveBattlesFromEvents, normalizeState, normalizeCourtMinute, normalizeCourtStateResponse, normalizeExecutionDeviation, normalizeReplacementRecord } from "../../src/api/normalize"
import {
	COURT_MINUTE_SECTION_IDS,
	advisoryLineTextsOf,
	availableMinuteTurns,
	buildCourtMinuteSections,
	filterMinutes,
	formatLimitValue,
	limitSourceNote,
	mergeMinutes,
	ministerCallsOf,
	minuteBadges,
	monarchCallOf,
	pickMinute,
	seatBadges,
	seatRank,
	sortMemoSummaries,
	trustDirectionSymbol,
} from "../../src/features/countries/courtView"
import { TURN_PHASES } from "../../src/types"
import type { EventProjection, MemoSummaryProjection } from "../../src/types"

// ── bandColors ──────────────────────────────────────────────────────────
test("countryAbbreviation: CJK 取前两个字", () => {
	assert.equal(countryAbbreviation("中华联邦"), "中华")
})
test("countryAbbreviation: 英文取首字母组合", () => {
	assert.equal(countryAbbreviation("United Kingdom"), "UK")
})
test("countryAbbreviation: 空字符串回退", () => {
	assert.equal(countryAbbreviation("   "), "??")
})
test("occupationPatternId: 稳定生成", () => {
	assert.equal(occupationPatternId("country_a"), "occupation-pattern-country_a")
})
test("relativeLuminance: 白色亮度高于黑色", () => {
	assert.ok(relativeLuminance("#ffffff") > relativeLuminance("#000000"))
})
test("textColorFor: 浅色背景配深色文字", () => {
	assert.equal(textColorFor("#ffffff"), "#111827")
	assert.equal(textColorFor("#000000"), "#ffffff")
})

// ── regionGeometry ──────────────────────────────────────────────────────
const square: Array<[number, number]> = [
	[0, 0],
	[10, 0],
	[10, 10],
	[0, 10],
]
test("geometryToPoints: 生成 SVG points 字符串", () => {
	assert.equal(geometryToPoints(square), "0,0 10,0 10,10 0,10")
})
test("geometryCentroid: 正方形质心", () => {
	const [cx, cy] = geometryCentroid(square)
	assert.equal(cx, 5)
	assert.equal(cy, 5)
})
test("computeViewBox: 含 5% 边距", () => {
	const vb = computeViewBox([{ geometry: square } as never])
	assert.equal(vb.width, 11)
	assert.equal(vb.height, 11)
	assert.equal(vb.minX, -0.5)
})
test("isFrontBorderRegion: 命中边界地区", () => {
	const fronts = [{ borderRegionsA: ["r1"], borderRegionsB: ["r2"] }]
	assert.equal(isFrontBorderRegion("r1", fronts), true)
	assert.equal(isFrontBorderRegion("r3", fronts), false)
})
test("battlesForRegion: 按地区计数", () => {
	const battles = [{ targetRegionId: "r1" }, { targetRegionId: "r1" }, { targetRegionId: "r2" }]
	assert.equal(battlesForRegion("r1", battles), 2)
	assert.equal(battlesForRegion("r3", battles), 0)
})

// ── bands ───────────────────────────────────────────────────────────────
test("normalizedBandVisual: 已知档位词映射", () => {
	assert.equal(normalizedBandVisual("很低").colorToken, "danger")
	assert.equal(normalizedBandVisual("很高").colorToken, "good")
	assert.equal(normalizedBandVisual("中等").widthPercent, 60)
})
test("normalizedBandVisual: 未知档位词回退中性", () => {
	const v = normalizedBandVisual("未知词")
	assert.equal(v.colorToken, "neutral")
	assert.equal(v.widthPercent, 50)
})
test("magnitudeBandVisual: 已知档位词映射", () => {
	assert.equal(magnitudeBandVisual("告急").colorToken, "danger")
	assert.equal(magnitudeBandVisual("充裕").colorToken, "good")
})
test("actionIconFor: 缺省回退圆点", () => {
	assert.equal(actionIconFor(undefined), "•")
	assert.equal(actionIconFor("🔥"), "🔥")
})

// ── filters ─────────────────────────────────────────────────────────────
const events: EventProjection[] = [
	{ id: "e1", turn: 3, sequence: 2, domain: "WAR", type: "war.battle_resolved", description: "a", actorCountryIds: ["c1"], subjectIds: [], numericImpact: { war_id: "war_1" } },
	{ id: "e2", turn: 1, sequence: 1, domain: "ECONOMY", type: "economy.tax", description: "b", actorCountryIds: ["c2"], subjectIds: [], numericImpact: {} },
	{ id: "e3", turn: 2, sequence: 4, domain: "WAR", type: "military.recon", description: "c", actorCountryIds: ["c1"], subjectIds: [], numericImpact: {} },
]
test("filterEvents: 按 domain 过滤", () => {
	const result = filterEvents(events, { domain: "WAR" })
	assert.equal(result.length, 2)
})
test("filterEvents: 按事件类型过滤", () => {
	assert.deepEqual(filterEvents(events, { type: "military.recon" }).map((event) => event.id), ["e3"])
})
test("filterEvents: warId 同时匹配 numericImpact", () => {
	assert.deepEqual(filterEvents(events, { warId: "war_1" }).map((event) => event.id), ["e1"])
})
test("filterEvents: 按 countryId 过滤", () => {
	const result = filterEvents(events, { countryId: "c2" })
	assert.equal(result.length, 1)
	assert.equal(result[0]!.id, "e2")
})
test("filterEvents: countryId 同时匹配事件主体", () => {
	const subjectEvent = { ...events[0]!, actorCountryIds: [], subjectIds: ["c3"] }
	assert.equal(filterEvents([subjectEvent], { countryId: "c3" }).length, 1)
})
test("sortEventsByTurnAscending: 按回合升序", () => {
	const sorted = sortEventsByTurnAscending(events)
	assert.deepEqual(sorted.map((e) => e.turn), [1, 2, 3])
})
test("sortEventsByTurnDescending: 最新回合优先", () => {
	assert.deepEqual(sortEventsByTurnDescending(events).map((e) => e.turn), [3, 2, 1])
})
test("sortEventsByTurnDescending: 同回合按 sequence 最新优先", () => {
	const sameTurn = [{ ...events[0]!, id: "later", sequence: 9 }, { ...events[0]!, id: "earlier", sequence: 1 }]
	assert.deepEqual(sortEventsByTurnDescending(sameTurn).map((event) => event.id), ["later", "earlier"])
})
test("eventDomainLabel: 中文标签", () => {
	assert.equal(eventDomainLabel("WAR"), "战争")
	assert.equal(eventDomainLabel("SYSTEM_ERROR"), "系统")
})

// ── useSelection reducer ───────────────────────────────────────────────
test("selectionReducer: 选中国家清空地区", () => {
	const next = selectionReducer(
		{ selectedCountryId: "c1", selectedRegionId: "r1" },
		{ type: "SELECT_COUNTRY", countryId: "c2" },
	)
	assert.deepEqual(next, { selectedCountryId: "c2", selectedRegionId: undefined, selectedCellKey: undefined })
})
test("selectionReducer: 选中地区联动控制国", () => {
	const next = selectionReducer(initialSelectionState, {
		type: "SELECT_REGION",
		regionId: "r1",
		controllerCountryId: "c3",
	})
	assert.deepEqual(next, { selectedCountryId: "c3", selectedRegionId: "r1", selectedCellKey: undefined })
})
test("selectionReducer: CLEAR 重置", () => {
	const next = selectionReducer({ selectedCountryId: "c1", selectedRegionId: "r1" }, { type: "CLEAR" })
	assert.deepEqual(next, {})
})

// ── normalize ───────────────────────────────────────────────────────────
test("unitBand: 与后端 _unit_band 边界一致", () => {
	assert.equal(unitBand(0.1), "很低")
	assert.equal(unitBand(0.25), "偏低")
	assert.equal(unitBand(0.45), "中等")
	assert.equal(unitBand(0.65), "较高")
	assert.equal(unitBand(0.85), "很高")
})
test("magnitudeBand: 与后端 _magnitude_band 边界一致", () => {
	assert.equal(magnitudeBand(150, 100), "充裕")
	assert.equal(magnitudeBand(80, 100), "尚可")
	assert.equal(magnitudeBand(40, 100), "吃紧")
	assert.equal(magnitudeBand(10, 100), "告急")
	assert.equal(magnitudeBand(10, 0), "未知")
})
test("normalizeEvent: 战斗事件提取 numeric_impact 字段", () => {
	const raw = {
		id: "evt1",
		turn: 4,
		domain: "WAR",
		type: "war.battle_resolved",
		description: "desc",
		actor_country_ids: ["c1"],
		subject_ids: ["r1", "c2"],
		numeric_impact: { battle_id: "battle_1", front_id: "f1", region_id: "r1", outcome: "STALEMATE", action: "ASSAULT" },
		source_command_id: "cmd_1",
	}
	const result = normalizeEvent(raw)
	assert.equal(result.battleId, "battle_1")
	assert.equal(result.frontId, "f1")
	assert.equal(result.targetRegionId, "r1")
	assert.equal(result.outcome, "STALEMATE")
	assert.equal(result.numericImpact.region_id, "r1")
	assert.equal(result.sourceCommandId, "cmd_1")
})
test("normalizeEvent: 非战斗事件不带战斗字段", () => {
	const raw = { id: "evt2", turn: 1, domain: "ECONOMY", type: "economy.tax", description: "d", actor_country_ids: [], subject_ids: [] }
	const result = normalizeEvent(raw)
	assert.equal(result.battleId, undefined)
})
test("deriveBattlesFromEvents: 仅取当前回合战斗事件", () => {
	const evs: EventProjection[] = [
		{ id: "e1", turn: 5, sequence: 2, domain: "WAR", type: "war.battle_resolved", description: "", actorCountryIds: [], subjectIds: ["war_1"], numericImpact: {}, battleId: "b1", frontId: "f1", targetRegionId: "r1", outcome: "STALEMATE", action: "ASSAULT" },
		{ id: "e2", turn: 4, sequence: 1, domain: "WAR", type: "war.battle_resolved", description: "", actorCountryIds: [], subjectIds: ["war_1"], numericImpact: {}, battleId: "b0", frontId: "f1", targetRegionId: "r1", outcome: "STALEMATE", action: "ASSAULT" },
	]
	const battles = deriveBattlesFromEvents(evs, 5)
	assert.equal(battles.length, 1)
	assert.equal(battles[0]!.id, "b1")
	assert.equal(battles[0]!.warId, "war_1")
})
test("normalizeState: 转换 snake_case 为 camelCase 投影", () => {
	const raw = {
		simulation: { current_turn: 2, status: "RUNNING" },
		viewpoint: "GOD_VIEW",
		countries: {
			c1: { id: "c1", name: "国家一", color: "#ff0000", treasury: 100, stability: 0.5, war_exhaustion: 0.1 },
		},
		regions: {
			r1: {
				id: "r1",
				name: "地区一",
				owner_country_id: "c1",
				controller_country_id: "c1",
				control_status: "NORMAL",
				terrain: "PLAINS",
				fortification_level: 1,
				geometry: [[0, 0], [1, 0], [1, 1]],
			},
		},
		wars: {},
		fronts: {},
		reign_goal_results: [{ country_id: "c1", goal_id: "goal-1", evaluated_turn: 2, fulfilled: true, metric: "treasury_at_least", actual: 1200, target: 1200 }],
		modifier_clamp_events: [{ event_id: "a".repeat(64), turn: 2, kind: "FOOD_YIELD", scope_path: ["WORLD", "COUNTRY:c1"], raw_value: 99, clamped_value: 80, source_ids: ["TECH:t1"] }],
	}
	const state = normalizeState(raw, [])
	assert.equal(state.turn, 2)
	assert.equal(state.maxTurns, 50)
	assert.equal(state.status, "RUNNING")
	assert.equal(state.countries[0]!.id, "c1")
	assert.equal(state.regions[0]!.ownerCountryId, "c1")
	assert.equal(state.regions[0]!.geometry.length, 3)
	assert.equal(state.reignGoalResults[0]!.goalId, "goal-1")
	assert.equal(state.reignGoalResults[0]!.fulfilled, true)
	assert.deepEqual(state.modifierClampEvents[0]!.scopePath, ["WORLD", "COUNTRY:c1"])
})

// ──────────────────────────── v1.15 六边形外轮廓（修复“方框式选中”的几何基础）────

const HEX = 18

test("boundarySegments: 单格有 6 条外沿边", () => {
	assert.equal(boundarySegments([[0, 0]], HEX).length, 6)
})

test("boundarySegments: 相邻两格共享的内部边被剔除", () => {
	assert.equal(boundarySegments([[0, 0], [1, 0]], HEX).length, 10)
})

test("boundarySegments: 中心+6 邻居（12 条内部边）只剩 18 条外沿", () => {
	const flower: Array<[number, number]> = [
		[0, 0],
		...hexNeighbors(0, 0).map((n) => [n.q, n.r] as [number, number]),
	]
	assert.equal(boundarySegments(flower, HEX).length, 18)
})

test("boundarySegments: 每条边长度都等于六边形边长（不会退化成包围盒直线）", () => {
	const segs = boundarySegments([[0, 0], [1, 0], [0, 1]], HEX)
	for (const [a, b] of segs) {
		assert.ok(Math.abs(Math.hypot(a[0] - b[0], a[1] - b[1]) - HEX) < 1e-9)
	}
})

test("boundarySegments: 外轮廓闭合（每个顶点被偶数条边共用）", () => {
	const flower: Array<[number, number]> = [
		[0, 0],
		...hexNeighbors(0, 0).map((n) => [n.q, n.r] as [number, number]),
	]
	const norm = (v: number): string => (Math.abs(v) < 1e-9 ? 0 : v).toFixed(4)
	const degree = new Map<string, number>()
	for (const [a, b] of boundarySegments(flower, HEX)) {
		for (const p of [a, b]) {
			const key = `${norm(p[0])},${norm(p[1])}`
			degree.set(key, (degree.get(key) ?? 0) + 1)
		}
	}
	for (const count of degree.values()) {
		assert.equal(count % 2, 0)
	}
})

test("boundarySegments: 飞地各自成环", () => {
	assert.equal(boundarySegments([[0, 0], [9, 9]], HEX).length, 12)
})

test("boundaryPath: 段数与边数一致", () => {
	const cells: Array<[number, number]> = [[0, 0], [1, 0]]
	const path = boundaryPath(cells, HEX)
	assert.equal((path.match(/M/g) ?? []).length, boundarySegments(cells, HEX).length)
})

test("mergeCells: 去重且保持顺序，忽略 undefined", () => {
	const merged = mergeCells([[[0, 0], [1, 0]], [[1, 0], [2, 0]], undefined])
	assert.equal(merged.length, 3)
	assert.equal(cellKey(merged[0]![0], merged[0]![1]), "0,0")
	assert.equal(cellKey(merged[2]![0], merged[2]![1]), "2,0")
})

// ────────────── Commit 9（court-ui）朝议纯逻辑 ──────────────
// 契约锚点：后端投影为 snake_case，归一化层负责转驼峰并剔除玩家不可见字段。

function rawBreach(over: boolean): Record<string, unknown> {
	return {
		line: "FINANCE_GOLD",
		status: over ? "OVER" : "WITHIN",
		machine_value: over ? 140 : 60,
		threshold: 100,
		threshold_source: "MEMO",
		delta: over ? 40 : 0,
		action_ids: ["act-1"],
	}
}

function rawMinute(patch: Record<string, unknown> = {}): Record<string, unknown> {
	return {
		id: "cm_1",
		simulation_id: "sim-1",
		turn: 3,
		country_id: "C1",
		session_id: "cs_1",
		memo_summaries: [
			{ seat: "INTERIOR_MINISTER", outcome: "COMPLETED", urgency: 3, stance: "守", assessment: "稳", request_or_limit_lines: ["内政线：可动员人力 200"], risk_if_ignored: "民变", to_monarch: "请缓征", normalization_warnings: ["urgency 夹回"] },
			{ seat: "WAR_MINISTER", outcome: "COMPLETED", urgency: 5, stance: "攻", assessment: "急", request_or_limit_lines: [], risk_if_ignored: "失地", to_monarch: "请增兵", normalization_warnings: [] },
			{ seat: "FOREIGN_MINISTER", outcome: "SICK", urgency: null, stance: "", assessment: "", request_or_limit_lines: [], risk_if_ignored: "", to_monarch: "", normalization_warnings: [] },
			{ seat: "FINANCE_MINISTER", outcome: "REPAIRED", urgency: 3, stance: "紧", assessment: "缺金", request_or_limit_lines: [], risk_if_ignored: "破产", to_monarch: "请节流", normalization_warnings: [] },
		],
		advisory_lines: {
			finance_gold: 100,
			finance_manpower: null,
			finance_food: 0,
			finance_source: "MEMO",
			interior_manpower: 200,
			interior_source: "DEGRADED_STOCK",
			stability_cost: null,
			stability_cost_source: "UNKNOWN",
		},
		advisory_line_texts: ["财政线：金 100，人力 未知，粮 0"],
		ruling: {
			dispositions: { WAR_MINISTER: "PARTIAL", FINANCE_MINISTER: "REJECTED", FOREIGN_MINISTER: "UNSTATED", INTERIOR_MINISTER: "" },
			official_command_id: "cmd-1",
			reason: "先守后攻",
			reason_truncated: true,
			validation_repair_used: false,
			hold_downgraded: true,
		},
		line_report: { country_id: "C1", turn: 3, projected: [rawBreach(false)], actual: [rawBreach(true)] },
		reign_goal_result_line: "本朝之志：goal-1，达成。",
		deviations: [
			{ seat: "WAR_MINISTER", kind: "WAR_OVERCOMMIT", triggered: true, applied: true, reason_code: "NO_APPLICABLE_COMMAND", before: "0.4", after: "0.6", rng_seed: "seed-x", rng_roll: 0.12 },
		],
		readbacks: [
			{ seat: "WAR_MINISTER", turn: 2, prediction_id: "pr_1", status: "HIT", evidence_event_ids: ["ev-1"], trust_before_band: "中等", trust_after_band: "较高", trust_direction: "上升", summary: "应验" },
		],
		replacements: [
			{ seat: "FINANCE_MINISTER", reason: "LOSS_OF_TRUST", turn: 3, outgoing_person_id: "p1", incoming_person_id: "p2", outgoing_tenure_turns: 7, invalidated_prediction_ids: ["pr_9"], trust_after_reset: 0.5 },
		],
		created_at: "2026-08-07T00:00:00Z",
		...patch,
	}
}

test("normalizeCourtMinute：蛇形转驼峰且五段结构完整", () => {
	const m = normalizeCourtMinute(rawMinute())
	assert.equal(m.id, "cm_1")
	assert.equal(m.simulationId, "sim-1")
	assert.equal(m.countryId, "C1")
	assert.equal(m.sessionId, "cs_1")
	assert.equal(m.memoSummaries.length, 4)
	assert.equal(m.lineReport.actual[0]!.machineValue, 140)
	assert.equal(m.ruling.officialCommandId, "cmd-1")
	assert.equal(m.readbacks[0]!.predictionId, "pr_1")
	assert.equal(m.replacements[0]!.outgoingTenureTurns, 7)
	assert.equal(m.reignGoalResultLine, "本朝之志：goal-1，达成。")
})

test("normalizeCourtMinute：称病席位的急迫度是 undefined，不得伪造 0", () => {
	const sick = normalizeCourtMinute(rawMinute()).memoSummaries.find((s) => s.outcome === "SICK")!
	assert.equal(sick.urgency, undefined)
})

test("normalizeAdvisoryLimits：缺失额度是 undefined，0 仍然是 0", () => {
	const l = normalizeCourtMinute(rawMinute()).advisoryLines
	assert.equal(l.financeManpower, undefined)
	assert.equal(l.financeFood, 0)
	assert.equal(l.interiorSource, "DEGRADED_STOCK")
	assert.equal(l.stabilityCost, undefined)
})

test("normalizeCourtRuling：空裁断口径归一为 UNSTATED", () => {
	const d = normalizeCourtMinute(rawMinute()).ruling.dispositions
	assert.equal(d.INTERIOR_MINISTER, "UNSTATED")
	assert.equal(d.WAR_MINISTER, "PARTIAL")
	assert.equal(d.FINANCE_MINISTER, "REJECTED")
})

test("normalizeExecutionDeviation：rng_seed / rng_roll 不得出现在前端投影里", () => {
	const d = normalizeExecutionDeviation({ seat: "WAR_MINISTER", kind: "WAR_OVERCOMMIT", triggered: true, applied: true, reason_code: "X", before: "a", after: "b", rng_seed: "seed", rng_roll: 0.5 })
	assert.equal(Object.prototype.hasOwnProperty.call(d, "rngSeed"), false)
	assert.equal(Object.prototype.hasOwnProperty.call(d, "rngRoll"), false)
	assert.equal(Object.keys(d).length, 7)
})

test("normalizeReplacementRecord：不携带 trust_after_reset", () => {
	const r = normalizeReplacementRecord({ seat: "FINANCE_MINISTER", reason: "LOSS_OF_TRUST", turn: 3, outgoing_person_id: "p1", incoming_person_id: "p2", outgoing_tenure_turns: 7, invalidated_prediction_ids: [], trust_after_reset: 0.5 })
	assert.equal(Object.prototype.hasOwnProperty.call(r, "trustAfterReset"), false)
	assert.equal(r.outgoingTenureTurns, 7)
})

test("normalizeCourtStateResponse：带国家过滤也保持 {turn, countries} 形状", () => {
	const res = normalizeCourtStateResponse({
		turn: 4,
		countries: [{ country_id: "C1", schema_version: 1, seats: [{ seat: "MONARCH", incumbent_name: "王", trust_band: "较高", tenure_turns: 4, last_readback: null }] }],
	})
	assert.equal(res.turn, 4)
	assert.equal(res.countries.length, 1)
	assert.equal(res.countries[0]!.seats[0]!.incumbentName, "王")
	assert.equal(res.countries[0]!.seats[0]!.lastReadback, undefined)
})

test("buildCourtMinuteSections：恒为固定五段，空数据也占位", () => {
	const empty = normalizeCourtMinute(rawMinute({
		memo_summaries: [],
		deviations: [],
		readbacks: [],
		replacements: [],
		line_report: { country_id: "C1", turn: 3, projected: [], actual: [] },
	}))
	const sections = buildCourtMinuteSections(empty)
	assert.equal(sections.length, 5)
	assert.deepEqual(sections.map((s) => s.id), [...COURT_MINUTE_SECTION_IDS])
	assert.equal(sections[0]!.itemCount, 0)
	assert.equal(sections[0]!.empty, true)
	assert.equal(sections[4]!.empty, true)
})

test("buildCourtMinuteSections：有数据时不报空，顺序不变", () => {
	const sections = buildCourtMinuteSections(normalizeCourtMinute(rawMinute()))
	assert.equal(sections.length, 5)
	assert.deepEqual(sections.map((s) => s.id), [...COURT_MINUTE_SECTION_IDS])
	assert.equal(sections[0]!.itemCount, 4)
	assert.equal(sections[0]!.empty, false)
	assert.equal(sections[4]!.empty, false)
})

test("sortMemoSummaries：急迫度降序、同级按席位顺序、称病垫底", () => {
	const sorted = sortMemoSummaries(normalizeCourtMinute(rawMinute()).memoSummaries)
	assert.deepEqual(sorted.map((s) => s.seat), ["WAR_MINISTER", "FINANCE_MINISTER", "INTERIOR_MINISTER", "FOREIGN_MINISTER"])
})

test("seatBadges：称病 / 已修复 / 字段夹回 都不省略", () => {
	const m = normalizeCourtMinute(rawMinute())
	const bySeat = (seat: string): MemoSummaryProjection => m.memoSummaries.find((s) => s.seat === seat)!
	assert.deepEqual(seatBadges(bySeat("FOREIGN_MINISTER")).map((b) => b.label), ["称病"])
	assert.deepEqual(seatBadges(bySeat("FINANCE_MINISTER")).map((b) => b.label), ["已修复"])
	assert.deepEqual(seatBadges(bySeat("INTERIOR_MINISTER")).map((b) => b.label), ["字段夹回 1"])
	assert.deepEqual(seatBadges(bySeat("WAR_MINISTER")), [])
})

test("minuteBadges：HOLD / 截断 / 阳奉阴违 / 越线 / 人事 / 称病 都出徽标", () => {
	const labels = minuteBadges(normalizeCourtMinute(rawMinute())).map((b) => b.label)
	assert.ok(labels.includes("HOLD 兜底"))
	assert.ok(labels.includes("理由已截断"))
	assert.ok(labels.includes("阳奉阴违 1"))
	assert.ok(labels.includes("实际越线 1"))
	assert.ok(labels.includes("人事更替 1"))
	assert.ok(labels.includes("称病 1"))
})

test("minuteBadges：每个徽标都自带文字，颜色不是唯一状态表达", () => {
	for (const b of minuteBadges(normalizeCourtMinute(rawMinute()))) {
		assert.ok(b.label.length > 0)
	}
})

test("formatLimitValue / limitSourceNote：未知不得写成 0", () => {
	assert.equal(formatLimitValue(undefined), "未知")
	assert.equal(formatLimitValue(0), "0")
	assert.equal(limitSourceNote("MEMO"), "")
	assert.equal(limitSourceNote("DEGRADED_STOCK"), "（退化为真实存量）")
	assert.equal(limitSourceNote("UNKNOWN"), "（未知）")
})

test("advisoryLineTextsOf：优先后端文本，缺失时本地兜底写「未知」", () => {
	assert.deepEqual(advisoryLineTextsOf(normalizeCourtMinute(rawMinute())), ["财政线：金 100，人力 未知，粮 0"])
	const lines = advisoryLineTextsOf(normalizeCourtMinute(rawMinute({ advisory_line_texts: [] })))
	assert.equal(lines.length, 3)
	assert.ok(lines[0]!.includes("未知"))
	assert.ok(lines[1]!.includes("（退化为真实存量）"))
	assert.ok(lines[2]!.includes("未知"))
})

test("filterMinutes / availableMinuteTurns / pickMinute：只认精确回合", () => {
	const a = normalizeCourtMinute(rawMinute({ id: "cm_a", turn: 1 }))
	const b = normalizeCourtMinute(rawMinute({ id: "cm_b", turn: 3 }))
	const other = normalizeCourtMinute(rawMinute({ id: "cm_c", turn: 3, country_id: "C2" }))
	const all = [b, other, a]
	assert.equal(filterMinutes(all, { countryId: "C1" }).length, 2)
	assert.deepEqual(availableMinuteTurns(filterMinutes(all, { countryId: "C1" })), [1, 3])
	assert.equal(pickMinute(all, "C1", 3)!.id, "cm_b")
	assert.equal(pickMinute(all, "C1", 2), undefined)
	assert.equal(pickMinute(all, "C1")!.id, "cm_b")
})

test("mergeMinutes：回放模式绝不混入实时纪要", () => {
	const existing = [normalizeCourtMinute(rawMinute({ id: "cm_a", turn: 1 }))]
	const incoming = [normalizeCourtMinute(rawMinute({ id: "cm_b", turn: 9 }))]
	assert.equal(mergeMinutes(existing, incoming, { replay: true }), existing)
	assert.deepEqual(mergeMinutes(existing, incoming, { replay: false }).map((m) => m.id), ["cm_a", "cm_b"])
})

test("mergeMinutes：同 id 以新纪要覆盖，不重复", () => {
	const existing = [normalizeCourtMinute(rawMinute({ id: "cm_a", turn: 1 }))]
	const incoming = [normalizeCourtMinute(rawMinute({ id: "cm_a", turn: 1, session_id: "cs_new" }))]
	const merged = mergeMinutes(existing, incoming, { replay: false })
	assert.equal(merged.length, 1)
	assert.equal(merged[0]!.sessionId, "cs_new")
})

test("monarchCallOf：国家主状态只采用君主，不被大臣覆盖", () => {
	const calls = [
		{ countryId: "C1", seat: "WAR_MINISTER" as const },
		{ countryId: "C1", seat: "MONARCH" as const },
		{ countryId: "C1", seat: "INTERIOR_MINISTER" as const },
	]
	assert.equal(monarchCallOf(calls, "C1")!.seat, "MONARCH")
	assert.equal(monarchCallOf(calls, "C2"), undefined)
})

test("monarchCallOf：旧单领袖记录（无 seat）仍视作国家主状态", () => {
	const calls = [{ countryId: "C1", seat: undefined }]
	assert.equal(monarchCallOf(calls, "C1")!.countryId, "C1")
})

test("ministerCallsOf：四席按固定顺序且不含君主", () => {
	const calls = [
		{ countryId: "C1", seat: "INTERIOR_MINISTER" as const },
		{ countryId: "C1", seat: "MONARCH" as const },
		{ countryId: "C1", seat: "WAR_MINISTER" as const },
		{ countryId: "C1", seat: "FOREIGN_MINISTER" as const },
		{ countryId: "C1", seat: "FINANCE_MINISTER" as const },
		{ countryId: "C2", seat: "WAR_MINISTER" as const },
	]
	assert.deepEqual(ministerCallsOf(calls, "C1").map((c) => c.seat), ["WAR_MINISTER", "FINANCE_MINISTER", "FOREIGN_MINISTER", "INTERIOR_MINISTER"])
})

test("seatRank：未知席位排到最后", () => {
	assert.ok(seatRank("NOT_A_SEAT") > seatRank("MONARCH"))
})

test("trustDirectionSymbol：三种方向各有符号", () => {
	assert.equal(trustDirectionSymbol("上升"), "↑")
	assert.equal(trustDirectionSymbol("下降"), "↓")
	assert.equal(trustDirectionSymbol("持平"), "→")
})

test("TURN_PHASES：十一阶段且 INSUBORDINATION 紧随 VALIDATION", () => {
	assert.equal(TURN_PHASES.length, 11)
	assert.equal(TURN_PHASES[TURN_PHASES.indexOf("VALIDATION") + 1], "INSUBORDINATION")
})

