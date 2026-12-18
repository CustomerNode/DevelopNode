/* Web Push for this device: alerts while the app is closed.
 *
 * window.VNPush = {
 *   supported()  -> true when this browser can take push alerts here
 *   state()      -> Promise of 'unsupported' | 'needs-install' | 'off' | 'on' | 'denied'
 *   enable()     -> Promise of {ok, state, error?}; call it from a tap
 *   disable()    -> Promise of {ok, state}
 *   test()       -> Promise of {ok, error?}; one test alert to this device only
 * }
 *
 * No control is drawn here: the opt-in is placed by whoever calls enable().
 * The worker (/sw.js) is registered only by enable(), so a device that never
 * opted in runs exactly as before.  A server without the push routes answers
 * 404 to /api/push/key, which reads as 'unsupported', never as an error.
 *
 * Opening a session from an alert: the worker posts {type: 'vn:open-session',
 * sid, project} to an open window; a cold start arrives as /?chat=<id> with
 * push_project=<project>, read once here (before the app restores its
 * session) and removed from the address.
 */
(function () {
  'use strict';

  const SW_URL = '/sw.js';
  let _keyCache = null;       // {key, enabled} once read; false when the server has no push

  // ---------------------------------------------------------------- cold start
  // An alert opened with the app closed names the session's project, so the
  // app's own restore (which reads activeProject and ?chat=) lands on it.
  try {
    const u = new URL(window.location.href);
    const proj = u.searchParams.get('push_project');
    if (proj !== null) {
      if (proj && u.searchParams.get('chat')) {
        try { localStorage.setItem('activeProject', proj); } catch (_) {}
      }
      u.searchParams.delete('push_project');
      history.replaceState(history.state, '', u.pathname + u.search + u.hash);
    }
  } catch (_) {}

  // ---------------------------------------------------------------- helpers
  function _isAppleMobile() {
    const ua = navigator.userAgent || '';
    if (/iPad|iPhone|iPod/.test(ua)) return true;
    // An iPad asks for the desktop site and says "Macintosh"; touch gives it away.
    return /Macintosh/.test(ua) && (navigator.maxTouchPoints || 0) > 1;
  }

  function _installed() {
    if (navigator.standalone === true) return true;
    try { return window.matchMedia('(display-mode: standalone)').matches; } catch (_) { return false; }
  }

  function _apisPresent() {
    return window.isSecureContext !== false && 'serviceWorker' in navigator
      && 'PushManager' in window && 'Notification' in window;
  }

  function supported() {
    if (_isAppleMobile() && !_installed()) return false;
    return _apisPresent();
  }

  function _keyBytes(b64url) {
    const pad = '='.repeat((4 - (b64url.length % 4)) % 4);
    const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function _sameKey(sub, b64url) {
    try {
      const have = sub && sub.options && sub.options.applicationServerKey;
      if (!have) return true;            // the browser does not say: assume it matches
      const a = new Uint8Array(have), b = _keyBytes(b64url);
      if (a.length !== b.length) return false;
      for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
      return true;
    } catch (_) { return true; }
  }

  async function _serverKey(fresh) {
    if (_keyCache !== null && !fresh) return _keyCache;
    try {
      const r = await fetch('/api/push/key', { credentials: 'same-origin' });
      if (r.status === 404) { _keyCache = false; return false; }
      if (!r.ok) return null;          // a passing fault: not remembered
      const j = await r.json();
      _keyCache = (j && j.key) ? { key: j.key, enabled: !!j.enabled } : false;
      return _keyCache;
    } catch (_) { return null; }
  }

  async function _registration() {
    if (!('serviceWorker' in navigator)) return null;
    try { return (await navigator.serviceWorker.getRegistration('/')) || null; } catch (_) { return null; }
  }

  async function _post(url, body) {
    try {
      const r = await fetch(url, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      let j = null;
      try { j = await r.json(); } catch (_) {}
      return { status: r.status, ok: r.ok && !!(j && j.ok), body: j || {} };
    } catch (_) {
      return { status: 0, ok: false, body: { error: 'network' } };
    }
  }

  async function _deviceId(endpoint) {
    // The same short id the server lists (push.device_id_of): sha256, 12 hex.
    const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
    return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 12);
  }

  async function _serverKnows(endpoint) {
    try {
      const r = await fetch('/api/push/devices', { credentials: 'same-origin' });
      if (!r.ok) return null;
      const j = await r.json();
      const id = await _deviceId(endpoint);
      return !!(j && Array.isArray(j.devices) && j.devices.some((d) => d && d.id === id));
    } catch (_) { return null; }
  }

  function _postSub(sub, extra) {
    const body = Object.assign(sub.toJSON(), { alert_on: ['needs'] }, extra || {});
    return _post('/api/push/subscribe', body);
  }

  // ---------------------------------------------------------------- the API
  async function state() {
    if (_isAppleMobile() && !_installed()) return 'needs-install';
    if (!_apisPresent()) return 'unsupported';
    const k = await _serverKey();
    if (k === false || k === null) return 'unsupported';
    if (Notification.permission === 'denied') return 'denied';
    const reg = await _registration();
    const sub = reg ? await reg.pushManager.getSubscription().catch(() => null) : null;
    if (!sub || Notification.permission !== 'granted') return 'off';
    if (!_sameKey(sub, k.key)) return 'off';
    const known = await _serverKnows(sub.endpoint);
    return known === false ? 'off' : 'on';
  }

  async function enable() {
    if (_isAppleMobile() && !_installed()) return { ok: false, state: 'needs-install', error: 'needs_install' };
    if (!_apisPresent()) return { ok: false, state: 'unsupported', error: 'unsupported' };
    // The permission prompt is asked for first, while the tap still counts
    // (Safari drops a prompt asked for after other awaits).
    const permission = Notification.requestPermission();
    let reg;
    try {
      reg = await navigator.serviceWorker.register(SW_URL, { scope: '/' });
    } catch (e) {
      return { ok: false, state: 'unsupported', error: 'worker_failed' };
    }
    const granted = await permission;
    if (granted !== 'granted') {
      return { ok: false, state: granted === 'denied' ? 'denied' : 'off', error: 'permission_' + granted };
    }
    const k = await _serverKey(true);
    if (!k) return { ok: false, state: 'unsupported', error: k === false ? 'no_server_support' : 'server_unreachable' };
    try { await navigator.serviceWorker.ready; } catch (_) {}
    let sub = await reg.pushManager.getSubscription().catch(() => null);
    let replaces = '';
    if (sub && !_sameKey(sub, k.key)) {
      replaces = sub.endpoint;
      try { await sub.unsubscribe(); } catch (_) {}
      sub = null;
    }
    if (!sub) {
      try {
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: _keyBytes(k.key) });
      } catch (e) {
        return { ok: false, state: 'off', error: 'subscribe_failed' };
      }
    }
    const r = await _postSub(sub, replaces ? { replaces } : null);
    if (!r.ok) {
      if (r.status === 404) return { ok: false, state: 'unsupported', error: 'no_server_support' };
      return { ok: false, state: 'off', error: (r.body && r.body.error) || 'server_refused' };
    }
    return { ok: true, state: 'on' };
  }

  async function disable() {
    const reg = await _registration();
    const sub = reg ? await reg.pushManager.getSubscription().catch(() => null) : null;
    if (sub) {
      const endpoint = sub.endpoint;
      try { await sub.unsubscribe(); } catch (_) {}
      await _post('/api/push/unsubscribe', { endpoint });
    }
    return { ok: true, state: await state() };
  }

  async function test() {
    const reg = await _registration();
    const sub = reg ? await reg.pushManager.getSubscription().catch(() => null) : null;
    if (!sub) return { ok: false, error: 'not_subscribed' };
    const r = await _post('/api/push/test', { endpoint: sub.endpoint });
    return r.ok ? { ok: true } : { ok: false, error: (r.body && r.body.error) || 'failed' };
  }

  // ---------------------------------------------------------------- keep it true
  // A device that already opted in is kept subscribed without a tap: a
  // subscription the server lost is posted again, and one made with an older
  // sender key is replaced.  Nothing happens on a device that never opted in.
  async function _sync() {
    if (!_apisPresent() || Notification.permission !== 'granted') return;
    const reg = await _registration();
    if (!reg) return;
    const sub = await reg.pushManager.getSubscription().catch(() => null);
    if (!sub) return;
    const k = await _serverKey();
    if (!k) return;
    if (!_sameKey(sub, k.key)) {
      const old = sub.endpoint;
      try {
        await sub.unsubscribe();
        const fresh = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: _keyBytes(k.key) });
        await _postSub(fresh, { replaces: old });
      } catch (_) {}
      return;
    }
    if ((await _serverKnows(sub.endpoint)) === false) await _postSub(sub);
  }

  // ---------------------------------------------------------------- opening a session
  async function _openSession(sid, project) {
    if (!sid) return;
    try {
      const current = localStorage.getItem('activeProject') || '';
      if (project && project !== current && typeof window.setProject === 'function') {
        await window.setProject(project);
        // app.js keeps the list load setProject started in a top-level let.
        // eslint-disable-next-line no-undef
        const load = (typeof _projectSwitchLoad !== 'undefined') ? _projectSwitchLoad : null;
        if (load && typeof load.then === 'function') {
          try { await load; } catch (_) {}
        }
      }
    } catch (_) {}
    try {
      if (typeof window.openInGUI === 'function') await window.openInGUI(sid);
    } catch (_) {}
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', (event) => {
      const m = event.data;
      if (!m || m.type !== 'vn:open-session' || typeof m.sid !== 'string') return;
      _openSession(m.sid, typeof m.project === 'string' ? m.project : '');
    });
  }

  window.VNPush = { supported, state, enable, disable, test };

  // After the page has settled, never during its first paint.
  window.addEventListener('load', () => { setTimeout(() => { _sync().catch(() => {}); }, 4000); });
})();
