// Build a self-contained, API-free file from the same UI and verified result tables used by the site.
import { writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';
import react from '@vitejs/plugin-react';

const destination = process.argv[2];
if (!destination || !destination.endsWith('.html')) throw new Error('Expected a new output file ending in .html');
const root = fileURLToPath(new URL('../', import.meta.url));
const artifact = await build({
  root, configFile: false, publicDir: false, logLevel: 'warn',
  plugins: [react(), {
    name: 'use-local-system-fonts', enforce: 'pre',
    transform(code, id) {
      if (id.endsWith('/src/styles.css')) return code.replace(/@font-face\s*\{[^}]*\}/g, '');
    },
  }],
  build: {
    write: false, cssCodeSplit: false, modulePreload: false, assetsInlineLimit: 1e7, chunkSizeWarningLimit: 20000,
    rolldownOptions: {
      input: root + 'src/stocks/validation/OfflineReview.tsx',
      output: { codeSplitting: false, format: 'esm' },
    },
  },
});
const chunks = artifact.output.filter(f => f.type === 'chunk');
const assets = artifact.output.filter(f => f.type === 'asset');
if (chunks.length !== 1 || assets.length !== 1 || !assets[0].fileName.endsWith('.css')) {
  throw new Error('Offline viewer must have exactly one script and one stylesheet.');
}
const js = chunks[0].code.replaceAll(/<\/script/gi, '<\\/script');
const css = assets[0].source.replaceAll(/<\/style/gi, '<\\/style');
const page = `<!doctype html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<title>多空判断验证 · 2026-12-24 · Richman</title>
<style>${css}
.offline{max-width:1290px;margin:auto;padding:20px clamp(14px,3vw,42px) 52px}
.offline-bar{display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--border);padding-bottom:14px;margin-bottom:16px}
.offline-bar a{color:var(--ink);text-decoration:none;font-weight:670}
.offline footer{color:var(--muted);font-size:.82rem;margin-top:26px}
@media print{.offline-bar button,.oos-tabs,.oos-switch,.oos-controls{display:none!important}.oos-card{break-inside:avoid}}
</style></head><body><div id="root"></div><noscript>需要启用 JavaScript 才能打开本地研究归档。</noscript>
<script type="module">${js}</script></body></html>`;
await writeFile(destination, page, { flag: 'wx', mode: 0o600 });
console.log('Offline review written', Buffer.byteLength(page), 'bytes');
