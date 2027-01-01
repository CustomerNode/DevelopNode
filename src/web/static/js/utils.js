/* utils.js — shared helper functions and premium modal system */

const _IS_MAC = /Mac|iPod|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
const _MOD = _IS_MAC ? '\u2318' : 'Ctrl';

var _pmCloseTimer = null;

// ---------------------------------------------------------------------------
// Every request names this page's own project
// ---------------------------------------------------------------------------
// The server keeps ONE current project for every open page, so a page on one
// device followed whatever another device picked last: a save or a rewind
// asked for here could land in the project the other device had just opened.
// Each same-origin /api request therefore carries this page's project in the
// X-VN-Project header, and the server answers for that project without reading
// or moving the shared one (request_project in src/web/config.py).  The value
// is read at the moment of each request, so embed mode's pinned project (its
// localStorage shim) is honoured.  A request that already names one is left
// alone, and nothing is added to another origin's requests.
(function () {
  if (typeof window.fetch !== 'function' || window._vnProjectFetch) return;
  var plain = window.fetch;
  function own(url) {
    try {
      var u = new URL(url, location.href);
      return u.origin === location.origin && u.pathname.indexOf('/api/') === 0;
    } catch (e) { return false; }
  }
  window._vnProjectFetch = true;
  window.fetch = function (input, init) {
    try {
      var url = typeof input === 'string' ? input : (input && input.url) || String(input);
      var project = own(url) ? (localStorage.getItem('activeProject') || '') : '';
      if (project) {
        var headers = new Headers((init && init.headers) || (typeof input === 'object' && input && input.headers) || {});
        if (!headers.has('X-VN-Project')) {
          headers.set('X-VN-Project', encodeURIComponent(project));
          init = Object.assign({}, init, { headers: headers });
        }
      }
    } catch (e) { /* never let the label break a request */ }
    return plain.call(this, input, init);
  };
})();

function escHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g,'&amp;')
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}

// ---------------------------------------------------------------------------
// Floating notices: ONE place, clear of the chat composer
// ---------------------------------------------------------------------------
// Every bottom-of-screen notice lives in one stack on the right, just above
// the chat composer (or 20px off the corner when no composer is on screen):
//   - #git-sync-mini       "Pulling & pushing..." (clickable)
//   - .vn-undo-toast       "Session slept · Undo" (clickable)
//   - .compose-undo-toast  "Deleted · Undo" in Compose (clickable)
//   - .vn-job-toast        "Job needs you · Relaunch / Leave it" (jobs.js)
//   - #toast               plain notices
// Notices at fixed offsets in separate corners covered the composer's Send
// button, and the clickable ones blocked it.  _layoutFloats() is the ONE
// writer of their `bottom`: it stacks whatever is showing, nearest-first in
// the order above, so two notices never overlap.  Anything that shows or
// hides one of them calls it.  If you add a new floating notice, add it to
// _floatEls() rather than giving it its own corner.
const _FLOAT_GAP = 8;
// Clearance between the bottom of the stack and the top of the composer.
// It MUST exceed the largest entry-animation travel of any float, because each
// one slides up into place from below its final `bottom` and is measurably
// lower for the length of that animation.  At 12px the git-sync indicator
// (translateY(16px)) and the compose undo toast (translateY(20px)) dipped over
// the paste / mic / Send buttons for ~350ms every time they appeared.  The
// travels are normalised to 10px in CSS; 14px keeps a positive gap through the
// whole animation.  If you raise a float's entry transform, raise this too.
const _FLOAT_CLEARANCE = 14;
// How far the stack stands off the counts row of the phone's session list
// (_floatOverList).  Only the Sync pill ever stands there, and it slides up
// 10px into place (miniSlideIn in style.css): the gap covers that travel, so
// the pill never crosses the row on its way in.
const _FLOAT_LIST_GAP = 10;
let _floatLift = 20;

function _floatEls() {
  const out = [];
  const mini = document.getElementById('git-sync-mini');
  if (mini && mini.classList.contains('show')) out.push(mini);
  document.querySelectorAll('.vn-undo-toast, .compose-undo-toast, .vn-job-toast, .vn-approval-toast, .pf-toast').forEach(e => out.push(e));
  const t = document.getElementById('toast');
  if (t && t.classList.contains('show')) out.push(t);
  return out;
}

// At phone width the session list is a full-screen layer over the chat
// (mobile.css .sidebar), and Sync is started from that list's own menu.  Its
// pill, stood above a composer the list covers and on a layer under the list,
// was drawn and never seen.  So while that list is on screen and the pill is
// showing, the stack starts from the list instead: above its counts row
// (topbar.js) when it has one, else 20px off the corner, and the pill takes the
// class that lifts it over the list (mobile.css).  With no pill showing the
// stack is where it always was, so no other notice moves.  Returns the list.
function _floatOverList(els) {
  if (!els.length || els[0].id !== 'git-sync-mini') return null;
  if (typeof window.matchMedia !== 'function' || !window.matchMedia('(max-width: 700px)').matches) return null;
  const list = document.querySelector('.sidebar');
  if (!list || list.classList.contains('collapsed') || !list.getClientRects().length) return null;
  return list;
}

function _layoutFloats() {
  const els = _floatEls();
  let y = _floatLift;
  const list = _floatOverList(els);
  if (list) {
    const foot = list.querySelector('.vn-foot-counts');
    const r = foot && foot.getClientRects().length ? foot.getBoundingClientRect() : null;
    y = r && r.height > 0 && r.top < window.innerHeight
      ? Math.max(20, Math.round(window.innerHeight - r.top + _FLOAT_LIST_GAP)) : 20;
  }
  const mini = document.getElementById('git-sync-mini');
  if (mini && mini.classList.contains('on-list') !== !!list) mini.classList.toggle('on-list', !!list);
  els.forEach(e => {
    // A float whose CSS pins it to the TOP opts out with `--vn-float: top`
    // (the phone toast, mobile.css: a capsule under the header).  Writing
    // `bottom` on it as well gave it both edges, and it stretched from the
    // header down to the composer.  It takes no slot in the stack.
    if (getComputedStyle(e).getPropertyValue('--vn-float').trim() === 'top') {
      e.style.bottom = '';
      return;
    }
    e.style.bottom = y + 'px';
    y += e.offsetHeight + _FLOAT_GAP;
  });
}

// The composer's height changes as you type, so a ResizeObserver keeps the
// lift current while it is on screen.
let _floatRO = null, _floatObserved = null;
function _updateFloatOffset() {
  const bar = document.getElementById('live-input-bar');
  let lift = 20;
  // The on-screen test is getClientRects(), NOT offsetParent.  offsetParent is
  // null for ANY position:fixed element in Blink and WebKit, and the phone
  // layout pins the composer with position:fixed (mobile.css .live-input-bar).
  // So on every phone the bar measured as "not on screen", the lift fell back
  // to 20px, and the whole stack landed squarely on the paste / mic / Send
  // buttons — the exact overlap this stack exists to prevent.  Verified in Chromium:
  // offsetParent null, lift 20, all three buttons covered; with
  // getClientRects() the lift clears the bar and nothing intersects.
  // getClientRects() is empty only for a genuinely unrendered box
  // (display:none, detached), which is the one case where there is no composer
  // to clear.  Do NOT go back to offsetParent, :visible-style checks, or
  // `bar.offsetHeight` guards that read 0 under a hidden ancestor.
  if (bar && bar.getClientRects().length) {
    const r = bar.getBoundingClientRect();
    if (r.height > 0 && r.top < window.innerHeight) {
      lift = Math.max(20, Math.round(window.innerHeight - r.top + _FLOAT_CLEARANCE));
    }
  }
  _floatLift = lift;
  document.documentElement.style.setProperty('--vn-float-bottom', lift + 'px');
  _layoutFloats();
  if (bar !== _floatObserved && typeof ResizeObserver === 'function') {
    if (_floatRO) _floatRO.disconnect();
    _floatObserved = bar;
    if (bar) {
      if (!_floatRO) _floatRO = new ResizeObserver(() => _updateFloatOffset());
      _floatRO.observe(bar);
    }
  }
  _watchFloatList();
}
window.addEventListener('resize', _updateFloatOffset);

// Nothing tells the stack when the phone's list opens or closes, or when its
// counts row is built (topbar.js builds it after the page loads, and a Sync
// still running shows its pill at once).  The list itself is watched: its class
// and its own children only, never its rows.
let _floatListMO = null;
function _watchFloatList() {
  if (_floatListMO || typeof MutationObserver !== 'function') return;
  const list = document.querySelector('.sidebar');
  if (!list) return;
  _floatListMO = new MutationObserver(() => { if (_floatEls().length) _updateFloatOffset(); });
  _floatListMO.observe(list, {attributes: true, attributeFilter: ['class'], childList: true});
}

// The home-screen app on an iPhone or iPad cannot save a file from a link: a
// followed link swaps the whole app for iOS's file viewer, so the app-wide
// rule for that app (last-card.js) takes every followed download link and
// holds the file for a second tap.  What saves a file there is the share
// sheet: its "Save to Files" asks where the file goes and its "Copy" puts the
// file on the clipboard.  iOS opens the sheet only inside a tap, never after
// a wait, so a caller needs the file in hand before the tap.
//
// vnHomeScreenApp(): this page is that app, or is shown in a frame inside it
// (the app frames its own pages in the viewer and the review windows, and a
// frame is not promised the flag its top page carries).  vnShareFile(file):
// hand the file to the share sheet; false when the sheet cannot take it, so
// the caller can fall back.  Closing the sheet without choosing is not an error.
function vnHomeScreenApp() {
  try { if (window.navigator.standalone === true) return true; } catch (e) { /* ask the top page */ }
  try { return window.top !== window && window.top.navigator.standalone === true; } catch (e) { return false; }
}
function vnShareFile(file) {
  try {
    if (typeof navigator.share !== 'function' || typeof navigator.canShare !== 'function') return false;
    if (!navigator.canShare({ files: [file] })) return false;
    navigator.share({ files: [file], title: file.name }).catch(function(err) {
      if (!err || err.name !== 'AbortError') showToast('Could not open the share sheet.', true);
    });
    return true;
  } catch (e) { return false; }
}

function showToast(msg, isError=false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'toast show' + (isError ? ' error' : '');
  _updateFloatOffset();                 // measure + place with the new text
  setTimeout(() => { t.classList.remove('show'); }, 3000);
}

// ---------------------------------------------------------------------------
// Send Behavior Preference — 'ctrl-enter' (default) or 'enter'
// ---------------------------------------------------------------------------
let sendBehavior = localStorage.getItem('sendBehavior') || 'ctrl-enter';

// Mobile phones: Enter is the natural "new line" key on a virtual keyboard,
// and modifier combos (Shift/Ctrl/Alt+Enter) are impractical on touch. Always
// treat Enter as new-line — the visible send button next to the mic handles
// submission. Match the ≤700px breakpoint used everywhere else (mobile.js).
const _MOBILE_MQ = (typeof window !== 'undefined' && window.matchMedia)
  ? window.matchMedia('(max-width: 700px)')
  : { matches: false };
function _isMobileViewport() { return !!_MOBILE_MQ.matches; }

// Touch-first device (phone/tablet with an on-screen keyboard).  This, NOT the
// viewport width, decides keyboard behaviour: Enter-to-send, the send hint and
// the iOS keyboard-dismiss send.  Width breaks both ways: a desktop window 700px or narrower (half-screen on a scaled
// laptop) ignored "Enter to send" and could send a half-typed message when
// focus left the box, and a phone in landscape (wider than 700px) got desktop
// Enter-sends.
//
// The OPERATING SYSTEM decides, not the pointer.  Pointer media queries fail
// on a Surface Pro: Chrome on a Windows
// 2-in-1 reports `pointer: coarse` and, with the Type Cover folded or its
// touchpad not counted, no fine pointer either, so a machine with a physical
// keyboard ignored "Enter to send".  So: phone/tablet OSes (iOS, iPadOS,
// Android) get Enter = new line; every desktop OS (Windows, macOS, Linux)
// always follows the user's setting.  An iPad with a trackpad keyboard counts
// as a keyboard device.  Do NOT go back to pointer media queries alone.
const _mq = (q) => (typeof window !== 'undefined' && window.matchMedia)
  ? window.matchMedia(q) : { matches: false };
const _FINE_ANY_MQ = _mq('(any-pointer: fine)');
function _isTouchKeyboard() {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  if (/Android|iPhone|iPod/i.test(ua)) return true;
  // A desktop OS always follows the setting, whatever else it reports.
  if (/Windows|CrOS|X11|Linux/.test(ua)) return false;
  if (navigator.userAgentData && navigator.userAgentData.mobile === true) return true;
  // iPadOS reports a Mac user agent; touch points give it away.
  const iPad = /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  if (iPad) return !_FINE_ANY_MQ.matches;
  return false;
}

// ---------------------------------------------------------------------------
// iOS "keyboard-dismiss = send" detection
// ---------------------------------------------------------------------------
// Tapping the iPhone keyboard's Done / dismiss-chevron (the button that feels
// like a "send/confirm check") fires a blur on the focused textarea — but so
// does tapping anywhere else on the page.  We need to distinguish the two so
// only the keyboard-dismiss case auto-sends; tapping away should NOT commit
// a half-typed message.
//
// Trick: the keyboard is system UI, so tapping its Done chevron does NOT
// generate any pointerdown/touchstart event on the document.  Any page-tap
// blur, in contrast, is preceded by a pointerdown within a few ms.  We stamp
// the last pointer time globally (capture-phase, so we see it before any
// stopPropagation), and the blur handler asks "was there a page tap recently?"
// If not — keyboard dismissed itself → treat as send.
let _lastPagePointerTs = 0;
if (typeof document !== 'undefined') {
  const _stamp = () => { _lastPagePointerTs = Date.now(); };
  // pointerdown covers iOS 13+ Safari; touchstart is the pre-pointer-events
  // fallback and is harmless on modern browsers (both fire, stamp is idempotent).
  document.addEventListener('pointerdown', _stamp, { capture: true, passive: true });
  document.addEventListener('touchstart',  _stamp, { capture: true, passive: true });
  document.addEventListener('mousedown',   _stamp, { capture: true, passive: true });
}

/**
 * Returns true if a just-fired blur on a composer textarea was caused by the
 * user tapping the iOS keyboard's own dismiss button (Done / chevron-down),
 * as opposed to tapping somewhere else on the page. Desktop always returns
 * false — no virtual keyboard, no "dismiss" gesture to interpret as send.
 *
 * Call from an inline `onblur=""` on the textarea. Requires nothing else.
 */
function _wasKeyboardDismissBlur() {
  if (!_isTouchKeyboard()) return false;
  // 250ms window: real page taps land well under 50ms before the blur; the
  // buffer absorbs any browser scheduling jitter without opening the door to
  // "user tapped a second ago, then keyboard closed on its own" false-sends.
  return (Date.now() - _lastPagePointerTs) > 250;
}

/** Returns true if the keyboard event should trigger a send based on preference */
function _shouldSend(e) {
  if (e.key !== 'Enter') return false;
  if (_isTouchKeyboard()) return false;    // touch: Enter is always new-line, use the send button
  if (sendBehavior === 'enter') return !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey;
  return e.ctrlKey || e.shiftKey || e.altKey || e.metaKey;
}

// ---------------------------------------------------------------------------
// Auto-resize textarea — grows with content up to CSS max-height, then scrolls
// ---------------------------------------------------------------------------
const _TEXTAREA_MAX_PX = 300; // must match .live-textarea max-height in CSS

/** Resize a textarea to fit its content (up to max-height), then overflow-scroll */
function _autoResizeTextarea(ta) {
  if (!ta) return;
  ta.style.height = 'auto';                       // shrink to content first
  const scrollH = ta.scrollHeight;
  ta.style.height = Math.min(scrollH, _TEXTAREA_MAX_PX) + 'px';
  ta.style.overflowY = scrollH > _TEXTAREA_MAX_PX ? 'auto' : 'hidden';
}

/** Reset a textarea back to its default collapsed height */
function _resetTextareaHeight(ta) {
  if (!ta) return;
  ta.style.height = '';
  ta.style.overflowY = '';
}

/** Attach auto-resize listener to a textarea (safe to call multiple times) */
function _initAutoResize(ta) {
  if (!ta || ta._autoResizeBound) return;
  ta._autoResizeBound = true;
  ta.style.overflowY = 'hidden';                  // start with no scrollbar
  ta.addEventListener('input', () => _autoResizeTextarea(ta));
  // If textarea already has content (e.g. prefilled), resize immediately
  if (ta.value) _autoResizeTextarea(ta);
}

/** Returns HTML for the current send hint + toggle button */
function _sendHint() {
  // On mobile the Enter key always inserts a newline; sending is done via the
  // send button that appears next to the mic. The keyboard-shortcut toggle
  // below is desktop-only, so suppress the hint (and the toggle) on phones.
  if (_isTouchKeyboard()) return '';
  const full = sendBehavior === 'enter' ? `Enter to send · ${_MOD}+Enter, Shift+Enter, or Alt+Enter for new line` : `${_MOD}+Enter, Shift+Enter, or Alt+Enter to send`;
  // The bar shows the short form; the full list of shortcuts is the tooltip.
  const text = '<span title="' + full + '">' + (sendBehavior === 'enter' ? 'Enter to send' : `${_MOD}+Enter to send`) + '</span>';
  return text + '<span class="send-hint-btn" onclick="_toggleSendBehavior(event)" title="Change send shortcut">'
    + '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">'
    + '<polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/>'
    + '<polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>'
    + '</svg></span>';
}

/** Set the send behavior ('enter' | 'ctrl-enter') everywhere it is kept.
 *  The ONE way to change it: the server copy is restored on every reconnect
 *  (ui_prefs_loaded in socket.js), so a change saved only to localStorage
 *  is undone by the next reconnect. */
function _setSendBehavior(value) {
  sendBehavior = value === 'enter' ? 'enter' : 'ctrl-enter';
  localStorage.setItem('sendBehavior', sendBehavior);
  if (typeof socket !== 'undefined' && socket.connected) {
    socket.emit('set_ui_prefs', { sendBehavior: sendBehavior });
  }
  _refreshSendHints();
}

/** Toggle send behavior between ctrl-enter and enter */
function _toggleSendBehavior(e) {
  if (e) e.stopPropagation();
  _setSendBehavior(sendBehavior === 'enter' ? 'ctrl-enter' : 'enter');
  showToast('Send: ' + (sendBehavior === 'enter' ? 'Enter to send' : _MOD + '+Enter to send'));
}

/** Refresh all visible send-hint labels */
function _refreshSendHints() {
  document.querySelectorAll('.send-hint').forEach(el => {
    el.innerHTML = _sendHint();
  });
}

// ---------------------------------------------------------------------------
// Premium Modal System — replaces browser confirm/alert/prompt
// ---------------------------------------------------------------------------

/**
 * Show a premium alert modal. Returns a Promise that resolves when dismissed.
 * @param {string} title - Modal title
 * @param {string} message - Body text (supports HTML)
 * @param {object} opts - Optional: { icon, buttonText }
 */
function showAlert(title, message, opts = {}) {
  return new Promise(resolve => {
    if (_pmCloseTimer) { clearTimeout(_pmCloseTimer); _pmCloseTimer = null; }
    const overlay = document.getElementById('pm-overlay');
    const icon = opts.icon || '';
    const btnText = opts.buttonText || 'OK';

    overlay.innerHTML = `
      <div class="pm-card pm-enter">
        ${icon ? '<div class="pm-icon">' + icon + '</div>' : ''}
        <h2 class="pm-title">${escHtml(title)}</h2>
        <div class="pm-body">${message}</div>
        <div class="pm-actions">
          <button class="pm-btn pm-btn-primary" id="pm-ok">${escHtml(btnText)}</button>
        </div>
      </div>`;
    overlay.classList.add('show');
    requestAnimationFrame(() => overlay.querySelector('.pm-card').classList.remove('pm-enter'));

    const close = () => { _closePm(); resolve(); };
    document.getElementById('pm-ok').onclick = close;
    overlay.onclick = e => { if (e.target === overlay) close(); };
    document.getElementById('pm-ok').focus();
  });
}

/**
 * Show a premium confirm modal. Returns a Promise<boolean>.
 * @param {string} title - Modal title
 * @param {string} message - Body text (supports HTML)
 * @param {object} opts - Optional: { icon, confirmText, cancelText, danger }
 */
function showConfirm(title, message, opts = {}) {
  return new Promise(resolve => {
    if (_pmCloseTimer) { clearTimeout(_pmCloseTimer); _pmCloseTimer = null; }
    const overlay = document.getElementById('pm-overlay');
    const icon = opts.icon || '';
    const confirmText = opts.confirmText || 'Confirm';
    const cancelText = opts.cancelText || 'Cancel';
    const dangerClass = opts.danger ? ' pm-btn-danger' : ' pm-btn-primary';

    overlay.innerHTML = `
      <div class="pm-card pm-enter">
        ${icon ? '<div class="pm-icon">' + icon + '</div>' : ''}
        <h2 class="pm-title">${escHtml(title)}</h2>
        <div class="pm-body">${message}</div>
        <div class="pm-actions">
          <button class="pm-btn pm-btn-secondary" id="pm-cancel">${escHtml(cancelText)}</button>
          <button class="pm-btn${dangerClass}" id="pm-confirm">${escHtml(confirmText)}</button>
        </div>
      </div>`;
    overlay.classList.add('show');
    requestAnimationFrame(() => overlay.querySelector('.pm-card').classList.remove('pm-enter'));

    const close = (val) => { _closePm(); resolve(val); };
    document.getElementById('pm-confirm').onclick = () => close(true);
    document.getElementById('pm-cancel').onclick = () => close(false);
    overlay.onclick = e => { if (e.target === overlay) close(false); };
    document.getElementById('pm-confirm').focus();
  });
}

/**
 * Show a premium prompt modal. Returns a Promise<string|null>.
 * @param {string} title - Modal title
 * @param {string} message - Body text
 * @param {object} opts - Optional: { icon, placeholder, value, confirmText, cancelText }
 */
function showPrompt(title, message, opts = {}) {
  return new Promise(resolve => {
    if (_pmCloseTimer) { clearTimeout(_pmCloseTimer); _pmCloseTimer = null; }
    const overlay = document.getElementById('pm-overlay');
    const icon = opts.icon || '';
    const placeholder = opts.placeholder || '';
    const value = opts.value || '';
    const confirmText = opts.confirmText || 'OK';
    const cancelText = opts.cancelText || 'Cancel';

    overlay.innerHTML = `
      <div class="pm-card pm-enter">
        ${icon ? '<div class="pm-icon">' + icon + '</div>' : ''}
        <h2 class="pm-title">${escHtml(title)}</h2>
        <div class="pm-body">${message}</div>
        <input class="pm-input" id="pm-input" type="text"
               placeholder="${escHtml(placeholder)}" value="${escHtml(value)}"
               autocomplete="off" spellcheck="false">
        <div class="pm-actions">
          <button class="pm-btn pm-btn-secondary" id="pm-cancel">${escHtml(cancelText)}</button>
          <button class="pm-btn pm-btn-primary" id="pm-confirm">${escHtml(confirmText)}</button>
        </div>
      </div>`;
    overlay.classList.add('show');
    requestAnimationFrame(() => overlay.querySelector('.pm-card').classList.remove('pm-enter'));

    const input = document.getElementById('pm-input');
    const close = (val) => { _closePm(); resolve(val); };
    document.getElementById('pm-confirm').onclick = () => close(input.value);
    document.getElementById('pm-cancel').onclick = () => close(null);
    overlay.onclick = e => { if (e.target === overlay) close(null); };
    input.onkeydown = e => { if (e.key === 'Enter') close(input.value); if (e.key === 'Escape') close(null); };
    input.focus();
    input.select();
  });
}

function _closePm() {
  const overlay = document.getElementById('pm-overlay');
  const card = overlay.querySelector('.pm-card');
  if (card) card.classList.add('pm-exit');
  if (_pmCloseTimer) clearTimeout(_pmCloseTimer);
  _pmCloseTimer = setTimeout(() => { overlay.classList.remove('show'); overlay.innerHTML = ''; _pmCloseTimer = null; }, 150);
}
