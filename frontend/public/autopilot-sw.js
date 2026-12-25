const SEEN_REQUEST = new Request('/__richman_autopilot_seen__');
const SEEN_VERSION = 'richman-autopilot-seen-v1';

self.addEventListener('install', event => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', event => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil((async () => {
    const path = event.notification.data?.url;
    const allowed = path === '/alerts' || /^\/prediction-markets\/0x[a-f0-9]{64}$/i.test(path);
    const target = new URL(allowed ? path : '/autopilot', self.location.origin).href;
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if ('focus' in client) {
        await client.focus();
        if ('navigate' in client && client.url !== target) await client.navigate(target);
        return;
      }
    }
    if (self.clients.openWindow) await self.clients.openWindow(target);
  })());
});

self.addEventListener('push', event => {
  let payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch {
    payload = { body: event.data ? event.data.text() : '' };
  }
  const title = payload.title || 'Richman · 自动驾驶提醒';
  event.waitUntil(self.registration.showNotification(title, {
    body: payload.body || '有新的自动驾驶线索需要复核。',
    icon: '/brand/richman-mark.png',
    tag: payload.kind === 'probability_move' || payload.kind === 'large_trade' || payload.kind === 'wallet_consensus' || payload.kind === 'market_test'
      ? `richman-market-${payload.notificationId || 'test'}`
      : payload.notificationId ? `richman-autopilot-${payload.notificationId}` : 'richman-autopilot',
    renotify: false,
    data: { url: payload.url || '/autopilot' },
  }));
});

self.addEventListener('periodicsync', event => {
  if (event.tag === 'richman-autopilot') event.waitUntil(checkAutopilot());
});

self.addEventListener('sync', event => {
  if (event.tag === 'richman-autopilot') event.waitUntil(checkAutopilot());
});

async function readSeen(cache) {
  const response = await cache.match(SEEN_REQUEST);
  if (!response) return null;
  try { return await response.json(); } catch { return null; }
}

async function writeSeen(cache, revision, ids) {
  await cache.put(SEEN_REQUEST, new Response(JSON.stringify({ revision, ids: ids.slice(0, 80) }), {
    headers: { 'content-type': 'application/json' },
  }));
}

async function checkAutopilot() {
  if (!self.registration || typeof self.registration.showNotification !== 'function') return;
  let response;
  try {
    response = await fetch('/api/v1/research/autopilot', { cache: 'no-store' });
  } catch {
    return;
  }
  if (!response.ok) return;
  let data;
  try { data = await response.json(); } catch { return; }
  if (data.dataMode !== 'live' || !data.preferences?.notifyBrowser) return;
  const fresh = new Set((data.actions || []).filter(item => item.dataStatus === 'fresh').map(item => item.instrumentId));
  const priority = (data.notifications || []).filter(item => item.level === 'priority'
    && (item.instrumentIds || []).some(id => fresh.has(id)));
  const fingerprint = item => `${item.id}:${item.kind}:${(item.instrumentIds || []).join(',')}:${item.action}`;
  const current = priority.map(fingerprint);
  const cache = await caches.open(SEEN_VERSION);
  const previous = await readSeen(cache);
  const known = new Set(Array.isArray(previous?.ids) ? previous.ids : []);
  const first = priority.find(item => !known.has(fingerprint(item)));
  const visible = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
    .some(client => client.visibilityState === 'visible' && new URL(client.url).pathname === '/autopilot');
  if (first && !visible && previous?.revision === data.preferences.revision) {
    try {
      await self.registration.showNotification('Richman · 研究提醒', {
        body: '有新的优先线索，请打开终端复核。',
        tag: 'richman-autopilot',
        renotify: false,
        data: { url: '/autopilot' },
      });
    } catch { /* Permission or platform delivery can be unavailable. */ }
  }
  await writeSeen(cache, data.preferences.revision, current);
}
