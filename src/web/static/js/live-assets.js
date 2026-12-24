/* live-assets.js — open tabs pick up a changed card without a reload.
 *
 * Without this the page loads a script only once, so every change to the
 * card's code waits for a manual reload of each open tab.
 *
 * Each watched asset is checked with a HEAD request (the unversioned static
 * URL is served no-cache with Last-Modified) when the tab comes back into
 * view, on focus, and every 30 s while visible.  When the file on disk is
 * newer than the copy this page loaded (the ?v= mtime from versioned_static),
 * the new copy is loaded and `after()` runs.  For the card:
 *   - last-card.css: the <link> gets the new ?v=;
 *   - last-card.js: the new script is added; it replaces window.VNLastCard and
 *     the old copy's document listener stands down (it checks that it is
 *     still the current one), then every drawn card is drawn again from the
 *     JSON it keeps in data-card.  A card whose reply was already sent keeps
 *     its state and is left alone.
 *
 * Files that hand over cleanly to a newer copy of themselves are watched
 * by name below.  Do NOT name a file as 'js' without making it hand over.
 *
 * EVERY other script and stylesheet the page loaded is watched too
 * (_watchEverything): a stylesheet swaps in place, a script is kind 'reload'.
 * So no change to any file of the page can leave an open tab running old
 * code, whether or not anyone remembered to list it.  The versions come from
 * one request (GET /api/static-versions); a server without that route is
 * checked file by file, named watches only.  The same answer carries the page
 * template's version: a newer one than the first seen reloads the tab by the
 * same rules as a 'reload' script.  A file's loaded version is read
 * when it is checked, not when it is watched: a script tag below this one
 * does not exist yet when this file runs.
 *
 * Files that can NOT be loaded twice (sessions.js declares top-level `let`s)
 * are watched with kind 'reload', so an open tab never keeps running an old
 * copy of them.  When one is newer on disk the tab reloads itself the next
 * time it goes out of view, so the reload is never seen and the tab comes
 * back on the new code.  A tab that stays in view reloads once nobody has
 * touched it for IDLE_MS.  It never reloads while the chat box holds unsent
 * text, a dialog is open, a field being typed in has text, voice is
 * capturing, or during an in-app restart.
 */
(function () {
  'use strict';

  const CHECK_MS = 30000;
  const _upgrade = !!(document.currentScript && document.currentScript.hasAttribute('data-vn-live-assets-upgrade'));
  const _watches = [];

  function _loadedVersion(sel, attr) {
    const el = document.querySelector(sel);
    const m = el && /[?&]v=(\d+)/.exec(el.getAttribute(attr) || '');
    return m ? Number(m[1]) : 0;
  }

  async function _diskVersion(path) {
    try {
      const r = await fetch('/static/' + path, { method: 'HEAD', cache: 'no-store' });
      const lm = r.ok ? r.headers.get('Last-Modified') : '';
      const t = lm ? Date.parse(lm) : NaN;
      return isNaN(t) ? 0 : Math.floor(t / 1000);
    } catch (_e) { return 0; }
  }

  function _addScript(path, v) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/static/' + path + '?v=' + v;
      s.onload = resolve;
      s.onerror = reject;
      document.head.appendChild(s);
    });
  }

  /** Watch one file.  kind 'js' | 'css'; after() runs once the new copy is in. */
  function watch(path, kind, after) {
    const sel = kind === 'css' ? 'link[rel="stylesheet"][href*="' + path + '"]' : 'script[src*="' + path + '"]';
    const attr = kind === 'css' ? 'href' : 'src';
    _watches.push({ path, kind, sel, attr, after, have: _loadedVersion(sel, attr), busy: false });
  }

  /** Watch every /static/ script and stylesheet on the page not already watched. */
  function _watchEverything() {
    const named = new Set(_watches.map(w => w.path));
    document.querySelectorAll('script[src^="/static/"], link[rel="stylesheet"][href^="/static/"]').forEach(el => {
      const url = el.getAttribute(el.tagName === 'SCRIPT' ? 'src' : 'href') || '';
      const m = /^\/static\/([^?#]+)\?(?:[^#]*&)?v=\d+/.exec(url);
      if (!m || named.has(m[1]) || m[1].indexOf('scratch/') === 0) return;
      named.add(m[1]);
      watch(m[1], el.tagName === 'SCRIPT' ? 'reload' : 'css', null);
    });
  }

  // The page template's version (templates/index.html) in the first answer
  // that carried one.  A newer one later means the markup changed: the tab
  // reloads by the same rules as a changed 'reload' script.
  let _page = 0;

  /** {path: mtime} for every page file, or null when the server predates it. */
  async function _allVersions() {
    try {
      const r = await fetch('/api/static-versions', { cache: 'no-store' });
      if (!r.ok) return null;
      const j = await r.json();
      if (j && typeof j.page === 'number' && j.page > 0) {
        if (!_page) _page = j.page;
        else if (j.page > _page && !_stale) {
          console.info('[live-assets] the page changed: this tab reloads the next time it is out of view');
          _stale = true;
        }
      }
      return j && j.files ? j.files : null;
    } catch (_e) { return null; }
  }

  let _stale = false;
  // A tab that never leaves the screen (an app window kept open all day) is
  // never hidden, so it would run old code forever.  Such a tab reloads once
  // the person has not touched it for IDLE_MS and nothing would be lost.
  const IDLE_MS = 60000;
  let _lastInput = Date.now();
  ['keydown', 'pointerdown', 'wheel', 'touchstart', 'input'].forEach(ev =>
    document.addEventListener(ev, () => { _lastInput = Date.now(); }, { capture: true, passive: true }));

  /** Nothing on screen would be lost by a reload right now. */
  function _safeToReload() {
    const ta = document.getElementById('live-input-ta');
    if (ta && ta.value && ta.value.trim()) return false;      // unsent text: keep it
    if (document.getElementById('restart-overlay')) return false;  // the restart reloads it
    const pm = document.getElementById('pm-overlay');
    if (pm && pm.classList.contains('show')) return false;    // a dialog is open
    const a = document.activeElement;
    if (a && (a.tagName === 'TEXTAREA' || a.tagName === 'INPUT' || a.isContentEditable) && a.value) return false;
    try {   // voice.js's capture state (top-level lets, not window properties)
      // eslint-disable-next-line no-undef
      if ((typeof _activeRecognition !== 'undefined' && _activeRecognition) || (typeof _activeSpeechNode !== 'undefined' && _activeSpeechNode)) return false;
    } catch (_e) { /* voice.js not loaded */ }
    return true;
  }

  /** Reload a tab whose code is out of date, while nobody is looking or using it. */
  function _reloadIfStale() {
    if (!_stale) return;
    const away = document.visibilityState === 'hidden';
    if (!away && Date.now() - _lastInput < IDLE_MS) return;
    if (!_safeToReload()) return;
    _stale = false;
    try { location.reload(); } catch (_e) { /* nothing else to do */ }
  }
  setInterval(_reloadIfStale, 5000);

  // A tab on old code that is in use never goes idle, so a tap on a project
  // or a count would be drawn by the old code (a count that once opened the
  // whole project kept doing so).  A project switch replaces the whole
  // screen anyway, so a stale tab makes it a reload instead: what the tap
  // asked for (the project or All projects, and the count's status filter,
  // newest first) is saved where the page reads it as it loads, then the tab
  // reloads onto the new code.  A count names its own status (data-chip);
  // only a page drawn before counts did has none, and that page's columns
  // were Needs you, Standby, Working, so this order stays as that page drew
  // them whatever _PS_GROUPS in app.js says now.
  const _COUNT_CHIPS = ['needs', 'standby', 'working'];
  const _ALL = '__all__';
  function _switchIntent(t) {
    if (!t || !t.closest) return null;
    const go = t.closest('.hd-banner .hb-n, .hd-banner .hb-w');
    if (go) return { enc: _ALL, chip: go.classList.contains('hb-n') ? 'needs' : 'working' };
    const row = t.closest('#project-list .project-item[data-encoded]');
    if (!row || row.classList.contains('project-item-add')) return null;
    // Rename, delete and the fold arrows are not a switch.
    const btn = t.closest('button, input, label, .project-fold, .ap-fold');
    if (btn && row.contains(btn)) return null;
    if (row.closest('.ap-sub')) return null;
    let chip = null;
    const n = t.closest('.ps-n');
    if (n && !n.classList.contains('zero') && n.closest('.project-item-right') && n.closest('.project-item') === row) {
      chip = n.dataset.chip || _COUNT_CHIPS[Array.prototype.indexOf.call(n.parentElement.children, n)] || null;
    }
    return { enc: row.dataset.encoded, chip };
  }
  document.addEventListener('click', e => {
    if (!_stale || !_safeToReload()) return;
    try {
      if (window.VNAllProjects && VNAllProjects.choosing && VNAllProjects.choosing()) return;
      // eslint-disable-next-line no-undef
      if (typeof _projEditing !== 'undefined' && _projEditing) return;
    } catch (_e) { /* page globals missing: judge by the tap alone */ }
    const want = _switchIntent(e.target);
    if (!want || !want.enc) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    try {
      if (want.enc === _ALL) localStorage.setItem('vnAllProjects', '1');
      else { localStorage.removeItem('vnAllProjects'); localStorage.setItem('activeProject', want.enc); }
      let all = {};
      try { all = JSON.parse(localStorage.getItem('vnSessionFilters') || '{}') || {}; } catch (_e) { all = {}; }
      if (!want.chip) {
        // The row itself opens all of the project's sessions.
        delete all[want.enc];
        localStorage.setItem('vnSessionFilters', JSON.stringify(all));
      } else {
        all[want.enc] = [want.chip];
        localStorage.setItem('vnSessionFilters', JSON.stringify(all));
        localStorage.setItem('sortMode', 'date');
        localStorage.setItem('sortAsc', 'false');
        localStorage.setItem('wfSort', 'recent');
      }
      // Land on the sessions list, not Home or a session of the old project.
      const u = new URL(location.href);
      u.hash = '';
      u.searchParams.delete('chat');
      history.replaceState(history.state, '', u.pathname + u.search);
    } catch (_e) { /* private mode: the reload still brings the new code */ }
    _stale = false;
    try { location.reload(); } catch (_e) { /* nothing else to do */ }
  }, true);

  async function check() {
    if (document.visibilityState === 'hidden') return;
    _watchEverything();
    const all = await _allVersions();
    for (const w of _watches) {
      if (!w.have) w.have = _loadedVersion(w.sel, w.attr);
      if (w.busy || !w.have) continue;   // no ?v= on the page: nothing to compare with
      if (!all && !w.named) continue;     // an old server: named watches only, one HEAD each
      w.busy = true;
      try {
        const v = all ? (all[w.path] || 0) : await _diskVersion(w.path);
        if (v && v > w.have) {
          if (w.kind === 'reload') {
            if (!_stale) console.info('[live-assets] ' + w.path + ' changed: this tab reloads the next time it is out of view');
            _stale = true;
            continue;
          }
          if (w.kind === 'css') {
            const link = document.querySelector(w.sel);
            if (link) link.setAttribute('href', '/static/' + w.path + '?v=' + v);
          } else {
            await _addScript(w.path, v);
          }
          w.have = v;
          console.info('[live-assets] loaded the new ' + w.path);
          if (w.after) { try { w.after(); } catch (e) { console.warn('[live-assets]', e); } }
        }
      } catch (e) {
        console.warn('[live-assets] could not load the new ' + w.path, e);
      } finally {
        w.busy = false;
      }
    }
  }

  /** Draw every card on the page again with the current VNLastCard. */
  function redrawCards() {
    if (!window.VNLastCard) return;
    const parents = new Set();
    document.querySelectorAll('.lm[data-card]').forEach(card => {
      if (card.querySelector('.lm-sent.on')) return;   // a reply was sent: keep its state
      const ph = document.createElement('div');
      ph.className = 'vn-card-ph';
      ph.setAttribute('data-card', card.getAttribute('data-card'));
      card.replaceWith(ph);
      if (ph.parentElement) parents.add(ph.parentElement);
    });
    parents.forEach(p => window.VNLastCard.renderIn(p));
  }

  watch('js/last-card.js', 'js', redrawCards);
  watch('css/last-card.css', 'css', null);
  // Failed-job notices: a new copy replaces window.VNJobs and redraws any
  // notice the old copy drew (VNJobs.upgradeCards runs as it loads).
  watch('js/jobs.js', 'js', null);
  watch('css/quiet-chat.css', 'css', null);
  // The summary's edges and bars in the hairline finish.
  watch('css/hairline.css', 'css', null);
  // The phone layer: a stylesheet swaps in place, so open tabs pick up a fix.
  watch('css/mobile.css', 'css', null);
  watch('css/phone-a-friend.css', 'css', null);
  // The project label on All projects session cards.
  watch('css/all-projects.css', 'css', null);
  // Can't be loaded twice: reload the tab when it is out of view.
  ['js/sessions.js', 'js/session-verb.js', 'js/session-verdict.js', 'js/socket.js', 'js/live-panel.js', 'js/app.js', 'js/toolbar.js', 'js/mobile.js',
   // The thread's scroll rules (the classic facade wraps it, so never twice).
   'js/thread-scroll.js', 'js/thread-scroll-classic.js',
   // The publish dialog.
   'js/git-sync.js',
   // The approval notice (its listeners would run twice in one page).
   'js/approval-toast.js',
   // Settings.
   'js/modals.js',
   // Voice input.
   'js/voice.js', 'js/voice-local.js',
   // Workplace and Mission Control (ws-card and mc-card).
   'js/workspace.js', 'js/workforce.js',
   // Phone a Friend and the composer's four-squares menu.
   'js/phone-a-friend.js', 'js/image-attach.js',
   // The summary's edge rows (one observer per copy, so never twice).
   'js/hairline-fit.js',
   // This file itself: a new watch list reaches an open tab on its next load.
   'js/live-assets.js']
    .forEach(p => watch(p, 'reload', null));

  _watches.forEach(w => { w.named = true; });

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') check(); else _reloadIfStale();
  });
  window.addEventListener('focus', check);
  setInterval(check, CHECK_MS);

  window.VNLiveAssets = { check, watch, redrawCards, stale: () => _stale, idleReload: true, switchReload: true };
  // Brought into an open tab by last-card.js: look at once, not in 30 s.
  if (_upgrade) setTimeout(check, 0);
})();
