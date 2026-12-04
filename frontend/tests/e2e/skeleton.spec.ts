import { test, expect } from "@playwright/test"

// 步骤 1 冒烟：前端 “可启动” 即可。需 npm run dev 后才能跑。
test.skip("frontend renders skeleton title", async ({ page }) => {
  await page.goto("/")
  await expect(page.getByRole("heading", { level: 1 })).toContainText("WarAgent")
})
