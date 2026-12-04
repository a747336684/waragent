import assert from "node:assert/strict"
import test from "node:test"

import { SERVER_YAML_PRESETS } from "../../src/features/setup/WorldSetup"

test("numeric stress world is exposed as a one-click server preset", () => {
	const preset = SERVER_YAML_PRESETS.find((item) => item.id === "numeric_stress_world")
	assert.ok(preset)
	assert.match(preset.label, /4 国 30 回合/)
	assert.match(preset.label, /完整第二版/)
})
