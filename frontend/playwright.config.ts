import { defineConfig } from "@playwright/test"

// WarAgent 端到端测试配置（步骤 1 仅接入，具体用例在后续步骤补充）。
export default defineConfig({
  testDir: "tests/e2e",
  timeout: 30_000,
  use: {
    baseURL: "http://127.0.0.1:5180",
    trace: "retain-on-failure",
  },
})
