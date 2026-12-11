import { defineConfig } from '@playwright/test';
import { fileURLToPath } from 'node:url';

const executablePath = process.env.WAYFARE_CHROMIUM_PATH;
const python = process.env.WAYFARE_TEST_PYTHON || 'python';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:5177',
    browserName: 'chromium',
    launchOptions: executablePath ? { executablePath } : {},
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: `"${python}" -m tests.support.frontend_demo`,
      cwd: fileURLToPath(new URL('../backend/', import.meta.url)),
      url: 'http://127.0.0.1:8767/api/health',
      timeout: 60_000,
    },
    {
      command: 'node node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 5177 --strictPort',
      env: { API_PROXY_TARGET: 'http://127.0.0.1:8767' },
      url: 'http://127.0.0.1:5177',
    },
  ],
});
