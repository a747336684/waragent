/**
 * 朝议 e2e 的可执行契约层：不依赖 @playwright/test / Chromium。
 * Playwright spec 仍保留给有浏览器的环境；本文件保证沙盒也能验三条 DoD。
 */
import { test } from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

const html = readFileSync(
	path.resolve(path.dirname(fileURLToPath(import.meta.url)), "fixtures/court-panel.html"),
	"utf8",
)

const SECTION_TITLES = [
	"一、奏报摘要",
	"二、两条线",
	"三、君主裁断",
	"四、越线与执行偏移",
	"五、上回合回读",
]

test("fixture contains the five fixed court sections in order", () => {
	const headings = [...html.matchAll(/<h4>([^<]+)<\/h4>/g)].map((match) => match[1]!)
	assert.deepEqual(headings, SECTION_TITLES)
	assert.match(html, /id="country-panel-court"/)
	assert.match(html, /id="court-turn-select"/)
})

test("fixture replay path disables the turn picker and hides live minutes", () => {
	assert.match(html, /select\.disabled = true/)
	assert.match(html, /liveLeak\.hidden = true/)
	assert.match(html, /params\.get\("replay"\)/)
	assert.doesNotMatch(html, /liveLeak\.hidden = false/)
})

test("fixture never contains raw prompts, raw responses, or trust floats", () => {
	const lower = html.toLowerCase()
	assert.equal(lower.includes("system:"), false)
	assert.equal(html.includes("你是"), false)
	assert.equal(lower.includes("raw_response"), false)
	assert.equal(/信任\s*0\.\d+/.test(html), false)
})
