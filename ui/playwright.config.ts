// Browser tests for Ezra Studio (npm run test:e2e). They start the real API + built UI on a
// fresh throwaway database and never call a model; any request that isn't to that local
// server is blocked. Chromium: the one Playwright already has, or `npx playwright install chromium`.
import { defineConfig } from "@playwright/test";

const PORT = 8799;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: "list",
  timeout: 60_000,
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    browserName: "chromium",
    viewport: { width: 1280, height: 900 },
    trace: "off",
  },
  webServer: {
    command: `../.venv/bin/python e2e/serve_test_app.py --port ${PORT}`,
    url: `http://127.0.0.1:${PORT}/api/status`,
    reuseExistingServer: false,
    timeout: 30_000,
  },
});
