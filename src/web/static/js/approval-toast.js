/* approval-toast.js — a notice in the app while an approval page is waiting.
 *
 * A local script (a project's release pipeline) serves an approval page and
 * announces it with POST /api/notify/approval; src/web/approval_watch.py
 * watches the page and broadcasts the open ones as `approvals_open` every few
 * seconds (socket.js hands each snapshot to sync()).  Each open approval gets
 * a small notice in the shared float stack above the composer: what is
 * waiting, "Review & approve" and "Later".
 *
 * Review & approve opens the script's OWN page over the chat (the card
 * viewer in last-card.js, framed the way an approval link on a summary is),
 * so the answer is always a tap on the real page: the notice never answers
 * for the user.  The page's address is not in the broadcast, so it is read
 * from GET /api/notify/approvals on the tap.
 *
 * The notice lives only while the snapshots keep naming its approval, like
 * the title flash in notify.js: answered anywhere (this tab, the phone, the
 * page in another window), or no snapshot within its lease, and it goes.
 * Later (and the corner x) hides that approval on this device for good: it is
 * remembered in localStorage, so a reload or another tab never shows it again.
 * A new approval has a new id and shows as usual.
 */
(function () {
  'use strict';

  var DEFAULT_LEASE_MS = 10000;
  var MAX_LEASE_MS = 60000;
  var _toasts = {};     // approval id -> element
  var LATER_KEY = 'vnApprovalLater';
  var LATER_MAX_AGE_MS = 14 * 24 * 3600 * 1000;
  var _later = _loadLater();   // approval id -> when it was hidden
  var _leaseTimer = null;

  var SHIELD = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z"/><path d="M9 12l2 2 4-4"/></svg>';

  function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function _loadLater() {
    var out = {};
    try {
      var raw = JSON.parse(localStorage.getItem(LATER_KEY) || '{}') || {};
      var now = Date.now();
      for (var k in raw) if (typeof raw[k] === 'number' && now - raw[k] < LATER_MAX_AGE_MS) out[k] = raw[k];
    } catch (e) {}
    return out;
  }

  function _saveLater() {
    try { localStorage.setItem(LATER_KEY, JSON.stringify(_later)); } catch (e) {}
  }

  // Another tab hid one: hide it here too.
  window.addEventListener('storage', function (e) {
    if (e.key !== LATER_KEY) return;
    _later = _loadLater();
    for (var id in _toasts) if (_later[id]) _remove(id);
  });

  function _layout() {
    if (typeof _updateFloatOffset === 'function') _updateFloatOffset();
    else if (typeof _layoutFloats === 'function') _layoutFloats();
  }

  function _remove(id) {
    var el = _toasts[id];
    if (!el) return;
    delete _toasts[id];
    el.classList.remove('show');
    setTimeout(function () {
      try { el.remove(); } catch (e) {}
      _layout();
    }, 250);
  }

  function _open(id, title, btn) {
    btn.disabled = true;
    fetch('/api/notify/approvals', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        var item = null, list = (j && j.open) || [];
        for (var i = 0; i < list.length; i++) if (list[i].id === id) item = list[i];
        if (!item || !item.url) {
          _remove(id);   // answered meanwhile
          if (typeof showToast === 'function') showToast('That approval was already answered.');
          return;
        }
        var lc = window.VNLastCard;
        var src = lc && typeof lc.reviewSrc === 'function' ? lc.reviewSrc(item.url) : null;
        if (src && typeof lc.openViewer === 'function') lc.openViewer(title, src, false, item.url);
        else window.open(item.url, '_blank', 'noopener');
      })
      .catch(function () {
        if (typeof showToast === 'function') showToast('Could not open the approval page.', true);
      })
      .then(function () { btn.disabled = false; });
  }

  function _show(item) {
    var id = String(item.id);
    var title = String(item.title || 'Approval');
    var el = _toasts[id];
    if (el) {
      el.querySelector('.vn-approval-toast-what').textContent = title;
      return;
    }
    el = document.createElement('div');
    el.className = 'vn-approval-toast';
    el.setAttribute('role', 'alert');
    el.dataset.approvalId = id;
    el.innerHTML =
      '<div class="vn-approval-toast-head"><span class="vn-approval-toast-icon">' + SHIELD + '</span>' +
      '<span class="vn-approval-toast-title">Waiting for your approval</span>' +
      '<button type="button" class="vn-approval-toast-x" aria-label="Later" title="Later">&times;</button></div>' +
      '<div class="vn-approval-toast-what">' + _esc(title) + '</div>' +
      '<div class="vn-approval-toast-actions">' +
      '<button type="button" class="vn-approval-toast-btn" data-act="later">Later</button>' +
      '<button type="button" class="vn-approval-toast-btn vn-approval-toast-go" data-act="review">Review &amp; approve</button>' +
      '</div>';
    el.addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('button');
      if (!b) return;
      if (b.dataset.act === 'review') { _open(id, title, b); return; }
      _later[id] = Date.now();
      _saveLater();
      _remove(id);
    });
    _toasts[id] = el;
    document.body.appendChild(el);
    _layout();
    requestAnimationFrame(function () { el.classList.add('show'); _layout(); });
  }

  // The server's current list of open approvals. Listed: shown (unless hidden
  // with Later). Not listed: answered, gone now. No snapshot within the lease:
  // gone too, so a dead socket never leaves a notice up.
  function sync(open, ttlMs) {
    open = Array.isArray(open) ? open : [];
    var listed = {}, i, id;
    for (i = 0; i < open.length; i++) {
      var item = open[i] || {};
      if (!item.id) continue;
      id = String(item.id);
      listed[id] = true;
      if (!_later[id]) _show(item);
    }
    for (id in _toasts) if (!listed[id]) _remove(id);
    var ttl = (typeof ttlMs === 'number' && ttlMs > 0) ? Math.min(ttlMs, MAX_LEASE_MS) : DEFAULT_LEASE_MS;
    clearTimeout(_leaseTimer);
    if (Object.keys(_toasts).length) _leaseTimer = setTimeout(function () { sync([], ttl); }, ttl);
  }

  window.VNApprovalToast = {
    sync: sync,
    state: function () { return { shown: Object.keys(_toasts), later: Object.keys(_later) }; },
  };
})();
