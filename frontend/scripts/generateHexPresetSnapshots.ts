/**
 * 一次性离线生成脚本（施工规格 §25.7）：把 WorldSetup.tsx 中固定种子的 5 套六边形预设布局计算一次，
 * 固化保存为 JSON 快照文件，避免每次开局重新计算导致的地图不可复现风险。
 * 不修改 buildHexScenario / hexWorldGen.ts 的任何导出，仅调用其现有纯函数接口。
 * 运行：node --experimental-strip-types scripts/generateHexPresetSnapshots.ts
 */
import { writeFileSync, mkdirSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { buildHexScenario } from "../src/features/setup/hexWorldGen.ts"
import { DEFAULT_BUILDER_PARAMS, type WorldBuilderParams } from "../src/features/setup/scenarioBuilder.ts"

const __dirname = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = join(__dirname, "../src/features/setup/hexPresetSnapshots")

// 与 WorldSetup.tsx 中 HEX_PRESETS 完全一致的参数（固定种子）。
const PRESETS: Array<{ id: string; params: WorldBuilderParams }> = [
	{
		id: "hex_small",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形小规模", seed: 1101, countryCountMin: 4, countryCountMax: 4, regionsPerCountryMin: 3, regionsPerCountryMax: 3, maxTurns: 20, aggressionMin: 0.3, aggressionMax: 0.6 },
	},
	{
		id: "hex_medium",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形中等规模", seed: 2202, countryCountMin: 6, countryCountMax: 6, regionsPerCountryMin: 3, regionsPerCountryMax: 5, maxTurns: 24, aggressionMin: 0.2, aggressionMax: 0.7 },
	},
	{
		id: "hex_large",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形大规模", seed: 3303, countryCountMin: 8, countryCountMax: 8, regionsPerCountryMin: 4, regionsPerCountryMax: 6, maxTurns: 30, aggressionMin: 0.2, aggressionMax: 0.8 },
	},
	{
		id: "hex_aggressive",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形极端侵略", seed: 4404, countryCountMin: 5, countryCountMax: 5, regionsPerCountryMin: 3, regionsPerCountryMax: 4, maxTurns: 24, aggressionMin: 0.7, aggressionMax: 1.0 },
	},
	{
		id: "hex_balance",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形均势格局", seed: 5505, countryCountMin: 6, countryCountMax: 6, regionsPerCountryMin: 4, regionsPerCountryMax: 4, maxTurns: 24, aggressionMin: 0.35, aggressionMax: 0.45 },
	},
]

mkdirSync(OUT_DIR, { recursive: true })
for (const preset of PRESETS) {
	const scenario = buildHexScenario(preset.params)
	const outPath = join(OUT_DIR, `${preset.id}.json`)
	writeFileSync(outPath, JSON.stringify(scenario, null, 2) + "\n", "utf-8")
	console.log("wrote", outPath)
}
