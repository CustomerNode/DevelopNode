/* scroll-recorder.js — catches what moves the session chat when it will not scroll.
 *
 * A chat was seen stopped partway down a summary card, refusing to scroll to the
 * bottom, and it could not be made to happen again on demand.  This file
 * changes nothing on screen.  It writes a line to logs/client_diag.log (tag
 * "scroll", POST /api/client-log) when either of two things happens:
 *
 *   moved   - the page itself moved the chat (#live-log) within 3 s of the
 *             reader scrolling it (wheel, touch, keys), against the reader's
 *             direction or by more than a screen: who did it (the call stack), from
 *             where to where, and the session open.
 *   stuck   - the reader scrolls down three times in a row and the chat does
 *             not move although it is not at the bottom: the chat's measures,
 *             its overflow, and the element under the pointer.
 *
 * At most one line of each kind per second, and at most 60 per page load, so a loop cannot
 * flood the log.  Loaded before thread-scroll.js; patches the scrollTop
 * setter, scrollTo, scrollBy and scrollIntoView, filtered to the chat. */
(function () {
  'use strict';
  if (window.__vnScrollRec) return;
  window.__vnScrollRec = true;
  const LOG_ID = 'live-log';
  const WINDOW_MS = 3000;
  let userAt = 0, userDir = 0, sent = 0, stuckRun = 0, stuckTop = -1;
  const lastSent = {};
  let ptrX = 0, ptrY = 0;

  const sid = () => {
    try { return (typeof activeId !== 'undefined' && activeId) ? String(activeId).slice(0, 8) : ''; } catch (e) { return ''; }
  };
  function send(kind, msg) {
    const now = Date.now();
    if (sent >= 60 || now - (lastSent[kind] || 0) < 1000) return;
    sent++; lastSent[kind] = now;
    try {
      fetch('/api/client-log', { method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
        body: JSON.stringify({ tag: 'scroll', msg: (kind + ' sid=' + sid() + ' w=' + innerWidth + 'x' + innerHeight + ' ' + msg).slice(0, 500) }) });
    } catch (e) { /* offline: nothing to do */ }
  }
  const stack = () => ((new Error().stack || '').split('\n').slice(1)
    .filter(l => l.indexOf('scroll-recorder.js') < 0).slice(0, 4)
    .map(l => l.trim().replace(/^at /, '').replace(/https?:\/\/[^/]+\/static\/js\//g, '').replace(/\?v=\d+/g, ''))
    .join(' < '));
  const isLog = el => !!el && el.id === LOG_ID;

  // `instant`: the move is already applied, so a move put back before the
  // screen redraws (the same task) was never seen and is not logged.
  function note(el, from, to, instant) {
    if (!userAt || Date.now() - userAt > WINDOW_MS) return;
    const d = to - from;
    if (Math.abs(d) < 2) return;
    if ((userDir > 0 && d < -2) || (userDir < 0 && d > 2) || Math.abs(d) > el.clientHeight) {
      const line = 'from=' + Math.round(from) + ' to=' + Math.round(to) + ' max=' + (el.scrollHeight - el.clientHeight)
        + ' userDir=' + userDir + ' ago=' + (Date.now() - userAt) + 'ms by ' + stack();
      if (!instant) { send('moved', line); return; }
      Promise.resolve().then(() => { if (Math.abs(el.scrollTop - from) > 2) send('moved', line); });
    }
  }

  const desc = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
  if (desc && desc.set && desc.get) {
    Object.defineProperty(Element.prototype, 'scrollTop', {
      configurable: true, enumerable: desc.enumerable,
      get() { return desc.get.call(this); },
      set(v) {
        if (isLog(this)) { const from = desc.get.call(this); desc.set.call(this, v); note(this, from, desc.get.call(this), true); return; }
        desc.set.call(this, v);
      },
    });
  }
  ['scrollTo', 'scrollBy'].forEach(name => {
    const orig = Element.prototype[name];
    if (typeof orig !== 'function') return;
    Element.prototype[name] = function () {
      if (!isLog(this)) return orig.apply(this, arguments);
      const from = this.scrollTop;
      const r = orig.apply(this, arguments);
      // a smooth scroll lands later: judge where it is heading
      const a = arguments[0];
      const target = (a && typeof a === 'object' && typeof a.top === 'number')
        ? (name === 'scrollBy' ? from + a.top : a.top)
        : (typeof arguments[1] === 'number' ? (name === 'scrollBy' ? from + arguments[1] : arguments[1]) : this.scrollTop);
      note(this, from, Math.max(0, Math.min(target, this.scrollHeight - this.clientHeight)));
      return r;
    };
  });
  const origSIV = Element.prototype.scrollIntoView;
  if (typeof origSIV === 'function') {
    Element.prototype.scrollIntoView = function () {
      const log = document.getElementById(LOG_ID);
      if (!log || !log.contains(this)) return origSIV.apply(this, arguments);
      const from = log.scrollTop;
      const r = origSIV.apply(this, arguments);
      note(log, from, log.scrollTop, true);
      return r;
    };
  }

  function user(dir) {
    userAt = Date.now();
    userDir = dir;
  }
  function onWheel(e) {
    const log = document.getElementById(LOG_ID);
    if (!log || !log.contains(e.target)) return;
    user(e.deltaY > 0 ? 1 : e.deltaY < 0 ? -1 : 0);
    if (e.deltaY <= 0) { stuckRun = 0; return; }
    const top = log.scrollTop, room = log.scrollHeight - log.clientHeight - top;
    // judge after the browser has had the chance to apply this wheel
    setTimeout(() => {
      const moved = Math.abs(log.scrollTop - top) > 1;
      if (moved || room <= 4) { stuckRun = 0; stuckTop = -1; return; }
      stuckRun = (stuckTop === top) ? stuckRun + 1 : 1;
      stuckTop = top;
      if (stuckRun === 3) {
        const cs = getComputedStyle(log);
        const under = document.elementFromPoint(ptrX, ptrY);
        const name = under ? (under.tagName.toLowerCase() + (under.id ? '#' + under.id : '')
          + (typeof under.className === 'string' && under.className.trim() ? '.' + under.className.trim().split(/\s+/).slice(0, 3).join('.') : '')) : '-';
        send('stuck', 'top=' + Math.round(top) + ' room=' + Math.round(room) + ' sh=' + log.scrollHeight + ' ch=' + log.clientHeight
          + ' ov=' + cs.overflowY + ' anchor=' + cs.overflowAnchor + ' prevented=' + e.defaultPrevented + ' under=' + name.slice(0, 120));
      }
    }, 120);
  }
  document.addEventListener('wheel', onWheel, { passive: true, capture: true });
  document.addEventListener('pointermove', e => { ptrX = e.clientX; ptrY = e.clientY; }, { passive: true, capture: true });
  document.addEventListener('touchmove', e => {
    const log = document.getElementById(LOG_ID);
    if (log && log.contains(e.target)) user(0);
  }, { passive: true, capture: true });
  document.addEventListener('keydown', e => {
    const k = e.key;
    if (!/^(PageDown|PageUp|End|Home|ArrowDown|ArrowUp| )$/.test(k)) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    user(/Down|End| /.test(k) ? 1 : -1);
  }, { capture: true });
})();
