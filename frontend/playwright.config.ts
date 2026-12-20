import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

export default defineConfig({
  testDir: "./tests/browser",
  // The real Python API has a single session. Run browser contexts sequentially.
  workers: 1,
  use: {
    baseURL: "http://127.0.0.1:3000",
    channel: "chrome",
    timezoneId: "UTC",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "env PYTHONPATH=src .venv/bin/python -B frontend/tests/browser_fixture.py",
      cwd: fileURLToPath(new URL("../", import.meta.url)),
      port: 8765,
      reuseExistingServer: false,
    },
    {
      command: "npm run dev",
      url: "http://127.0.0.1:3000/",
      env: { NEXT_TELEMETRY_DISABLED: "1" },
      reuseExistingServer: false,
    },
  ],
});
