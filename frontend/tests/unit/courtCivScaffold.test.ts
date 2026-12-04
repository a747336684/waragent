/**
 * Commit B0（court-civ-view-scaffold）前端脚手架校验。
 *
 * 为何直接读 enums.py
 * ---------------
 * `src/types.ts` 的文件头把「与 backend/app/domain/enums.py 逐字一致」写成了契约，
 * 但以前没有任何东西强制它。结果就是：A1 给后端 `MilitaryAction` 加了 `BLOCKADE`
 * （D-125），前端还是 10 个成员——契约静默破了一个 commit 那么久。B0 补了那个
 * 成员，同时把「下次再漏就变红」的护欄一并装上：本文件把 Python 源文件当数据读，
 * 而不是把枚举在前端再拄一遍（拄一遍的话，两份手抄会一起错）。
 *
 * 跑法：node --import tsx --test tests/unit/courtCivScaffold.test.ts
 */
import { readFileSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { test } from "node:test"
import assert from "node:assert/strict"

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, "..", "..")
const REPO = resolve(FRONTEND, "..")

const TYPES_TS = readFileSync(resolve(FRONTEND, "src", "types.ts"), "utf8")
const NORMALIZE_TS = readFileSync(
	resolve(FRONTEND, "src", "api", "normalize.ts"),
	"utf8",
)
const DRAWER_TSX = readFileSync(
	resolve(FRONTEND, "src", "features", "countries", "CountryDrawer.tsx"),
	"utf8",
)
const ENUMS_PY = readFileSync(
	resolve(REPO, "backend", "app", "domain", "enums.py"),
	"utf8",
)

/** 取 Python `class Name(str, Enum):` 体内的 `MEMBER = "VALUE"` 的 VALUE，保序。 */
function pythonEnumValues(name: string): string[] {
	const start = ENUMS_PY.indexOf(`class ${name}(str, Enum):`)
	assert.notEqual(start, -1, `enums.py 里找不到 class ${name}(str, Enum)`)
	const rest = ENUMS_PY.slice(start)
	// 下一个顶层声明（class / def / 注释分隔线）为边界。
	const nextTop = rest.slice(1).search(/\n(?:class |def |# =)/)
	const body = nextTop === -1 ? rest : rest.slice(0, nextTop + 1)
	return [...body.matchAll(/^\s{4}([A-Z][A-Z_0-9]*) = "([^"]+)"$/gm)].map(
		(m) => m[2],
	)
}

/** 取 TS `export type Name = "A" | "B"`（单行或多行 `| "X"`）的成员，保序。 */
function tsUnionValues(name: string): string[] {
	const re = new RegExp(`export type ${name} =([\\s\\S]*?)\\n\\n`)
	const m = TYPES_TS.match(re)
	assert.ok(m, `types.ts 里找不到 export type ${name}`)
	return [...m[1].matchAll(/"([A-Z][A-Z_0-9]*)"/g)].map((x) => x[1])
}

// 契约 §4.1：A1 一次性交付的六个文明层枚举，加上本次补齐的 MilitaryAction。
const MIRRORED_ENUMS = [
	"YieldType",
	"StrategicResource",
	"FacilityKind",
	"WorksStatus",
	"RouteStatus",
	"MigrationCause",
	"MilitaryAction",
] as const

for (const name of MIRRORED_ENUMS) {
	test(`${name} 与后端 enums.py 逐字一致`, () => {
		assert.deepEqual(
			tsUnionValues(name),
			pythonEnumValues(name),
			`${name}: 前后端枚举不一致。types.ts 文件头把逐字一致写成了契约，` +
				`改后端枚举时必须同步本文件（含成员顺序）。`,
		)
	})
}

test("MilitaryAction 含 BLOCKADE（A1 的 D-125，B0 补齐）", () => {
	assert.ok(tsUnionValues("MilitaryAction").includes("BLOCKADE"))
})

test("RouteStatus 没有 BLOCKED（那是 WorksStatus 的成员）", () => {
	const route = tsUnionValues("RouteStatus")
	assert.ok(!route.includes("BLOCKED"), `RouteStatus 不得有 BLOCKED：${route}`)
	assert.ok(route.includes("BLOCKADED"))
	assert.ok(tsUnionValues("WorksStatus").includes("BLOCKED"))
})

test("文明层投影字段全部可缺省", () => {
	// 兼容模式（rulesetId 为空）下后端不下发任何一项，全部缺失时前端必须能渲染。
	const m = TYPES_TS.match(/export type CountryCivProjection = \{([\s\S]*?)\n\}/)
	assert.ok(m, "找不到 CountryCivProjection")
	const fields = [...m[1].matchAll(/^\t([A-Za-z]+)(\??):/gm)]
	assert.ok(fields.length >= 7, `字段太少：${fields.length}`)
	for (const [, field, optional] of fields) {
		assert.equal(optional, "?", `CountryCivProjection.${field} 必须可缺省`)
	}
})

test("civ 与 rulesetId 挂在宿主类型上且可缺省", () => {
	assert.match(TYPES_TS, /\n\tciv\?: CountryCivProjection\n/)
	assert.match(TYPES_TS, /\n\trulesetId\?: string\n/)
})

test("CivTermProjection 必须上行兜底来源", () => {
	// 兜底不是错误，但也不能静默——与 backend/app/agents/lexicon.py 的 ResolvedFrom 对应。
	const m = TYPES_TS.match(/export type CivTermProjection = \{([\s\S]*?)\n\}/)
	assert.ok(m, "找不到 CivTermProjection")
	for (const token of ['"LEXICON"', '"BUILTIN"', '"KEY"']) {
		assert.ok(m[1].includes(token), `resolvedFrom 缺 ${token}`)
	}
})

test("B5 normalize.ts 接入国级与格级文明层，字段仍可缺省", () => {
	for (const token of [
		"normalizeCountryCiv",
		"normalizeCellCiv",
		"ledger_entry_count",
		"policy_axes",
		"trade_routes",
	]) {
		assert.ok(NORMALIZE_TS.includes(token), `normalize.ts 缺 B5 接线：${token}`)
	}
})

test("B5 CountryDrawer 有文明只读页签且不在前端重算规则", () => {
	assert.ok(DRAWER_TSX.includes('civ: "文明"'))
	assert.ok(DRAWER_TSX.includes('data-testid="country-civ-panel"'))
	for (const token of ["policyAxes", "ledgerEntries", "tradeRoutes", "worksQueue"]) {
		assert.ok(DRAWER_TSX.includes(token), `文明页签缺 ${token}`)
	}
	assert.ok(!DRAWER_TSX.includes("STABILITY_DRIFT"))
})

test("五席顺序未被改动", () => {
	const m = TYPES_TS.match(/COURT_SEAT_ORDER[^=]*=\s*\[([\s\S]*?)\]/)
	assert.ok(m, "找不到 COURT_SEAT_ORDER")
	const seats = [...m[1].matchAll(/"([A-Z_]+)"/g)].map((x) => x[1])
	assert.equal(seats.length, 5, `五席应为 5，实为 ${seats.length}: ${seats}`)
	assert.ok(seats.includes("MONARCH"))
})


test("D-215/D-218 前端投影与固定五段终局展示已接线", () => {
	for (const token of [
		"ReignGoalResultProjection",
		"ModifierClampEventProjection",
		"reignGoalResults",
		"modifierClampEvents",
		"reignGoalResultLine",
	]) assert.ok(TYPES_TS.includes(token), `types.ts 缺 ${token}`)
	for (const token of ["reign_goal_results", "modifier_clamp_events", "reign_goal_result_line"]) {
		assert.ok(NORMALIZE_TS.includes(token), `normalize.ts 缺 ${token}`)
	}
	assert.ok(DRAWER_TSX.includes("reignGoalResult"))
	assert.ok(DRAWER_TSX.includes("待终局判定"))
})
