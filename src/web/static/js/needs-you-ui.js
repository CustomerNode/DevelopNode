/* needs-you-ui.js — the "Needs you" inbox across every project, and the
 * morning brief.
 *
 * Entry points, both opening the same inbox:
 *  - an amber inbox button with a count badge: on the desktop rail right under
 *    the logo, in the phone's top bar before the cloud.  It is always there;
 *    with nothing waiting it goes quiet and shows no count;
 *  - on a phone only, a "Needs you · N across projects" row at the top of the
 *    session list (which covers the top bar), shown only while something waits.
 *
 * The inbox slides in from the right over whatever is open (full screen on a
 * phone).  Close, Escape or the dimmed backdrop puts focus back where it was.
 * It lists every waiting session of every project, newest first (the arrow in
 * its header flips it to oldest first, remembered per device), beside
 * the chosen one's question and its answers (on a phone: the list, then the
 * item).  The answers are drawn with the summary card's own markup
 * (`.lm` with the session id in `data-sid`, `.lm-row.reply` with the reply
 * text in `data-reply`), so last-card.js's own click handler sends them,
 * marked as a card tap, to that session and no other.  Standby and Done set
 * the session's hold in ITS project (SessionVerb.setHold when the page would
 * resolve that project itself, else the same route with the item's project).
 * Open session switches to the session's project first when it is another.
 * An answered item leaves the list at once and stays gone until the session
 * asks again (a newer `waiting_since`).
 *
 * The morning brief is a sheet over Home, shown once on the first open of
 * the app (or the first return to its tab) after 6 or more hours away on this
 * device, and only when something finished or waits.  "Away" is the time
 * since this device last had the app open: every open, every hide of the tab
 * and every 20 minutes in use is recorded (localStorage for a quick check,
 * POST /api/brief/seen for the server's per-device record, which also sets
 * where the brief starts).  Its spend line shows only numbers the brief
 * returned.  A browser run by automation (navigator.webdriver) neither shows
 * it nor records an open, so test runs and page renders never move a
 * person's record; a test opts in with localStorage.vnBriefAutomation = '1'.
 *
 * Data: window.VNNeedsYou (needs-you.js).  The queue is fetched lazily after
 * load, again when the inbox opens, on session pushes (at most every 5 s)
 * and every 60 s while the page is visible: a cold first read takes seconds
 * and never holds up the page.  On a server without these routes
 * needs-you.js reads the queue another way and no brief shows.  "Nothing needs
 * you" is said only after an answer; a read that failed says so instead.
 *
 * API: window.VNInbox = { open(sid?), close(), isOpen(), refresh(), count(),
 *   items(), checkBrief(), showBrief(brief), closeBrief() }
 */
(function () {
  'use strict';
  if (window.VNInbox) return;

  const GAP_MS = 6 * 3600 * 1000;           // away this long before a brief
  const SEEN_EVERY_MS = 20 * 60 * 1000;     // an open app counts as "here"
  const REFRESH_MS = 60 * 1000;
  const PUSH_THROTTLE_MS = 5000;
  const FIRST_LOAD_MS = 2500;               // after the page's own loading
  const LS_SEEN = 'vnBriefSeenAt';
  const LS_AUTOMATION = 'vnBriefAutomation';
  const LS_ORDER = 'vnInboxOrder';          // 'oldest' flips the list; anything else is newest first

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const svg = (d, cls) => '<svg' + (cls ? ' class="' + cls + '"' : '') + ' viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
  const ICON = {
    inbox: svg('<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/>'),
    x: svg('<path d="M18 6 6 18M6 6l12 12"/>'),
    back: svg('<polyline points="15 6 9 12 15 18"/>'),
    open: svg('<path d="M7 17 17 7M8 7h9v9"/>'),
    pause: svg('<circle cx="12" cy="12" r="9.5"/><path d="M10 9v6"/><path d="M14 9v6"/>'),
    check: svg('<polyline points="20 6 9 17 4 12"/>'),
    done: svg('<circle cx="12" cy="12" r="9.5"/><polyline points="16.5 9 10.5 15 7.5 12"/>'),
    fwd: svg('<path d="M5 12h14M13 6l6 6-6 6"/>'),
    chev: svg('<polyline points="9 6 15 12 9 18"/>'),
    sort: svg('<path d="M7 4v16"/><polyline points="3 8 7 4 11 8"/><path d="M17 20V4"/><polyline points="13 16 17 20 21 16"/>'),
  };
  // The sidebar's own verb pictures (session-verb.js GLYPH).
  const GLYPH = {
    decide: '<path d="M12 21v-8"/><path d="M12 13 6 7"/><path d="M12 13l6-6"/><path d="M6 12V7h5"/><path d="M13 7h5v5"/>',
    unblock: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    approve: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
    review: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    read: '<path d="M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z"/><path d="M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z"/>',
    send: '<path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4z"/>',
  };
  const KIND_WORD = { decide: 'Decide', approve: 'Approve', unblock: 'Unblock', review: 'Review', read: 'Read',
    send: 'Send', permission: 'Permission', question: 'Question' };
  // Where the answer sits on the summary card (last-card.js's band names).
  const BAND = { decide: 'Decide', approve: 'Approve', unblock: 'To do', permission: 'Approve', question: 'Answer' };
  const verbIcon = it => svg(GLYPH[it.verb] || GLYPH.review, 'vni-kg');
  const kindWord = it => KIND_WORD[it.kind] || KIND_WORD[it.verb] || 'Review';
  // Something it asks a choice or a yes of; the rest report work to look at.
  const asks = it => ['decide', 'approve', 'unblock', 'permission', 'question'].indexOf(it.kind) >= 0 || (it.replies || []).length > 0;

  function waitText(epoch) {
    const m = Math.max(0, (Date.now() / 1000 - (Number(epoch) || 0)) / 60);
    if (m < 60) return Math.max(1, Math.round(m)) + ' min';
    if (m < 1440) return Math.round(m / 60) + ' h';
    const d = Math.round(m / 1440);
    return d + (d === 1 ? ' day' : ' days');
  }
  function toast(msg, bad) { if (typeof window.showToast === 'function') window.showToast(msg, !!bad); }
  const phone = () => window.matchMedia('(max-width: 700px)').matches;
  function automation() {
    try { return !!navigator.webdriver && localStorage.getItem(LS_AUTOMATION) !== '1'; } catch (_e) { return !!navigator.webdriver; }
  }

  // ── The queue ─────────────────────────────────────────────────────────
  let items = [];
  const gone = new Map();          // sid -> ms answered here; hidden until it asks again
  let loadedOnce = false;

  /** Newest first unless this device flipped it to oldest first. */
  function oldestFirst() { try { return localStorage.getItem(LS_ORDER) === 'oldest'; } catch (_e) { return false; } }
  function setOldestFirst(on) {
    try { if (on) localStorage.setItem(LS_ORDER, 'oldest'); else localStorage.removeItem(LS_ORDER); } catch (_e) {}
  }
  /** What is still waiting, in this device's order (newest first by default). */
  function _keep(list) {
    const dir = oldestFirst() ? 1 : -1;
    return (list || []).filter(it => {
      const at = gone.get(it.session_id);
      return !(at && (Number(it.waiting_since) || 0) * 1000 <= at);
    }).sort((a, b) => dir * ((Number(a.waiting_since) || 0) - (Number(b.waiting_since) || 0)));
  }
  function refresh() {
    if (!window.VNNeedsYou) return Promise.resolve([]);
    return window.VNNeedsYou.refresh().then(list => {
      loadedOnce = true;
      items = _keep(list);
      draw();
      return items.slice();
    }).catch(() => items.slice());
  }
  let _lastPush = 0, _pushTimer = null;
  function onPush() {
    const wait = PUSH_THROTTLE_MS - (Date.now() - _lastPush);
    if (_pushTimer) return;
    _pushTimer = setTimeout(() => { _pushTimer = null; _lastPush = Date.now(); if (!document.hidden) refresh(); }, Math.max(400, wait));
  }

  // ── The entry points ──────────────────────────────────────────────────
  let btn = null, row = null;
  function buildEntries() {
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'vn-inbox-btn';
      btn.className = 'vni-btn';
      btn.innerHTML = ICON.inbox + '<span class="vni-bdg" hidden></span>';
      btn.addEventListener('click', e => { e.stopPropagation(); if (isOpen()) close(); else open(); });
    }
    if (!row) {
      row = document.createElement('button');
      row.type = 'button';
      row.id = 'vn-inbox-row';
      row.className = 'vni-entry';
      row.hidden = true;
      row.innerHTML = ICON.inbox + '<span class="vni-entry-n"></span><span class="vni-entry-q">across projects</span>' + ICON.chev.replace('<svg', '<svg class="vni-entry-ch"');
      row.addEventListener('click', e => { e.stopPropagation(); open(); });
    }
  }
  /** Put each entry where this width shows it.  Other code moves the sidebar's
   *  controls about (topbar.js), so this runs again on every draw. */
  function place() {
    buildEntries();
    const header = document.querySelector('header');
    const spacer = header && header.querySelector('.hdr-spacer');
    if (header && btn.parentNode !== header) {
      if (spacer) header.insertBefore(btn, spacer.nextSibling); else header.appendChild(btn);
    }
    const sidebar = document.querySelector('.sidebar');
    if (!sidebar) return;
    const pill = sidebar.querySelector(':scope > .vn-new-row');
    const mast = sidebar.querySelector(':scope > .vn-mast');
    const head = sidebar.querySelector(':scope > .sidebar-header');
    let before = null;
    if (pill && pill.parentNode === sidebar) before = pill;
    else if (mast) before = mast.nextSibling;
    else if (head) before = head.nextSibling;
    if (row.parentNode !== sidebar || (before !== row && row.nextSibling !== before)) sidebar.insertBefore(row, before);
  }
  function drawEntries() {
    place();
    const n = items.length;
    const bdg = btn.querySelector('.vni-bdg');
    bdg.hidden = !n;
    bdg.textContent = n > 99 ? '99+' : String(n);
    btn.classList.toggle('has', n > 0);
    btn.classList.toggle('on', isOpen());
    btn.title = n ? 'Needs you: ' + n + ' across projects' : 'Needs you: nothing waiting';
    btn.setAttribute('aria-label', btn.title);
    row.hidden = !n;
    row.querySelector('.vni-entry-n').textContent = 'Needs you · ' + n;
  }

  // ── The inbox ─────────────────────────────────────────────────────────
  let wrap = null, picked = null, detail = false, opener = null, said = null;
  function isOpen() { return !!(wrap && !wrap.hidden); }

  function build() {
    if (wrap) return;
    wrap = document.createElement('div');
    wrap.id = 'vn-inbox';
    wrap.className = 'vni';
    wrap.hidden = true;
    wrap.innerHTML = '<div class="vni-scrim" data-vni="close"></div>' +
      '<aside class="vni-panel" role="dialog" aria-modal="true" aria-labelledby="vni-title" tabindex="-1">' +
      '<div class="vni-head">' + ICON.inbox.replace('<svg', '<svg class="vni-lead"') +
      '<b id="vni-title">Needs you</b><span class="vni-sub"></span><span class="vni-sp"></span>' +
      '<button type="button" class="vni-ord" data-vni="order">' + ICON.sort + '<span></span></button>' +
      '<button type="button" class="vni-x" data-vni="close" aria-label="Close" title="Close">' + ICON.x + '</button></div>' +
      '<div class="vni-body"></div></aside>';
    document.body.appendChild(wrap);
    wrap.addEventListener('click', onPanelClick);
  }

  function pickedItem() {
    return items.find(i => i.session_id === picked) || items[0] || null;
  }

  function rowHtml(it, on) {
    return '<button type="button" class="vni-row' + (on ? ' on' : '') + '" data-sid="' + esc(it.session_id) + '"' + (on ? ' aria-current="true"' : '') + '>' +
      '<span class="vni-l1"><span class="vni-dot' + (asks(it) ? '' : ' fin') + '"></span><span class="vni-t">' + esc(it.title || 'Untitled session') + '</span>' +
      '<span class="vni-w">' + esc(waitText(it.waiting_since)) + '</span></span>' +
      '<span class="vni-l2">' + esc(it.ask || '') + '</span>' +
      '<span class="vni-l3">' + esc(it.project_name || it.project || '') + ' · ' + verbIcon(it) + esc(kindWord(it)) + '</span></button>';
  }

  function replyRows(it) {
    const rs = it.replies || [];
    if (!rs.length) return '';
    const primary = Math.max(0, rs.findIndex(r => r.recommended));
    return '<div class="lm-rows lm-ctas">' + rs.map((r, i) =>
      '<button type="button" class="lm-row reply cta' + (i === primary ? ' primary' : '') + '" data-reply="' + esc(r.reply || r.label) + '">' +
        '<span class="tile">' + esc(r.key || String.fromCharCode(65 + i)) + '</span>' +
        '<span class="tx"><span class="tt"><span class="ck">' + ICON.check + '</span>' + esc(r.label || r.reply) +
          (r.recommended && rs.length > 1 ? '<span class="rec">Recommended</span>' : '') + '</span></span></button>').join('') + '</div>';
  }

  // The chosen item, drawn with the summary card's own classes so it looks
  // like the card and its answer buttons are handled by last-card.js.
  function cardHtml(it) {
    const replies = replyRows(it);
    let move;
    if (replies) {
      move = '<div class="lm-dl lm-sec lm-move lm-move-needs"><div class="dt">Review &amp; respond</div><div class="dd">' +
        '<div class="lm-dl lm-sec lm-needs"><div class="dt">' + esc(BAND[it.kind] || 'Next') + '</div><div class="dd">' +
        '<p class="lm-ask">' + esc(it.ask || it.title || '') + '</p>' + replies + '</div></div></div></div>';
    } else if (it.kind === 'permission' || it.kind === 'question') {
      move = '<div class="lm-dl lm-sec lm-move lm-move-needs"><div class="dt">Review &amp; respond</div><div class="dd">' +
        '<p class="lm-ask">' + esc(it.ask || '') + '</p><p class="vni-note">It is waiting for an answer inside the session. Open it to answer.</p></div></div>';
    } else {
      move = '<div class="lm-dl lm-sec lm-move"><div class="dt">Review &amp; respond</div><div class="dd">' +
        '<div class="vni-acts vni-verdict">' +
        '<button type="button" class="vni-chip vni-ok" data-vni="done">' + ICON.done + 'Done</button>' +
        '<button type="button" class="vni-chip" data-vni="talk">' + (it.kind === 'review' ? 'Problem' : 'Ask more') + '</button></div></div></div>';
    }
    return '<div class="lm skim t-needs lm-titled vni-card" data-sid="' + esc(it.session_id) + '">' +
      '<div class="lm-head"><div class="lm-pillrow"><span class="lm-pill">Needs you</span></div>' +
      '<h3 class="lm-headline lm-title">' + esc(it.title || 'Untitled session') + '</h3>' +
      (it.ask && replies ? '' : (it.ask ? '<p class="lm-subtitle">' + esc(it.ask) + '</p>' : '')) + '</div>' + move + '</div>';
  }

  function saidHtml() {
    if (!said || Date.now() - said.at > 8000) return '';
    return '<div class="vni-said" role="status">' + ICON.check + '<span>' + esc(said.text) + '</span></div>';
  }

  function drawPanel() {
    if (!isOpen()) return;
    const body = wrap.querySelector('.vni-body');
    const projects = new Set(items.map(i => i.project)).size;
    wrap.querySelector('.vni-sub').textContent = items.length
      ? items.length + ' across ' + projects + (projects === 1 ? ' project' : ' projects') : '';
    const ord = wrap.querySelector('.vni-ord'), old = oldestFirst();
    ord.hidden = items.length < 2;
    ord.classList.toggle('old', old);
    ord.querySelector('span').textContent = old ? 'Oldest first' : 'Newest first';
    ord.title = old ? 'Showing oldest first. Tap for newest first' : 'Showing newest first. Tap for oldest first';
    ord.setAttribute('aria-label', ord.title);
    if (!items.length) {
      const lost = loadedOnce && !!(window.VNNeedsYou && VNNeedsYou.failed && VNNeedsYou.failed());
      wrap.querySelector('.vni-panel').classList.remove('vni-detail');
      body.innerHTML = '<div class="vni-empty">' + (lost ? ICON.inbox : ICON.done) + '<h3>' + (lost ? 'Couldn’t check your sessions' : loadedOnce ? 'Nothing needs you' : 'Looking across your projects…') + '</h3>' +
        (lost ? '<p>It tries again every minute.</p>' : loadedOnce ? '<p>Every session is working, done or set aside.</p>' : '') + saidHtml() + '</div>';
      return;
    }
    const it = pickedItem();
    picked = it.session_id;
    const listScroll = body.querySelector('.vni-list') ? body.querySelector('.vni-list').scrollTop : 0;
    wrap.querySelector('.vni-panel').classList.toggle('vni-detail', detail && phone());
    body.innerHTML = '<div class="vni-list" role="list">' + items.map(x => rowHtml(x, x.session_id === it.session_id)).join('') + '</div>' +
      '<div class="vni-det"><div class="vni-dh"><button type="button" class="vni-back" data-vni="list">' + ICON.back + 'Needs you · ' + items.length + '</button>' +
      '<span class="vni-m">' + esc(it.project_name || it.project || '') + ' · ' + esc(kindWord(it)) + ' · waiting ' + esc(waitText(it.waiting_since)) + '</span></div>' +
      '<div class="vni-cbody">' + cardHtml(it) + '</div>' +
      '<div class="vni-foot"><div class="vni-acts">' +
      '<button type="button" class="vni-chip" data-vni="open">Open session ' + ICON.open + '</button>' +
      '<button type="button" class="vni-chip vni-sb" data-vni="standby">' + ICON.pause + 'Standby</button></div>' + saidHtml() + '</div></div>';
    const list = body.querySelector('.vni-list');
    if (list) list.scrollTop = listScroll;
  }

  function draw() { drawEntries(); drawPanel(); }

  function open(sid) {
    build();
    if (!isOpen()) {
      opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : btn;
      said = null;
    }
    if (sid) { picked = sid; detail = true; } else if (!isOpen()) detail = false;
    closeBrief(true);
    wrap.hidden = false;
    document.documentElement.classList.add('vni-open');
    draw();
    const panel = wrap.querySelector('.vni-panel');
    try { panel.focus({ preventScroll: true }); } catch (_e) { panel.focus(); }
    refresh();
  }
  function close() {
    if (!isOpen()) return;
    wrap.hidden = true;
    document.documentElement.classList.remove('vni-open');
    drawEntries();
    const back = opener && opener.isConnected ? opener : btn;
    opener = null;
    if (back && typeof back.focus === 'function') { try { back.focus({ preventScroll: true }); } catch (_e) { back.focus(); } }
  }

  /** The item leaves the list; the one after it is chosen. */
  function answered(sid, text) {
    const at = items.findIndex(i => i.session_id === sid);
    const it = items[at];
    gone.set(sid, Date.now());
    items = items.filter(i => i.session_id !== sid);
    if (picked === sid) picked = items.length ? items[Math.min(Math.max(at, 0), items.length - 1)].session_id : null;
    if (it) said = { text: text.replace('{t}', () => it.title || 'the session'), at: Date.now() };
    draw();
  }

  function sameProjectAsPage(it) {
    let here = '';
    try {
      here = (window.VNAllProjects && typeof VNAllProjects.projectFor === 'function')
        ? VNAllProjects.projectFor(it.session_id) : (localStorage.getItem('activeProject') || '');
    } catch (_e) { here = ''; }
    return !it.project || here === it.project;
  }

  /** Standby or Done, saved in the session's own project. */
  function hold(it, state) {
    const word = state === 'standby' ? 'Standby' : 'Done';
    answered(it.session_id, (state === 'standby' ? 'Set aside: {t}' : 'Marked Done: {t}'));
    const restore = () => {
      gone.delete(it.session_id);
      toast('Couldn’t save ' + word + '. Try again.', true);
      refresh();
    };
    if (window.SessionVerb && typeof SessionVerb.setHold === 'function' && sameProjectAsPage(it)) {
      // setHold says why on a failure and puts the session's look back itself.
      SessionVerb.setHold(it.session_id, state).then(ok => { if (!ok) { gone.delete(it.session_id); refresh(); } });
      return;
    }
    const post = () => fetch('/api/session-hold/' + encodeURIComponent(it.session_id), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ state: state, project: it.project }),
    }).then(r => r.ok).catch(() => false);
    post().then(ok => ok ? ok : new Promise(r => setTimeout(r, 1500)).then(post)).then(ok => {
      if (!ok) { restore(); return; }
      if (window.SessionVerb && typeof SessionVerb.applyHold === 'function') {
        try { SessionVerb.applyHold(it.session_id, state, Date.now() / 1000); } catch (_e) { /* drawn on the next list load */ }
      }
    });
  }

  /** Open a session in its own project (the Home screen's rule, toolbar.js). */
  async function openSession(it) {
    close();
    const sid = it.session_id;
    try {
      let inView = sameProjectAsPage(it);
      if (!inView && window.VNAllProjects && typeof VNAllProjects.on === 'function' && VNAllProjects.on()
          && typeof VNAllProjects.included === 'function' && VNAllProjects.included(it.project)) inView = true;
      if (inView) {
        if (typeof viewMode !== 'undefined' && viewMode !== 'sessions' && typeof setViewMode === 'function') setViewMode('sessions');
      } else if (typeof selectProjectFromOverlay === 'function') {
        await selectProjectFromOverlay(it.project);
      } else if (typeof setProject === 'function') {
        await setProject(it.project);
      }
    } catch (_e) { /* open it where we are */ }
    if (typeof openInGUI === 'function') openInGUI(sid);
  }

  function onPanelClick(e) {
    const t = e.target;
    const act = t.closest('[data-vni]');
    const it = pickedItem();
    if (act) {
      const a = act.getAttribute('data-vni');
      if (a === 'close') { close(); return; }
      if (a === 'list') { detail = false; drawPanel(); return; }
      if (a === 'order') {
        setOldestFirst(!oldestFirst());
        items = _keep(items);
        drawPanel();
        const l = wrap.querySelector('.vni-list');
        if (l) l.scrollTop = 0;
        return;
      }
      if (!it) return;
      if (a === 'open' || a === 'talk') { openSession(it); return; }
      if (a === 'standby') { hold(it, 'standby'); return; }
      if (a === 'done') { hold(it, 'done'); return; }
      return;
    }
    const r = t.closest('.vni-row[data-sid]');
    if (r) { picked = r.getAttribute('data-sid'); detail = true; said = null; drawPanel(); return; }
    // An answer: last-card.js's document listener sends it after this one
    // runs, and marks its group done when the send went out.
    const reply = t.closest('.vni-card .lm-row.reply');
    if (reply && it) {
      const sid = it.session_id, text = reply.getAttribute('data-reply') || '';
      setTimeout(() => {
        const group = reply.closest('.lm-rows');
        if (group && group.classList.contains('done')) {
          const short = text.length > 60 ? text.slice(0, 59) + '…' : text;
          answered(sid, 'Sent to {t}: “' + short + '”');
        }
      }, 0);
    }
  }

  // ── The morning brief ─────────────────────────────────────────────────
  let sheet = null, briefOpener = null, briefChecked = false, lastPost = 0;

  function recordOpen(force) {
    if (automation()) return;
    const now = Date.now();
    try { localStorage.setItem(LS_SEEN, String(now)); } catch (_e) { /* private mode */ }
    if (!force && now - lastPost < SEEN_EVERY_MS / 2) return;
    lastPost = now;
    try {
      fetch('/api/brief/seen', { method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
    } catch (_e) { /* the next open records it */ }
  }

  /** Show the brief when this is the first open after 6+ hours away. */
  function checkBrief() {
    if (briefChecked || automation() || !window.VNNeedsYou) return Promise.resolve(false);
    briefChecked = true;
    let local = 0;
    try { local = Number(localStorage.getItem(LS_SEEN)) || 0; } catch (_e) { local = 0; }
    const now = Date.now();
    if (local && now - local < GAP_MS) { recordOpen(false); return Promise.resolve(false); }
    return window.VNNeedsYou.brief({}).then(b => {
      if (!b || !b.ok) return false;                 // a server without the brief
      const last = (Number(b.last_seen) || 0) * 1000;
      recordOpen(true);
      if (!last || now - last < GAP_MS) return false;  // never opened here before, or not away
      const c = b.counts || {};
      if (!((c.finished || 0) + (c.needs_you || 0))) return false;   // nothing happened
      showBrief(b);
      return true;
    }).catch(() => false);
  }

  function greeting() {
    const h = new Date().getHours();
    return h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  }
  function sinceText(since) {
    const at = new Date((Number(since) || 0) * 1000);
    const hrs = (Date.now() - at.getTime()) / 3600000;
    let when = at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }).toLowerCase();
    if (new Date().toDateString() !== at.toDateString() && hrs >= 24) when = at.toLocaleDateString([], { weekday: 'short' }) + ' ' + when;
    const span = hrs >= 48 ? Math.round(hrs / 24) + ' days' : Math.round(hrs) + (Math.round(hrs) === 1 ? ' hour' : ' hours');
    return 'While you were away · since ' + when + ', ' + span;
  }
  const pct = v => Math.round(Number(v) * 100) + '%';

  function showBrief(b) {
    if (!b) return;
    closeBrief(true);
    // A sheet over Home: when nothing is open, Home is what it sits on.
    try {
      if (typeof viewMode !== 'undefined' && viewMode === 'sessions' && !(typeof activeId !== 'undefined' && activeId)
          && typeof setViewMode === 'function') setViewMode('homepage');
    } catch (_e) { /* shown over what is there */ }
    const c = b.counts || {};
    const top = (b.needs_you && b.needs_you.top && b.needs_you.top[0]) || null;
    const sp = b.spend || {};
    const meta = [];
    if (typeof sp.week_used === 'number') meta.push('Week <b>' + pct(sp.week_used) + '</b> used');
    if (typeof sp.window_used === 'number') meta.push('<b>' + pct(sp.window_used) + '</b> of the week since then');
    const fin = (b.finished || []).slice(0, 8);
    sheet = document.createElement('div');
    sheet.id = 'vn-brief';
    sheet.className = 'vnb';
    sheet.innerHTML = '<div class="vnb-scrim" data-vnb="later"></div>' +
      '<div class="vnb-sheet" role="dialog" aria-modal="true" aria-labelledby="vnb-title" tabindex="-1">' +
      '<h3 id="vnb-title">' + greeting() + '</h3><div class="vnb-since">' + esc(sinceText(b.since)) + '</div>' +
      '<div class="vnb-nums">' +
        '<div>' + (fin.length ? '<button type="button" class="vnb-fin" data-vnb="fin" aria-expanded="false">' : '<span>') +
          '<b>' + (c.finished || 0) + '</b><span>finished' + (fin.length ? ' ▸' : '') + '</span>' + (fin.length ? '</button>' : '</span>') + '</div>' +
        '<div><b class="n">' + (c.needs_you || 0) + '</b><span>need you</span></div>' +
        '<div><b>' + (c.working || 0) + '</b><span>still working</span></div></div>' +
      (fin.length ? '<div class="vnb-flist" hidden>' + fin.map(f => '<div class="vnb-f">' + ICON.done + '<span class="t">' + esc(f.title || 'Untitled session') +
        ' <i>· ' + esc(f.project_name || '') + '</i></span><span class="d">' + esc(waitText(f.at)) + ' ago</span></div>').join('') + '</div>' : '') +
      (top ? '<button type="button" class="vnb-top" data-vnb="top" data-sid="' + esc(top.session_id) + '"><span class="k">' + esc(top.project_name || '') + ' · ' +
        verbIcon(top) + esc(kindWord(top)) + ' · waiting ' + esc(waitText(top.waiting_since)) + '</span><span class="q">' + esc(top.ask || top.title || '') + '</span></button>' : '') +
      (meta.length ? '<div class="vnb-meta">' + meta.map(m => '<span>' + m + '</span>').join('') + '</div>' : '') +
      '<div class="vnb-acts"><button type="button" class="vnb-later" data-vnb="later">Later</button>' +
      ((c.needs_you || 0) ? '<button type="button" class="vnb-go" data-vnb="go">Start with what needs you ' + ICON.fwd + '</button>' : '') + '</div></div>';
    document.body.appendChild(sheet);
    briefOpener = document.activeElement;
    sheet.addEventListener('click', e => {
      const a = e.target.closest('[data-vnb]');
      if (!a) return;
      const k = a.getAttribute('data-vnb');
      if (k === 'later') closeBrief();
      else if (k === 'fin') {
        const l = sheet.querySelector('.vnb-flist'), on = l.hidden;
        l.hidden = !on;
        a.setAttribute('aria-expanded', String(on));
        a.querySelector('span').textContent = 'finished ' + (on ? '▾' : '▸');
      } else if (k === 'go') { closeBrief(true); open(); }
      else if (k === 'top') { const sid = a.getAttribute('data-sid'); closeBrief(true); open(sid); }
    });
    const s = sheet.querySelector('.vnb-sheet');
    try { s.focus({ preventScroll: true }); } catch (_e) { s.focus(); }
  }
  function closeBrief(quiet) {
    if (!sheet) return;
    sheet.remove();
    sheet = null;
    if (!quiet && briefOpener && briefOpener.isConnected && typeof briefOpener.focus === 'function') briefOpener.focus();
    briefOpener = null;
  }

  // ── Wiring ────────────────────────────────────────────────────────────
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (sheet) { closeBrief(); e.stopPropagation(); return; }
    if (isOpen()) { close(); e.stopPropagation(); }
  }, true);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { recordOpen(true); return; }
    briefChecked = !!sheet;
    checkBrief();
    refresh();
  });
  window.matchMedia('(max-width: 700px)').addEventListener('change', () => setTimeout(draw, 0));

  function start() {
    draw();
    if (typeof socket !== 'undefined' && socket && typeof socket.on === 'function') {
      ['session_state', 'session_entry', 'session_hold'].forEach(ev => socket.on(ev, onPush));
    }
    setTimeout(() => { refresh(); checkBrief(); }, FIRST_LOAD_MS);
    setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
    setInterval(() => { if (!document.hidden && document.hasFocus()) recordOpen(true); }, SEEN_EVERY_MS);
    // Other code redraws the sidebar's top (topbar.js); keep the row in place.
    if (window.SessionStore && typeof SessionStore.subscribe === 'function') SessionStore.subscribe(() => place());
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();

  window.VNInbox = { open, close, isOpen, refresh, count: () => items.length, items: () => items.map(i => Object.assign({}, i)),
    checkBrief, showBrief, closeBrief };
})();
