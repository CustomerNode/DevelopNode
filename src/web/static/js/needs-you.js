/* needs-you.js — the cross-project "Needs you" queue and the brief, as data.
 *
 * No DOM.  A page that wants to draw the queue or the brief reads it here:
 *
 *   VNNeedsYou.refresh()        Promise of the queue, fetched now (shares a
 *                               request already in flight)
 *   VNNeedsYou.items()          the last queue fetched (a copy), longest wait first;
 *                               starts a background refresh when it is older than 20 s
 *   VNNeedsYou.count()          how many items that queue holds
 *   VNNeedsYou.failed()         true when the last refresh got no answer, so an
 *                               empty queue does not mean nothing waits
 *   VNNeedsYou.nextAfter(sid)   the item after session *sid* in the queue (the
 *                               first item when *sid* is not in it, null when
 *                               nothing else waits)
 *   VNNeedsYou.brief(opts)      Promise of the brief; opts: {hours, since,
 *                               device, markSeen}.  markSeen records this open
 *                               AFTER the brief is read, so the brief still
 *                               covers the time since the previous open.
 *
 * The server is GET /api/needs-you, GET /api/brief and POST /api/brief/seen
 * (src/web/routes/inbox_api.py).  A server older than this file answers 404
 * (the page's files are newer than the running server after every Update until
 * it restarts).  The queue is then built from the older GET /api/feed of every
 * project, never read as empty: "nothing waits" may only come from an answer.
 * A null brief means the server has none.  A failed request keeps the last
 * good queue, and failed() is true until one succeeds.
 */
(function () {
  'use strict';

  var TTL_MS = 20000;
  var _items = [];
  var _at = 0;            // when _items was fetched (ms), 0 = never
  var _failed = false;    // the last refresh got no answer
  var _inflight = null;

  function _copy(list) {
    return list.map(function (it) {
      var c = Object.assign({}, it);
      c.replies = Array.isArray(it.replies) ? it.replies.map(function (r) { return Object.assign({}, r); }) : [];
      return c;
    });
  }

  function _json(url) {
    return fetch(url, { credentials: 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error(url.split('?')[0] + ' ' + r.status);
      return r.json();
    });
  }

  function _projectName(p) {
    var parts = String(p.display || '').split(/[\\/]/).filter(Boolean);
    return String(p.custom_name || '').trim() || parts[parts.length - 1] || p.encoded;
  }

  /** A /api/feed item in the shape /api/needs-you gives (src/web/needs_you.py _needs_item). */
  function _fromFeed(it, p) {
    var needs = (it.card && it.card.needs) || {};
    var live = it.verb === 'approve';     // an open prompt: answered inside the session
    var replies = live || !Array.isArray(needs.replies) ? [] : needs.replies.filter(function (r) {
      return r && (r.label || r.reply);
    }).slice(0, 4).map(function (r) {
      return { key: String(r.key || ''), label: String(r.label || r.reply), reply: String(r.reply || r.label),
        recommended: r.recommended === true };
    });
    return { session_id: it.session_id, project: p.encoded, project_name: _projectName(p),
      title: it.name || it.title || '', verb: it.verb,
      kind: live ? 'permission' : (it.verb === 'decide' && needs.kind === 'approve' ? 'approve' : it.verb),
      ask: live ? 'A permission is waiting for your OK' : String(it.line || it.headline || ''),
      waiting_since: Number(it.ts) || Date.now() / 1000, replies: replies, pinned: false };
  }

  /** The queue from a server without /api/needs-you: every project's feed. */
  function _olderServer() {
    return _json('/api/projects').then(function (projects) {
      var lost = null;
      return Promise.all(projects.map(function (p) {
        return _json('/api/feed?project=' + encodeURIComponent(p.encoded)).then(function (d) {
          return (d.items || []).filter(function (it) { return it.group === 'needs'; })
            .map(function (it) { return _fromFeed(it, p); });
        }).catch(function (e) { lost = e; return []; });
      })).then(function (lists) {
        var all = [].concat.apply([], lists);
        // With a project unread, an empty list would claim what nobody checked.
        if (lost && !all.length) throw lost;
        all.sort(function (a, b) { return a.waiting_since - b.waiting_since; });
        return { items: all };
      });
    });
  }

  function refresh() {
    if (_inflight) return _inflight;
    _inflight = fetch('/api/needs-you', { credentials: 'same-origin' })
      .then(function (r) {
        if (r.status === 404) return _olderServer();
        if (!r.ok) throw new Error('needs-you ' + r.status);
        return r.json();
      })
      .then(function (j) {
        _items = (j && Array.isArray(j.items)) ? j.items : [];
        _at = Date.now();
        _failed = false;
        return _copy(_items);
      })
      .catch(function (e) {
        _failed = true;
        // Keep the last good queue; say so once in the console only.
        if (!refresh._warned) { refresh._warned = true; console.warn('[needs-you]', e && e.message); }
        return _copy(_items);
      })
      .then(function (out) { _inflight = null; return out; });
    return _inflight;
  }

  function _fresh() {
    if (Date.now() - _at >= TTL_MS && !_inflight) refresh();
  }

  function items() { _fresh(); return _copy(_items); }

  function count() { _fresh(); return _items.length; }

  function failed() { return _failed; }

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

  window.VNNeedsYou = { refresh: refresh, items: items, count: count, failed: failed, nextAfter: nextAfter, brief: brief };
})();
