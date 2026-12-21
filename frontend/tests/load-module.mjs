import { after } from 'node:test';
import { createServer } from 'vite';

// Render tests run in parallel. Skip the browser plugins and their shared dependency cache.
const server = await createServer({
  root: import.meta.dirname + '/..',
  configFile: false,
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());

export function loadModule(path) {
  return server.environments.ssr.runner.import(path);
}
