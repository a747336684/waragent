import assert from "node:assert/strict"
import { describe, it } from "node:test"

function expect<T>(actual: T) {
	return {
		toBe(expected: unknown) {
			assert.equal(actual, expected)
		},
		toEqual(expected: unknown) {
			assert.deepEqual(actual, expected)
		},
		not: {
			toBe(expected: unknown) {
				assert.notEqual(actual, expected)
			},
		},
	}
}

import {
	COURT_CONSTANTS_V1,
	COURT_SEAT_ORDER,
	attachCourtStep1ToGeneratedScenario,
	candidatePoolSize,
	courtConstantsForHorizon,
} from "../../src/features/setup/courtScenario"
import { buildHexScenario } from "../../src/features/setup/hexWorldGen"
import { DEFAULT_BUILDER_PARAMS } from "../../src/features/setup/scenarioBuilder"

type JsonObject = Record<string, unknown>

function asRecord(value: unknown, label: string): JsonObject {
	if (typeof value !== "object" || value === null || Array.isArray(value)) {
		throw new Error(`${label} must be an object`)
	}
	return value as JsonObject
}

function buildScenario(seed = 777, maxTurns = 50): JsonObject {
	return buildHexScenario({
		...DEFAULT_BUILDER_PARAMS,
		name: "五席随机世界回归",
		seed,
		countryCountMin: 4,
		countryCountMax: 4,
		regionsPerCountryMin: 3,
		regionsPerCountryMax: 3,
		maxTurns,
	})
}

describe("随机六边形世界的五席朝廷", () => {
	it("同一输入生成完全确定的完整朝廷种子", () => {
		expect(buildScenario()).toEqual(buildScenario())
	})

	it("为每个国家启用五席、候补池与后端 v1 常量", () => {
		const scenario = buildScenario(20260809, 50)
		expect(scenario.court_enabled).toBe(true)
		expect(scenario.court_constants).toEqual(courtConstantsForHorizon(50))
		const constants = asRecord(scenario.court_constants, "court_constants")
		const personnel = asRecord(constants.personnel, "court_constants.personnel")
		const tenure = asRecord(personnel.tenure_turns_by_seat, "tenure_turns_by_seat")
		expect(tenure.MONARCH).toBe(51)
		expect(tenure.WAR_MINISTER).toBe(COURT_CONSTANTS_V1.personnel.tenure_turns_by_seat.WAR_MINISTER)

		const countries = scenario.countries
		expect(Array.isArray(countries)).toBe(true)
		const courts = asRecord(scenario.courts, "courts")
		expect(Object.keys(courts).sort()).toEqual((countries as JsonObject[]).map((country) => String(country.id)).sort())

		const personIds = new Set<string>()
		for (const countryRaw of countries as JsonObject[]) {
			const country = asRecord(countryRaw, "country")
			const countryId = String(country.id)
			const court = asRecord(courts[countryId], `courts.${countryId}`)
			const seats = asRecord(court.seats, `${countryId}.seats`)
			const candidatePool = asRecord(court.candidate_pool, `${countryId}.candidate_pool`)
			expect(Object.keys(seats).sort()).toEqual([...COURT_SEAT_ORDER].sort())
			expect(Object.keys(candidatePool).sort()).toEqual([...COURT_SEAT_ORDER].sort())

			for (const seat of COURT_SEAT_ORDER) {
				const incumbent = asRecord(seats[seat], `${countryId}.${seat}.incumbent`)
				expect(incumbent.eligible_seat).toBe(seat)
				expect(personIds.has(String(incumbent.person_id))).toBe(false)
				personIds.add(String(incumbent.person_id))

				const candidates = candidatePool[seat]
				expect(Array.isArray(candidates)).toBe(true)
				expect((candidates as unknown[]).length).toBe(candidatePoolSize(50, seat))
				for (const candidateRaw of candidates as unknown[]) {
					const candidate = asRecord(candidateRaw, `${countryId}.${seat}.candidate`)
					expect(candidate.eligible_seat).toBe(seat)
					expect(personIds.has(String(candidate.person_id))).toBe(false)
					personIds.add(String(candidate.person_id))
				}
			}

			expect(asRecord(seats.MONARCH, `${countryId}.monarch`).monarch_persona).toEqual(country.persona)
		}
	})

	it("按场景上限材料化君主任期，并升级旧的完整朝廷包", () => {
		// 世界生成器的合法回合域是 1–50；用非默认值验证动态材料化，
		// 不把越界输入在 clamp 后的 50 误当成 73。
		const current = buildScenario(20260826, 37)
		const currentConstants = asRecord(current.court_constants, "court_constants")
		const currentPersonnel = asRecord(currentConstants.personnel, "court_constants.personnel")
		const currentTenure = asRecord(currentPersonnel.tenure_turns_by_seat, "tenure_turns_by_seat")
		expect(currentTenure.MONARCH).toBe(38)

		const stale = JSON.parse(JSON.stringify(current)) as JsonObject
		const staleConstants = asRecord(stale.court_constants, "stale.court_constants")
		const stalePersonnel = asRecord(staleConstants.personnel, "stale.personnel")
		const staleTenure = asRecord(stalePersonnel.tenure_turns_by_seat, "stale.tenure")
		staleTenure.MONARCH = 24
		const upgraded = attachCourtStep1ToGeneratedScenario(stale)
		expect(upgraded).not.toBe(stale)
		const upgradedConstants = asRecord(upgraded.court_constants, "upgraded.court_constants")
		const upgradedPersonnel = asRecord(upgradedConstants.personnel, "upgraded.personnel")
		const upgradedTenure = asRecord(upgradedPersonnel.tenure_turns_by_seat, "upgraded.tenure")
		expect(upgradedTenure.MONARCH).toBe(38)
	})

	it("对旧快照补齐一次后保持幂等", () => {
		const current = buildScenario(99, 20)
		expect(attachCourtStep1ToGeneratedScenario(current)).toBe(current)
		const legacySnapshot = { ...current }
		delete legacySnapshot.court_enabled
		delete legacySnapshot.court_constants
		delete legacySnapshot.courts
		const upgraded = attachCourtStep1ToGeneratedScenario(legacySnapshot)
		expect(upgraded.court_enabled).toBe(true)
		expect(attachCourtStep1ToGeneratedScenario(upgraded)).toBe(upgraded)
	})
})
