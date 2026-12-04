/**
 * 新世界的第二版能力开关。
 *
 * 第二步文明层依赖第一步五席朝廷：只有五席朝廷已开启时，`classical`
 * 规则包才允许启用。这里集中做归一化与场景材料化，避免自定义世界、固定
 * 六边形预设和 API 请求各自维护一份容易漂移的判断。
 */
import { attachCourtStep1ToGeneratedScenario } from "./courtScenario"

export const V2_STEP2_RULESET_ID = "classical" as const

export type V2FeatureFlags = {
	step1Enabled: boolean
	step2Enabled: boolean
}

/** 第二步不能脱离第一步单独开启。 */
export function normalizeV2FeatureFlags(flags: V2FeatureFlags): V2FeatureFlags {
	const step1Enabled = flags.step1Enabled === true
	return {
		step1Enabled,
		step2Enabled: step1Enabled && flags.step2Enabled === true,
	}
}

/** 建局请求需要发送的规则包 ID；空串是显式兼容模式。 */
export function rulesetIdForV2FeatureFlags(flags: V2FeatureFlags): string {
	return normalizeV2FeatureFlags(flags).step2Enabled ? V2_STEP2_RULESET_ID : ""
}

/**
 * 把两级开关投影到完整场景：
 * - 全关：单领袖兼容路径，且移除休眠朝廷种子；
 * - 仅第一步：完整五席朝廷，文明层关闭；
 * - 两步全开：完整五席朝廷 + classical 文明层。
 */
export function applyV2FeatureFlagsToGeneratedScenario(
	scenario: Record<string, unknown>,
	flags: V2FeatureFlags,
): Record<string, unknown> {
	const normalized = normalizeV2FeatureFlags(flags)
	if (!normalized.step1Enabled) {
		const compatible: Record<string, unknown> = {
			...scenario,
			court_enabled: false,
			ruleset_id: "",
		}
		delete compatible.courts
		delete compatible.court_constants
		return compatible
	}

	const withCourt = attachCourtStep1ToGeneratedScenario(scenario)
	return {
		...withCourt,
		ruleset_id: rulesetIdForV2FeatureFlags(normalized),
	}
}
