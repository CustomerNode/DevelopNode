/**
 * Unit tests for src/web/static/js/thread-scroll.js — the session-thread scroll +
 * collapse state machine.
 *
 * Run:  node tests/test_thread_scroll.js
 *
 * There is no browser here, so this stubs the four DOM facilities the module
 * depends on (Element, IntersectionObserver, MutationObserver, rAF) with
 * *manually pumped* versions. That is deliberate: it makes observer delivery
 * explicit and deterministic instead of racing real async callbacks, which is
 * exactly what you want when the thing under test is a state machine.
 *
 * The behaviours pinned here are the ones the old boolean got wrong:
 *   - a PROGRAMMATIC scroll off the bottom must not look like user intent
 *   - content the user can see must never be collapsed, in any state
 *   - returning to the bottom restores scrolling but NOT collapsing
 */
'use strict';

const fs = require('fs');
const path = require('path');
const assert = require('assert');

// ── Minimal DOM stubs ─────────────────────────────────────────────────────

let _pendingRecords = [];
let _moCallback = null;
let _ioCallback = null;
let _rafQueue = [];

class FakeClassList {
  constructor() { this._s = new Set(); }
  add(...c) { c.forEach((x) => this._s.add(x)); }
  remove(...c) { c.forEach((x) => this._s.delete(x)); }
  contains(c) { return this._s.has(c); }
  toggle(c, force) {
    const on = force === undefined ? !this._s.has(c) : !!force;
    if (on) this._s.add(c); else this._s.delete(c);
    return on;
  }
}

class FakeEl {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.nodeType = 1;   // ELEMENT_NODE: the module skips anything else
    this.classList = new FakeClassList();
    this.children = [];
    this.parentNode = null;
    this.isConnected = true;
    this.rect = { top: 0, bottom: 0, left: 0, right: 0 };
    this.scrollTop = 0;
    this.scrollHeight = 1000;
    this.clientHeight = 500;
    this.style = {};
    this._attrs = {};
    this._listeners = {};
    this._html = '';
  }
  set className(v) {
    this.classList = new FakeClassList();
    String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
  }
  get className() { return Array.from(this.classList._s).join(' '); }
  get lastElementChild() {
    return this.children.length ? this.children[this.children.length - 1] : null;
  }
  appendChild(c) {
    if (c.parentNode) c.parentNode.removeChild(c);
    this.children.push(c);
    c.parentNode = this;
    _pendingRecords.push({ addedNodes: [c] });
    return c;
  }
  removeChild(c) {
    const i = this.children.indexOf(c);
    if (i >= 0) this.children.splice(i, 1);
    c.parentNode = null;
    return c;
  }
  setAttribute(k, v) { this._attrs[k] = v; }
  getAttribute(k) { return this._attrs[k]; }
  getBoundingClientRect() { return this.rect; }
  // Enough for '.msg': direct children carrying the class.
  querySelectorAll(sel) {
    const cls = sel.replace(/^\./, '');
    return this.children.filter((c) => c.classList.contains(cls));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(t, f) { (this._listeners[t] = this._listeners[t] || []).push(f); }
  removeEventListener(t, f) {
    const a = this._listeners[t];
    if (!a) return;
    const i = a.indexOf(f);
    if (i >= 0) a.splice(i, 1);
  }
  dispatch(t, ev) { (this._listeners[t] || []).slice().forEach((f) => f(ev || {})); }
  set innerHTML(v) { this.children.forEach((c) => { c.parentNode = null; }); this.children = []; this._html = v; }
  get innerHTML() { return this._html; }
}

/** Deliver queued mutation records the way a real MutationObserver batches. */
function flushMutations(maxRounds = 6) {
  let rounds = 0;
  while (_pendingRecords.length && rounds++ < maxRounds) {
    const batch = _pendingRecords;
    _pendingRecords = [];
    if (_moCallback) _moCallback(batch);
  }
  assert.ok(rounds < maxRounds, 'mutation handling did not converge (tail re-pin loop?)');
  _pendingRecords = [];
}

function fireIO(isIntersecting) {
  if (_ioCallback) _ioCallback([{ isIntersecting: !!isIntersecting }]);
}

function flushRaf() {
  const q = _rafQueue;
  _rafQueue = [];
  q.forEach((f) => f());
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ── Install globals, then load the module under test ─────────────────────

global.window = global;
global.document = { createElement: (t) => new FakeEl(t) };
global.matchMedia = () => ({ matches: false });
global.window.matchMedia = global.matchMedia;
global.IntersectionObserver = class {
  constructor(cb) { _ioCallback = cb; }
  observe() {} unobserve() {} disconnect() { _ioCallback = null; }
};
global.MutationObserver = class {
  constructor(cb) { _moCallback = cb; }
  observe() {} disconnect() { _moCallback = null; }
};
global.requestAnimationFrame = (f) => { _rafQueue.push(f); return _rafQueue.length; };
global.cancelAnimationFrame = () => {};
// live-panel.js normally declares this; thread-scroll.js owns its value.
global.liveAutoScroll = true;
const _ls = { liveScroll: 'off' };   // most cases pin Auto off; the default itself is tested below
global.localStorage = { getItem: (k) => (k in _ls ? _ls[k] : null), setItem: (k, v) => { _ls[k] = String(v); }, removeItem: (k) => { delete _ls[k]; } };
const _ss = {};
global.sessionStorage = { getItem: (k) => (k in _ss ? _ss[k] : null), setItem: (k, v) => { _ss[k] = String(v); }, removeItem: (k) => { delete _ss[k]; } };

const SRC = path.join(__dirname, '..', 'src', 'web', 'static', 'js', 'thread-scroll.js');
// eslint-disable-next-line no-eval
(0, eval)(fs.readFileSync(SRC, 'utf8'));
const TS = global.window.ThreadScroll;
assert.ok(TS, 'ThreadScroll did not install on window');

// ── Harness ───────────────────────────────────────────────────────────────

let log;
function setup() {
  _pendingRecords = [];
  _rafQueue = [];
  log = new FakeEl('div');
  log.rect = { top: 0, bottom: 500, left: 0, right: 800 };
  log.scrollTop = 0;
  log.scrollHeight = 1000;
  log.clientHeight = 500;
  TS.attach(log, 'sess-1');
  flushMutations();
  fireIO(true);            // start caught up
  return log;
}

/** A real upward scroll by the reader: input event, then the view moves up. */
function scrollUp(kind) {
  log.scrollTop = 400;
  log.dispatch('scroll', {});            // where the view was
  log.dispatch(kind || 'wheel', {});     // the reader is driving
  log.scrollTop = 100;
  log.dispatch('scroll', {});            // ...and it moved UP
  fireIO(false);
}

function msg(topPx, bottomPx) {
  const el = new FakeEl('div');
  el.className = 'msg assistant';
  el.rect = { top: topPx, bottom: bottomPx, left: 0, right: 760 };
  log.appendChild(el);
  flushMutations();
  return el;
}

// ThreadScroll is a singleton bound to one log at a time, so tests MUST run
// sequentially — an async test that yields would otherwise have its state
// stomped by the next test's setup().
const cases = [];
function test(name, fn) { cases.push([name, fn]); }

// ── Tests ─────────────────────────────────────────────────────────────────

test('starts in LIVE with auto-scroll enabled', () => {
  setup();
  assert.strictEqual(TS.state(), 'LIVE');
  assert.strictEqual(TS.mayAutoScroll(), true);
  assert.strictEqual(TS.mayAutoCollapse(), true);
  assert.strictEqual(global.liveAutoScroll, true);
});

test('PROGRAMMATIC scroll off the bottom does NOT drop out of LIVE', () => {
  // This is the defect the old 150ms `_autoScrollTopAlignTs` blind spot
  // existed to paper over: a top-align moved the view off the bottom and the
  // position-based listener read it as a manual scroll-up.
  setup();
  fireIO(false);                       // sentinel left the viewport, no input event
  assert.strictEqual(TS.state(), 'LIVE', 'programmatic scroll must not imply intent');
  assert.strictEqual(global.liveAutoScroll, true);
});

test('a user scroll UP drops to READING and disables auto-scroll', () => {
  setup();
  log.dispatch('wheel', {});           // an input event alone is not a pause
  fireIO(false);
  assert.strictEqual(TS.state(), 'LIVE', 'no movement up, no pause');
  scrollUp();                          // the view actually moved up under the reader
  assert.strictEqual(TS.state(), 'READING');
  assert.strictEqual(TS.mayAutoScroll(), false);
  assert.strictEqual(global.liveAutoScroll, false, 'legacy global must mirror READING');
});

test('touchmove counts as driving (mobile path)', () => {
  setup();
  scrollUp('touchmove');
  assert.strictEqual(TS.state(), 'READING');
});

test('typing in the composer is not a scroll intent', () => {
  setup();
  log.dispatch('keydown', { key: 'a', target: { tagName: 'TEXTAREA' } });
  fireIO(false);
  assert.strictEqual(TS.state(), 'LIVE');
});

test('expanding a message drops to READING', () => {
  setup();
  TS.noteUserExpand();
  assert.strictEqual(TS.state(), 'READING');
});

test('returning to the bottom restores FOLLOW, not LIVE (after settle)', async () => {
  setup();
  scrollUp();
  assert.strictEqual(TS.state(), 'READING');

  fireIO(true);                        // back at the bottom
  assert.strictEqual(TS.state(), 'READING', 'must not promote before settling');
  await sleep(450);                    // > DRIVE_DECAY_MS + SETTLE_MS
  assert.strictEqual(TS.state(), 'FOLLOW', 'weak signal restores scrolling only');
  assert.strictEqual(TS.mayAutoScroll(), true);
  assert.strictEqual(TS.mayAutoCollapse(), false, 'collapse needs a STRONG signal');
});

test('a flick that overshoots the bottom does not promote mid-flick', async () => {
  setup();
  scrollUp();
  fireIO(true);                        // momentum carries through the bottom
  await sleep(60);
  log.dispatch('touchmove', {});       // still moving
  fireIO(false);
  await sleep(450);
  assert.strictEqual(TS.state(), 'READING');
});

test('send restores full LIVE from READING and jumps to bottom', () => {
  setup();
  scrollUp();
  assert.strictEqual(TS.state(), 'READING');
  log.scrollTop = 0;
  log.scrollHeight = 4000;
  TS.onSend();
  assert.strictEqual(TS.state(), 'LIVE');
  assert.strictEqual(log.scrollTop, 4000, 'send must jump to the newest content');
});

test('catchUp (jump pill) restores full LIVE', () => {
  setup();
  scrollUp();
  TS.catchUp();
  assert.strictEqual(TS.state(), 'LIVE');
  assert.strictEqual(TS.mayAutoCollapse(), true);
});

test('collapse is DEFERRED while the element is on screen (even in LIVE)', () => {
  setup();
  const el = msg(100, 400);            // squarely inside the 0..500 viewport
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; });
  assert.strictEqual(ran, false, 'must never collapse what the user can see');
  assert.strictEqual(TS.state(), 'LIVE');
});

test('deferred collapse fires once the element clears the keep-alive zone', () => {
  setup();
  const el = msg(100, 400);
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; });
  assert.strictEqual(ran, false);

  el.rect = { top: -900, bottom: -600, left: 0, right: 760 };   // > 1 viewport up
  log.dispatch('scroll', {});
  flushRaf();
  assert.strictEqual(ran, true);
});

test('collapse runs immediately when a full viewport clear, in LIVE', () => {
  setup();                             // viewport is 0..500, clientHeight 500
  const el = msg(-900, -600);          // > 500px above the top edge
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; });
  assert.strictEqual(ran, true);
});

test('a message JUST off screen is kept alive (scroll-back-up is lossless)', () => {
  // The deciding case for the keep-alive zone: read a message, scroll down to
  // the newer one, then scroll back up a little to re-check something. With a
  // tight margin this message would already be a truncated stub.
  setup();
  const el = msg(-200, -50);           // off screen, but < 1 viewport clear
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; });
  assert.strictEqual(ran, false, 'one viewport of hysteresis must protect it');

  el.rect = { top: -1400, bottom: -1250, left: 0, right: 760 };   // now well clear
  log.dispatch('scroll', {});
  flushRaf();
  assert.strictEqual(ran, true, 'and collapse once genuinely far away');
});

test('FOLLOW never collapses, even off screen', async () => {
  setup();
  scrollUp();
  fireIO(true);
  await sleep(450);
  assert.strictEqual(TS.state(), 'FOLLOW');

  const el = msg(-900, -600);
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; });
  assert.strictEqual(ran, false, 'FOLLOW must preserve expanded content');
});

test('queued collapses flush on re-entering LIVE', async () => {
  setup();
  scrollUp();
  const a = msg(-2000, -1700);
  const b = msg(-1600, -1300);
  let n = 0;
  TS.requestCollapse(a, () => { n++; });
  TS.requestCollapse(b, () => { n++; });
  assert.strictEqual(n, 0);
  TS.catchUp();
  assert.strictEqual(n, 2, 'both backlogged collapses should run');
});

test('the same element is never queued twice', () => {
  setup();
  const el = msg(100, 400);
  let n = 0;
  TS.requestCollapse(el, () => { n++; });
  TS.requestCollapse(el, () => { n++; });
  el.rect = { top: -900, bottom: -600, left: 0, right: 760 };
  log.dispatch('scroll', {});
  flushRaf();
  assert.strictEqual(n, 1);
});

test('collapsing ABOVE the viewport anchors scrollTop against the height delta', () => {
  setup();
  const el = msg(-900, -600);
  log.scrollTop = 400;
  log.scrollHeight = 1000;
  TS.requestCollapse(el, () => { log.scrollHeight = 700; });   // shrank by 300
  assert.strictEqual(log.scrollTop, 100, 'reader position must hold: 400 - 300');
});

test('collapsing BELOW the viewport does not move the reader', () => {
  setup();
  const el = msg(1200, 1500);          // a full viewport below the 0..500 box
  log.scrollTop = 400;
  log.scrollHeight = 1000;
  let ran = false;
  TS.requestCollapse(el, () => { ran = true; log.scrollHeight = 700; });
  assert.strictEqual(ran, true, 'guard the test itself: the collapse must run');
  assert.strictEqual(log.scrollTop, 400, 'shrinking below the fold moves nothing');
});

test('detach tears down observers and listeners', () => {
  setup();
  TS.detach();
  assert.strictEqual(_ioCallback, null);
  assert.strictEqual(_moCallback, null);
  assert.strictEqual((log._listeners.wheel || []).length, 0);
});

test('attach resets state — READING must not leak across sessions', () => {
  setup();
  scrollUp();
  assert.strictEqual(TS.state(), 'READING');
  setup();                             // simulate switching sessions
  assert.strictEqual(TS.state(), 'LIVE');
  assert.strictEqual(global.liveAutoScroll, true);
});

test('sentinel stays pinned as the last child after appends', () => {
  setup();
  msg(100, 400);
  msg(410, 480);
  const last = log.lastElementChild;
  assert.ok(last.classList.contains('vn-thread-sentinel'),
    'sentinel must remain last or "caught up" detection breaks');
});

// ── New content never moves the view; the jump button announces it ───────
// (thread-scroll.js)

function tail() { return log.children.find((c) => c.classList.contains('vn-thread-sentinel')); }
function pillWrap() { return log.children.find((c) => c.classList.contains('vn-jump-wrap')); }
function pill() { return pillWrap().children[0]; }
function tailBelowFold() { tail().rect = { top: 900, bottom: 901, left: 0, right: 800 }; }
function tailInView() { tail().rect = { top: 499, bottom: 500, left: 0, right: 800 }; }

test('a new message below the fold lights the button and does NOT scroll', () => {
  setup();
  log.scrollTop = 123;
  tailBelowFold();
  msg(600, 900);
  assert.strictEqual(log.scrollTop, 123, 'new content must never move the view');
  assert.ok(pillWrap().classList.contains('visible'));
  assert.ok(pill().classList.contains('is-done'), 'idle + unseen output reads "Done"');
  assert.ok(/Done/.test(pill().innerHTML));
  assert.strictEqual(TS.hasNew(), true);
  assert.strictEqual(TS.atBottom(), false, 'unseen content means not caught up');
});

test('a new message the reader can already see is not "new"', () => {
  setup();
  tailInView();
  msg(300, 450);
  assert.strictEqual(TS.hasNew(), false);
  assert.ok(!pillWrap().classList.contains('visible'));
});

test('"Load older" prepends are never counted as new', () => {
  setup();
  tailInView();
  msg(100, 200);                     // an existing message to prepend before
  tailBelowFold();
  const older = new FakeEl('div');
  older.className = 'msg user';
  _pendingRecords.push({ addedNodes: [older], nextSibling: log.children[0] });
  flushMutations();
  assert.strictEqual(TS.hasNew(), false);
});

test('a fresh render (positioned) is not news', async () => {
  setup();
  tailBelowFold();
  msg(0, 100);                       // queued render batch...
  // ...but in the browser the MO callback runs after positioned(); emulate that.
  TS.positioned();
  const el = new FakeEl('div'); el.className = 'msg assistant';
  log.appendChild(el);
  flushMutations();
  // first batch after positioned() is skipped
  assert.strictEqual(TS.hasNew(), false);
});

test('streaming growth below the fold lights the button; scrolling to it clears', () => {
  setup();
  tailBelowFold();
  TS.noteNewContent();
  assert.ok(pill().classList.contains('is-done'));
  tailInView();
  log.dispatch('scroll', {});
  flushRaf();
  assert.strictEqual(TS.hasNew(), false, 'reaching the new content means it was seen');
  assert.ok(!pillWrap().classList.contains('visible'), 'caught up: nothing to jump to');
});

test('quiet arrow shows when scrolled up with nothing new', () => {
  setup();
  scrollUp();
  assert.ok(pillWrap().classList.contains('visible'));
  assert.ok(!pill().classList.contains('is-done'));
});

// The selector the bubble opens: third child of the wrap.
const NOEV = { preventDefault() {}, stopPropagation() {} };
function menu() { return pillWrap().children[2]; }
function choose(act) {
  menu().dispatch('click', Object.assign({ target: { closest: () => ({ getAttribute: () => act }) } }, NOEV));
}

test('clicking the button jumps to the final message and clears "new"', () => {
  setup();
  tailBelowFold();
  msg(600, 900);
  log.scrollHeight = 3000;
  const before = log.scrollTop;
  pill().dispatch('click', NOEV);
  assert.ok(menu().classList.contains('open'), 'tapping the bubble opens the selector');
  assert.strictEqual(log.scrollTop, before, 'the tap itself does not scroll');
  choose('jump');
  assert.ok(!menu().classList.contains('open'), 'choosing closes it');
  assert.strictEqual(log.scrollTop, 592, 'top of the final message, minus the 8px pad');
  assert.strictEqual(TS.hasNew(), false);
  assert.strictEqual(TS.state(), 'LIVE');
});

test('the button lands on the TOP of the final message; a second tap goes to the bottom', () => {
  setup();
  log.scrollTop = 0; log.scrollHeight = 3000; log.clientHeight = 500;
  msg(100, 400);
  msg(1200, 2900);                    // final message: top 1200px down the log
  scrollUp();
  log.scrollTop = 0;                  // the fake does not reflow: measure from the top
  TS.catchUp();
  assert.strictEqual(log.scrollTop, 1192, 'top of final box (minus 8px pad), not the bottom');
  assert.strictEqual(TS.hasNew(), false);
  // the fake does not reflow, so shift the rect to match the new scrollTop
  log.children.filter((c) => c.classList.contains('msg')).pop().rect =
    { top: 8, bottom: 1708, left: 0, right: 760 };
  TS.catchUp();
  assert.strictEqual(log.scrollTop, 3000, 'second tap: all the way down');
});

test('a short final message clamps to the bottom', () => {
  setup();
  log.scrollTop = 0; log.scrollHeight = 1000; log.clientHeight = 500;
  msg(900, 960);                      // top would need 892, max is 500
  scrollUp();
  TS.catchUp();
  assert.strictEqual(log.scrollTop, 500);
});

test('holdBottom pins a caught-up reader but never reveals new content', () => {
  setup();
  log.scrollTop = 500; log.scrollHeight = 1200;
  TS.holdBottom();
  assert.strictEqual(log.scrollTop, 1200, 'layout correction for a caught-up reader');

  log.scrollTop = 500; log.scrollHeight = 1600;
  tailBelowFold();
  msg(600, 900);
  TS.holdBottom();
  assert.strictEqual(log.scrollTop, 500, 'must not scroll to unseen content');
});

test('while the session works the button says "Working", even with nothing new', () => {
  setup();
  global.liveSessionId = 'sess-1';
  global.sessionKinds = { 'sess-1': 'working' };
  try {
    scrollUp();
    assert.ok(pill().classList.contains('is-working'));
    assert.ok(/Working/.test(pill().innerHTML));
    // the turn finishes with output the reader has not seen -> "Done"
    tailBelowFold();
    msg(600, 900);
    global.sessionKinds['sess-1'] = 'idle';
    TS.refresh();
    assert.ok(pill().classList.contains('is-done'));
    // a question below the fold -> "Needs you"
    global.sessionKinds['sess-1'] = 'question';
    TS.refresh();
    assert.ok(pill().classList.contains('is-waiting'));
    assert.ok(/Needs you/.test(pill().innerHTML));
  } finally {
    delete global.liveSessionId;
    delete global.sessionKinds;
  }
});

test('a session waiting on its own work says "Working", never a green "Done"', () => {
  setup();
  global.liveSessionId = 'sess-1';
  global.sessionKinds = { 'sess-1': 'idle' };   // the turn ended...
  let drawn = 'waiting';                        // ...but its summary says it is still working
  global.SessionVerb = { display: () => drawn };
  try {
    scrollUp();
    tailBelowFold();
    msg(600, 900);
    TS.refresh();
    assert.ok(pill().classList.contains('is-working'), 'waiting on background work reads "Working"');
    assert.ok(!pill().classList.contains('is-done'));
    // once it is really finished, unseen output reads "Done" again
    drawn = 'review';
    TS.refresh();
    assert.ok(pill().classList.contains('is-done'));
  } finally {
    delete global.liveSessionId;
    delete global.sessionKinds;
    delete global.SessionVerb;
  }
});

// ── Live scroll preference ───────────────────────────────

test('with the default set off, live scroll is off (static)', () => {
  setup();
  assert.strictEqual(TS.isLiveScroll(), false);
});

test('live scroll ON follows new content', () => {
  setup();
  TS.setLiveScroll(true);
  log.scrollTop = 0; log.scrollHeight = 2000;
  tailBelowFold();
  msg(600, 900);
  assert.strictEqual(log.scrollTop, 2000, 'live mode follows the new entry');
  assert.strictEqual(TS.hasNew(), false, 'followed content is not announced');
  TS.setLiveScroll(false);
});

test('the DEFAULT (Preferences) persists per device and every session starts with it', () => {
  setup();
  TS.setDefaultLiveScroll(true);
  try {
    assert.strictEqual(global.localStorage.getItem('liveScroll'), 'on');
    assert.strictEqual(TS.isLiveScroll(), true, 'applies to the session on screen');
    TS.attach(log, 'sess-other');
    assert.strictEqual(TS.isLiveScroll(), true, 'a new session starts with the default');
  } finally { TS.setDefaultLiveScroll(false); }
  assert.strictEqual(global.localStorage.getItem('liveScroll'), 'off', 'off is stored, never inferred');
});

test('the pill switch changes ONLY the session on screen, never the default', () => {
  setup();                                 // sess-1, default off
  TS.setLiveScroll(true);
  assert.strictEqual(TS.getDefaultLiveScroll(), false, 'default untouched');
  assert.strictEqual(global.localStorage.getItem('liveScroll'), 'off');
  TS.attach(log, 'sess-2');
  assert.strictEqual(TS.isLiveScroll(), false, 'another session keeps the default');
  TS.attach(log, 'sess-1');
  assert.strictEqual(TS.isLiveScroll(), true, 'coming back keeps the choice made for this session');
  TS.setLiveScroll(false);                 // back to the default: override dropped
  assert.strictEqual(global.localStorage.getItem('liveScrollSessions'), '{}');
});

test('changing the default clears per-session choices', () => {
  setup();
  TS.setLiveScroll(true);                  // sess-1 override: on
  TS.setDefaultLiveScroll(false);          // user says default off
  TS.attach(log, 'sess-1');
  assert.strictEqual(TS.isLiveScroll(), false, '"default off" means off everywhere');
});

test('live scroll still never moves a reader who scrolled away', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    scrollUp();
    assert.strictEqual(TS.state(), 'READING');
    log.scrollTop = 123; log.scrollHeight = 2000;
    tailBelowFold();
    msg(600, 900);
    assert.strictEqual(log.scrollTop, 123, 'scrolling up pauses live scroll');
    assert.ok(pill().classList.contains('is-done'), 'and the button announces it');
  } finally { TS.setLiveScroll(false); }
});

test('live scroll uses the live panel follow rule when it is loaded', () => {
  setup();
  let called = 0;
  global._autoScrollLiveLog = (el) => { called++; el.scrollTop = 777; };
  TS.setLiveScroll(true);
  try {
    called = 0;
    log.scrollTop = 0;
    tailBelowFold();
    TS.noteNewContent();               // a streamed chunk
    assert.strictEqual(called, 1);
    assert.strictEqual(log.scrollTop, 777);
  } finally { TS.setLiveScroll(false); delete global._autoScrollLiveLog; }
});

test('the selector Auto scroll row flips auto scroll for this session', () => {
  setup();
  scrollUp();
  const auto = pillWrap().children[1];
  assert.strictEqual(auto.style.display, 'none', 'standalone switch hidden while the bubble shows');
  log.scrollHeight = 2500;
  pill().dispatch('click', NOEV);
  choose('auto');
  try {
    assert.strictEqual(TS.isLiveScroll(), true);
    assert.ok(auto.classList.contains('on'));
    assert.strictEqual(TS.state(), 'LIVE', 'turning it on starts following now');
    assert.ok(!menu().classList.contains('open'));
    // following at the bottom of a non-working session: nothing shown; flip back via API
    TS.setLiveScroll(false);
    assert.strictEqual(TS.isLiveScroll(), false);
    assert.ok(!auto.classList.contains('on'));
  } finally { TS.setLiveScroll(false); }
});

test('tapping the bubble again closes the selector', () => {
  setup();
  scrollUp();
  pill().dispatch('click', NOEV);
  assert.ok(menu().classList.contains('open'));
  pill().dispatch('click', NOEV);
  assert.ok(!menu().classList.contains('open'));
});

test('a change made from a menu repaints the pill switch', () => {
  setup();
  scrollUp();
  const auto = pillWrap().children[1];
  TS.setLiveScroll(true);
  try { assert.strictEqual(auto.getAttribute('aria-checked'), 'true'); }
  finally { TS.setLiveScroll(false); }
  assert.strictEqual(auto.getAttribute('aria-checked'), 'false');
});

test('the Auto chip is PERSISTENT at the bottom: turning Auto off never hides it', () => {
  setup();                              // caught up, at the bottom
  global.liveSessionId = 'sess-1';
  global.sessionKinds = { 'sess-1': 'working' };
  try {
    const wrap = pillWrap(), auto = wrap.children[1];
    TS.refresh();
    assert.ok(!wrap.classList.contains('visible'), 'empty thread: nothing to show');
    tailInView();
    msg(100, 400);                      // the thread has a message now
    TS.refresh();
    assert.ok(wrap.classList.contains('visible'), 'chip shows at the bottom');
    assert.strictEqual(pill().style.display, 'none', 'nothing to jump to: bubble hidden');
    assert.strictEqual(auto.style.display, '', 'Auto chip shown instead');
    assert.ok(auto.classList.contains('solo'));
    TS.setLiveScroll(true);
    assert.ok(auto.classList.contains('on'));
    // The reported bug: turning it OFF made the chip vanish for good.
    auto.dispatch('click', NOEV);
    assert.strictEqual(TS.isLiveScroll(), false);
    assert.ok(wrap.classList.contains('visible'), 'still there after turning Auto off');
    global.sessionKinds['sess-1'] = 'idle';
    TS.refresh();
    assert.ok(wrap.classList.contains('visible'), 'still there when the session is idle');
    auto.dispatch('click', NOEV);       // and it turns back on from the same chip
    assert.strictEqual(TS.isLiveScroll(), true);
  } finally {
    TS.setLiveScroll(false);
    delete global.liveSessionId; delete global.sessionKinds;
  }
});

// ── Follow the work after a card decision ────────────────

test('followWork follows new content with Auto scroll OFF, without changing the setting', () => {
  setup();                                 // sess-1, Auto off
  scrollUp();
  assert.strictEqual(TS.state(), 'READING');
  TS.followWork();                         // the person answered a card
  assert.strictEqual(TS.state(), 'LIVE', 'a decision restores following from anywhere');
  assert.strictEqual(TS.isLiveScroll(), false, 'the Auto scroll setting is untouched');
  log.scrollTop = 0; log.scrollHeight = 2000;
  tailBelowFold();
  msg(600, 900);
  assert.strictEqual(log.scrollTop, 2000, 'the work trail is followed');
  assert.strictEqual(TS.hasNew(), false);
});

test('followWork stops at the first scroll away and does not re-arm', () => {
  setup();
  TS.followWork();
  scrollUp();
  assert.strictEqual(TS.state(), 'READING');
  log.scrollTop = 123; log.scrollHeight = 2000;
  tailBelowFold();
  msg(600, 900);
  assert.strictEqual(log.scrollTop, 123, 'scrolling away ends the follow');
  TS.catchUp();                            // back to the bottom by the button
  log.scrollTop = 0; log.scrollHeight = 3000;
  tailBelowFold();
  msg(900, 1200);
  assert.strictEqual(log.scrollTop, 0, 'with Auto off, coming back does not re-arm it');
});

test('followWork belongs to the session it was armed in', () => {
  setup();
  TS.followWork();
  TS.attach(log, 'sess-2');
  log.scrollTop = 0; log.scrollHeight = 2000;
  tailBelowFold();
  msg(600, 900);
  assert.strictEqual(log.scrollTop, 0, 'another session is not followed');
});

// ── Auto scroll stays on unless the person turns it off ──────────────────

test('Auto scroll is ON by default when nothing is stored, and per-session choices survive the tab', () => {
  const saved = Object.assign({}, _ls);
  const old = global.window.ThreadScroll;
  try {
    Object.keys(_ls).forEach((k) => delete _ls[k]);
    _ss.liveScrollSessions = JSON.stringify({ 'sess-old': false });   // an older build's per-tab choice
    // eslint-disable-next-line no-eval
    (0, eval)(fs.readFileSync(SRC, 'utf8'));
    const fresh = global.window.ThreadScroll;
    assert.strictEqual(fresh.getDefaultLiveScroll(), true, 'nothing stored means ON');
    const el = new FakeEl('div');
    fresh.attach(el, 'sess-new');
    assert.strictEqual(fresh.isLiveScroll(), true, 'a new session follows');
    fresh.attach(el, 'sess-old');
    assert.strictEqual(fresh.isLiveScroll(), false, 'the per-tab choice was carried over');
    fresh.setLiveScroll(false);   // differs from the default (on), so it is kept
    assert.strictEqual(JSON.parse(_ls.liveScrollSessions)['sess-old'], false,
      'kept on the device, not in the tab');
    assert.ok(!('liveScrollSessions' in _ss), 'the per-tab copy is gone');
    fresh.detach();
  } finally {
    global.window.ThreadScroll = old;
    Object.keys(_ls).forEach((k) => delete _ls[k]);
    Object.assign(_ls, saved);
    delete _ss.liveScrollSessions;
  }
});

test('a tap while a reply grows past the bottom does NOT pause Auto scroll', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    fireIO(false);                         // content grew; the follow has not caught up
    log.dispatch('touchstart', {});        // the reader taps something
    log.dispatch('touchmove', {});         // ...even with a finger wobble
    fireIO(false);
    assert.notStrictEqual(TS.state(), 'READING', 'no upward scroll, no pause');
    log.scrollTop = 0; log.scrollHeight = 2000;
    tailBelowFold();
    msg(600, 900);
    assert.strictEqual(log.scrollTop, 2000, 'still following');
  } finally { TS.setLiveScroll(false); }
});

test('scrolling back down to the bottom resumes at once, even while a reply streams', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    scrollUp();
    assert.strictEqual(TS.state(), 'READING');
    log.scrollHeight = 2000; log.clientHeight = 500;
    log.dispatch('touchmove', {});
    log.scrollTop = 1450;                  // within the bottom slop
    log.dispatch('scroll', {});
    assert.strictEqual(TS.state(), 'FOLLOW', 'no waiting for a quiet moment');
    log.scrollTop = 1450; log.scrollHeight = 2600;
    tailBelowFold();
    msg(1700, 2600);
    assert.strictEqual(log.scrollTop, 2600, 'new output is followed again');
  } finally { TS.setLiveScroll(false); }
});

test('a pause shows on the button as "Auto paused"; with Auto off it does not', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    scrollUp();
    assert.ok(/Auto paused/.test(pill().innerHTML), 'the pause is visible');
    assert.ok(pill().classList.contains('is-paused'));
    assert.strictEqual(TS.isLiveScroll(), true, 'the setting itself never changed');
    TS.catchUp();
    assert.ok(!/Auto paused/.test(pill().innerHTML), 'resumed: label gone');
  } finally { TS.setLiveScroll(false); }
  scrollUp();
  assert.ok(!/Auto paused/.test(pill().innerHTML), 'nothing to pause when Auto is off');
});

test('the module moving the view under a finger is not read as a scroll up', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    global._autoScrollLiveLog = (el) => { el.scrollTop = 900; };   // top-aligns a long reply
    log.scrollTop = 1500; log.dispatch('scroll', {});
    log.dispatch('touchstart', {});        // a finger is on the glass
    tailBelowFold();
    TS.noteNewContent();                   // the follow moves the view UP to 900
    log.dispatch('scroll', {});
    assert.notStrictEqual(TS.state(), 'READING');
    log.scrollTop = 700;                   // now the reader really scrolls up
    log.dispatch('scroll', {});
    assert.strictEqual(TS.state(), 'READING', 'a real scroll right after is still seen');
  } finally { TS.setLiveScroll(false); delete global._autoScrollLiveLog; }
});

test('a follow never pulls a reader back up a long card they are scrolling down', () => {
  setup();
  TS.setLiveScroll(true);
  try {
    global._autoScrollLiveLog = (el) => { el.scrollTop = 900; };   // top-aligns the long card
    log.scrollTop = 1200;
    tailBelowFold();
    TS.noteNewContent();                   // nobody has scrolled: the view follows to the card top
    log.dispatch('scroll', {});
    assert.strictEqual(log.scrollTop, 900, 'unplaced view still follows to the card top');
    log.dispatch('wheel', {});             // the reader scrolls DOWN the card
    log.scrollTop = 1400; log.dispatch('scroll', {});
    assert.notStrictEqual(TS.state(), 'READING', 'scrolling down does not pause');
    tailBelowFold();
    TS.noteNewContent();                   // anything lands below
    assert.strictEqual(log.scrollTop, 1400, 'the view stays where the reader put it');
  } finally { TS.setLiveScroll(false); delete global._autoScrollLiveLog; }
});

// ── Report ────────────────────────────────────────────────────────────────

(async () => {
  let failed = 0;
  for (const [name, fn] of cases) {
    try {
      await fn();
      console.log('  PASS  ' + name);
    } catch (e) {
      failed++;
      console.log('  FAIL  ' + name + '\n        ' + (e && e.message));
    }
  }
  console.log('\n' + (cases.length - failed) + '/' + cases.length + ' passed');
  process.exit(failed ? 1 : 0);
})();
