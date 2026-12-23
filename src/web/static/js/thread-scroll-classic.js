/**
 * thread-scroll-classic.js — "Classic scroll": the thread exactly as it
 * scrolled before new output stopped moving the view, on a switch, beside
 * the current design.
 *
 * Why this file exists. The current design (thread-scroll.js, D) never moves
 * the view for new output, with a status button and an opt-in "Auto scroll".
 * Some users prefer the earlier thread exactly, so both are kept, and a
 * subtle control flips between them.
 *
 * So there are two complete implementations and a switch between them:
 *
 *   thread-scroll.js          the current design, untouched by this file.
 *   this file, upper part     the earlier thread-scroll.js, copied
 *                             verbatim from git (46817f2~1). The only edits
 *                             are marked [classic]: its pill gets the
 *                             `vn-classic` / `vn-jump-classic` classes (so
 *                             style.css can give it its old look back) and the
 *                             faint flip control.
 *   this file, lower part     the switch: `window.ThreadScroll` becomes a
 *                             facade that forwards every call to whichever
 *                             implementation is on.
 *
 * The setting is per device: localStorage 'vnClassicScroll' = 'on'. Off by
 * default, so the current design is what everyone gets unless they flip it.
 * It is flipped by the faint control beside the jump button (both designs
 * carry one, so it can always be flipped back) or System → Preferences.
 *
 * The old thread also scrolled from the update handlers themselves (streamed
 * text, new entries, output cards, conflict cards, queued and hook messages,
 * state-change settles). The current design removed those calls; they are
 * restored in live-panel.js and socket.js behind `vnClassicScroll()`, each one
 * the earlier line verbatim. Search for "[classic]" to find them all.
 *
 * Do NOT "simplify" by merging this into thread-scroll.js or by deleting
 * either half: each user gets the design they chose. Do NOT edit the upper
 * part to modernise it: it is a restoration, and its value is being the old
 * behaviour exactly. Tests: node tests/test_thread_scroll_classic.js.
 *
 * ── The earlier header follows ──────────────────────────────────────────────
 *
 * thread-scroll.js — the session thread's scroll + collapse state machine.
 *
 * ── The problem this replaces ──────────────────────────────────────────────
 * The old model was a single boolean (`liveAutoScroll`) flipped by a `scroll`
 * listener that compared `scrollHeight - scrollTop - clientHeight < 60`.  Two
 * defects fell out of that:
 *
 *   1. Intent was inferred from scroll *position*, which is noisy.  A
 *      programmatic scroll fires an indistinguishable `scroll` event, so a
 *      150ms blind-spot hack (`_autoScrollTopAlignTs`) was needed to tell them
 *      apart — and on mobile, momentum scrolling and iOS Safari's address-bar
 *      collapse (which changes `clientHeight`) both defeat it.
 *
 *   2. Auto-collapse was unsafe *regardless* of state.  Reading a tall, newly
 *      arrived AI message means scrolling DOWN, toward the bottom — so the old
 *      "user scrolled away" heuristic never fired, `_collapseRecentAsst()` ran
 *      anyway, and the message you were mid-way through shrank by thousands of
 *      pixels under your eyes.
 *
 * ── The model ─────────────────────────────────────────────────────────────
 * Three states, on a descending ladder of automation:
 *
 *   LIVE     follow the tail + auto-collapse superseded messages
 *   FOLLOW   follow the tail, never auto-collapse
 *   READING  touch nothing
 *
 *                     ┌──────────────────────────────┐
 *     session open ──▶ │            LIVE              │
 *                     └──┬───────────────────────▲───┘
 *         userScroll-away│           send /       │
 *         or userExpand  │           catchUp()    │
 *                     ┌──▼───────────────────────┴───┐
 *                     │           FOLLOW             │
 *                     └──┬───────────────────────▲───┘
 *         userScroll-away│           atBottom     │
 *                        │           (settled)    │
 *                     ┌──▼───────────────────────┴───┐
 *                     │           READING            │
 *                     └──────────────────────────────┘
 *          READING ──send / catchUp()──▶ LIVE (+ scroll to bottom)
 *
 * The governing principle, and the reason FOLLOW exists as a distinct rung:
 *
 *     RESTORE AUTOMATION IN ORDER OF HOW DESTRUCTIVE IT IS.
 *
 * Scrolling is cheap and reversible — you can always scroll back — so it is
 * restored on a *weak* signal (drifting to the bottom).  Collapsing is
 * destructive: it discards the expanded state of something you were reading and
 * there is no undo.  So it is restored only on a *strong, deliberate* signal —
 * sending a message, or tapping the jump-to-latest pill.
 *
 * ── Three mechanisms make it work ─────────────────────────────────────────
 *
 * A. INTENT COMES FROM INPUT EVENTS, NOT SCROLL EVENTS.  `wheel`, `touchmove`,
 *    `mousedown` (scrollbar drags) and navigation `keydown` set a "user is
 *    driving" flag.  A programmatic `scrollTop =` produces none of these, so it
 *    can never be mistaken for user intent.  This is what lets us delete the
 *    150ms blind-spot hack outright.
 *
 * B. "CAUGHT UP" IS A SENTINEL, NOT ARITHMETIC.  A zero-height element pinned
 *    as the last child of the log, watched by an IntersectionObserver.  Immune
 *    to iOS address-bar resize, sub-pixel rounding and high-DPI off-by-ones.
 *    It also resolves defect (2) for free: reading a tall message means the
 *    sentinel is NOT visible, so you are — correctly — not caught up.
 *
 * C. COLLAPSE IS VIEWPORT-SAFE IN EVERY STATE.  `requestCollapse()` never
 *    collapses an element inside the KEEP-ALIVE ZONE — the viewport plus one
 *    viewport of hysteresis on each side; it queues it and fires once the
 *    element is well clear.  The hysteresis matters because the common move is
 *    read a message, scroll down to the newer one, then scroll back up a little
 *    to re-check something: a tight margin would collapse the older message the
 *    instant it cleared the edge and that round trip would lose it.  When a
 *    queued collapse does fire on content ABOVE the viewport, the resulting
 *    height delta is compensated in `scrollTop` so the reader's position does
 *    not jump — the same anchoring technique already used by the load-older
 *    prepend path in socket.js.
 *
 * PERF: one IntersectionObserver + one MutationObserver + one passive scroll
 * listener per attached log, all torn down in attach()/detach().  The scroll
 * listener is rAF-coalesced and only does work when a collapse is queued.
 */
(function () {
  'use strict';

  var LIVE = 'LIVE', FOLLOW = 'FOLLOW', READING = 'READING';

  // ── Tunables ────────────────────────────────────────────────────────────
  // Sentinel visible AND no input for this long => genuinely caught up.
  // Without a settle delay a fast mobile flick that overshoots into the bottom
  // rubber-band would flip us into FOLLOW mid-flick and then yank the view.
  var SETTLE_MS = 200;
  // How long the "user is driving" flag survives the last input event. Covers
  // iOS momentum scrolling, which keeps firing scroll events after touchend.
  var DRIVE_DECAY_MS = 150;
  // Multiplier on the viewport height defining the "keep alive" zone around
  // the visible box. A message is collapsed only once it is this far BEYOND
  // the edge — merely being off-screen is not enough.
  //
  // Why a whole viewport instead of a few px of slack: the common move is to
  // read a message, scroll down to the newer one, then scroll back up a little
  // to re-check something. With a tight margin the older message collapses the
  // instant it clears the edge, so scrolling back finds a truncated stub. One
  // viewport of hysteresis makes that round trip lossless, and costs only one
  // screenful of extra expanded DOM.
  var KEEP_ALIVE_VIEWPORTS = 1;
  var KEEP_ALIVE_FALLBACK_PX = 600;   // if clientHeight is not measurable yet
  // Bottom tolerance for the sentinel. Touch devices get more: rubber-banding
  // and dynamic viewport chrome make the exact bottom edge fuzzy.
  var _isTouch = (function () {
    try { return window.matchMedia('(pointer: coarse)').matches; } catch (e) { return false; }
  })();
  var BOTTOM_SLOP = _isTouch ? 120 : 80;
  // A childList mutation adding more than this many nodes is a full re-render
  // (innerHTML replace), not new chat activity — don't count it toward the pill.
  var RERENDER_NODE_THRESHOLD = 5;

  // ── Per-attachment state ────────────────────────────────────────────────
  var _state = LIVE;
  var _sid = null;
  var _logEl = null;
  var _sentinel = null;
  var _pillWrap = null;
  var _pillEl = null;
  var _io = null;
  var _mo = null;
  var _atBottom = true;
  var _driving = false;
  var _driveTimer = null;
  var _settleTimer = null;
  var _rafId = null;
  var _pending = [];      // deferred collapses: [{el, fn}]
  var _newCount = 0;
  var _listeners = [];    // [[target, type, fn, opts]] for teardown

  // ── State transitions ───────────────────────────────────────────────────

  function _setState(next, why) {
    if (next === _state) return;
    var prev = _state;
    _state = next;

    // Keep the legacy global in sync. Many call sites across live-panel.js and
    // socket.js still do `if (liveAutoScroll) logEl.scrollTop = ...`; mapping
    // READING -> false makes every one of them correct with no edit.
    try { liveAutoScroll = (_state !== READING); } catch (e) { /* not loaded yet */ }
    window._threadScrollState = _state;

    if (_state === LIVE) {
      _newCount = 0;
      _flushPending();
    }
    _renderPill();

    if (window._threadScrollDebug) {
      console.log('[thread-scroll]', prev, '->', _state, '(' + (why || '') + ')');
    }
  }

  function _markDriving() {
    _driving = true;
    if (_driveTimer) clearTimeout(_driveTimer);
    _driveTimer = setTimeout(function () {
      _driving = false;
      _maybeSettle();
    }, DRIVE_DECAY_MS);
    // If we already know we're off the bottom, drop out immediately rather than
    // waiting for the observer to fire.
    if (!_atBottom && _state !== READING) _setState(READING, 'user-scroll');
  }

  function _maybeSettle() {
    if (_settleTimer) { clearTimeout(_settleTimer); _settleTimer = null; }
    if (!_atBottom || _state !== READING) return;
    _settleTimer = setTimeout(function () {
      _settleTimer = null;
      // Re-check everything — the user may have flicked away again.
      if (_atBottom && !_driving && _state === READING) {
        _setState(FOLLOW, 'settled-at-bottom');
      }
    }, SETTLE_MS);
  }

  // ── Sentinel / observers ────────────────────────────────────────────────

  /**
   * Keep the tail as [ ...content, pillWrap, sentinel ].
   *
   * The bail-out check must test BOTH slots together. Checking them
   * independently ("is pillWrap last? is sentinel last?") is an infinite loop:
   * satisfying one condition breaks the other, so every MutationObserver pass
   * reorders the pair and schedules another pass, forever.
   */
  function _placeTail() {
    if (!_logEl || !_sentinel) return;
    var kids = _logEl.children;
    var n = kids.length;
    var last = n ? kids[n - 1] : null;
    var secondLast = n >= 2 ? kids[n - 2] : null;
    if (last === _sentinel && (!_pillWrap || secondLast === _pillWrap)) return;
    if (_pillWrap) _logEl.appendChild(_pillWrap);
    _logEl.appendChild(_sentinel);
  }

  function _onSentinel(entries) {
    if (!entries || !entries.length) return;
    _atBottom = !!entries[entries.length - 1].isIntersecting;

    if (_atBottom) {
      _newCount = 0;
      _renderPill();
      _maybeSettle();
      return;
    }

    // Scrolled off the bottom. Only a USER-driven scroll demotes us to READING;
    // a programmatic top-align must not. This is the replacement for the old
    // 150ms `_autoScrollTopAlignTs` blind spot.
    if (_driving && _state !== READING) _setState(READING, 'user-scroll-away');
    _renderPill();
  }

  function _onMutation(records) {
    if (!_logEl) return;

    // Re-pin the tail. Our own append arrives as a later record, by which point
    // the sentinel IS last, so this cannot loop.
    _placeTail();

    if (_atBottom) return;   // nothing to announce; the user can see it

    var added = 0;
    for (var i = 0; i < records.length; i++) {
      var nodes = records[i].addedNodes;
      for (var j = 0; j < nodes.length; j++) {
        var n = nodes[j];
        if (n.nodeType !== 1) continue;
        if (n === _sentinel || n === _pillWrap) continue;
        if (n.classList && (n.classList.contains('msg') || n.classList.contains('live-entry'))) added++;
      }
    }
    // A big batch is a full re-render, not new chat activity.
    if (!added || added > RERENDER_NODE_THRESHOLD) return;
    _newCount += added;
    _renderPill();
  }

  function _onScrollPassive() {
    if (_rafId) return;
    _rafId = requestAnimationFrame(function () {
      _rafId = null;
      _flushPending();
    });
  }

  // ── Viewport-safe collapse ──────────────────────────────────────────────

  /**
   * Is `el` inside the keep-alive zone — the viewport plus one viewport of
   * hysteresis on each side? Anything in here is off limits for auto-collapse.
   */
  function _inKeepAliveZone(el) {
    if (!_logEl || !el || !el.isConnected) return false;
    var pad = (_logEl.clientHeight || KEEP_ALIVE_FALLBACK_PX) * KEEP_ALIVE_VIEWPORTS;
    var r = el.getBoundingClientRect();
    var c = _logEl.getBoundingClientRect();
    return r.bottom > c.top - pad && r.top < c.bottom + pad;
  }

  /**
   * Run `fn` (which changes `el`'s height) while holding the reader's position
   * steady. Only content ABOVE the viewport can displace what the user is
   * looking at, so that is the only case we compensate.
   */
  function _anchored(el, fn) {
    if (!_logEl) { fn(); return; }
    var cTop = _logEl.getBoundingClientRect().top;
    var isAbove = el.getBoundingClientRect().bottom <= cTop;
    var beforeH = _logEl.scrollHeight;
    var beforeTop = _logEl.scrollTop;
    fn();
    if (!isAbove) return;
    var delta = _logEl.scrollHeight - beforeH;
    if (delta) _logEl.scrollTop = Math.max(0, beforeTop + delta);
  }

  function _flushPending() {
    if (_state !== LIVE || !_pending.length) return;
    var keep = [];
    for (var i = 0; i < _pending.length; i++) {
      var p = _pending[i];
      if (!p.el || !p.el.isConnected) continue;         // element went away
      if (_inKeepAliveZone(p.el)) { keep.push(p); continue; }
      try { _anchored(p.el, p.fn); } catch (e) { /* non-fatal */ }
    }
    _pending = keep;
  }

  // ── Jump-to-latest pill ─────────────────────────────────────────────────

  function _buildPill() {
    _pillWrap = document.createElement('div');
    _pillWrap.className = 'vn-jump-wrap vn-classic';   // [classic] scopes the earlier pill look
    _pillWrap.setAttribute('aria-hidden', 'true');

    _pillEl = document.createElement('button');
    _pillEl.type = 'button';
    _pillEl.className = 'vn-jump-pill vn-jump-classic';   // [classic]
    _pillEl.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      catchUp();
    });
    _pillWrap.appendChild(_pillEl);
    _pillWrap.appendChild(_flipButton());   // [classic] the faint switch back
  }

  function _renderPill() {
    if (!_pillEl || !_pillWrap) return;
    // The pill means "there is new content you are not seeing". At the bottom
    // there is nothing to jump to, so it stays hidden regardless of state.
    var show = !_atBottom && _newCount > 0;
    if (!show) {
      _pillWrap.classList.remove('visible');
      _pillWrap.setAttribute('aria-hidden', 'true');
      return;
    }
    // Compact label on purpose — the pill is an ambient hint, not a banner.
    _pillEl.innerHTML =
      '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">' +
      '<line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/></svg>' +
      '<span>' + _newCount + ' new</span>';
    _pillEl.setAttribute('aria-label',
      'Jump to latest — ' + _newCount + ' new message' + (_newCount === 1 ? '' : 's'));
    _pillWrap.classList.add('visible');
    _pillWrap.setAttribute('aria-hidden', 'false');
  }

  // ── Public API ──────────────────────────────────────────────────────────

  function _on(target, type, fn, opts) {
    target.addEventListener(type, fn, opts);
    _listeners.push([target, type, fn, opts]);
  }

  /**
   * Bind the state machine to a live-log scroll container. Idempotent per
   * element; re-attaching (e.g. on session switch) tears the old one down and
   * resets to LIVE — state must never leak across sessions.
   */
  function attach(logEl, sessionId) {
    detach();
    if (!logEl) return;
    _logEl = logEl;
    _sid = sessionId || null;
    _state = LIVE;
    _atBottom = true;
    _driving = false;
    _newCount = 0;
    _pending = [];
    try { liveAutoScroll = true; } catch (e) { /* not loaded yet */ }
    window._threadScrollState = LIVE;

    if (!_sentinel) {
      _sentinel = document.createElement('div');
      _sentinel.className = 'vn-thread-sentinel';
      _sentinel.setAttribute('aria-hidden', 'true');
    }
    if (!_pillWrap) _buildPill();
    _placeTail();
    _renderPill();

    // (B) "Caught up" is an observed sentinel, not arithmetic.
    if (typeof IntersectionObserver === 'function') {
      _io = new IntersectionObserver(_onSentinel, {
        root: _logEl,
        rootMargin: '0px 0px ' + BOTTOM_SLOP + 'px 0px',
        threshold: 0,
      });
      _io.observe(_sentinel);
    }

    // Keeps the sentinel pinned last across every append site, and counts new
    // entries for the pill — no edits needed at the ~8 append call sites.
    if (typeof MutationObserver === 'function') {
      _mo = new MutationObserver(_onMutation);
      _mo.observe(_logEl, { childList: true });
    }

    // (A) Intent comes from input events, never from the scroll event.
    _on(_logEl, 'wheel', _markDriving, { passive: true });
    _on(_logEl, 'touchmove', _markDriving, { passive: true });
    _on(_logEl, 'touchstart', _markDriving, { passive: true });
    _on(_logEl, 'mousedown', _markDriving, { passive: true });   // scrollbar drag
    _on(_logEl, 'keydown', function (e) {
      var t = e.target;
      if (t && (t.tagName === 'TEXTAREA' || t.tagName === 'INPUT' || t.isContentEditable)) return;
      if (/^(ArrowUp|ArrowDown|PageUp|PageDown|Home|End)$/.test(e.key)) _markDriving();
    });
    // Position-only listener: drains the deferred-collapse queue. Never used
    // to decide intent.
    _on(_logEl, 'scroll', _onScrollPassive, { passive: true });
  }

  function detach() {
    for (var i = 0; i < _listeners.length; i++) {
      var l = _listeners[i];
      try { l[0].removeEventListener(l[1], l[2], l[3]); } catch (e) { /* ignore */ }
    }
    _listeners = [];
    if (_io) { try { _io.disconnect(); } catch (e) {} _io = null; }
    if (_mo) { try { _mo.disconnect(); } catch (e) {} _mo = null; }
    if (_driveTimer) { clearTimeout(_driveTimer); _driveTimer = null; }
    if (_settleTimer) { clearTimeout(_settleTimer); _settleTimer = null; }
    if (_rafId) { cancelAnimationFrame(_rafId); _rafId = null; }
    _pending = [];
    _logEl = null;
    _sid = null;
  }

  /**
   * Ask to collapse `el` by running `fn`. Honors the state machine AND the
   * hard keep-alive rule: content the user can see — or could reach with a
   * small scroll back — is never collapsed, in any state. Deferred work is
   * retried as the user scrolls (in LIVE) and flushed wholesale on re-entering
   * LIVE.
   */
  function requestCollapse(el, fn) {
    if (typeof fn !== 'function') return;
    if (!el) { fn(); return; }
    if (_state === LIVE && !_inKeepAliveZone(el)) {
      try { _anchored(el, fn); } catch (e) { fn(); }
      return;
    }
    for (var i = 0; i < _pending.length; i++) if (_pending[i].el === el) return;  // already queued
    _pending.push({ el: el, fn: fn });
  }

  /** The user expanded something — that is a reading signal. */
  function noteUserExpand() {
    if (_state !== READING) _setState(READING, 'user-expand');
  }

  /**
   * The user sent a message. Unambiguous "I'm driving again" intent, so it
   * restores full LIVE from ANY scroll position and jumps to the bottom — if
   * you scrolled up to copy something and then sent, you want the reply.
   */
  function onSend() {
    _newCount = 0;
    _setState(LIVE, 'send');
    scrollToBottom();
  }

  /** Explicit catch-up (jump pill). The strong signal that restores LIVE. */
  function catchUp() {
    _newCount = 0;
    _setState(LIVE, 'catch-up');
    scrollToBottom();
  }

  function scrollToBottom() {
    if (!_logEl) return;
    _logEl.scrollTop = _logEl.scrollHeight;
    _atBottom = true;
    _renderPill();
  }

  function state() { return _state; }
  function isReading() { return _state === READING; }
  function mayAutoScroll() { return _state !== READING; }
  function mayAutoCollapse() { return _state === LIVE; }
  function atBottom() { return _atBottom; }

  // ════════════════════════════════════════════════════════════════════════
  // [classic] Everything below is new: the switch between this
  // restored implementation and the current one in thread-scroll.js.
  // ════════════════════════════════════════════════════════════════════════

  var classic = {
    attach: attach,
    detach: detach,
    requestCollapse: requestCollapse,
    noteUserExpand: noteUserExpand,
    onSend: onSend,
    catchUp: catchUp,
    scrollToBottom: scrollToBottom,
    state: state,
    isReading: isReading,
    mayAutoScroll: mayAutoScroll,
    mayAutoCollapse: mayAutoCollapse,
    atBottom: atBottom,
  };
  var modern = window.ThreadScroll || null;   // thread-scroll.js, loaded just before this file

  var CLASSIC_KEY = 'vnClassicScroll';
  var _classicOn = (function () {
    try { return localStorage.getItem(CLASSIC_KEY) === 'on'; } catch (e) { return false; }
  })();
  var _curLog = null;
  var _curSid = null;
  var _flips = [];

  function isClassic() { return _classicOn || !modern; }
  function _impl() { return isClassic() ? classic : modern; }

  var _FLIP_SVG =
    '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">' +
    '<polyline points="6 6 12 12 18 6"/><polyline points="6 13 12 19 18 13"/></svg>';

  function _paintFlip(b) {
    var on = isClassic();
    var t = on ? 'Classic scroll is on: the chat follows new output. Tap to turn it off'
               : 'Classic scroll: follow new output the way it used to. Tap to turn it on';
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.setAttribute('aria-label', t);
    b.title = t;
  }
  function _paintFlips() { for (var i = 0; i < _flips.length; i++) _paintFlip(_flips[i]); }

  /** The faint control that flips the setting. One sits beside each design's button. */
  function _flipButton() {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'vn-scroll-flip';
    b.innerHTML = _FLIP_SVG;
    b.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      setClassic(!isClassic());
    });
    _flips.push(b);
    _paintFlip(b);
    return b;
  }

  /** Remove both designs' tail nodes; the one attached next re-appends its own. */
  function _clearTail(logEl) {
    var kids = logEl.children;
    for (var i = kids.length - 1; i >= 0; i--) {
      var k = kids[i];
      if (k && k.classList && (k.classList.contains('vn-jump-wrap') ||
                               k.classList.contains('vn-thread-sentinel'))) {
        logEl.removeChild(k);
      }
    }
  }

  /** Put the flip control on the current design's button, without touching its code. */
  function _mountFlipOnModern(logEl) {
    var kids = logEl.children, wrap = null;
    for (var i = kids.length - 1; i >= 0; i--) {
      if (kids[i] && kids[i].classList && kids[i].classList.contains('vn-jump-wrap')) { wrap = kids[i]; break; }
    }
    if (!wrap || wrap._vnFlip) return;
    wrap._vnFlip = _flipButton();
    wrap.appendChild(wrap._vnFlip);
  }

  function attachActive(logEl, sessionId) {
    _curLog = logEl || null;
    _curSid = sessionId || null;
    var on = _impl();
    var off = (on === classic) ? modern : classic;
    _cpEnd('closed');
    if (off) off.detach();
    if (logEl) _clearTail(logEl);
    on.attach(logEl, sessionId);
    if (logEl && on === modern) _mountFlipOnModern(logEl);
    _paintFlips();
  }

  /**
   * Turn classic scroll on or off, on this device. Takes effect at once on the
   * open thread: turning it on also catches up (the old pill's tap), so it
   * starts following now.
   */
  function setClassic(on, opts) {
    on = !!on;
    if (on === _classicOn) return _classicOn;
    _classicOn = on;
    try {
      if (on) localStorage.setItem(CLASSIC_KEY, 'on');
      else localStorage.removeItem(CLASSIC_KEY);
    } catch (e) { /* private mode: this page only */ }
    _swap();
    if (!(opts && opts.quiet) && typeof window.showToast === 'function') {
      window.showToast(on ? 'Classic scroll on: the chat follows new output'
                          : 'Classic scroll off');
    }
    return _classicOn;
  }

  function _swap() {
    _paintFlips();
    if (!_curLog || !modern) return;
    attachActive(_curLog, _curSid);
    if (_classicOn) classic.catchUp();
    else modern.refresh();
  }

  // Another tab on this device flipped it.
  try {
    window.addEventListener('storage', function (e) {
      if (!e || e.key !== CLASSIC_KEY) return;
      var on = e.newValue === 'on';
      if (on === _classicOn) return;
      _classicOn = on;
      _swap();
    });
  } catch (e) { /* no window events (tests) */ }

  // ── [classic] A summary shown from its title stays on its title ─────────
  // Classic scroll puts a long final reply on its first line when a session
  // opens (_autoScrollLiveLog). What sits ABOVE it keeps changing height after
  // that (steps fold into one line, long replies collapse, pictures load), and
  // a browser without scroll anchoring (Safari, so every iPhone) keeps the
  // same offset through it: the view slides down the summary, to its last
  // line when enough went away. So a summary shown from its title is held
  // there: every change of height, and every move nobody asked for, puts the
  // title back. It ends when the reader scrolls, a newer message arrives, the
  // jump pill, a send or something he pressed takes the view elsewhere, or
  // the thread is redrawn or closed.
  var CP_PAD = 8;            // gap above the title, as in thread-scroll.js
  var CP_INPUT_MS = 1500;    // a scroll this soon after a swipe, wheel or key is the reader's
  var CP_RECORD_MS = 3000;
  var _cp = null;            // { log, el, top, ro, mo, off } while a summary is held
  var _cpEnded = '';

  function _cpLast(log) {
    var m = log && log.querySelectorAll ? log.querySelectorAll('.msg') : [];
    return m.length ? m[m.length - 1] : null;
  }
  /** scrollTop that puts the summary's title at the top (thread-scroll.js `_finalBoxScrollTop`). */
  function _cpTarget(log, el) {
    var top = el.getBoundingClientRect().top - log.getBoundingClientRect().top + log.scrollTop - CP_PAD;
    var ya = el.querySelector('.lm .lm-ya');
    if (!(ya && !ya.hidden) && typeof getComputedStyle === 'function') {
      try { top -= parseFloat(getComputedStyle(log).getPropertyValue('--vn-stick-top')) || 0; } catch (e) { /* no styles */ }
    }
    return Math.max(0, Math.min(top, Math.max(0, log.scrollHeight - log.clientHeight)));
  }
  function _cpEnd(why) {
    if (!_cp) return;
    var p = _cp;
    _cp = null;
    _cpEnded = why || '';
    try { if (p.ro) p.ro.disconnect(); } catch (e) { /* ignore */ }
    try { if (p.mo) p.mo.disconnect(); } catch (e) { /* ignore */ }
    for (var i = 0; i < p.off.length; i++) { try { p.off[i](); } catch (e) { /* ignore */ } }
  }
  function _cpHold(el) {
    var log = _curLog;
    if (!log || !log.querySelectorAll || !isClassic()) return;
    if (!el) el = _cpLast(log);
    if (!el || !el.querySelector || !el.querySelector('.lm') || !log.contains(el) || _cpLast(log) !== el) return;
    if (_cp && _cp.el === el && _cp.log === log) { _cp.go(); return; }
    _cpEnd('new-hold');
    var pin = { log: log, el: el, top: null, ro: null, mo: null, off: [], inputAt: 0, pressAt: 0, touching: false, go: null };
    _cp = pin; _cpEnded = '';
    var now = function () { return Date.now(); };
    var readerAtIt = function () { return pin.touching || (now() - pin.inputAt) < CP_INPUT_MS; };
    var go = function () {
      if (_cp !== pin) return;
      if (_curLog !== log || !el.isConnected || !log.contains(el)) { _cpEnd('redrawn'); return; }
      if (_cpLast(log) !== el) { _cpEnd('newer-message'); return; }
      if (log.querySelector('.msg.assistant.streaming-bubble')) { _cpEnd('newer-message'); return; }
      var t = _cpTarget(log, el);
      if (Math.abs(log.scrollTop - t) > 1) log.scrollTop = t;
      pin.top = log.scrollTop;
    };
    pin.go = go;
    var on = function (target, type, fn, opts) {
      target.addEventListener(type, fn, opts);
      pin.off.push(function () { target.removeEventListener(type, fn, opts); });
    };
    var input = function () { pin.inputAt = now(); };
    on(log, 'touchstart', function () { pin.touching = true; }, { passive: true });
    on(log, 'touchmove', input, { passive: true });
    on(log, 'touchend', function () { pin.touching = false; }, { passive: true });
    on(log, 'touchcancel', function () { pin.touching = false; }, { passive: true });
    on(log, 'wheel', input, { passive: true });
    on(log, 'mousedown', function (ev) { if (ev.target === log) input(); }, { passive: true });   // the scrollbar
    on(document, 'keydown', function (ev) {
      var k = ev && ev.key;
      if (k === 'PageUp' || k === 'PageDown' || k === 'ArrowUp' || k === 'ArrowDown' ||
          k === 'Home' || k === 'End' || k === ' ') input();
    }, true);
    on(document, 'click', function () { pin.pressAt = now(); }, true);
    on(document, 'keydown', function (ev) { if (ev && ev.key === 'Enter') pin.pressAt = now(); }, true);
    // The jump pill takes the view to the end on purpose.
    on(log, 'click', function (ev) {
      var t = ev && ev.target;
      if (t && t.closest && t.closest('.vn-jump-wrap') && !t.closest('.vn-scroll-flip')) _cpEnd('jump');
    }, true);
    on(log, 'scroll', function () {
      if (_cp !== pin || pin.top == null || Math.abs(log.scrollTop - pin.top) <= 2) return;
      // A finger on the thread that moved it, a wheel, a key: the thread is the reader's.
      if (pin.inputAt && readerAtIt()) { _cpEnd('reader-scrolled'); return; }
      // Something he just pressed took the view far from the summary's title
      // (find in thread, a jump to an earlier message): that wins too.
      if (pin.pressAt && (now() - pin.pressAt) < CP_INPUT_MS && el.isConnected &&
          Math.abs(log.scrollTop - _cpTarget(log, el)) > log.clientHeight / 2) { _cpEnd('moved-elsewhere'); return; }
      go();
    }, { passive: true });
    go();
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(go);
    setTimeout(go, 250);
    if (typeof ResizeObserver !== 'undefined') {
      try {
        pin.ro = new ResizeObserver(go);
        pin.ro.observe(log);
        for (var i = 0; i < log.children.length; i++) pin.ro.observe(log.children[i]);
      } catch (e) { pin.ro = null; }
    }
    if (!pin.ro) { setTimeout(go, 600); setTimeout(go, 1500); setTimeout(go, 3000); }
    if (typeof MutationObserver !== 'undefined') {
      try {
        pin.mo = new MutationObserver(function (recs) {
          if (_cp !== pin) return;
          for (var r = 0; r < recs.length; r++) {
            var added = recs[r].addedNodes || [];
            for (var a = 0; a < added.length; a++) {
              var x = added[a];
              if (!x || x.nodeType !== 1) continue;
              // Work that arrives below the summary is followed as usual.
              if (x !== el && x.classList && (x.classList.contains('msg') || x.classList.contains('live-entry')) &&
                  (el.compareDocumentPosition(x) & 4)) { _cpEnd('newer-message'); return; }
              if (pin.ro) { try { pin.ro.observe(x); } catch (e) { /* ignore */ } }
            }
          }
          go();
        });
        pin.mo.observe(log, { childList: true });
      } catch (e) { pin.mo = null; }
    }
    _cpRecord(pin);
  }
  /** One line in the diagnostic log when a held summary is not on its title
   *  a few seconds later and the reader did not move it. */
  function _cpRecord(pin) {
    var sid = _curSid;
    setTimeout(function () {
      try {
        var log = pin.log, el = pin.el;
        if (_curLog !== log || _curSid !== sid || !el.isConnected || _cpLast(log) !== el) return;
        if (_cpEnded === 'reader-scrolled' || _cpEnded === 'moved-elsewhere' || _cpEnded === 'jump') return;
        var t = _cpTarget(log, el);
        if (Math.abs(log.scrollTop - t) <= 4) return;
        var msg = 'card-not-on-top classic=1 sid=' + String(sid || '').slice(0, 8) + ' w=' + innerWidth + 'x' + innerHeight +
          ' top=' + Math.round(log.scrollTop) + ' want=' + Math.round(t) +
          ' max=' + Math.round(log.scrollHeight - log.clientHeight) +
          ' pinned=' + (_cp === pin ? 1 : 0) + ' ended=' + (_cpEnded || '-');
        fetch('/api/client-log', { method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
          body: JSON.stringify({ tag: 'scroll', msg: msg.slice(0, 500) }) });
      } catch (e) { /* a recorder never breaks the thread */ }
    }, CP_RECORD_MS);
  }
  /** A call that takes the view somewhere on purpose lets go of the summary first. */
  function _cpLetGo(name) {
    return function () { _cpEnd('jump'); var i = _impl(); return i[name].apply(i, arguments); };
  }

  function _fwd(name) {
    return function () { var i = _impl(); return i[name].apply(i, arguments); };
  }
  // Calls that exist only in the current design. In classic mode they do
  // nothing: the old thread had no such hooks.
  function _modernOnly(name, dflt) {
    return function () {
      if (isClassic()) return dflt;
      return modern[name].apply(modern, arguments);
    };
  }
  // The current design's own Auto scroll setting: always its own business.
  function _modernSetting(name) {
    return function () { return modern ? modern[name].apply(modern, arguments) : false; };
  }

  window.vnClassicScroll = isClassic;
  window.ThreadScroll = {
    attach: attachActive,
    detach: function () {
      _cpEnd('closed');
      _curLog = null; _curSid = null;
      classic.detach();
      if (modern) modern.detach();
    },
    requestCollapse: _fwd('requestCollapse'),
    noteUserExpand: _fwd('noteUserExpand'),
    onSend: _cpLetGo('onSend'),
    catchUp: _cpLetGo('catchUp'),
    scrollToBottom: _cpLetGo('scrollToBottom'),
    state: _fwd('state'),
    isReading: _fwd('isReading'),
    mayAutoScroll: _fwd('mayAutoScroll'),
    mayAutoCollapse: _fwd('mayAutoCollapse'),
    atBottom: _fwd('atBottom'),
    positioned: _modernOnly('positioned'),
    noteNewContent: _modernOnly('noteNewContent'),
    holdBottom: _modernOnly('holdBottom'),
    refresh: _modernOnly('refresh'),
    followWork: _modernOnly('followWork'),   // classic already follows unless scrolled up
    // Classic scroll puts a long reply on its first line by itself; a summary
    // is then held there while the thread above it settles (_cpHold).
    landCard: function (el) {
      if (!isClassic()) return modern.landCard.apply(modern, arguments);
      if (classic.mayAutoScroll()) _cpHold(el);   // classic follows only a reader who did not scroll away
    },
    showFinalCard: function () {
      if (!isClassic()) return modern.showFinalCard.apply(modern, arguments);
      _cpHold(null);
    },
    hasNew: _modernOnly('hasNew', false),
    isLiveScroll: _modernSetting('isLiveScroll'),
    setLiveScroll: _modernSetting('setLiveScroll'),
    getDefaultLiveScroll: _modernSetting('getDefaultLiveScroll'),
    setDefaultLiveScroll: _modernSetting('setDefaultLiveScroll'),
    isClassic: isClassic,
    setClassic: setClassic,
    STATES: { LIVE: LIVE, FOLLOW: FOLLOW, READING: READING },
  };
})();
