/* Project switch log (src/web/project_switch_log.py writes logs/project_switches.log), and each window's own project.
 *
 * A session typed in one project could start in another, and nothing showed
 * how the active project had drifted.  This records, on the server:
 *   - every write of localStorage.activeProject in this window, with the code
 *     path that made it (a short stack) and the name on the project button;
 *   - a change another window made (the browser's "storage" event: all
 *     windows of this app share localStorage, so one window's switch moves
 *     the project every other window will start its next session in);
 *   - for each new session, the project this window had on screen, so the
 *     server can flag a session whose folder does not match it.
 * Loaded before every other app script so no write is missed.
 */
(function () {
  const KEY = 'activeProject';
  let WIN = '';
  try {
    WIN = sessionStorage.getItem('vnWindowId') || '';
    if (!WIN) { WIN = Math.random().toString(36).slice(2, 8); sessionStorage.setItem('vnWindowId', WIN); }
  } catch (e) { WIN = Math.random().toString(36).slice(2, 8); }

  function label() {
    const el = document.getElementById('project-label');
    return el ? (el.textContent || '').replace(/\s*project\s*$/i, '').trim() : '';
  }
  function allView() {
    try { return localStorage.getItem('vnAllProjects') === '1'; } catch (e) { return false; }
  }
  function stack() {
    try {
      return String(new Error().stack || '').split('\n').slice(3, 9)
        .map(s => s.trim().replace(/https?:\/\/[^/]+\/static\/js\//, '').replace(/\?v=[^:)]*/, ''))
        .join(' < ');
    } catch (e) { return ''; }
  }
  function send(body) {
    body.window = WIN;
    body.label = body.label || label();
    body.all_view = allView() ? 'yes' : 'no';
    body.url = location.pathname + location.hash;
    try {
      const json = JSON.stringify(body);
      if (navigator.sendBeacon) {
        navigator.sendBeacon('/api/project-switch-log', new Blob([json], { type: 'application/json' }));
      } else {
        fetch('/api/project-switch-log', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: json, keepalive: true }).catch(() => {});
      }
    } catch (e) { /* a record only */ }
  }

  /* This window's own project.  localStorage.activeProject is shared by every window of this app, so a project picked
   * in one window moved where the NEXT session started in every other window, whatever that window showed.  The
   * project this window itself last chose is kept apart (sessionStorage: per window, survives a reload); new
   * sessions start there (socket.js _currentProjectDir).  A new window starts from the shared value. */
  const WKEY = 'vnWindowProject';
  let _own = '';
  try { _own = sessionStorage.getItem(WKEY) || localStorage.getItem(KEY) || ''; } catch (e) { _own = ''; }
  function _keep(v) {
    _own = v || '';
    try { if (_own) sessionStorage.setItem(WKEY, _own); else sessionStorage.removeItem(WKEY); } catch (e) {}
  }

  // Every write of the active project in this window.
  try {
    const proto = Storage.prototype;
    const origSet = proto.setItem, origRemove = proto.removeItem, origGetItem = proto.getItem;
    proto.setItem = function (k, v) {
      if (this === window.localStorage && k === KEY) {
        let old = null;
        try { old = origGetItem.call(this, KEY); } catch (e) {}
        const nv = String(v);
        if (old !== nv) send({ event: 'switch', old: old || '(none)', new: nv, reason: 'this window', stack: stack() });
        _keep(nv);
      }
      return origSet.apply(this, arguments);
    };
    proto.removeItem = function (k) {
      if (this === window.localStorage && k === KEY) {
        send({ event: 'cleared', old: origGetItem.call(this, KEY) || '(none)', new: '(none)', reason: 'this window', stack: stack() });
        _keep('');
      }
      return origRemove.apply(this, arguments);
    };
  } catch (e) { /* logging only */ }

  // A switch made in another window of this app.
  window.addEventListener('storage', (ev) => {
    if (ev.key !== KEY || ev.oldValue === ev.newValue) return;
    send({ event: 'other-window', old: ev.oldValue || '(none)', new: ev.newValue || '(none)',
           reason: 'another window changed it; this window keeps ' + (_own || '(none)') });
  });

  // Each new session carries the project this window shows.
  function attach() {
    if (typeof socket === 'undefined' || !socket || typeof socket.emit !== 'function') return false;
    if (socket._vnProjectSwitchLog) return true;
    const orig = socket.emit.bind(socket);
    socket.emit = function (ev, data) {
      if (ev === 'start_session' && data && typeof data === 'object' && !data.resume) {
        try {
          data.ui_project = _own || localStorage.getItem(KEY) || '';
          data.ui_label = label();
          data.all_view = allView();
          data.ui_window = WIN;
        } catch (e) {}
      }
      return orig.apply(null, arguments);
    };
    socket._vnProjectSwitchLog = true;
    return true;
  }
  if (!attach()) {
    const t = setInterval(() => { if (attach()) clearInterval(t); }, 250);
    setTimeout(() => clearInterval(t), 60000);
  }

  window.VNProjectSwitchLog = { windowId: WIN, attach };
  /** The project this window shows: where its new sessions start. */
  window.VNWindowProject = { get: () => _own };
})();
