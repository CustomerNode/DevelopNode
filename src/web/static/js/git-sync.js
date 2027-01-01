/* git-sync.js — git status polling and sync actions */

let _gitStatus = {};

// Drawn icons for the three states (were the text characters ↓ ↑ ↓↑ in a badge).
const _GIT_ICO = (d) => '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
const _GIT_ICONS = {
  pull: _GIT_ICO('<path d="M7 17.5A4.5 4.5 0 0 1 6.6 8.6 6 6 0 0 1 18 9.5a3.8 3.8 0 0 1-.3 7.6"/><path d="M12 12v9"/><path d="m8.5 17.5 3.5 3.5 3.5-3.5"/>'),   // down out of the cloud: there is something to bring in
  push: _GIT_ICO('<path d="M7 17.5A4.5 4.5 0 0 1 6.6 8.6 6 6 0 0 1 18 9.5a3.8 3.8 0 0 1-.3 7.6"/><path d="M12 21v-9"/><path d="m8.5 15.5 3.5-3.5 3.5 3.5"/>'),   // up into the cloud: there is something to send out
  sync: _GIT_ICO('<path d="M7 17.5A4.5 4.5 0 0 1 6.6 8.6 6 6 0 0 1 18 9.5a3.8 3.8 0 0 1-.3 7.6"/><path d="M10 13v8"/><path d="m8 19 2 2 2-2"/><path d="M14.5 21v-8"/><path d="m12.5 15 2-2 2 2"/>'),   // both ways
};

/** One state button: icon, a count where there is one, and a tooltip that says exactly what is waiting. */
function _setGitBtn(btn, badgeId, kind, count, tip) {
  document.getElementById(badgeId).innerHTML = _GIT_ICONS[kind];
  if (count > 0) btn.dataset.count = String(count); else delete btn.dataset.count;
  // The button shows only its icon, so the tooltip and the accessible name carry the words.
  const name = {pull: 'Update app', push: 'Publish app update', sync: 'Sync app'}[kind];
  btn.title = name + ': ' + tip;
  btn.setAttribute('aria-label', btn.title);
  btn.style.display = 'inline-flex';
}

function _applyGitStatus(s) {
  _gitStatus = s;
  const hasPush = s.ahead > 0 || s.uncommitted;
  const hasPull = s.behind > 0;
  const btnUpdate  = document.getElementById('btn-git-update');
  const btnPublish = document.getElementById('btn-git-publish');
  const btnSync    = document.getElementById('btn-git-sync');
  const n = (k, one, many) => k + ' ' + (k === 1 ? one : many);
  const pullTip = n(s.behind || 0, 'update', 'updates') + ' available';
  const pushTip = s.ahead > 0
    ? n(s.ahead, 'change', 'changes') + ' to publish' + (s.uncommitted ? ', plus unsaved edits' : '')
    : 'Unsaved edits to publish';
  if (hasPull && hasPush) {
    // Both directions — show single Sync button
    btnUpdate.style.display = 'none';
    btnPublish.style.display = 'none';
    _setGitBtn(btnSync, 'git-badge-sync', 'sync', 0, pullTip + ' \u00b7 ' + pushTip);
  } else {
    btnSync.style.display = 'none';
    if (hasPull) _setGitBtn(btnUpdate, 'git-badge-pull', 'pull', s.behind, pullTip);
    else btnUpdate.style.display = 'none';
    if (hasPush) _setGitBtn(btnPublish, 'git-badge-push', 'push', s.ahead, pushTip);
    else btnPublish.style.display = 'none';
  }
  _gitNudgeStep(hasPull || hasPush);
  _gitSyncLabel();
}

// ── The sonar nudge under the rail's buttons grows in steps the longer they have been showing ──
// The clock starts when a button first appears and is kept in localStorage, so a reload does not
// reset it; it clears when nothing is waiting.  Steps: 0 under 10 min, 1 under 1 h, 2 under 4 h,
// 3 after; hairline.css draws them from header[data-git-nudge].
const _GIT_NUDGE_KEY = 'vnGitWaitingSince';
const _GIT_NUDGE_AT = [10, 60, 240];   // minutes where the next step starts
function _gitNudgeStep(waiting) {
  const header = document.querySelector('header');
  if (!header) return;
  let since = 0;
  try {
    if (!waiting) { localStorage.removeItem(_GIT_NUDGE_KEY); header.removeAttribute('data-git-nudge'); return; }
    since = +localStorage.getItem(_GIT_NUDGE_KEY) || 0;
    if (!since) { since = Date.now(); localStorage.setItem(_GIT_NUDGE_KEY, String(since)); }
  } catch (e) { since = since || Date.now(); }
  const mins = (Date.now() - since) / 60000;
  const step = _GIT_NUDGE_AT.filter(m => mins >= m).length;
  if (header.getAttribute('data-git-nudge') !== String(step)) header.setAttribute('data-git-nudge', String(step));
}

// ── Settings > Sync: the same Update / Publish / Sync nudges as the top bar, inside the Settings window ──
// The section's nav row carries the waiting count (#sys-sync-label, read by modals.js like the other values),
// and the section shows what is waiting with the button that does it.  The buttons open the same dialogs as
// the top bar's, after the Settings window closes.
function _gitSyncWaiting() {
  const g = _gitStatus || {};
  return {pull: g.behind > 0 ? g.behind : 0, push: g.ahead > 0 ? g.ahead : 0, edits: !!g.uncommitted};
}
function _gitSyncLabel() {
  const el = document.getElementById('sys-sync-label');
  if (!el) return;
  const w = _gitSyncWaiting();
  const n = w.pull + w.push + (w.edits && !w.push ? 1 : 0);
  el.textContent = n ? n + ' waiting' : '';
  const sec = document.querySelector('.sx-item[data-key="Sync"]');
  if (sec) {
    sec.classList.toggle('sx-nudge', !!n);
    let v = sec.querySelector('.sx-item-value');
    if (n && !v) { v = document.createElement('span'); v.className = 'sx-item-value'; sec.appendChild(v); }
    if (v) { if (n) v.textContent = el.textContent; else v.remove(); }
  }
  const card = document.querySelector('#pm-overlay .gsx-card');
  if (card) card.querySelector('.gsx-rows').innerHTML = _gitSyncRowsHtml();
}
function _gitSyncRowsHtml() {
  const w = _gitSyncWaiting();
  const plural = (k, one, many) => k + ' ' + (k === 1 ? one : many);
  const row = (kind, title, hint, btn, act) => '<div class="pref-row gsx-row">'
    + '<span class="gsx-ico">' + _GIT_ICONS[kind] + '</span>'
    + '<div class="pref-row-text"><div class="pref-row-label">' + title + '</div><div class="pref-row-hint">' + hint + '</div></div>'
    + '<button type="button" class="pm-btn pm-btn-primary gsx-go" data-gsx="' + act + '">' + btn + '</button></div>';
  const rows = [];
  if (w.pull && (w.push || w.edits)) {
    rows.push(row('sync', 'Updates to bring in and changes to publish',
      plural(w.pull, 'update', 'updates') + ' available, ' + (w.push ? plural(w.push, 'change', 'changes') + ' to publish' : 'unsaved edits to publish') + '.',
      'Sync App', 'sync'));
  } else {
    if (w.pull) rows.push(row('pull', plural(w.pull, 'update', 'updates') + ' available', 'Bring in the newest VibeNode.', 'Update App', 'pull'));
    if (w.push || w.edits) rows.push(row('push', w.push ? plural(w.push, 'change', 'changes') + ' to publish' : 'Unsaved edits to publish',
      w.push && w.edits ? 'Plus unsaved edits.' : 'Send your changes out.', 'Publish App Update', 'push'));
  }
  if (!rows.length) rows.push('<div class="pref-row gsx-row"><div class="pref-row-text"><div class="pref-row-label">Up to date</div>'
    + '<div class="pref-row-hint">Nothing to bring in and nothing to publish.</div></div>'
    + '<button type="button" class="pm-btn pm-btn-secondary gsx-go" data-gsx="check">Check now</button></div>');
  return rows.join('');
}
function openSyncSettings() {
  const overlay = document.getElementById('pm-overlay');
  if (!overlay) return;
  overlay.innerHTML = '<div class="pm-card pm-enter gsx-card" style="width:440px;">'
    + '<h2 class="pm-title">Sync</h2>'
    + '<div class="pref-list gsx-rows">' + _gitSyncRowsHtml() + '</div>'
    + '<div class="pm-actions"><button class="pm-btn pm-btn-secondary" onclick="_closePm()">Close</button></div></div>';
  overlay.classList.add('show');
  requestAnimationFrame(() => { const c = overlay.querySelector('.pm-card'); if (c) c.classList.remove('pm-enter'); });
  overlay.onclick = e => { if (e.target === overlay) _closePm(); };
  overlay.querySelector('.gsx-rows').addEventListener('click', e => {
    const b = e.target.closest('.gsx-go');
    if (!b) return;
    const act = b.dataset.gsx;
    if (act === 'check') { b.disabled = true; pollGitStatus().finally(() => { b.disabled = false; }); return; }
    if (typeof closeSettings === 'function') closeSettings(); else _closePm();
    setTimeout(() => { if (act === 'pull') openGitUpdate(); else if (act === 'push') openGitPublish(); else openGitSyncBoth(); }, 120);
  });
  pollGitStatus();
}
// Step up between git polls too, without a request
setInterval(() => { const g = _gitStatus || {}; _gitNudgeStep(g.behind > 0 || g.ahead > 0 || !!g.uncommitted); }, 60000);

async function pollGitStatus() {
  try {
    const res = await fetch('/api/git-status');
    const s = await res.json();
    _applyGitStatus(s);
  } catch(e) {}
}

// Arm the approval-notification capability on any git-button press. This is
// the reliable "user gesture on their phone" moment for iOS Safari — pressing
// the Update button unlocks the WebAudio context and opportunistically
// requests Notification permission, so later approval pings can actually
// make sound. Idempotent, safe to call every time. See notify.js.
function _armNotifyOnGesture() {
  try {
    if (window.VNNotify && typeof window.VNNotify.arm === 'function') {
      window.VNNotify.arm();
    }
  } catch (e) {}
}

// ── What goes into the commit ──
// The commit message is the user's one-line "What changed" (auto-generated from
// the staged areas when left empty) plus a "Publish gate" line recording which
// test mode ran and how it went, or that it was skipped.  Both are read here
// and sent with the /api/git-sync request (src/web/git_ops.py build_commit_message).
let _publishSummary = '';
let _publishGate = null;       // {mode, passed, skipped, failed, seconds, anyway}

// What each test mode really runs, from /api/test-modes (src/web/routes/test_api.py
// MODES).  The fallback matches it; both modes run the same files, and only
// the per-test timeout differs.  The Code Pipeline tests never run here.
const _TEST_MODE_FALLBACK = {
  fast: {label: 'Fast: unit + browser tests, 60s timeout (Code Pipeline tests not included)'},
  full: {label: 'Full: unit + browser tests, 120s timeout (Code Pipeline tests not included)'},
};
let _testModesCache = null;
async function _testModes() {
  if (_testModesCache) return _testModesCache;
  try {
    const r = await fetch('/api/test-modes');
    const d = r.ok ? await r.json() : null;
    if (d && d.modes && d.modes.fast && d.modes.full) _testModesCache = d.modes;
  } catch (_) {}
  return _testModesCache || _TEST_MODE_FALLBACK;
}

// ── The dialog's parts ──
// Every screen is built from the shared dialog parts (.pm-*) and the test ring
// (.trun, test-runner.js), so it matches Preferences and Recovery & Watchdog.
const _GS_RC = 2 * Math.PI * 52;
const _GS_ICON = {
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
  x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="m7 7 10 10M17 7 7 17"/></svg>',
};

/** The ring with a big line, a description and a count line under it.
 *  o: {pct, tone: 'ok'|'bad'|'', big, mark, desc, counts, file}
 *  mark: an icon drawn inside the ring (a finished result). */
function _gsRing(o) {
  const off = (_GS_RC * (1 - (o.pct || 0) / 100)).toFixed(2);
  const ring = o.tone === 'ok' ? ' trun-ring-ok' : o.tone === 'bad' ? ' trun-ring-bad' : '';
  const big = o.tone === 'ok' ? ' trun-ok' : o.tone === 'bad' ? ' trun-bad' : '';
  return '<div class="trun"><div class="gs-ringwrap">'
    + '<svg class="trun-ring" id="gs-ring-svg" viewBox="0 0 120 120" aria-hidden="true">'
    +   '<circle class="trun-ring-track" cx="60" cy="60" r="52"/>'
    +   '<circle class="trun-ring-fill' + ring + '" id="gs-ring" cx="60" cy="60" r="52"'
    +     ' stroke-dasharray="' + _GS_RC.toFixed(2) + '" stroke-dashoffset="' + off + '"/>'
    + '</svg>'
    + (o.mark ? '<div class="gs-mark' + big + '">' + o.mark + '</div>' : '')
    + '</div>'
    + '<div class="trun-pct' + big + '" id="gs-big">' + (o.big || '') + '</div>'
    + (o.desc != null ? '<div class="trun-desc" id="sync-step-label">' + o.desc + '</div>' : '')
    + (o.counts != null ? '<div class="trun-counts" id="scan-progress-text">' + o.counts + '</div>' : '')
    + (o.file ? '<div class="gs-file" id="scan-file-name"></div>' : '')
    + '</div>';
}

/** Move the ring to a known percentage. */
function _gsProgress(pct) {
  _gsStopCreep();
  _gsFill(pct);
  const big = document.getElementById('gs-big');
  if (big) big.textContent = Math.round(pct) + '%';
}

function _gsFill(pct) {
  const fill = document.getElementById('gs-ring');
  if (fill) fill.setAttribute('stroke-dashoffset', (_GS_RC * (1 - Math.max(0, Math.min(100, pct)) / 100)).toFixed(2));
}

// ── The git steps: the dialog shows the work itself ──
// The server names its steps up front, says when each starts, and while one
// runs reports what it is doing right now: each file the security check reads,
// git's own upload and download counts and speed (/api/git-sync-stream).  The
// ring and the number in it are the real share done; under it, the step, the
// live line, and a checklist of every step with how long it took.  Only when
// a step reports no count does its share of the ring ease forward.
let _gsSteps = null;     // [{key, label, start, end}]
let _gsCur = -1;         // index of the step running now
let _gsCreepTimer = null;
let _gsRunStart = 0;     // when this sync started
let _gsStepStart = 0;    // when the current step started
let _gsStepPct = null;   // the current step's own reported share, 0-100, or null

function _gsStopCreep() {
  if (_gsCreepTimer) { clearInterval(_gsCreepTimer); _gsCreepTimer = null; }
}

function _gsClock(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
}

/** The checklist of steps under the ring. */
function _gsDrawChecklist() {
  const body = document.getElementById('git-sync-body');
  if (!body || !_gsSteps || _gsSteps.length < 2) return;
  let list = document.getElementById('gs-steps');
  if (!list) {
    list = document.createElement('ul');
    list.id = 'gs-steps';
    list.className = 'gs-steps';
    body.appendChild(list);
  }
  list.innerHTML = _gsSteps.map((s, i) => {
    const state = i < _gsCur ? 'done' : i === _gsCur ? 'cur' : 'todo';
    const time = state === 'done' ? _gsClock((s.end || 0) - (s.start || 0))
      : state === 'cur' ? '<span id="gs-step-clock">' + _gsClock(Date.now() - _gsStepStart) + '</span>' : '';
    const mark = state === 'done' ? _GS_ICON.check : '<i></i>';
    return '<li class="gs-st ' + state + '"><span class="gs-st-mark">' + mark + '</span>'
      + '<span class="gs-st-name">' + escHtml(s.label) + '</span><span class="gs-st-time">' + time + '</span></li>';
  }).join('');
}

/** The ring, the number in it and the clocks, from where the run is now. */
function _gsDrawNow() {
  const n = (_gsSteps && _gsSteps.length) || 1;
  const i = Math.max(0, _gsCur);
  const inStep = _gsStepPct !== null
    ? _gsStepPct / 100
    : 0.9 * (1 - Math.exp(-(Date.now() - _gsStepStart) / 5000));   // no count reported: ease forward
  const overall = 100 * (i + inStep) / n;
  _gsFill(overall);
  const big = document.getElementById('gs-big');
  if (big) big.textContent = Math.floor(overall) + '%';
  const clock = document.getElementById('gs-step-clock');
  if (clock) clock.textContent = _gsClock(Date.now() - _gsStepStart);
  const total = document.getElementById('gs-total-clock');
  if (total) total.textContent = _gsClock(Date.now() - _gsRunStart) + ' so far';
}

/** Step `i` has started. */
function _gsStep(i, label) {
  const now = Date.now();
  if (_gsSteps && _gsCur >= 0 && _gsSteps[_gsCur]) _gsSteps[_gsCur].end = now;
  _gsCur = i;
  if (_gsSteps && _gsSteps[i]) _gsSteps[i].start = now;
  _gsStepStart = now;
  _gsStepPct = null;
  if (!_gsRunStart) _gsRunStart = now;
  if (_gsSteps && _gsSteps[i]) _gsTlEnter('g:' + _gsSteps[i].key);
  const el = document.getElementById('sync-step-label');
  const text = document.getElementById('scan-progress-text');
  const fname = document.getElementById('scan-file-name');
  if (el) el.textContent = label;
  if (text) text.textContent = 'Starting…';
  if (fname) fname.textContent = '';
  if (!document.getElementById('gs-total-clock')) {
    const t = document.createElement('div');
    t.id = 'gs-total-clock';
    t.className = 'gs-file';
    const trun = document.querySelector('#git-sync-body .trun');
    if (trun) trun.appendChild(t);
  }
  _gsDrawChecklist();
  _gsStopCreep();
  _gsDrawNow();
  _gsCreepTimer = setInterval(() => {
    if (!document.getElementById('gs-ring')) return _gsStopCreep();
    _gsDrawNow();
  }, 200);
  _gitSyncMiniLabel = label;
  if (_gitSyncMinimized) {
    const miniLabel = document.getElementById('git-sync-mini-label');
    if (miniLabel) miniLabel.textContent = label;
  }
}

/** What the current step is doing right now, and how far through it is. */
function _gsDetail(ev) {
  const i = (_gsSteps || []).findIndex(s => s.key === ev.key);
  if (i >= 0 && i !== _gsCur) _gsStep(i, _gsSteps[i].label);
  const text = document.getElementById('scan-progress-text');
  if (text && ev.text) text.textContent = ev.text;
  if (typeof ev.pct === 'number') _gsStepPct = Math.max(0, Math.min(100, ev.pct));
  _gsDrawNow();
}

/** One event of a streamed sync drawn on the dialog; returns the result on 'done'. */
function _gsSyncEvent(ev) {
  if (ev.type === 'steps') {
    _gsSteps = (ev.steps || []).map(s => ({key: s.key, label: s.label}));
    _gsTlGitSteps(_gsSteps);
  } else if (ev.type === 'step') {
    const i = (_gsSteps || []).findIndex(s => s.key === ev.key);
    if (i >= 0) _gsStep(i, _gsSteps[i].label);
  } else if (ev.type === 'detail') {
    _gsDetail(ev);
  } else if (ev.type === 'done') {
    return ev.result;
  }
  return null;
}

/** Run the sync, showing the work as the server reports it.  Returns its result. */
let _gsSyncJobId = null;   // the server's id for the upload in progress (also in the saved record)

async function _gsRunSync(payload) {
  _gsSyncJobId = null;
  const req = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)};
  _gsSteps = null;
  _gsCur = -1;
  _gsRunStart = Date.now();
  let res = null;
  try { res = await fetch('/api/git-sync-stream', req); } catch (_) { res = null; }
  if (res && res.status === 409) {
    // Another tab (or this one before a reload) is already uploading: follow
    // that run instead of starting a second one (executeGitAction's catch).
    let j = null;
    try { j = await res.json(); } catch (_) {}
    if (j && j.job) { _gsSyncJobId = j.job; _gsJobSave({phase: 'sync', jobId: j.job}); }
    throw new Error('A sync is already running');
  }
  const ndjson = res && res.ok && res.body && res.headers
    && /ndjson/.test(res.headers.get('content-type') || '');
  if (!ndjson) {
    // A web server that has not restarted onto the stream: one step with a
    // clock, the same request.
    _gsSteps = [{key: 'all', label: payload.action === 'pull' ? 'Pulling in updates' : 'Saving and uploading'}];
    _gsTlGitSteps(_gsSteps);
    _gsStep(0, _gsSteps[0].label);
    const text = document.getElementById('scan-progress-text');
    if (text) text.textContent = 'Working on the server';
    const r = await (await fetch('/api/git-sync', req)).json();
    _gsStopCreep();
    return r;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '', result = null;
  for (;;) {
    const {value, done} = await reader.read();
    if (value) buf += dec.decode(value, {stream: true});
    let nl;
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      let ev;
      try { ev = JSON.parse(line); } catch (_) { continue; }
      if (ev.type === 'steps' && ev.job) { _gsSyncJobId = ev.job; _gsJobSave({jobId: ev.job}); }
      const r = _gsSyncEvent(ev);
      if (r) result = r;
    }
    if (done) break;
  }
  _gsStopCreep();
  if (!result) throw new Error('The sync ended without a result');
  return result;
}

/** Words for each action, from the button label the callers pass. */
function _gsWords(label) {
  if (/^Sync/.test(label)) return {ing: 'Syncing', ed: 'Synced', not: 'Not synced', verb: 'sync', Verb: 'Sync'};
  if (/^Update/.test(label)) return {ing: 'Updating', ed: 'Updated', not: 'Not updated', verb: 'update', Verb: 'Update'};
  return {ing: 'Publishing', ed: 'Published', not: 'Not published', verb: 'publish', Verb: 'Publish'};
}

// ── The release notes sheet ──
// Update, Publish and Sync draw as one sheet: a side panel with the cloud, a
// big number and what it counts; the title, a progress bar, the screen's own
// body and its buttons on the right.  Every screen of those flows (the
// question, the security check, tests, the steps, the result) keeps its own
// markup and ids; the sheet only frames it.  Other users of this dialog (the
// test runner, the security scan) set no kind and draw as before.
let _gsKind = null;        // 'update' | 'publish' | 'sync' while one of those flows is open
let _gsChanges = null;     // /api/git-changes for the open flow
let _gsSideTimer = null;
const _GS_KIND_WORDS = {
  update: {ing: 'updating', ed: 'updated', not: 'not updated'},
  publish: {ing: 'publishing', ed: 'published', not: 'not published'},
  sync: {ing: 'syncing', ed: 'synced', not: 'not synced'},
};
const _GS_BIG = (d) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
const _GS_SIDE_ICON = {
  update: _GS_BIG(_GIT_ICONS.pull.replace(/^<svg[^>]*>|<\/svg>$/g, '')),
  publish: _GS_BIG(_GIT_ICONS.push.replace(/^<svg[^>]*>|<\/svg>$/g, '')),
  sync: _GS_BIG(_GIT_ICONS.sync.replace(/^<svg[^>]*>|<\/svg>$/g, '')),
  ok: _GS_BIG('<path d="m5 12.5 4.5 4.5L19 7.5"/>'),
  bad: _GS_BIG('<path d="m7 7 10 10M17 7 7 17"/>'),
};

function _gsKindOf(label) {
  return /^Sync/.test(label) ? 'sync' : /^Update/.test(label) ? 'update' : 'publish';
}

/** Turn the card into the sheet (or back), adding the side panel and the bar once. */
function _gsSheetFrame(on) {
  const card = document.getElementById('git-sync-card');
  if (!card) return false;
  card.classList.toggle('gs-sheet', on);
  if (on && !document.getElementById('git-sync-side')) {
    const side = document.createElement('div');
    side.id = 'git-sync-side';
    side.className = 'gs-side';
    card.prepend(side);
    const bar = document.createElement('div');
    bar.id = 'git-sync-bar';
    bar.className = 'gs-bar';
    bar.innerHTML = '<i></i>';
    document.getElementById('git-sync-title').after(bar);
  }
  return on;
}

/** The side panel: the cloud (or a check or a cross), a big number and what it counts. */
function _gsSide(s) {
  const side = document.getElementById('git-sync-side');
  if (!side) return;
  side.className = 'gs-side' + (s.mark === 'ok' ? ' ok' : s.mark === 'bad' ? ' bad' : '');
  const card = document.getElementById('git-sync-card');
  if (card) card.classList.toggle('gs-tl-on', !!s.timeline);
  if (s.timeline) {
    side.classList.add('gs-side-tl');
    side.innerHTML = '<div class="gs-side-ico">' + (_GS_SIDE_ICON[s.mark] || '') + '</div>';
    _gsTlDraw();
    return;
  }
  const rows = (s.nums || [[s.big, s.label]]).filter(n => n[0] !== undefined && n[0] !== '');
  side.innerHTML = '<div class="gs-side-ico">' + (_GS_SIDE_ICON[s.mark] || '') + '</div>'
    + rows.map((n, i) => '<div class="gs-side-num"' + (i === 0 && s.live ? ' id="gs-side-big"' : '') + '>' + escHtml(String(n[0])) + '</div>'
      + '<div class="gs-side-lbl">' + escHtml(n[1] || '') + '</div>').join('');
  if (!rows.length && s.label) side.innerHTML += '<div class="gs-side-lbl">' + escHtml(s.label) + '</div>';
}

/** The bar under the title: hidden on a question, live while running, full when finished. */
function _gsBar(state) {
  const bar = document.getElementById('git-sync-bar');
  if (!bar) return;
  bar.className = 'gs-bar' + (state ? ' ' + state : '');
  if (state === 'ok' || state === 'bad') bar.firstChild.style.width = '100%';
  if (!state) bar.firstChild.style.width = '0%';
}

/** While running: the side's number and the bar follow the screen's own ring. */
function _gsSideFollow(on) {
  if (_gsSideTimer) { clearInterval(_gsSideTimer); _gsSideTimer = null; }
  if (!on) return;
  const tick = () => {
    if (_gsTl && document.querySelector('#git-sync-side .gs-tl-box')) _gsTlDraw();
    const f = _gsDialogFraction();
    if (f === null) return;
    const big = document.getElementById('gs-side-big');
    if (big) big.textContent = Math.floor(f * 100 + 1e-6) + '%';
    const bar = document.querySelector('#git-sync-bar > i');
    if (bar) bar.style.width = (f * 100).toFixed(1) + '%';
  };
  tick();
  _gsSideTimer = setInterval(tick, 200);
}

/** The side panel for this screen, unless the caller gave one. */
function _gsSideFor(running, opts) {
  const w = _GS_KIND_WORDS[_gsKind];
  if (opts.side) return opts.side;
  if (_gsTl && (running || opts.tone === 'ok' || opts.tone === 'bad')) {
    if (!running) _gsTlFinish(opts.tone === 'ok');
    return {mark: running ? _gsKind : opts.tone, timeline: true};
  }
  if (running) return {mark: _gsKind, big: '0%', label: w.ing, live: true};
  if (opts.tone === 'ok') return {mark: 'ok', nums: _gsCountNums(), label: w.ed};
  if (opts.tone === 'bad') return {mark: 'bad', label: w.not};
  return {mark: _gsKind, nums: _gsCountNums()};
}

/** The big numbers: what this flow moves, from the status and /api/git-changes. */
function _gsCountNums() {
  const s = _gitStatus || {};
  const c = _gsChanges;
  const out = c ? c.outgoing.files : null;
  if (_gsKind === 'update') return [[s.behind || 0, (s.behind === 1 ? 'update' : 'updates')]];
  if (_gsKind === 'publish') return [[out === null ? '' : out, out === 1 ? 'file' : 'files']];
  return [[s.behind || 0, 'coming in'], [out === null ? '' : out, 'going out']];
}

// ── The run's timeline in the side panel ──
// One run goes through several stages (the tests, the security check, then the
// server's git steps), and each stage's ring counts from 0 to 100 again.  So the
// side panel shows the stages as a timeline instead of one number: a dot per
// stage, how long each finished one took, and the running one's clock, share
// and a small bar.  The git steps replace their placeholder row when the server
// names them.  Rows: {key, name, start, end}; _gsTl.cur is the running row,
// rows.length once everything finished; _gsTl.bad marks the row that stopped it.
let _gsTl = null;

function _gsTlBegin(withTests, withScan, gitLabel) {
  const rows = [];
  if (withTests) rows.push({key: 'tests', name: 'Tests'});
  if (withScan) rows.push({key: 'scan', name: 'Security check'});
  rows.push({key: 'git', name: gitLabel || 'Uploading'});
  _gsTl = {rows, cur: -1, bad: false};
}

/** The stage `key` has started; every row before it is finished. */
function _gsTlEnter(key) {
  if (!_gsTl) return;
  const i = _gsTl.rows.findIndex(r => r.key === key);
  if (i < 0 || i === _gsTl.cur) return;
  const now = Date.now();
  _gsTl.rows.forEach((r, j) => {
    if (j < i) { if (!r.start) r.start = now; if (!r.end) r.end = now; }
  });
  _gsTl.cur = i;
  _gsTl.rows[i].start = now;
  _gsTl.bad = false;
  _gsTl.wait = false;
}

/** The server named its git steps: they take the placeholder's place. */
function _gsTlGitSteps(steps) {
  if (!_gsTl || !steps || !steps.length) return;
  const at = _gsTl.rows.findIndex(r => r.key === 'git' || r.key.startsWith('g:'));
  const head = at < 0 ? _gsTl.rows : _gsTl.rows.slice(0, at);
  const running = _gsTl.cur >= head.length;
  _gsTl.rows = head.concat(steps.map(s => ({key: 'g:' + s.key, name: s.label})));
  if (running) {   // the placeholder was running: its first step is now
    _gsTl.cur = head.length;
    _gsTl.rows[head.length].start = Date.now();
  }
}

/** The run ended: every row done, or the running one marked as where it stopped. */
function _gsTlFinish(ok) {
  if (!_gsTl) return;
  const now = Date.now();
  const cur = _gsTl.rows[_gsTl.cur];
  if (cur && !cur.end) cur.end = now;
  if (ok) {
    _gsTl.rows.forEach(r => { if (!r.start) r.start = now; if (!r.end) r.end = now; });
    _gsTl.cur = _gsTl.rows.length;
  } else {
    _gsTl.bad = _gsTl.cur >= 0;
  }
}

/** The running row's own share, 0..1: a git step's reported count, else the screen's ring. */
function _gsTlShare() {
  const row = _gsTl && _gsTl.rows[_gsTl.cur];
  if (!row) return null;
  if (row.key.startsWith('g:') && _gsSteps && _gsCur >= 0) {
    return _gsStepPct !== null ? _gsStepPct / 100
      : 0.9 * (1 - Math.exp(-(Date.now() - _gsStepStart) / 5000));
  }
  return _gsDialogFraction();
}

function _gsTlHtml() {
  const t = _gsTl, now = Date.now(), share = _gsTlShare();
  return '<ol class="gs-tl">' + t.rows.map((r, i) => {
    // wait: the run is paused before row `cur` (the release auto-fix waiting
    // for the person's OK), so that row has not started.
    const state = i < t.cur ? 'done' : i === t.cur ? (t.bad ? 'bad' : t.wait ? 'todo' : 'cur') : 'todo';
    let tm = '';
    if (state === 'done' && r.start) tm = _gsClock(r.end - r.start);
    else if (state === 'cur') tm = _gsClock(now - r.start) + (share === null ? '' : ' · ' + Math.floor(share * 100 + 1e-6) + '%');
    else if (state === 'bad' && r.start) tm = _gsClock((r.end || now) - r.start);
    const bar = state === 'cur' && share !== null
      ? '<span class="gs-tl-bar"><b style="width:' + (share * 100).toFixed(1) + '%"></b></span>' : '';
    return '<li class="gs-tl-row ' + state + '"><span class="gs-tl-dot"></span><span class="gs-tl-name">' + escHtml(r.name) + '</span>'
      + (tm ? '<span class="gs-tl-tm">' + tm + '</span>' : '') + bar + '</li>';
  }).join('') + '</ol>';
}

/** The side panel's timeline: drawn once, then its times and bar kept current. */
function _gsTlDraw() {
  const side = document.getElementById('git-sync-side');
  if (!side || !_gsTl) return;
  let box = side.querySelector('.gs-tl-box');
  if (!box) {
    box = document.createElement('div');
    box.className = 'gs-tl-box';
    side.appendChild(box);
  }
  box.innerHTML = _gsTlHtml();
}

/** One section of the notes: what an update brings or what a publish sends. */
function _gsNotesHtml(title, part, done, max) {
  max = max || 4;
  if (!part || !part.files) return '';
  const mark = done ? '<span class="gs-nm ok">' + _GS_ICON.check + '</span>' : '<span class="gs-nm"><i></i></span>';
  const rows = [];
  (part.notes || []).slice(0, 3).forEach(n => rows.push('<li>' + mark + '<span>' + escHtml(n) + '</span></li>'));
  const areas = part.areas || [];
  const room = Math.max(1, (areas.length > max - rows.length ? max - 1 : max) - rows.length);
  areas.slice(0, room).forEach(a => rows.push('<li>' + mark + '<span>' + escHtml(a.name)
    + '<small>' + escHtml(a.what) + ' · ' + a.files + ' file' + (a.files === 1 ? '' : 's') + '</small></span></li>'));
  if (areas.length > room) {
    const names = areas.slice(room).map(a => a.name.toLowerCase());
    const rest = names.slice(0, 3).join(', ') + (names.length > 3 ? ' and ' + (names.length - 3) + ' others' : '');
    rows.push('<li class="gs-more">' + mark + '<span>' + (areas.length - room) + ' more areas<small>' + escHtml(rest) + '</small></span></li>');
  }
  return '<div class="gs-sect">' + title + '</div><ul class="gs-notes">' + rows.join('') + '</ul>';
}

/** Fill the question's notes once /api/git-changes answers. */
async function _gsLoadNotes() {
  try {
    const r = await fetch('/api/git-changes');
    if (!r.ok) throw new Error('no route');
    _gsChanges = await r.json();
  } catch (_) { _gsChanges = null; }
  const box = document.getElementById('gs-notes-box');
  if (!box) return;
  if (!_gsChanges) { box.innerHTML = ''; return; }
  box.innerHTML = _gsKind === 'update' ? _gsNotesHtml('What’s new', _gsChanges.incoming)
    : _gsKind === 'publish' ? _gsNotesHtml('What goes out', _gsChanges.outgoing)
    : _gsNotesHtml('Coming in', _gsChanges.incoming, false, 2) + _gsNotesHtml('Going out', _gsChanges.outgoing, false, 2);
  if (_gsKind && document.getElementById('git-sync-card')?.classList.contains('gs-sheet')) _gsSide(_gsSideFor(false, {}));
}

/** The notes on a finished flow, each checked. */
function _gsDoneNotes(action) {
  const c = _gsChanges;
  if (!c) return '';
  if (action === 'pull') return _gsNotesHtml('What’s new', c.incoming, true);
  if (action === 'push') return _gsNotesHtml('What went out', c.outgoing, true);
  return _gsNotesHtml('Came in', c.incoming, true, 2) + _gsNotesHtml('Went out', c.outgoing, true, 2);
}

/** How many things the scan stopped on, for the big line. */
function _gsFound(scan) {
  const n = ((scan && scan.findings) || []).length + ((scan && scan.blocked_files) || []).length;
  return (n || 1) + ' found';
}

/** What changed, and which tests run first: Fast, Full or Skip, each with what it runs. */
function _gateChoiceHtml(modes, verb) {
  const hint = {fast: modes.fast.label, full: modes.full.label, skip: 'Skip: no tests run; the commit message says so.'};
  // The button says what the mode runs in a few words: the label without its name and its aside.
  const short = k => k === 'skip' ? 'no tests; the record says so'
    : String(hint[k]).replace(/^\w+:\s*/, '').replace(/\s*\(.*\)\s*$/, '');
  return '<input id="git-publish-summary" class="pm-input" type="text" maxlength="120" autocomplete="off" '
    + 'aria-label="What changed? (one line, optional)" placeholder="Describe it in one line (optional)">'
    + '<div class="gs-label gs-sect">Tests before ' + verb + '</div>'
    + '<div class="gs-seg gs-seg-desc" id="gs-gate" role="radiogroup" aria-label="Tests before ' + verb + '">'
    + [['fast', 'Fast'], ['full', 'Full'], ['skip', 'Skip']].map(([k, l], i) =>
        '<button type="button" role="radio" aria-checked="' + (i === 0) + '" data-gate="' + k + '"'
        + ' data-hint="' + escHtml(hint[k]) + '" title="' + escHtml(hint[k]) + '" class="' + (i === 0 ? 'on' : '') + '"'
        + ' onclick="_gsPickGate(this)"><b>' + l + '</b><small>' + escHtml(short(k)) + '</small></button>').join('')
    + '</div><div class="gs-hint" id="gs-gate-hint">' + escHtml(hint.fast) + '</div>';
}

function _gsPickGate(btn) {
  btn.parentElement.querySelectorAll('[data-gate]').forEach(b => {
    const on = b === btn;
    b.classList.toggle('on', on);
    b.setAttribute('aria-checked', String(on));
  });
  const hint = document.getElementById('gs-gate-hint');
  if (hint) hint.textContent = btn.dataset.hint || '';
}

function _gsSelectedGate() {
  const on = document.querySelector('#gs-gate [aria-checked="true"]');
  return on ? on.dataset.gate : 'fast';
}

/** Run the chosen gate, then the git action. */
function _gsGo(actionType, actionLabel, btnId) {
  _readSummaryField();
  const mode = _gsSelectedGate();
  if (mode === 'skip') {
    _publishGate = {mode: 'skipped'};
    executeGitAction('both', btnId, actionLabel);
  } else {
    _testThenAction(mode, actionType, actionLabel, btnId);
  }
}

/** Read the summary field before the dialog body is replaced. */
function _readSummaryField() {
  const el = document.getElementById('git-publish-summary');
  _publishSummary = el ? String(el.value || '').trim().slice(0, 120) : '';
}

/** A run is in progress (in the pill, or its dialog hidden some other way), or
 *  sits finished in the pill: the Update / Publish / Sync buttons open its
 *  dialog. Without this the button's own dialog was drawn into the hidden one,
 *  overwriting the run; the pill read the new screen as "finished", closing it
 *  threw the run away, and the next press hit "Tests already running". */
function _gsRunOnScreen() {
  const acts = document.getElementById('git-sync-actions');
  return !!(acts && acts.classList.contains('gs-running'));
}
function _gsExpandIfMinimized() {
  if (!_gitSyncMinimized && !_gsRunOnScreen()) return false;
  restoreGitSyncModal();
  return true;
}

async function openGitPublish() {
  if (_gsExpandIfMinimized()) return;
  _armNotifyOnGesture();
  const s = _gitStatus;
  const hasPush = s.ahead > 0 || s.uncommitted;
  if (!hasPush) {
    showGitSyncModal('Nothing to publish', '<p>Your app is already up to date on remote.</p>',
      [{label: 'OK', primary: true, onclick: closeGitSyncModal}]);
    return;
  }
  // Branch guard FIRST — before any publish/test options are shown.
  if (s.on_default === false) {
    _showBranchWarning('both', 'btn-git-publish', 'Publish App Update', s);
    return;
  }
  const saved = s.ahead > 0 ? s.ahead + ' saved change' + (s.ahead === 1 ? '' : 's') : '';
  const what = [saved, s.uncommitted ? 'unsaved edits' : ''].filter(Boolean).join(' and ');
  let body = '<p class="gs-sub">' + escHtml(what.charAt(0).toUpperCase() + what.slice(1))
    + (s.behind > 0 ? ' · ' + s.behind + ' update' + (s.behind === 1 ? '' : 's') + ' pulled in first' : '') + '</p>'
    + '<div id="gs-notes-box"></div>';
  body += _gateChoiceHtml(await _testModes(), 'publishing');
  body += '<p class="gs-safe">Checked for keys and personal details before anything leaves this computer.</p>';
  _publishGate = null;
  _gsKind = 'publish';
  _gsChanges = null;
  showGitSyncModal('Publish your changes', body, [
    {label: 'Later', onclick: closeGitSyncModal},
    {label: 'Publish', primary: true, onclick: () => _gsGo('publish', 'Publish App Update', 'btn-git-publish')},
  ]);
  _gsLoadNotes();
}

function _testThenPublish(mode) {
  _testThenAction(mode, 'publish', 'Publish App Update', 'btn-git-publish');
}

async function openGitSyncBoth() {
  if (_gsExpandIfMinimized()) return;
  _armNotifyOnGesture();
  const s = _gitStatus;
  // Branch guard FIRST — before any sync/test options are shown.
  if (s.on_default === false) {
    _showBranchWarning('both', 'btn-git-sync', 'Sync App', s);
    return;
  }
  const body = '<p class="gs-sub">Updates come in first. If a line changed on both sides, it stops and asks.</p>'
    + '<div id="gs-notes-box"></div>'
    + _gateChoiceHtml(await _testModes(), 'syncing')
    + '<p class="gs-safe">Checked for keys and personal details before anything leaves this computer.</p>';
  _publishGate = null;
  _gsKind = 'sync';
  _gsChanges = null;
  showGitSyncModal('Sync DevelopNode', body, [
    {label: 'Later', onclick: closeGitSyncModal},
    {label: 'Sync', primary: true, onclick: () => _gsGo('sync', 'Sync App', 'btn-git-sync')},
  ]);
  _gsLoadNotes();
}

function _testThenSync(mode) {
  _testThenAction(mode, 'sync', 'Sync App', 'btn-git-sync');
}

/**
 * Shared helper: run tests, then execute a git action if they pass.
 * @param {string} mode - "fast" or "full"
 * @param {string} actionType - "publish" or "sync" (for labels)
 * @param {string} actionLabel - display label for the git action
 * @param {string} btnId - button ID for executeGitAction
 */
// Cap on traceback text embedded in the fix prompt.  The full output is always
// in the saved log file, which the fix session is told to read.
const _TEST_FIX_DETAIL_CAP = 15000;

/** The command a fix session runs: the same tests the Publish gate runs
 *  (src/web/routes/test_api.py).  A plain run of the whole tests/ folder picks
 *  its own parallel workers (tests/conftest.py), so "passes for the fix
 *  session" means "passes Publish". */
function _gateCommand(mode) {
  return 'python -m pytest --tb=short -q --no-header'
    + (mode === 'fast' ? ' --ignore-glob=tests/test_code_pipeline*.py --timeout=60'
                       : ' --ignore-glob=tests/test_code_pipeline*.py --timeout=120')
    + ' tests/';
}

/**
 * Turn raw pytest -q output into what the failure dialog and the fix session
 * need: the FAILED/ERROR lines, the traceback sections, the run's tail (for
 * runs that died without a summary, e.g. a timeout abort), a copyable text
 * blob, and a ready-to-send prompt.
 */
function _testFailureReport(lines, d, mode) {
  const failLines = lines.filter(l => l.startsWith('FAILED') || l.startsWith('ERROR'));
  // Traceback sections: from "== FAILURES ==" / "== ERRORS ==" up to the
  // short test summary.
  let detail = [];
  let inDetail = false;
  for (const l of lines) {
    if (/^=+ (FAILURES|ERRORS) =+$/.test(l)) { inDetail = true; }
    else if (/^=+ short test summary info =+$/.test(l)) { inDetail = false; }
    if (inDetail) detail.push(l);
  }
  const tail = lines.slice(-40);
  let detailText = detail.join('\n');
  let truncated = false;
  if (detailText.length > _TEST_FIX_DETAIL_CAP) {
    detailText = detailText.slice(0, _TEST_FIX_DETAIL_CAP);
    truncated = true;
  }
  const failText = failLines.join('\n');
  const logPath = d.log_path || '';
  const cmd = _gateCommand(mode);

  let prompt = 'TEST FAILURES ARE BLOCKING PUBLISH\n\n';
  prompt += 'The DevelopNode pre-publish test run (' + mode + ' mode) failed. Fix the failures so the developer can publish.\n\n';
  prompt += '## Result\n';
  prompt += 'passed ' + (d.passed || 0) + ', failed ' + (d.failed || 0) + ', errors ' + (d.errors || 0)
    + ', skipped ' + (d.skipped || 0) + ', exit code ' + d.exit_code + '\n';
  prompt += 'Command: `' + cmd + '`\n';
  if (logPath) prompt += 'Full output (read this first, it has every traceback): `' + logPath + '`\n';
  prompt += '\n## Failing tests\n';
  prompt += (failText || '(no FAILED/ERROR summary lines; the run likely aborted. Last output lines:)\n' + tail.join('\n')) + '\n';
  if (detailText) {
    prompt += '\n## Tracebacks' + (truncated ? ' (truncated; see the full log)' : '') + '\n```\n' + detailText + '\n```\n';
  }
  prompt += '\n## Instructions\n';
  prompt += '1. Read the full log, then reproduce each failure by running only that test.\n';
  prompt += '2. Find the root cause. Decide whether the app code is wrong or the test is stale against intended behavior, and fix the right one.\n';
  prompt += '3. Do NOT skip, delete, or weaken tests or assertions to get a pass. If a test is genuinely obsolete, say so and explain why before changing it.\n';
  prompt += '4. Check for order-dependence: a test that passes alone but fails in the full run usually means shared state between test files (see the guard notes in tests/conftest.py).\n';
  prompt += '5. Re-run the failing tests, then the full command above, and confirm 0 failures.\n';
  prompt += '6. Report what failed, why, and what you changed. Do not commit or publish; the developer will press Publish again.\n';
  prompt += '\nFollow CLAUDE.md. This is a public repository, and never restart the Session Engine (the daemon).\n';

  const copyText = (failText || tail.join('\n'))
    + (detailText ? '\n\n' + detailText : '')
    + (logPath ? '\n\nFull output: ' + logPath : '');
  return {failLines, tail, prompt, copyText};
}

/** Copy the failure text, with visible feedback on the button. */
function _copyTestErrors(text, btn) {
  const done = ok => {
    if (btn) {
      const old = btn.textContent;
      btn.textContent = ok ? 'Copied ✓' : 'Copy failed';
      setTimeout(() => { btn.textContent = old; }, 1600);
    } else if (typeof showToast === 'function') {
      showToast(ok ? 'Errors copied' : 'Copy failed');
    }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => done(true), () => done(_legacyCopy(text)));
  } else {
    done(_legacyCopy(text));
  }
}

function _legacyCopy(text) {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch (e) { return false; }
}

// ── A passing result the gate refused ──
// The tests passed and the server still did not accept the result: a part of
// the suite did not run on this machine, the files changed under the run, or
// the run left no report (src/web/routes/test_api.py _refusals, and
// missing_lines in src/web/gate_reuse.py).  No test failed, so the failure
// screen's words are wrong for it, and the server's reason is the LAST line
// of an output box that opens on its first.  This screen opens on the reason
// in sentences, names what its main button does, and keeps the output folded.

// A part of the suite that skips when its tool is absent (gate_reuse.py).
const _REFUSED_PARTS = {
  browser: {what: 'browser test', why: 'The test browser is not installed, so this result does not count as a full pass.',
            next: 'Fix with AI starts a session that installs it.'},
  node: {what: 'Node test', why: 'Node was not found, so this result does not count as a full pass.',
         next: 'Fix with AI starts a session that sets it up.'},
};
const _REFUSED_COUNT = {2: 'Two', 3: 'Three', 4: 'Four'};

/** Why a passing result was refused, in the order the server gave its lines.
 *  Each reason is {kind, lead, why, next, fix, raw}: fix is 'ai' when a
 *  session can put it right and 'again' when running the tests again does.
 *  The lines are read by their wording; one this code does not know keeps the
 *  server's sentence (kind 'other'), so a new reason is never hidden. */
function _refusalReasons(d) {
  const missing = (d && d.missing) || {};
  const out = [];
  const part = (key, n, raw) => {
    const p = _REFUSED_PARTS[key];
    n = +n || 0;
    out.push({kind: key, fix: 'ai', raw: raw,
      lead: n.toLocaleString() + ' ' + p.what + (n === 1 ? '' : 's') + ' did not run on this computer.',
      why: p.why, next: p.next});
  };
  ((d && d.refused) || []).forEach(line => {
    const raw = String(line);
    const m = /(\d+) (browser|Node) tests? did not run here/.exec(raw);
    if (m) {
      const key = m[2].toLowerCase();
      part(key, missing[key] != null ? missing[key] : m[1], raw);
    } else if (/left no report of its own/.test(raw)) {
      out.push({kind: 'report', fix: 'again', raw: raw, lead: 'The tests left no record of what ran.',
        why: 'Without it there is no proof the whole set ran.', next: 'Run the tests again.'});
    } else if (/files changed while the tests ran/.test(raw)) {
      out.push({kind: 'files', fix: 'again', raw: raw, lead: 'Files changed while the tests were running.',
        why: 'The result is for the files as they were, not as they are now.',
        next: 'Run the tests again once the edits have stopped.'});
    } else {
      const own = raw.replace(/^\[tests\]\s*(?:Not accepted:)?\s*/, '');
      out.push({kind: 'other', fix: 'again', raw: raw, lead: 'The test result was not accepted.',
        why: own.charAt(0).toUpperCase() + own.slice(1), next: 'Run the tests again.'});
    }
  });
  // A part the event counts and no line names still stopped the result.
  Object.keys(missing).sort().forEach(key => {
    if (_REFUSED_PARTS[key] && !out.some(r => r.kind === key)) part(key, missing[key], '');
  });
  return out;
}

/** The message a "Fix with AI" session starts with for a refused result.  It
 *  says no test failed: the failure prompt would send the session looking for
 *  a failing test that does not exist. */
function _refusalPrompt(reasons, d, mode) {
  let p = 'THE PRE-PUBLISH TEST RESULT WAS NOT ACCEPTED\n\n';
  p += 'The DevelopNode pre-publish test run (' + mode + ' mode) passed, and its result was still refused, so nothing was published. '
    + 'No test failed. Put right what the run was missing so the developer can publish.\n\n';
  p += '## Why the result was refused\n';
  p += reasons.map(r => '- ' + (r.raw || (r.lead + ' ' + r.why))).join('\n') + '\n';
  p += '\n## Result\n';
  p += 'passed ' + (d.passed || 0) + ', failed ' + (d.failed || 0) + ', errors ' + (d.errors || 0)
    + ', skipped ' + (d.skipped || 0) + ', exit code ' + d.exit_code + '\n';
  p += 'Command: `' + _gateCommand(mode) + '`\n';
  if (d.log_path) p += 'Full output (its first lines show the exact command and the Python that ran it): `' + d.log_path + '`\n';
  p += '\n## Instructions\n';
  p += '1. Tests that did not run: the line above names the tool they need. Install it for the Python that ran the tests, then run one of those tests and confirm it runs instead of being skipped.\n';
  p += '2. Files that changed while the tests ran, or a run that left no report: nothing in the code is wrong. Run the command again once nothing is editing the files.\n';
  p += '3. Do NOT skip, delete, or weaken tests, and do not loosen the check that refused the result.\n';
  p += '4. Run the full command above with `-rs` added, and confirm 0 failures and that no test is skipped for want of a browser or Node.\n';
  p += '5. Report what was missing and what you changed. Do not commit or publish; the developer will press Publish again.\n';
  p += '\nFollow CLAUDE.md. This is a public repository, and never restart the Session Engine (the daemon).\n';
  return p;
}

/** Open or close the folded test output; opened, it shows its last lines,
 *  where the server's own reason is. */
function _gsToggleOutput(btn) {
  const box = document.getElementById('gs-out');
  if (!box) return;
  const open = box.hidden;
  box.hidden = !open;
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  btn.textContent = open ? 'Hide the test output' : 'Show the test output';
  const pre = document.getElementById('test-fail-pre');
  if (open && pre) pre.scrollTop = pre.scrollHeight;
}

/** The screen for a passing result the gate refused.
 *  ctx: {mode, actionType, actionLabel, btnId}, as _testThenAction takes them. */
function _showRefusedResult(reasons, d, lines, ctx) {
  const W = _gsWords(ctx.actionLabel);
  const verb = ctx.actionType === 'publish' ? 'publish' : 'sync';
  const Verb = verb.charAt(0).toUpperCase() + verb.slice(1);
  const nothing = 'Nothing was ' + (verb === 'publish' ? 'uploaded' : 'synced') + '.';
  const esc = l => (typeof _escTestHtml === 'function' ? _escTestHtml(l) : escHtml(l));
  const ai = reasons.some(r => r.fix === 'ai');
  const n = reasons.length;
  let desc, say;
  if (n === 1) {
    desc = esc(reasons[0].lead);
    say = '<p class="gs-why">' + esc((reasons[0].why ? reasons[0].why + ' ' : '') + nothing) + '</p>'
      + '<p class="gs-then">' + esc(reasons[0].next) + '</p>';
  } else {
    desc = (_REFUSED_COUNT[n] || n) + ' things stopped this ' + verb + '.';
    const next = ai ? 'Fix with AI starts a session on ' + (n === 2 ? 'both' : 'all of them') + '.'
      : reasons.some(r => r.kind === 'files') ? 'Run the tests again once the edits have stopped.' : 'Run the tests again.';
    say = reasons.map(r => '<p class="gs-why"><b>' + esc(r.lead) + '</b> ' + esc(r.why) + '</p>').join('')
      + '<p class="gs-why">' + nothing + '</p><p class="gs-then">' + next + '</p>';
  }
  const tail = lines.slice(-40);
  let out = '';
  if (tail.length || d.log_path) {
    out = '<button type="button" class="gs-outfold" aria-expanded="false" aria-controls="gs-out">Show the test output</button>'
      + '<div id="gs-out" hidden>'
      + (tail.length ? '<pre id="test-fail-pre" class="gs-pre">' + tail.map(esc).join('\n') + '</pre>' : '')
      + (d.log_path ? '<div class="gs-note">Full output saved to ' + esc(d.log_path) + '</div>' : '')
      + '</div>';
  }
  // Copied: the reason in sentences, then the server's own lines, then the log.
  const copyText = [
    reasons.map(r => (r.lead + ' ' + r.why).trim()).join('\n'),
    reasons.map(r => r.raw).filter(Boolean).join('\n'),
    d.log_path ? 'Full output: ' + d.log_path : '',
  ].filter(Boolean).join('\n\n');
  showGitSyncModal(W.not, _gsRing({pct: 100, tone: 'bad', big: 'Stopped', desc: desc}) + say + out, [
    {label: Verb + ' anyway', onclick: () => {
      // Still allowed; the commit message says it went out anyway.
      if (_publishGate) _publishGate.anyway = true;
      executeGitAction('both', ctx.btnId, ctx.actionLabel);
    }},
    {label: 'Copy details', onclick: e => _copyTestErrors(copyText, e && e.currentTarget)},
    // A missing tool is a job for a session; changed files or a missing
    // report leave nothing to fix, so the way on is to run the tests again.
    ai ? {label: 'Fix with AI', primary: true, onclick: () => {
        closeGitSyncModal();
        _startFixSession('Fix Refused Test Run', 'Fixing what the test run was missing...', _refusalPrompt(reasons, d, ctx.mode));
      }}
      : {label: 'Run again', primary: true,
         onclick: () => _testThenAction(ctx.mode, ctx.actionType, ctx.actionLabel, ctx.btnId)},
  ], {sticky: true, center: true, tone: 'bad'});
  const fold = document.querySelector('#git-sync-body .gs-outfold');
  if (fold) fold.onclick = () => _gsToggleOutput(fold);
}

function _testThenAction(mode, actionType, actionLabel, btnId, resume) {
  closeGitSyncModal();
  _gsKind = actionType === 'sync' ? 'sync' : 'publish';
  const W = _gsWords(actionLabel);
  const verb = actionType === 'publish' ? 'publish' : 'sync';
  const Verb = verb.charAt(0).toUpperCase() + verb.slice(1);
  const desc = (mode === 'fast' ? 'Fast' : 'Full') + ' tests · ' + verb + (verb === 'publish' ? 'es' : 's') + ' when they pass';

  if (!resume && typeof _testRunning !== 'undefined' && _testRunning) {
    showGitSyncModal('Tests already running', '<p>Tests are already running in this tab. '
      + 'The earlier run carries on and reports when it finishes.</p>',
      [{label: 'Cancel tests', onclick: () => { if (typeof cancelTests === 'function') cancelTests(); }},
       {label: 'OK', primary: true, onclick: closeGitSyncModal}]);
    return;
  }

  if (typeof _testRunning !== 'undefined') _testRunning = true;

  _gsTlBegin(true, true, W.ing);
  _gsTlEnter('tests');
  // Stopping: 'cancel' ends the run and uploads nothing; 'skip' ends it and
  // goes on to publish, the commit's gate line saying the tests were stopped
  // early.  The server marks the run cancelled, so onDone below sees it.
  let stopIntent = null;
  const stopRun = (intent, btn) => {
    if (stopIntent) return;
    stopIntent = intent;
    if (btn) { btn.disabled = true; btn.textContent = intent === 'skip' ? 'Stopping tests…' : 'Stopping…'; }
    fetch('/api/cancel-tests', {method: 'POST'}).then(r => r.json()).then(j => {
      // Nothing was running any more (it ended meanwhile): onDone has or will
      // handle the real result, so forget the intent.
      if (!j || !j.ok) stopIntent = null;
    }).catch(() => { stopIntent = null; if (btn) { btn.disabled = false; btn.textContent = 'Stop'; } });
  };
  showGitSyncModal(W.ing, typeof _testRunnerHtml === 'function' ? _testRunnerHtml(desc) : '<p>' + desc + '</p>', [], {
    center: true,
    runBtns: [
      {label: 'Stop', title: 'Stop the tests. Nothing is ' + verb + 'ed.',
       onclick: e => stopRun('cancel', e.currentTarget)},
      {label: 'Skip tests, ' + verb + ' now', title: 'Stop the tests and ' + verb + ' now. The commit says the tests were skipped.',
       onclick: e => stopRun('skip', e.currentTarget)},
    ]});
  _gsJobStart({phase: 'tests', mode, actionType, actionLabel, btnId, summary: _publishSummary,
               runId: resume && resume.runId || null});

  const startedAt = Date.now();
  // The run lives on the server and survives a dropped connection; the
  // stream reattaches by itself (_streamTestRun in test-runner.js), so a
  // phone locking its screen mid-run does not leave this dialog on "running".

  _streamTestRun(mode, {
    runId: resume && resume.runId || null,
    onRun: id => _gsJobSave({runId: id}),
    onLine: lines => { if (typeof _updateTestOutput === 'function') _updateTestOutput(lines); },
    onDone: (d, lines) => {
      if (typeof _testRunning !== 'undefined') _testRunning = false;
      // Recorded in the commit message's "Publish gate" line.
      _publishGate = {
        mode: d.mode || mode,   // the run joined may be a full one
        passed: d.passed || 0,
        skipped: d.skipped || 0,
        failed: (d.failed || 0) + (d.errors || 0),
        seconds: (typeof d.seconds === 'number') ? d.seconds : Math.round((Date.now() - startedAt) / 1000),
        anyway: false,
      };
      // Reuse (src/web/gate_reuse.py): a passing run on identical files stood in
      // for this one, or the A/B tests were left out because nothing they
      // depend on changed.  Both go into the commit's gate line; a run
      // without reuse keeps the gate's old shape.
      if (d.reused_from) _publishGate.reused_from = d.reused_from;
      if (d.ab_reused_from) _publishGate.ab_reused_from = d.ab_reused_from;
      // Tests that failed in the busy parallel run and passed when the server
      // ran them again alone (test_api.py RERUN); the gate line says so.
      if (d.rerun_passed) _publishGate.rerun_passed = d.rerun_passed;
      if (d.cancelled && !d.ok) {
        _publishGate.stopped = true;
        if (stopIntent === 'skip') {
          // Skip tests: go straight on; the gate line reads "stopped early
          // ... published anyway" with the counts so far.
          _publishGate.anyway = true;
          executeGitAction('both', btnId, actionLabel, false, {continued: true});
          return;
        }
        // Stopped here, or from another tab: nothing was uploaded.
        showGitSyncModal('Stopped', _gsRing({pct: 100, tone: 'bad', big: 'Stopped',
          desc: 'Nothing was ' + (verb === 'publish' ? 'uploaded' : 'synced') + '.',
          counts: (d.passed || 0).toLocaleString() + ' passed, ' + ((d.failed || 0) + (d.errors || 0)) + ' failed before it stopped.'}), [
          {label: 'Close', onclick: closeGitSyncModal},
          {label: Verb + ' anyway', onclick: () => {
            if (_publishGate) _publishGate.anyway = true;
            executeGitAction('both', btnId, actionLabel);
          }},
          {label: 'Run again', primary: true, onclick: () => _testThenAction(mode, actionType, actionLabel, btnId)},
        ], {center: true, tone: 'bad'});
        return;
      }
      if (d.ok) {
        const reuseNote = d.reused_from
          ? 'Reused the full run that passed at ' + escHtml(d.reused_from) + ' on identical files.'
          : (d.ab_reused_from
            ? 'A/B tests reused from ' + escHtml(d.ab_reused_from) + ': nothing they depend on changed.'
            : (d.rerun_passed
              ? d.rerun_passed + (d.rerun_passed === 1 ? ' test' : ' tests') + ' failed in the busy full run and passed when run again alone.'
              : null));
        showGitSyncModal(W.ing, _gsRing({pct: 100, tone: 'ok', big: (d.passed || 0).toLocaleString(),
          desc: 'tests passed, ' + verb + 'ing now', counts: reuseNote}), [], {center: true});
        setTimeout(() => {
          executeGitAction('both', btnId, actionLabel, false, {continued: true});
        }, 1200);
      } else {
        // Passed and refused (no failure to fix): its own screen says why.
        const refused = (d.failed || 0) + (d.errors || 0) ? [] : _refusalReasons(d);
        if (refused.length) {
          _showRefusedResult(refused, d, lines, {mode, actionType, actionLabel, btnId});
          return;
        }
        const report = _testFailureReport(lines, d, mode);
        const nFail = report.failLines.length;
        const headline = nFail
          ? 'Fix them, or ' + verb + ' anyway and the commit says so.'
          : 'The test run did not finish cleanly (exit ' + d.exit_code + '). See the output below.';
        const esc = l => (typeof _escTestHtml === 'function' ? _escTestHtml(l) : escHtml(l));
        let body = _gsRing({pct: 100, tone: 'bad', big: nFail ? nFail + ' failed' : 'Stopped',
          desc: 'Nothing was ' + (verb === 'publish' ? 'uploaded' : 'synced') + '.', counts: headline});
        const shown = nFail ? report.failLines : report.tail;
        if (shown.length > 0) {
          body += '<pre id="test-fail-pre" class="gs-pre">' + shown.map(esc).join('\n') + '</pre>';
        }
        if (d.log_path) {
          body += '<div class="gs-note">Full output saved to ' + esc(d.log_path) + '</div>';
        }
        // Failed tests are fixed by a hidden session at once
        // (src/web/release_fix.py); the dialog comes back with the fixes and a
        // passing run.  This manual screen stays as the fallback when the
        // automatic fix cannot start (no failing tests named, engine down).
        const showManual = () => showGitSyncModal(W.not, body, [
          {label: Verb + ' anyway', onclick: () => {
            // Still allowed (a non-technical user must be able to ship), but
            // the commit message will say "published anyway" with the counts.
            if (_publishGate) _publishGate.anyway = true;
            executeGitAction('both', btnId, actionLabel);
          }},
          {label: 'Copy errors', onclick: (e) => _copyTestErrors(report.copyText, e && e.currentTarget)},
          {label: 'Fix errors', primary: true, onclick: () => {
            closeGitSyncModal();
            _startFixSession('Fix Test Failures', 'Fixing failing tests...', report.prompt);
          }},
        ], {sticky: true, center: true, tone: 'bad'});
        if (nFail) _rfStart(report, d, {mode, actionType, actionLabel, btnId, summary: _publishSummary}, showManual);
        else showManual();
      }
    },
    onError: (msg, info) => {
      if (typeof _testRunning !== 'undefined') _testRunning = false;
      _publishGate = {mode: 'skipped'};   // nothing ran to completion
      const esc = m => (typeof _escTestHtml === 'function' ? _escTestHtml(m) : escHtml(m));
      if (info && info.busy) {
        // Another run (started elsewhere) is in progress.  Never offer to
        // sync anyway here: say so, and give a way to cancel it.
        showGitSyncModal('Tests already running', '<p>' + esc(msg) + '</p>', [
          {label: 'Cancel that run', onclick: () => { if (typeof cancelTests === 'function') cancelTests(); }},
          {label: 'OK', primary: true, onclick: closeGitSyncModal}
        ]);
        return;
      }
      if (info && info.started && info.lost && (resume && resume.autoRestarts || 0) < 2) {
        // The run is gone (the web server restarted under it): start it again
        // without asking, at most twice in a row, so a Publish survives a
        // restart.  The new run's own lines say what it is doing.
        _testThenAction(mode, actionType, actionLabel, btnId,
                        {autoRestarts: (resume && resume.autoRestarts || 0) + 1});
        return;
      }
      if (info && info.started) {
        // The run started but its result never arrived.  Never offer to
        // publish anyway here: nothing says the tests passed.
        showGitSyncModal('Test run interrupted', '<p>' + esc(msg) + ' Nothing was ' + verb + 'ed.</p>', [
          {label: 'Close', onclick: closeGitSyncModal},
          {label: 'Run again', primary: true, onclick: () => _testThenAction(mode, actionType, actionLabel, btnId)}
        ], {tone: 'bad'});
        return;
      }
      const why = msg ? ' (' + esc(msg) + ')' : '';
      showGitSyncModal('Tests could not run', '<p>Could not run tests' + why + '. ' + Verb + ' anyway?</p>', [
        {label: 'Cancel', onclick: closeGitSyncModal},
        {label: Verb + ' anyway', onclick: () => executeGitAction('both', btnId, actionLabel)}
      ], {tone: 'bad'});
    },
  });
}

function openGitUpdate() {
  if (_gsExpandIfMinimized()) return;
  _armNotifyOnGesture();
  const s = _gitStatus;
  if (s.behind === 0) {
    showGitSyncModal('Already up to date', '<p>Your app is already up to date.</p>',
      [{label: 'OK', primary: true, onclick: closeGitSyncModal}]);
    return;
  }
  // Branch guard FIRST — pulling while off-branch updates the wrong branch.
  if (s.on_default === false) {
    _showBranchWarning('pull', 'btn-git-update', 'Update App', s);
    return;
  }
  _gsKind = 'update';
  _gsChanges = null;
  showGitSyncModal('Update DevelopNode', '<p class="gs-sub">' + s.behind + ' update' + (s.behind === 1 ? ' is' : 's are') + ' ready.</p>'
    + '<div id="gs-notes-box"></div>'
    + '<p class="gs-safe">Your own edits stay as they are. If a line changed on both sides, it stops and asks.</p>', [
    {label: 'Later', onclick: closeGitSyncModal},
    {label: 'Update now', primary: true, onclick: () => executeGitAction('pull', 'btn-git-update', 'Update App')}
  ]);
  _gsLoadNotes();
}

// ── Minimize / restore state ──
let _gitSyncMinimized = false;
let _gsOnClose = null;          // the open screen's own dismissal (opts.onClose), for Escape
let _gitSyncFinished = false;  // true when operation completed while minimized
let _gitSyncMiniLabel = '';    // current step label for the mini indicator

function showGitSyncModal(title, body, btns, opts) {
  opts = opts || {};
  // A failure is read (often copied): a stray click outside never closes it.
  if (opts.tone === 'bad' && btns.length && opts.sticky === undefined) opts.sticky = true;
  // sticky: ignore backdrop clicks; only the dialog's own buttons close it.
  // Used for results the user needs to read or copy (test failures): a text
  // selection that ends on the backdrop counts as a backdrop click and used to
  // close the dialog mid-copy.
  document.getElementById('git-sync-overlay').dataset.sticky = opts.sticky ? '1' : '';
  // center: the ring screens (running and results); questions stay left-aligned.
  const card = document.getElementById('git-sync-card');
  if (card) card.classList.toggle('gs-center', !!opts.center);
  document.getElementById('git-sync-title').textContent = title;
  document.getElementById('git-sync-body').innerHTML = body;
  const acts = document.getElementById('git-sync-actions');
  acts.innerHTML = '';
  btns.forEach(b => {
    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'pm-btn ' + (b.primary ? 'pm-btn-primary' : 'pm-btn-secondary');
    el.textContent = b.label;
    el.onclick = b.onclick;
    acts.appendChild(el);
  });
  // While something runs (no buttons of its own) the dialog's one action is
  // Minimize: a full-width primary button at the bottom, not a corner mark.
  // In the release notes sheet it is a quiet button: the work is the screen.
  const running = btns.length === 0;
  const sheet = !!_gsKind && _gsSheetFrame(true);
  if (!_gsKind) _gsSheetFrame(false);
  acts.classList.toggle('gs-running', running);
  if (running) {
    // opts.runBtns: quiet buttons that act on the work in progress (stop the
    // Publish gate's tests, or skip them), drawn before Minimize.
    (opts.runBtns || []).forEach(b => {
      const el = document.createElement('button');
      el.type = 'button';
      el.className = 'pm-btn pm-btn-secondary gs-run-btn';
      el.textContent = b.label;
      if (b.title) el.title = b.title;
      el.onclick = b.onclick;
      acts.appendChild(el);
    });
    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'pm-btn ' + (sheet ? 'pm-btn-secondary gs-min-quiet' : 'pm-btn-primary') + ' gs-min-cta';
    el.dataset.minimize = '1';
    el.textContent = sheet ? 'Keep working, notify when done' : 'Minimize';
    el.title = 'Keep it running in the background';
    el.onclick = minimizeGitSyncModal;
    if (!sheet) {
      el.style.flex = '1';      // full width, set here so an open tab gets it without a reload
      el.style.width = '100%';
    }
    acts.appendChild(el);
  }
  if (sheet) {
    _gsSide(_gsSideFor(running, opts));
    _gsBar(running ? 'run' : opts.tone === 'ok' ? 'ok' : opts.tone === 'bad' ? 'bad' : '');
    _gsSideFollow(running);
  } else {
    _gsSideFollow(false);
  }
  const minBtn = document.getElementById('git-sync-minimize-btn');
  if (minBtn) minBtn.style.display = 'none';
  // A result the backdrop cannot close (sticky) gets the corner close mark,
  // so its own row keeps only the buttons that do something.
  const closeBtn = document.getElementById('git-sync-close-btn');
  if (closeBtn) {
    closeBtn.style.display = (opts.sticky && btns.length) ? 'inline-flex' : 'none';
    // opts.onClose: what closing this screen means (the AI fix's result tells
    // the server it was answered, or every reload would bring it back).
    closeBtn.onclick = opts.onClose ? () => { opts.onClose(); closeGitSyncModal(); } : closeGitSyncModal;
  }
  _gsOnClose = opts.onClose || null;
  // A result ends the run: kept while it sits unseen in the pill, so a reload
  // still shows it, and dropped once it is on screen.
  if (!running) {
    if (_gitSyncMinimized) _gsJobSave({phase: 'done', title, ok: opts.tone ? opts.tone === 'ok' : /✓|All Clear/.test(title)});
    else _gsJobClear();
  }
  // Track label for mini indicator
  _gitSyncMiniLabel = title;
  // If minimized, update the mini indicator label instead of showing the overlay
  if (_gitSyncMinimized) {
    const label = document.getElementById('git-sync-mini-label');
    if (label) label.textContent = title;
    // If this is a completion call (has buttons), notify mini
    if (!running) {
      const isOk = opts.tone ? opts.tone === 'ok' : (title.includes('✓') || title.includes('All Clear'));
      _notifyMiniComplete(title, isOk);
    }
    return;  // don't show overlay — user minimized it
  }
  document.getElementById('git-sync-overlay').classList.add('show');
}

/** Escape on the dialog: the same rule as a click outside it. A running screen
 *  goes to the pill; a result with the corner close closes the way that close
 *  does; any other screen closes. Captured, so nothing under the dialog (the
 *  chat panel, session shortcuts) sees the key. */
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const ov = document.getElementById('git-sync-overlay');
  if (!ov || !ov.classList.contains('show') || ov.classList.contains('gs-docked')) return;
  e.preventDefault();
  e.stopPropagation();
  const acts = document.getElementById('git-sync-actions');
  if (acts && (acts.classList.contains('gs-running') || acts.querySelector('[data-minimize]'))) { minimizeGitSyncModal(); return; }
  if (ov.dataset.sticky === '1') {
    const x = document.getElementById('git-sync-close-btn');
    if (x && x.style.display !== 'none') x.click();
    return;
  }
  closeGitSyncModal();
}, true);

function closeGitSyncModal() {
  document.getElementById('git-sync-overlay').classList.remove('show');
  // Closed, not minimized: nothing is left running for the buttons to bring back.
  const acts = document.getElementById('git-sync-actions');
  if (acts) acts.classList.remove('gs-running');
  _gsKind = null;
  _gsTl = null;
  _gsSideFollow(false);
  _dismissMiniIndicator();
}

function minimizeGitSyncModal() {
  _gitSyncMinimized = true;
  document.getElementById('git-sync-overlay').classList.remove('show');
  // Show floating mini indicator
  const mini = document.getElementById('git-sync-mini');
  const label = document.getElementById('git-sync-mini-label');
  const spinner = document.getElementById('git-sync-mini-spinner');
  const closeBtn = document.getElementById('git-sync-mini-close');
  label.textContent = _gitSyncMiniLabel || document.getElementById('git-sync-title').textContent || 'Working...';
  // The dialog's own cloud in its amber, and a bar along the pill's bottom
  // edge filled as far as the dialog's is: never a spinner.
  spinner.className = 'git-sync-mini-spinner kind';
  spinner.innerHTML = _GIT_ICONS[_gsKind === 'update' ? 'pull' : _gsKind === 'sync' ? 'sync' : 'push'];
  _gsMiniBar(0, 'run');
  closeBtn.style.display = 'none';
  mini.classList.add('show');
  _gsMiniFollow();
  if (typeof _updateFloatOffset === 'function') _updateFloatOffset();   // shared float stack (utils.js)
}

let _gsMiniTimer = null;

/** How far the dialog's ring is filled (0..1): the git steps, the scan or the tests. */
/** The bar along the pill's bottom edge: 'run' (amber), 'ok' or 'bad'. */
function _gsMiniBar(fraction, state) {
  const mini = document.getElementById('git-sync-mini');
  if (!mini) return;
  let bar = mini.querySelector('.git-sync-mini-bar');
  if (!bar) {
    bar = document.createElement('span');
    bar.innerHTML = '<i id="git-sync-mini-bar-fill"></i>';
    mini.appendChild(bar);
  }
  bar.className = 'git-sync-mini-bar ' + state;
  bar.firstChild.style.width = (Math.max(0, Math.min(1, fraction)) * 100).toFixed(1) + '%';
}

function _gsDialogFraction() {
  const ring = document.getElementById('gs-ring') || document.getElementById('test-progress-ring');
  if (!ring) return null;
  const c = parseFloat(ring.getAttribute('stroke-dasharray'));
  const off = parseFloat(ring.getAttribute('stroke-dashoffset'));
  if (!(c > 0) || isNaN(off)) return null;
  return Math.max(0, Math.min(1, 1 - off / c));
}

/** While minimized, keep the pill's ring and percentage in step with the dialog's. */
function _gsMiniFollow() {
  if (_gsMiniTimer) clearInterval(_gsMiniTimer);
  const tick = () => {
    if (!_gitSyncMinimized || _gitSyncFinished) { clearInterval(_gsMiniTimer); _gsMiniTimer = null; return; }
    const f = _gsDialogFraction();
    if (f !== null) _gsMiniBar(f, 'run');
    let pct = document.getElementById('git-sync-mini-pct');
    const label = document.getElementById('git-sync-mini-label');
    if (!pct && label) {
      pct = document.createElement('span');
      pct.id = 'git-sync-mini-pct';
      pct.className = 'git-sync-mini-pct';
      label.after(pct);
    }
    if (pct) pct.textContent = f === null ? '' : Math.floor(f * 100 + 1e-6) + '%';   // as the dialog's number
  };
  tick();
  _gsMiniTimer = setInterval(tick, 250);
}

function restoreGitSyncModal() {
  // A finished result is seen now: a reload must not bring its pill back.
  const job = _gsJobLoad();
  if (job && job.phase === 'done') _gsJobClear();
  _gitSyncMinimized = false;
  document.getElementById('git-sync-mini').classList.remove('show');
  if (typeof _layoutFloats === 'function') _layoutFloats();
  document.getElementById('git-sync-overlay').classList.add('show');
}

function _dismissMiniIndicator() {
  const job = _gsJobLoad();
  if (job && job.phase === 'done') _gsJobClear();
  _gitSyncMinimized = false;
  _gitSyncFinished = false;
  document.getElementById('git-sync-mini').classList.remove('show');
  if (typeof _layoutFloats === 'function') _layoutFloats();
}

function dismissGitSyncMini() {
  // If finished, just dismiss. If still working, restore modal instead.
  if (_gitSyncFinished) {
    _dismissMiniIndicator();
  } else {
    restoreGitSyncModal();
  }
}

// Called when operation finishes — if minimized, update the mini indicator
function _notifyMiniComplete(title, isOk) {
  if (!_gitSyncMinimized) return;
  _gitSyncFinished = true;
  const label = document.getElementById('git-sync-mini-label');
  const spinner = document.getElementById('git-sync-mini-spinner');
  const closeBtn = document.getElementById('git-sync-mini-close');
  label.textContent = title;
  spinner.innerHTML = isOk ? _GIT_ICO('<path d="m5 12.5 4.5 4.5L19 7.5"/>') : _GIT_ICO('<path d="m7 7 10 10M17 7 7 17"/>');
  spinner.className = 'git-sync-mini-spinner ' + (isOk ? 'done' : 'error');
  _gsMiniBar(1, isOk ? 'ok' : 'bad');
  const pct = document.getElementById('git-sync-mini-pct');
  if (pct) pct.textContent = '';
  closeBtn.style.display = 'inline-flex';
  if (typeof _layoutFloats === 'function') _layoutFloats();   // its size just changed
  // Flash the indicator to draw attention
  const mini = document.getElementById('git-sync-mini');
  mini.classList.add('flash');
  setTimeout(() => mini.classList.remove('flash'), 1500);
}

// ── A run that outlives the page ──
// Publish, Sync and Update run on the server; the page only watches.  The run
// in progress is kept in localStorage, so a reload (or the tab reloading itself
// onto new code, live-assets.js) picks it back up as the pill instead of
// losing it: the tests by their run id, the upload through /api/git-sync-job.
const _GS_JOB_KEY = 'vnGitSyncJob';
const _GS_JOB_MAX_AGE_MS = 3 * 60 * 60 * 1000;

function _gsJobLoad() {
  try { return JSON.parse(localStorage.getItem(_GS_JOB_KEY) || 'null'); } catch (_) { return null; }
}
function _gsJobStart(job) {
  const prev = _gsJobLoad();
  job.at = (prev && prev.phase !== 'done' && prev.at) || Date.now();
  try { localStorage.setItem(_GS_JOB_KEY, JSON.stringify(job)); } catch (_) {}
}
/** Add to the run in progress (no-op when there is none). */
function _gsJobSave(fields) {
  const job = _gsJobLoad();
  if (!job) return;
  try { localStorage.setItem(_GS_JOB_KEY, JSON.stringify(Object.assign(job, fields))); } catch (_) {}
}
function _gsJobClear() {
  try { localStorage.removeItem(_GS_JOB_KEY); } catch (_) {}
}

/** On page load: bring back the pill of a run that was going (or had finished
 *  minimized, unseen) when the page went away. */
function _gsResume() {
  const job = _gsJobLoad();
  if (!job) return;
  if (!job.at || Date.now() - job.at > _GS_JOB_MAX_AGE_MS) { _gsJobClear(); return; }
  _publishSummary = job.summary || '';
  if (job.phase === 'done') {
    _gsKind = _gsKindOf(job.btnLabel || job.actionLabel || '');
    minimizeGitSyncModal();
    showGitSyncModal(job.title || 'Finished', _gsRing({pct: 100, tone: job.ok ? 'ok' : 'bad',
      mark: job.ok ? _GS_ICON.check : _GS_ICON.x}),
      [{label: 'Done', primary: true, onclick: closeGitSyncModal}], {center: true, tone: job.ok ? 'ok' : 'bad'});
    return;
  }
  if (job.phase === 'tests') {
    _testThenAction(job.mode, job.actionType, job.actionLabel, job.btnId, {runId: job.runId});
    minimizeGitSyncModal();
    return;
  }
  _publishGate = job.gate || null;
  if (job.phase === 'scan') {
    // Nothing was sent yet: run the scan and the upload again.
    executeGitAction(job.action, job.btnId, job.btnLabel, job.confirmBranch);
    minimizeGitSyncModal();
    return;
  }
  if (job.phase === 'sync') _gsFollowJob(job);
}

/** Follow an upload the server is already running, after a reload. */
async function _gsFollowJob(job, opts) {
  const inPlace = !!(opts && opts.inPlace);   // same page, the connection dropped
  const W = _gsWords(job.btnLabel || '');
  _gsKind = _gsKindOf(job.btnLabel || '');
  if (!inPlace) {
    _gsTlBegin(false, false, W.ing);
    _gsTlEnter('git');
  }
  showGitSyncModal(W.ing, _syncStatusHtml(inPlace ? 'Connection dropped, following the upload…' : 'Picking the run back up…'),
    [], {center: true});
  if (!inPlace) minimizeGitSyncModal();
  _gsSteps = null;
  _gsCur = -1;
  _gsRunStart = job.at || Date.now();
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let result = null, n = 0, followed = false, misses = 0;
  for (let tries = 0; !result && tries < 3600; tries++) {
    let d = null, answered = false;
    try {
      const res = await fetch('/api/git-sync-job?since=' + n);
      answered = res.ok || res.status === 404;   // 404: a server without the route
      d = res.ok ? await res.json() : null;
    } catch (_) { d = null; }
    if (!answered) {   // a dropped request is not the end of the run: try again
      if (++misses <= 30) { await sleep(2000); continue; }
      break;
    }
    misses = 0;
    if (!d || !d.job || (job.jobId && d.job !== job.jobId)) break;   // not this run: watch the status
    followed = true;
    if (!_gsSteps && d.steps) _gsSyncEvent({type: 'steps', steps: d.steps});
    (d.events || []).forEach(ev => { const r = _gsSyncEvent(ev); if (r) result = r; });
    n = d.count || n;
    if (d.done && d.result) result = d.result;
    if (!result) await sleep(1000);
  }
  if (!result && !followed) result = await _gsWaitForStatus(job);
  _gsStopCreep();
  if (!result) {
    showGitSyncModal('Lost track of it', '<p>The page reloaded and the run could not be followed. '
      + 'Open the sync settings to see where it stands.</p>',
      [{label: 'OK', primary: true, onclick: closeGitSyncModal}], {tone: 'bad'});
    return;
  }
  await _gsShowSyncResult(result, job.action, job.btnId, job.btnLabel);
}

/** A server that cannot report the run (not restarted onto /api/git-sync-job,
 *  or restarted since): done once git says nothing is left to send or bring in. */
async function _gsWaitForStatus(job) {
  const push = job.action === 'push' || job.action === 'both';
  const pull = job.action === 'pull' || job.action === 'both';
  for (let i = 0; i < 300; i++) {
    let s = null;
    try { s = await (await fetch('/api/git-status')).json(); } catch (_) { s = null; }
    if (s && (!push || (s.ahead === 0 && !s.uncommitted)) && (!pull || s.behind === 0)) {
      return {ok: true, messages: [_gsWords(job.btnLabel || '').ed + '.'], git_status: s};
    }
    await new Promise(r => setTimeout(r, 3000));
  }
  return null;
}

function _syncStatusHtml(stepLabel) {
  return _gsRing({pct: 0, desc: stepLabel || 'Starting…', counts: ''});
}

// ── Branch guard warning ──
// Shown when a sync/publish is attempted while NOT on the repo's default
// branch. Preserves the Fork feature (you can proceed) but stops a
// non-technical user from silently pushing to the wrong branch.
function _showBranchWarning(action, btnId, btnLabel, info) {
  info = info || {};
  // A question, not a result: it opens the dialog even from the pill.
  if (_gitSyncMinimized) {
    _gitSyncMinimized = false;
    _dismissMiniIndicator();
  }
  const branch = info.branch || '';
  const def = info.default_branch || 'main';
  const branchLabel = branch ? branch : 'a detached HEAD (no branch)';
  const body = '<p>You are on <strong>' + escHtml(branchLabel) + '</strong>, not <strong>' + escHtml(def) + '</strong>. '
    + 'Going ahead sends your work there, not to your main app.</p>'
    + '<p>Unless you meant this, cancel and switch back to <strong>' + escHtml(def) + '</strong> first.</p>';
  showGitSyncModal('You are not on ' + def, body, [
    {label: 'Sync to “' + branchLabel + '” anyway',
     onclick: () => executeGitAction(action, btnId, btnLabel, true)},
    {label: 'Cancel', primary: true, onclick: closeGitSyncModal}
  ], {tone: 'bad'});
}

async function executeGitAction(action, btnId, btnLabel, confirmBranch, opts) {
  // A publish is one job: tests, then the scan and upload.  When this call
  // continues a run the person minimized, it stays minimized (the pill keeps
  // following it) instead of popping the dialog back up for the second phase.
  const carryOn = !!(opts && opts.continued) && _gitSyncMinimized;
  const tl = opts && opts.continued ? _gsTl : null;   // the tests' timeline carries on
  if (!carryOn) {
    closeGitSyncModal();
    // Reset minimize state for new operation
    _gitSyncMinimized = false;
    _gitSyncFinished = false;
    _dismissMiniIndicator();
  }
  // After closeGitSyncModal, which clears the kind.
  _gsKind = _gsKindOf(btnLabel);
  const btn = document.getElementById(btnId);
  btn.disabled = true;

  // ── Branch guard: warn before syncing while on a non-default branch. ──
  // Uses the last-polled status for an instant pre-flight; the server enforces
  // the same check again in case this status is stale.
  if (!confirmBranch && _gitStatus && _gitStatus.on_default === false) {
    btn.disabled = false;
    _showBranchWarning(action, btnId, btnLabel, _gitStatus);
    return;
  }

  const isPush = action === 'push' || action === 'both';
  const isPull = action === 'pull' || action === 'both';
  _gsTl = tl;
  if (!_gsTl) _gsTlBegin(false, isPush, _gsWords(btnLabel).ing);
  _gsTlEnter(isPush ? 'scan' : 'git');
  _gsJobStart({phase: 'scan', action, btnId, btnLabel, confirmBranch: !!confirmBranch,
               summary: _publishSummary, gate: _publishGate});

  const W = _gsWords(btnLabel);
  // Show the ring for all actions: the scan's progress first when pushing.
  showGitSyncModal(W.ing, isPush ? _scanAnimationHtml() : _syncStatusHtml('Starting…'),
    [], {center: true});

  // For push/sync: run streaming scan first
  if (isPush) {
    try {
      const preScan = await _runStreamingScan();
      await new Promise(r => setTimeout(r, 300));
      if (!preScan.ok) {
        const body = _gsRing({pct: 100, tone: 'bad', big: _gsFound(preScan),
          desc: 'The security scan stopped it. Nothing was uploaded.'}) + _renderScanFindings(preScan);
        showGitSyncModal(W.not, body, [
          {label: 'Close', onclick: closeGitSyncModal},
          {label: 'Fix with AI', primary: true, onclick: () => { closeGitSyncModal(); _launchRemediationSession(preScan); }}
        ], {center: true, tone: 'bad'});
        btn.disabled = false;
        return;
      }
    } catch(_) {
      // Stream failed — fall through to normal sync (server has its own scan)
    }
  }

  try {
    const payload = {action, confirm_branch: !!confirmBranch};
    if (isPush) {
      payload.summary = _publishSummary || '';
      payload.gate = _publishGate || {mode: 'skipped'};
    }
    _gsJobSave({phase: 'sync', gate: payload.gate || null});
    _gsTlEnter('git');
    const r = await _gsRunSync(payload);
    await _gsShowSyncResult(r, action, btnId, btnLabel);
  } catch(e) {
    _gsStopCreep();
    // The connection dropped mid-upload: the server carries on, so follow its
    // run instead of saying it failed (and inviting a second upload).
    const saved = _gsJobLoad();
    const jobId = _gsSyncJobId || (saved && saved.phase === 'sync' && saved.jobId);
    if (jobId) {
      await _gsFollowJob(Object.assign({}, saved || {}, {phase: 'sync', jobId, action, btnId, btnLabel}), {inPlace: true});
      return;
    }
    showGitSyncModal('Something went wrong', '<p>Could not complete. Try again.</p>',
      [{label: 'OK', primary: true, onclick: closeGitSyncModal}], {tone: 'bad'});
  } finally {
    btn.disabled = false;
  }
}

/** The finished sync on the dialog (or the pill, when minimized). */
async function _gsShowSyncResult(r, action, btnId, btnLabel) {
    const isPush = action === 'push' || action === 'both';
    const isPull = action === 'pull' || action === 'both';
    const W = _gsWords(btnLabel);
    if (isPush && !r.needs_branch_confirm) { _publishSummary = ''; _publishGate = null; }

    // Server-side branch guard (in case the polled status was stale).
    if (r.needs_branch_confirm) {
      if (r.git_status) _applyGitStatus(r.git_status);
      _showBranchWarning(action, btnId, btnLabel, r);
      return;
    }

    const scanBad = !!(r.scan && !r.scan.ok);
    const clash = !!(r.conflicts && r.conflicts.length);
    let body = _gsRing({pct: 100, tone: r.ok ? 'ok' : 'bad',
      mark: r.ok ? _GS_ICON.check : (scanBad ? null : _GS_ICON.x), big: scanBad ? _gsFound(r.scan) : ''})
      + '<ul class="gs-lines">' + (r.messages || []).map(m => '<li>' + escHtml(m) + '</li>').join('') + '</ul>';

    if (scanBad) {
      body += _renderScanFindings(r.scan);
    } else if (r.ok) {
      body += _gsDoneNotes(isPush && isPull ? (btnLabel.startsWith('Sync') ? 'both' : 'push') : isPull ? 'pull' : 'push');
    }

    // The pull changed requirements.txt and pip ran (src/web/git_ops.py).
    if (r.pip_ran) {
      if (r.pip_ok) {
        const n = r.pip_installed || 0;
        if (typeof showToast === 'function') {
          showToast(n ? 'Installed ' + n + ' new dependenc' + (n === 1 ? 'y' : 'ies') : 'Dependencies already satisfied');
        }
      } else {
        if (typeof showToast === 'function') showToast('Dependency install failed — see the Update dialog');
        body += '<pre class="gs-pre">' + escHtml(r.pip_output_tail || '(no pip output)') + '</pre>';
      }
    }

    const btns = [{label: r.ok ? 'Done' : 'Close', primary: r.ok, onclick: closeGitSyncModal}];
    if (scanBad) {
      btns.push({label: 'Fix with AI', primary: true, onclick: () => { closeGitSyncModal(); _launchRemediationSession(r.scan); }});
    } else if (clash) {
      // A clash stopped it: offer the same way out as a scan finding.
      btns.push({label: 'Fix with AI', primary: true, onclick: () => { closeGitSyncModal(); _launchClashSession(r.conflicts, !!r.pull_clash); }});
    }
    // Only a scan finding is a security issue; a clash or a failed pull gets
    // its own title.
    const title = r.ok ? W.ed : clash ? W.not + ': changes clash' : W.not;
    showGitSyncModal(title, body, btns, {center: true, tone: r.ok ? 'ok' : 'bad'});
    if (r.git_status) {
      _applyGitStatus(r.git_status);
    } else {
      await pollGitStatus();
    }
}

// ── Security scan rendering ──
function _renderScanFindings(scan) {
  const row = (name, value, desc) => '<div class="rw-row"><div class="rw-head"><span class="rw-name">' + name + '</span>'
    + '<span class="rw-value">' + value + '</span></div>' + (desc ? '<div class="rw-desc">' + desc + '</div>' : '') + '</div>';
  let html = '<div class="gs-findings"><div class="rw-group-label">' + escHtml(scan.summary)
    + ' · ' + (scan.files_scanned || 0) + ' files scanned</div>';
  (scan.blocked_files || []).forEach(f => {
    html += row(escHtml(f.file), 'blocked file', escHtml(f.reason));
  });
  const findings = scan.findings || [];
  findings.slice(0, 15).forEach(f => {
    html += row(escHtml(f.file) + ':' + f.line, escHtml(f.type), 'Looks like <code>' + escHtml(f.match) + '</code>');
  });
  if (findings.length > 15) {
    html += '<div class="rw-desc">…and ' + (findings.length - 15) + ' more</div>';
  }
  return html + '</div>';
}

function _scanAnimationHtml() {
  return _gsRing({pct: 0, big: '0%', desc: 'Checking for keys and personal details', counts: 'Connecting…', file: true});
}

function _runStreamingScan() {
  return new Promise((resolve, reject) => {
    const es = new EventSource('/api/git-scan-stream');
    const text = () => document.getElementById('scan-progress-text');
    const fname = () => document.getElementById('scan-file-name');

    es.onmessage = (ev) => {
      try {
        const d = JSON.parse(ev.data);
        if (d.type === 'progress') {
          _gsProgress((d.current / d.total) * 100);
          if (text()) text().textContent = d.current + ' of ' + d.total + ' files';
          if (fname()) fname().textContent = d.file;
        } else if (d.type === 'done') {
          es.close();
          _gsProgress(100);
          if (text()) text().textContent = d.files_scanned + ' files checked';
          if (fname()) fname().textContent = '';
          resolve(d);
        }
      } catch(_) {}
    };
    es.onerror = () => {
      es.close();
      reject(new Error('Scan stream failed'));
    };
  });
}

async function runCodeScan() {
  if (_gsExpandIfMinimized()) return;   // never drawn over a run in progress
  showGitSyncModal('Security scan', _scanAnimationHtml(), [], {center: true});
  try {
    const scan = await _runStreamingScan();
    // Brief pause so user sees 100%
    await new Promise(r => setTimeout(r, 400));
    if (scan.ok) {
      showGitSyncModal('Security scan', _gsRing({pct: 100, tone: 'ok', mark: _GS_ICON.check, desc: 'All clear',
        counts: scan.files_scanned + ' files checked, no keys or personal details found.'}),
        [{label: 'Done', primary: true, onclick: closeGitSyncModal}], {center: true, tone: 'ok'});
    } else {
      showGitSyncModal('Security scan', _gsRing({pct: 100, tone: 'bad', big: _gsFound(scan), desc: 'Fix these before publishing.'})
        + _renderScanFindings(scan), [
        {label: 'Close', onclick: closeGitSyncModal},
        {label: 'Fix with AI', primary: true, onclick: () => { closeGitSyncModal(); _launchRemediationSession(scan); }}
      ], {center: true, tone: 'bad'});
    }
  } catch(e) {
    showGitSyncModal('Something went wrong', '<p>Could not run the scan. Try again.</p>',
      [{label: 'OK', primary: true, onclick: closeGitSyncModal}], {tone: 'bad'});
  }
}

// ── Launch AI remediation session ──
// Spins up a new Claude session with the scan results and a remediation prompt.
// Switches to sessions view and opens the new session automatically.
let _lastScanResults = null;

function _launchRemediationSession(scan) {
  _lastScanResults = scan;

  // Build a detailed prompt for the AI
  let prompt = 'SECURITY SCAN VIOLATION — REMEDIATION REQUIRED\n\n';
  prompt += 'The DevelopNode pre-push security scanner has detected issues that are blocking publish.\n';
  prompt += 'You must remediate these issues so the developer can safely publish the app.\n\n';
  prompt += '## Scan Summary\n';
  prompt += scan.summary + ' (' + scan.files_scanned + ' files scanned)\n\n';

  if (scan.blocked_files && scan.blocked_files.length) {
    prompt += '## Blocked Files\n';
    scan.blocked_files.forEach(f => {
      prompt += '- `' + f.file + '` — ' + f.reason + '\n';
    });
    prompt += '\n';
  }

  if (scan.findings && scan.findings.length) {
    prompt += '## Potential Secrets Found\n';
    scan.findings.forEach(f => {
      prompt += '- `' + f.file + ':' + f.line + '` — ' + f.type + ': `' + f.match + '`\n';
    });
    prompt += '\n';
  }

  prompt += '## Instructions\n';
  prompt += '1. Read each flagged file and understand the issue\n';
  prompt += '2. For real secrets: move them to environment variables or kanban_config.json (gitignored)\n';
  prompt += '3. For false positives in source code patterns (like regex patterns that look like keys): add the file to the scanner\'s skip list in app/git_scanner.py\n';
  prompt += '4. For forbidden files (.env, credentials, etc): ensure they are in .gitignore and remove from tracking with `git rm --cached`\n';
  prompt += '5. After making fixes, run the scan again by calling: curl http://localhost:5050/api/git-scan\n';
  prompt += '6. Verify the scan returns {"ok": true} before considering the task complete\n';
  prompt += '\nIMPORTANT: This is a public repository. Everything committed will be visible on the internet.\n';

  _startFixSession('Security Remediation', 'Fixing security scan violations...', prompt);
}

// ── Launch AI clash-resolution session ──
// An Update pulled code that clashed with local changes (src/web/git_ops.py
// returns `conflicts`).  The session resolves the clash; it never publishes.
// `pulled` (the result's `pull_clash`): the pull itself clashed and was undone,
// so there are no markers on disk yet; the session redoes the pull by hand.
function _launchClashSession(files, pulled) {
  let prompt = 'UPDATE STOPPED: CHANGES CLASH\n\n';
  prompt += 'Publishing DevelopNode stopped because the pulled code clashed with local changes in:\n';
  files.forEach(f => { prompt += '- `' + f + '`\n'; });
  prompt += '\n## Instructions\n';
  if (pulled) {
    prompt += '0. The Update undid its pull, so the files have no conflict markers yet. Stash any uncommitted changes, run `git pull --rebase` (never with -X theirs or -X ours), and for each clash: resolve it keeping the intent of both sides, `git add` the file, `git rebase --continue`. Then `git stash pop` and resolve the same way.\n';
  }
  prompt += '1. Open each file and resolve every <<<<<<< / ======= / >>>>>>> block, keeping the intent of both sides.\n';
  prompt += '2. Run `git status`: no file may stay unmerged (UU). Unstage with `git reset` so the tree is back to plain local changes.\n';
  prompt += '3. Leave the stash git kept (`git stash list`) alone; it is a backup of the same changes.\n';
  prompt += '4. Run the tests for the files you touched, then grep the repo for leftover conflict markers.\n';
  prompt += '5. Do NOT make new commits or push (finishing the rebase is fine). The developer will press Publish again.\n';
  prompt += '\nIMPORTANT: This is a public repository. Everything committed will be visible on the internet.\n';
  _startFixSession('Resolve Update Clash', 'Resolving the clash...', prompt);
}

/**
 * Start a new visible session that immediately works on `prompt`.
 * Shared by the security-scan "Fix with AI" and the test-failure "Fix errors"
 * buttons.  Uses the system default model and thinking level, like any new
 * session the user starts.
 */
let _repoProjectCache = null;
/** The VibeNode repo as a project ({root, project, registered}), or null. */
async function _repoProject() {
  if (_repoProjectCache) return _repoProjectCache;
  try {
    const r = await fetch('/api/repo-project');
    const d = r.ok ? await r.json() : null;
    if (d && d.ok && d.root && d.project) _repoProjectCache = d;
  } catch (_) {}
  return _repoProjectCache;
}

async function _startFixSession(title, preview, prompt) {
  // The fix session works on THIS repo (its tests, its scan), so it is created
  // in the repo's own project, never in whatever project the browser is
  // showing.  If the browser is elsewhere, switch first so

  // the user watches the session where it actually lives.
  const repo = await _repoProject();
  let cwd = (typeof _currentProjectDir === 'function') ? _currentProjectDir() : '';
  let project = localStorage.getItem('activeProject') || '';
  if (repo) {
    // The session starts in the project's folder (that is what lists it under
    // the project).  When that folder is another copy of the repository, the
    // work still happens in the copy that ran the check.
    cwd = repo.cwd || repo.root;
    project = repo.project;
    if (cwd !== repo.root) {
      prompt = 'The copy of this repository that ran this check is ' + repo.root +
        '. Run every command and make every edit there, not in the folder this session started in.\n\n' + prompt;
    }
    if (localStorage.getItem('activeProject') !== repo.project) {
      const known = (typeof _allProjects !== 'undefined') && _allProjects.some(p => p.encoded === repo.project);
      if (known && typeof setProject === 'function') {
        await setProject(repo.project, true);
      } else if (typeof showToast === 'function') {
        showToast('Fix session created in the DevelopNode project');
      }
    }
  }

  // Switch to sessions view and create a new session
  if (typeof setViewMode === 'function' && typeof viewMode !== 'undefined' && viewMode !== 'sessions') {
    setViewMode('sessions');
  }

  // Create a new session with the remediation prompt
  const newId = crypto.randomUUID();
  const optimistic = {
    id: newId,
    display_title: title,
    custom_title: title,
    last_activity: '',
    size: '',
    message_count: 0,
    preview: preview,
  };

  if (typeof allSessions !== 'undefined') {
    allSessions.unshift(optimistic);
    if (typeof allSessionIds !== 'undefined') allSessionIds.add(optimistic.id);
  }
  if (typeof filterSessions === 'function') filterSessions();
  if (typeof guiOpenAdd === 'function') guiOpenAdd(newId);

  // Set as active session
  if (typeof activeId !== 'undefined') activeId = newId;
  liveSessionId = newId;
  localStorage.setItem('activeSessionId', newId);

  // Update URL
  if (typeof _pushChatUrl === 'function') _pushChatUrl(newId);

  // Mark as running and emit start_session
  if (typeof runningIds !== 'undefined') runningIds.add(newId);
  if (typeof sessionKinds !== 'undefined') sessionKinds[newId] = 'working';

  const startOpts = {
    session_id: newId,
    prompt: prompt,
    cwd: cwd,
    project: project,
    name: title,
  };
  if (typeof SessionModel !== 'undefined') {
    const _m = SessionModel.getDefault();
    const _t = SessionModel.getDefaultThinking();
    if (_m) startOpts.model = _m;
    if (_t) startOpts.thinking_level = _t;
  }

  socket.emit('start_session', startOpts);

  // Switch to live panel and show the session
  if (typeof startLivePanel === 'function') startLivePanel(newId, {skipLog: true});

  // Add optimistic user bubble
  if (typeof _addOptimisticBubble === 'function') {
    _liveSending = true;
    _addOptimisticBubble(newId, prompt);
    setTimeout(() => { _liveSending = false; }, 500);
  }

  // Update toolbar
  if (typeof setToolbarSession === 'function') setToolbarSession(newId, title, false, title);
  if (typeof updateLiveInputBar === 'function') updateLiveInputBar();
}

// ── Release auto-fix (src/web/release_fix.py) ──
// A failed Publish gate starts a hidden session that fixes the failures; the
// server then runs the same tests again.  This dialog follows it: "Fixing"
// while it works (Minimize keeps it as the pill), then the failed tests, what
// was changed and the passing run, with Release.  The job lives on the
// server, so a closed dialog or a reloaded tab picks it up again
// (_rfResume) and the result is shown once it is ready.
let _rfJob = null;        // the last status the server gave
let _rfTimer = null;
let _rfShownStage = '';   // the stage the dialog last drew
const _RF_POLL_MS = 3000;

function _rfShortTest(line) {
  const s = String(line || '').replace(/^(FAILED|ERROR)\s+/, '').split(' - ')[0];
  const m = s.match(/^(?:.*\/)?([^/:]+?)(?:\.py)?::(.+)$/);
  return m ? m[2].replace(/_/g, ' ') + '  (' + m[1] + ')' : s;
}

function _rfStart(report, d, ctx, fallback) {
  ctx.mode = d.mode || ctx.mode;
  fetch('/api/release-fix/start', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({prompt: report.prompt, mode: ctx.mode, failed: report.failLines, context: ctx}),
  }).then(r => r.json().then(j => ({r, j}))).then(({r, j}) => {
    if (!r.ok || !j || !j.ok || !j.job) throw new Error((j && j.error) || 'start failed');
    // The fix is the run now: the tests' own resume record would reattach to
    // the checking run on a reload.
    if (typeof _gsJobClear === 'function') _gsJobClear();
    _rfJob = j.job;
    _rfShownStage = '';
    _rfTimeline(ctx);
    _rfDraw();
    _rfPoll();
  }).catch(e => {
    console.warn('[release-fix] could not start; showing the manual screen:', e);
    fallback();
  });
}

/** The side panel's stages: the failed run, the fix, the tests again, then the upload. */
function _rfTimeline(ctx) {
  const W = _gsWords(ctx.actionLabel || 'Publish');
  if (!_gsTl) _gsTlBegin(true, true, W.ing);
  const at = _gsTl.rows.findIndex(r => r.key === 'tests');
  if (at >= 0 && !_gsTl.rows.some(r => r.key === 'fix')) {
    const n = (_rfJob && _rfJob.failed || []).length;
    _gsTl.rows[at].name = 'Tests: ' + n + ' failed';
    _gsTl.rows.splice(at + 1, 0, {key: 'fix', name: 'AI fix'}, {key: 'retest', name: 'Tests again'});
  }
  _gsKind = _gsKindOf(ctx.actionLabel || 'Publish');
}

function _rfPoll() {
  clearTimeout(_rfTimer);
  _rfTimer = setTimeout(() => {
    fetch('/api/release-fix').then(r => r.json()).then(j => {
      const job = j && j.job;
      if (!job || (_rfJob && job.id !== _rfJob.id)) {
        // The fix this tab follows is gone (replaced, or the server forgot it).
        if (_rfJob) _rfDraw(Object.assign({}, _rfJob, {stage: 'cancelled'}));
        return;
      }
      _rfJob = job;
      _rfDraw();
      if (job.stage === 'fixing' || job.stage === 'testing') _rfPoll();
    }).catch(() => _rfPoll());
  }, _RF_POLL_MS);
}

function _rfAgo(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  return s < 60 ? s + 's' : Math.floor(s / 60) + ' min';
}

function _rfFixesHtml(job) {
  const esc = s => escHtml(String(s == null ? '' : s));
  let h = '';
  (job.fixes || []).forEach(f => {
    if (f.summary) h += '<div class="rf-sum">' + esc(f.summary).replace(/\n/g, '<br>') + '</div>';
    if (f.files && f.files.length) {
      h += '<ul class="rf-files">' + f.files.map(x => '<li><span>' + esc(x.file) + '</span>'
        + (x.added !== '' ? ' <i class="rf-add">+' + esc(x.added) + '</i> <i class="rf-rem">−' + esc(x.removed) + '</i>' : '')
        + '</li>').join('') + '</ul>';
    }
  });
  return h;
}

function _rfFailedHtml(job) {
  const list = job.failed || [];
  if (!list.length) return '';
  return '<div class="rf-h">What failed</div><ul class="rf-fail">'
    + list.slice(0, 8).map(l => '<li>' + escHtml(_rfShortTest(l)) + '</li>').join('')
    + (list.length > 8 ? '<li>and ' + (list.length - 8) + ' more</li>' : '') + '</ul>';
}

function _rfDraw(given) {
  const job = given || _rfJob;
  if (!job) return;
  const ctx = job.context || {};
  const verb = (ctx.actionType === 'sync') ? 'sync' : 'publish';
  const Verb = verb === 'sync' ? 'Sync' : 'Release';
  const running = job.stage === 'fixing' || job.stage === 'testing';
  if (running) {
    if (_gsTl) _gsTlEnter(job.stage === 'fixing' ? 'fix' : 'retest');
    const nf = (job.failed || []).length;
    const live = (job.stage === 'fixing'
      ? 'An AI is fixing ' + nf + ' failed test' + (nf === 1 ? '' : 's') + (job.attempt > 1 ? ' (second try)' : '')
      : 'Running the tests again on the fix') + ' · ' + _rfAgo(job.stage === 'testing' ? job.updated_at : job.started_at);
    if (_rfShownStage === job.stage) {
      const el = document.getElementById('rf-live');
      if (el) { el.textContent = live; return; }
      if (_gitSyncMinimized) {
        const lab = document.getElementById('git-sync-mini-label');
        if (lab) lab.textContent = job.stage === 'fixing' ? 'AI fixing tests' : 'Testing the fix';
        return;
      }
    }
    _rfShownStage = job.stage;
    const body = _gsRing({pct: job.stage === 'fixing' ? 35 : 75, big: job.stage === 'fixing' ? 'Fixing' : 'Testing',
      desc: 'Nothing was ' + (verb === 'sync' ? 'synced' : 'released') + ' yet.', counts: ''})
      + '<div class="gs-note rf-live" id="rf-live">' + escHtml(live) + '</div>'
      + _rfFailedHtml(job) + (job.fixes && job.fixes.length ? '<div class="rf-h">Changed so far</div>' + _rfFixesHtml(job) : '');
    showGitSyncModal(job.stage === 'fixing' ? 'AI fixing tests' : 'Testing the fix', body, [], {
      center: true,
      runBtns: [
        {label: 'Stop the fix', title: 'Stop the AI. Nothing is released; what it already changed stays.',
         onclick: () => { fetch('/api/release-fix/stop', {method: 'POST'}).finally(() => { clearTimeout(_rfTimer); _rfJob = null; closeGitSyncModal(); }); }},
      ]});
    return;
  }
  if (job.stage === 'cancelled' || job.dismissed) {
    // Stopped or answered in another tab: drop the fix screen this tab still shows.
    clearTimeout(_rfTimer);
    _rfJob = null;
    if (_rfShownStage === 'fixing' || _rfShownStage === 'testing') {
      _rfShownStage = '';
      if (_gitSyncMinimized) _dismissMiniIndicator();
      closeGitSyncModal();
    }
    return;
  }
  if (_rfShownStage === job.stage) return;
  _rfShownStage = job.stage;
  clearTimeout(_rfTimer);
  const dismiss = () => { fetch('/api/release-fix/dismiss', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({id: job.id})}).catch(() => {}); };
  const btnOk = ctx.btnId && document.getElementById(ctx.btnId);
  const release = () => {
    dismiss();
    _publishSummary = ctx.summary || '';
    if (!btnOk) { closeGitSyncModal(); return; }
    if (!job.fresh) {   // files changed after the checking run: the gate runs again
      _testThenAction(ctx.mode || job.mode, ctx.actionType || 'publish', ctx.actionLabel, ctx.btnId);
      return;
    }
    const v = job.verify || {};
    _publishGate = {mode: v.mode || job.mode, passed: v.passed || 0, skipped: v.skipped || 0, failed: 0,
      seconds: v.seconds || 0, anyway: false, autofixed: true};
    if (v.reused_from) _publishGate.reused_from = v.reused_from;
    if (v.rerun_passed) _publishGate.rerun_passed = v.rerun_passed;
    if (_gsTl) { _gsTl.wait = false; _gsTl.cur = -1; _gsTlEnter('scan'); }
    executeGitAction('both', ctx.btnId, ctx.actionLabel, false, {continued: true});
  };
  if (typeof VNNotify !== 'undefined' && VNNotify.notice) {
    try { VNNotify.notice(job.stage === 'ready' ? 'Tests fixed: ready to release' : 'The automatic test fix needs you'); } catch (_) {}
  }
  if (_gitSyncMinimized) {   // the result opens the dialog, not only the pill
    _gitSyncMinimized = false;
    _dismissMiniIndicator();
  }
  if (job.stage === 'ready') {
    if (_gsTl) { _gsTlEnter('scan'); _gsTl.wait = true; }
    const v = job.verify || {};
    const body = _gsRing({pct: 100, tone: 'ok', mark: _GS_ICON.check, big: 'Passing now',
        desc: (v.passed || 0).toLocaleString() + ' tests pass after the fix.',
        counts: job.fresh ? null : 'Files changed since that run, so the tests run once more before releasing.'})
      + _rfFailedHtml(job) + '<div class="rf-h">What the AI changed</div>' + _rfFixesHtml(job);
    showGitSyncModal('Fixed: OK to ' + (verb === 'sync' ? 'sync' : 'release') + '?', body, [
      {label: 'Not now', onclick: () => { dismiss(); closeGitSyncModal(); }},
      {label: job.fresh ? Verb : 'Test again and ' + verb, primary: true, onclick: release},
    ], {sticky: true, center: true, tone: 'ok', onClose: dismiss, side: _gsTl ? {mark: 'ok', timeline: true} : undefined});
    return;
  }
  if (_gsTl) { _gsTlEnter(job.verify ? 'retest' : 'fix'); _gsTl.bad = true; }
  // still_failing, failed, interrupted: say so, keep what was changed, offer the ways on.
  const v = job.verify || {};
  const left = (v.fail_lines || []).length;
  const why = job.stage === 'still_failing'
    ? left + (left === 1 ? ' test still fails' : ' tests still fail') + ' after ' + (job.attempt || 2) + ' tries.'
    : (job.error || 'The automatic fix stopped.');
  let body = _gsRing({pct: 100, tone: 'bad', mark: _GS_ICON.x, big: 'Not fixed', desc: escHtml(why),
    counts: 'Nothing was ' + (verb === 'sync' ? 'synced' : 'released') + '.'});
  if (left) body += '<div class="rf-h">Still failing</div><ul class="rf-fail">'
    + v.fail_lines.slice(0, 8).map(l => '<li>' + escHtml(_rfShortTest(l)) + '</li>').join('') + '</ul>';
  else body += _rfFailedHtml(job);
  if ((job.fixes || []).length) body += '<div class="rf-h">What the AI changed</div>' + _rfFixesHtml(job);
  const failText = (left ? v.fail_lines : job.failed || []).join('\n');
  const logPath = v.log_path || 'logs/last_test_run.log';
  showGitSyncModal('Tests still failing', body, [
    {label: Verb + ' anyway', onclick: () => {
      dismiss();
      _publishGate = {mode: v.mode || job.mode, passed: v.passed || 0, skipped: v.skipped || 0,
        failed: (v.failed || 0) + (v.errors || 0), seconds: v.seconds || 0, anyway: true, autofixed: true};
      if (btnOk) executeGitAction('both', ctx.btnId, ctx.actionLabel); else closeGitSyncModal();
    }},
    {label: 'Fix it in a session', primary: true, onclick: () => {
      dismiss();
      closeGitSyncModal();
      _startFixSession('Fix Test Failures', 'Fixing failing tests...',
        'TEST FAILURES ARE BLOCKING PUBLISH\n\nAn automatic fix already ran and these DevelopNode Publish tests still fail:\n'
        + failText + '\n\nFull output: `' + logPath + '`\n\nReproduce each failure, fix the root cause (never skip or weaken a test), '
        + 'and re-run until 0 fail. Leave committing and publishing to the Publish button.\n'
        + '\nFollow CLAUDE.md. This is a public repository, and never restart the Session Engine (the daemon).\n');
    }},
  ], {sticky: true, center: true, tone: 'bad', onClose: dismiss, side: _gsTl ? {mark: 'bad', timeline: true} : undefined});
}

/** On page load: a fix still running comes back as the pill, and a finished
 *  one nobody has answered opens the dialog. */
function _rfResume() {
  fetch('/api/release-fix').then(r => r.ok ? r.json() : null).then(j => {
    const job = j && j.job;
    if (!job || job.dismissed) return;
    if (job.started_at && Date.now() / 1000 - job.started_at > 24 * 3600) return;
    _rfJob = job;
    _rfShownStage = '';
    _rfTimeline(job.context || {});
    const running = job.stage === 'fixing' || job.stage === 'testing';
    _rfDraw();
    if (running) { minimizeGitSyncModal(); _rfPoll(); }
  }).catch(() => {});
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => setTimeout(_rfResume, 0));
else setTimeout(_rfResume, 0);

// Pick up a run that was going when the page went away.
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => setTimeout(_gsResume, 0));
else setTimeout(_gsResume, 0);
