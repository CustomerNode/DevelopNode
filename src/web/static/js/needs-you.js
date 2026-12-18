/* needs-you.js — the cross-project "Needs you" queue and the brief, as data.
 *
 * No DOM.  A page that wants to draw the queue or the brief reads it here:
 *
 *   VNNeedsYou.refresh()        Promise of the queue, fetched now (shares a
 *                               request already in flight)
 *   VNNeedsYou.items()          the last queue fetched (a copy), longest wait first;
 *                               starts a background refresh when it is older than 20 s
 *   VNNeedsYou.count()          how many items that queue holds
 *   VNNeedsYou.nextAfter(sid)   the item after session *sid* in the queue (the
 *                               first item when *sid* is not in it, null when
 *                               nothing else waits)
 *   VNNeedsYou.brief(opts)      Promise of the brief; opts: {hours, since,
 *                               device, markSeen}.  markSeen records this open
 *                               AFTER the brief is read, so the brief still
 *                               covers the time since the previous open.
 *
 * The server is GET /api/needs-you, GET /api/brief and POST /api/brief/seen
 * (src/web/routes/inbox_api.py).  A server older than this file answers 404:
 * that reads as "feature absent" (an empty queue, a null brief), never as an
 * error.  A failed request keeps the last good queue.
 */
(function () {
  'use strict';

  var TTL_MS = 20000;
  var _items = [];
  var _at = 0;            // when _items was fetched (ms), 0 = never
  var _absent = false;    // the server has no such route
  var _inflight = null;

  function _copy(list) {
    return list.map(function (it) {
      var c = Object.assign({}, it);
      c.replies = Array.isArray(it.replies) ? it.replies.map(function (r) { return Object.assign({}, r); }) : [];
      return c;
    });
  }

  function refresh() {
    if (_inflight) return _inflight;
    _inflight = fetch('/api/needs-you', { credentials: 'same-origin' })
      .then(function (r) {
        if (r.status === 404) { _absent = true; return { items: [] }; }
        if (!r.ok) throw new Error('needs-you ' + r.status);
        _absent = false;
        return r.json();
      })
      .then(function (j) {
        _items = (j && Array.isArray(j.items)) ? j.items : [];
        _at = Date.now();
        return _copy(_items);
      })
      .catch(function (e) {
        // Keep the last good queue; say so once in the console only.
        if (!refresh._warned) { refresh._warned = true; console.warn('[needs-you]', e && e.message); }
        return _copy(_items);
      })
      .then(function (out) { _inflight = null; return out; });
    return _inflight;
  }

  function _fresh() {
    if (!_absent && Date.now() - _at >= TTL_MS && !_inflight) refresh();
  }

  function items() { _fresh(); return _copy(_items); }

  function count() { _fresh(); return _items.length; }

  function nextAfter(sid) {
    _fresh();
    if (!_items.length) return null;
    var i = -1;
    for (var k = 0; k < _items.length; k++) {
      if (_items[k].session_id === sid) { i = k; break; }
    }
    if (i < 0) return _copy([_items[0]])[0];
    if (_items.length === 1) return null;
    return _copy([_items[(i + 1) % _items.length]])[0];
  }

  function brief(opts) {
    opts = opts || {};
    var q = [];
    if (opts.since !== undefined && opts.since !== null) q.push('since=' + encodeURIComponent(opts.since));
    else if (opts.hours !== undefined && opts.hours !== null) q.push('hours=' + encodeURIComponent(opts.hours));
    if (opts.device) q.push('device=' + encodeURIComponent(opts.device));
    var url = '/api/brief' + (q.length ? '?' + q.join('&') : '');
    return fetch(url, { credentials: 'same-origin' })
      .then(function (r) {
        if (r.status === 404) return null;
        if (!r.ok) throw new Error('brief ' + r.status);
        return r.json();
      })
      .then(function (b) {
        if (b && opts.markSeen) {
          fetch('/api/brief/seen', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(opts.device ? { device: opts.device } : {}),
          }).catch(function () { /* the next brief starts from the older open */ });
        }
        return b;
      })
      .catch(function (e) {
        console.warn('[needs-you] brief', e && e.message);
        return null;
      });
  }

  window.VNNeedsYou = { refresh: refresh, items: items, count: count, nextAfter: nextAfter, brief: brief };
})();
