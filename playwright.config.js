const { defineConfig, devices } = require("@playwright/test");

module.exports = defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI
    ? [
        ["line"],
        ["json", { outputFile: "test-results/playwright.json" }],
        ["html", { outputFolder: "playwright-report", open: "never" }],
      ]
    : "line",
  use: {
    baseURL: "http://127.0.0.1:8765",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    ...devices["Desktop Chrome"],
  },
  webServer: {
    command: "node scripts/e2e_server.mjs",
    url: "http://127.0.0.1:8765/api/health/live",
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
