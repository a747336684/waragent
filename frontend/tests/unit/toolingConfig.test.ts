/**
 * 独立于 Vitest 的前端工具配置回归测试。
 * 用法：tsx tests/unit/toolingConfig.test.ts
 */
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"

const frontendRoot = fileURLToPath(new URL("../../", import.meta.url))
const viteConfig = readFileSync(new URL("vite.config.ts", `file://${frontendRoot}`), "utf8")
const playwrightConfig = readFileSync(new URL("playwright.config.ts", `file://${frontendRoot}`), "utf8")

const vitePort = viteConfig.match(/\bport:\s*(\d+)/)?.[1]
const playwrightPort = playwrightConfig.match(/baseURL:\s*["']http:\/\/127\.0\.0\.1:(\d+)["']/)?.[1]

assert.ok(vitePort, "Vite development port must be configured")
assert.ok(playwrightPort, "Playwright baseURL must target a loopback port")
assert.equal(
	playwrightPort,
	vitePort,
	`Playwright baseURL port (${playwrightPort}) must match Vite dev port (${vitePort})`,
)

console.log(`PASS tooling configuration: Vite and Playwright both use port ${vitePort}`)
