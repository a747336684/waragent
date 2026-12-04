import assert from "node:assert/strict"
import { test } from "node:test"

import { createSimulationFromScenario } from "../../src/api/client"
import { buildHexScenario } from "../../src/features/setup/hexWorldGen"
import {
	DEFAULT_BUILDER_PARAMS,
	clampBuilderParams,
} from "../../src/features/setup/scenarioBuilder"
import {
	V2_STEP2_RULESET_ID,
	applyV2FeatureFlagsToGeneratedScenario,
	normalizeV2FeatureFlags,
	rulesetIdForV2FeatureFlags,
} from "../../src/features/setup/versionFeatures"

function buildWith(step1Enabled: boolean, step2Enabled: boolean): Record<string, unknown> {
	return buildHexScenario({
		...DEFAULT_BUILDER_PARAMS,
		name: "第二版开关回归",
		seed: 20260826,
		countryCountMin: 2,
		countryCountMax: 2,
		regionsPerCountryMin: 2,
		regionsPerCountryMax: 2,
		maxTurns: 12,
		v2Step1Enabled: step1Enabled,
		v2Step2Enabled: step2Enabled,
	})
}

test("新世界默认开启两步并给完整链路 50 回合", () => {
	assert.equal(DEFAULT_BUILDER_PARAMS.v2Step1Enabled, true)
	assert.equal(DEFAULT_BUILDER_PARAMS.v2Step2Enabled, true)
	assert.equal(DEFAULT_BUILDER_PARAMS.maxTurns, 50)
})

test("第二步不能脱离第一步单独开启", () => {
	assert.deepEqual(normalizeV2FeatureFlags({ step1Enabled: false, step2Enabled: true }), {
		step1Enabled: false,
		step2Enabled: false,
	})
	assert.equal(rulesetIdForV2FeatureFlags({ step1Enabled: false, step2Enabled: true }), "")
	const clamped = clampBuilderParams({
		...DEFAULT_BUILDER_PARAMS,
		v2Step1Enabled: false,
		v2Step2Enabled: true,
	})
	assert.equal(clamped.v2Step2Enabled, false)
})

test("三个有效模式映射为兼容、第一步和完整第二版", () => {
	const legacy = buildWith(false, false)
	assert.equal(legacy.court_enabled, false)
	assert.equal(legacy.ruleset_id, "")
	assert.equal("courts" in legacy, false)
	assert.equal("court_constants" in legacy, false)

	const step1 = buildWith(true, false)
	assert.equal(step1.court_enabled, true)
	assert.equal(step1.ruleset_id, "")
	assert.equal(typeof step1.courts, "object")
	assert.equal(typeof step1.court_constants, "object")

	const full = buildWith(true, true)
	assert.equal(full.court_enabled, true)
	assert.equal(full.ruleset_id, V2_STEP2_RULESET_ID)
	assert.equal(typeof full.courts, "object")
})

test("预设快照关闭第一步时会移除休眠朝廷并强制关闭第二步", () => {
	const full = buildWith(true, true)
	const compatible = applyV2FeatureFlagsToGeneratedScenario(full, {
		step1Enabled: false,
		step2Enabled: true,
	})
	assert.equal(compatible.court_enabled, false)
	assert.equal(compatible.ruleset_id, "")
	assert.equal("courts" in compatible, false)
	assert.equal("court_constants" in compatible, false)
})

test("建局 HTTP 请求显式携带 classical，避免静默落入兼容模式", async () => {
	const originalFetch = globalThis.fetch
	let body: Record<string, unknown> | undefined
	globalThis.fetch = async (_input, init) => {
		body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>
		return new Response(JSON.stringify({
			id: "sim-v2",
			scenario_id: "scenario-v2",
			status: "CREATED",
			current_turn: 0,
			max_turns: 50,
			random_seed: 20260826,
			created_at: "2026-08-26T00:00:00Z",
		}), { status: 200, headers: { "Content-Type": "application/json" } })
	}
	try {
		await createSimulationFromScenario({
			scenario: { scenario_id: "scenario-v2" },
			rulesetId: V2_STEP2_RULESET_ID,
		})
	} finally {
		globalThis.fetch = originalFetch
	}
	assert.equal(body?.ruleset_id, V2_STEP2_RULESET_ID)
})
