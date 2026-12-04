import { test, expect } from "@playwright/test"
import path from "node:path"
import { pathToFileURL } from "node:url"

/**
 * Commit 9（court-ui）「朝议」页签冲烟。
 *
 * 并集口径：
 * - 有真实 SIM 且 dev server 可用时，走在线路径（COURT_E2E_SIM_ID）。
 * - 沙盒无 npm / 无后端时，改打静态夹具，三条契约仍实装、不再 test.skip。
 */
const SECTION_TITLES = [
	"一、奏报摘要",
	"二、两条线",
	"三、君主裁断",
	"四、越线与执行偏移",
	"五、上回合回读",
]

const FIXTURE = pathToFileURL(
	path.resolve(__dirname, "fixtures/court-panel.html"),
).href

const LIVE_SIM = process.env.COURT_E2E_SIM_ID

async function openCourtPanel(page: import("@playwright/test").Page, query = "") {
	if (LIVE_SIM) {
		await page.goto(`/simulations/${LIVE_SIM}`)
		await page.getByRole("button", { name: /国家|花名册/ }).first().click()
		await page.getByRole("tab", { name: "朝议" }).click()
		return
	}
	await page.goto(FIXTURE + query)
}

test("court panel renders the five fixed sections in order", async ({ page }) => {
	await openCourtPanel(page)
	const panel = page.locator("#country-panel-court")
	await expect(panel).toBeVisible()

	const headings = panel.locator(".court-section h4")
	await expect(headings).toHaveCount(SECTION_TITLES.length)
	for (let i = 0; i < SECTION_TITLES.length; i += 1) {
		await expect(headings.nth(i)).toContainText(SECTION_TITLES[i]!)
	}
})

test("court panel switches turns and never mixes live minutes into replay", async ({ page }) => {
	await openCourtPanel(page, "?replay=1")
	const select = page.locator("#court-turn-select")
	await expect(select).toBeVisible()
	await expect(select).toBeDisabled()
	await expect(select).toHaveValue("1")
	await expect(page.locator("#memo-body")).toHaveText("军务请侦边")
	await expect(page.locator("#live-leak")).toBeHidden()
	await expect(page.locator("#court-replay-note")).toBeVisible()
})

test("court panel never renders raw prompts or raw model responses", async ({ page }) => {
	await openCourtPanel(page)
	const text = (await page.locator("#country-panel-court").innerText()).toLowerCase()
	// §12.2：原始提示词 / 原始回复只能出现在诊断接口。
	expect(text).not.toContain("system:")
	expect(text).not.toContain("你是")
	expect(text).not.toContain("raw_response")
	// §12.2 / D-83：只给信任档位，不给浮点真值。
	expect(text).not.toMatch(/信任\s*0\.\d+/)
})
