/* DevelopNode push-only service worker.
 *
 * Served from the site root (GET /sw.js, src/web/routes/push_api.py) so its
 * scope covers the app's pages.  It does exactly three things: show a push
 * as a notification, open the right session when one is tapped, and renew a
 * subscription the browser replaced.
 *
 * There is deliberately NO fetch listener: the worker must never stand
 * between the app and its server (a stale cached page or a swallowed request
 * would be far worse than no alert).  Without one, every request goes to the
 * network exactly as if no worker were installed.
 */
'use strict';

const DEFAULT_TITLE = 'DevelopNode';
const ICON = '/static/developnode.png';

self.addEventListener('install', () => { self.skipWaiting(); });
self.addEventListener('activate', (event) => { event.waitUntil(self.clients.claim()); });

function _payloadOf(event) {
  if (!event.data) return {};
  try { return event.data.json() || {}; } catch (_) {}
  try { return { body: event.data.text() }; } catch (_) {}
  return {};
}

self.addEventListener('push', (event) => {
  // Every push shows a notification: Safari revokes a subscription whose
  // pushes arrive without one, and Chrome shows a generic one anyway.
  const p = _payloadOf(event);
  const options = {
    body: typeof p.body === 'string' ? p.body : '',
    icon: ICON,
    badge: ICON,
    data: {
      url: typeof p.url === 'string' && p.url.charAt(0) === '/' ? p.url : '/',
      sid: typeof p.sid === 'string' ? p.sid : '',
      project: typeof p.project === 'string' ? p.project : '',
    },
  };
  if (typeof p.tag === 'string' && p.tag) {
    // A newer alert for the same session replaces the older one, and still
    // makes a sound.
    options.tag = p.tag;
    options.renotify = true;
  }
  if (Array.isArray(p.actions)) {
    const acts = p.actions
      .filter((a) => a && typeof a.action === 'string' && typeof a.title === 'string')
      .slice(0, 2)
      .map((a) => ({ action: a.action, title: a.title }));
    if (acts.length) options.actions = acts;
  }
  const title = typeof p.title === 'string' && p.title ? p.title : DEFAULT_TITLE;
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const url = new URL(data.url || '/', self.location.origin).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const mine = wins.filter((c) => {
      try { return new URL(c.url).origin === self.location.origin; } catch (_) { return false; }
    });
    if (mine.length) {
      const win = mine.find((c) => c.focused) || mine[0];
      try { await win.focus(); } catch (_) {}
      win.postMessage({
        type: 'vn:open-session', sid: data.sid || '', project: data.project || '',
        action: event.action || '',
      });
      return;
    }
    if (self.clients.openWindow) await self.clients.openWindow(url);
  })());
});

async function _resubscribe(event) {
  const keyResp = await fetch('/api/push/key', { credentials: 'same-origin' });
  if (!keyResp.ok) return;
  const k = await keyResp.json();
  if (!k || !k.key) return;
  const old = event.oldSubscription || null;
  let sub = event.newSubscription || null;
  if (!sub) {
    sub = await self.registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: _keyBytes(k.key),
    });
  }
  const body = sub.toJSON();
  if (old && old.endpoint) body.replaces = old.endpoint;
  await fetch('/api/push/subscribe', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

function _keyBytes(b64url) {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4);
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil(_resubscribe(event).catch(() => {}));
});
