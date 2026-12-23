import { fileURLToPath } from 'node:url';
import { defineConfig } from '@playwright/test';

const backendPort = 18080;
const previewPort = 14173;
const backend = `http://127.0.0.1:${backendPort}`;
const preview = `http://127.0.0.1:${previewPort}`;
const gracefulShutdown = { signal: 'SIGTERM', timeout: 5000 } as const;

export default defineConfig({
  testDir: './e2e',
  globalSetup: './e2e/prepare-archive.ts',
  use: { baseURL: preview, browserName: 'chromium', trace: 'retain-on-failure' },
  webServer: [
    {
      command: `bash frontend/e2e/start-backend.sh ${backendPort} ${previewPort}`,
      cwd: fileURLToPath(new URL('..', import.meta.url)),
      url: `${backend}/api/v1/research/status`,
      gracefulShutdown,
    },
    {
      command: `npm run preview -- --port ${previewPort}`,
      env: { RICHMAN_API_TARGET: backend },
      url: preview,
      gracefulShutdown,
    },
  ],
});
