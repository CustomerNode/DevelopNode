/* jobs.js — Durable Jobs on the client.
 *
 * Invisible unless a person is needed.  The supervisor in the Session Engine
 * (src/engine/job_supervisor.py) relaunches a dead job by itself and shows nothing
 * here.  Only two states reach the browser:
 *
 *   job_needs_person   the job stopped past an irreversible step, died three
 *                      times with no progress, or failed outright.  Every open
 *                      tab (the phone included) gets a card in the shared float
 *                      stack above the composer with the reason and two
 *                      buttons, Relaunch and Leave it, and the same attention
 *                      ping a stalled session gets (VNNotify.attention).
 *                      Relaunch past a step that cannot be undone asks once
 *                      more, naming the step (_relaunch).
 *   job_registry_error the registry file cannot be read.  A plain error toast.
 *
 * The job list and each log tail live under System → Durable Jobs for
 * diagnosis (openDurableJobs); nothing surfaces them unprompted.
 *
 * The card is a float: it is placed by _layoutFloats() in utils.js like every
 * other bottom-of-screen notice, so it never covers the composer's buttons.
 */
(function () {
  'use strict';

  var _cards = {};   // job_id -> element

  function _pct(p) {
    if (!p || p.pct === null || p.pct === undefined) return '';
    return Math.round(p.pct) + '%';
  }

  function _layout() {
    if (typeof _updateFloatOffset === 'function') _updateFloatOffset();
    else if (typeof _layoutFloats === 'function') _layoutFloats();
  }

  function _post(url, body) {
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; }); });
  }

  // The second question before a job is relaunched past a step that cannot
  // be undone.  It names the job and the step, as text, never as markup.
  // Resolves true only on a yes; a page with no way to ask answers no.
  function _askPastStep(name, step, seen) {
    var passed = seen === false
      ? 'may have passed a step that cannot be undone (its log cannot be read):'
      : 'already passed a step that cannot be undone:';
    var after = 'Relaunching runs the job\'s command again, so that step can happen a second time.';
    if (typeof showConfirm === 'function') {
      return showConfirm('Relaunch past this step?',
        '<p><strong>' + _esc(name) + '</strong> ' + passed + '</p><p><code>' + _esc(step) + '</code></p><p>' + after + '</p>',
        { danger: true, confirmText: 'Relaunch anyway', cancelText: 'Cancel' });
    }
    if (typeof window.confirm === 'function') {
      return Promise.resolve(window.confirm(name + ' ' + passed + '\n\n' + step + '\n\n' + after));
    }
    return Promise.resolve(false);
  }

  // A person's relaunch.  The server does not relaunch a job past a step
  // that cannot be undone on the first ask: it answers with the step's name.
  // The person is then asked once more with that name in front of them, and
  // only a yes sends the relaunch again, carrying the name they were shown.
  // The answer has `asked` when the question was put and `cancelled` on a no.
  function _relaunch(jobId, name) {
    var url = '/api/jobs/' + encodeURIComponent(jobId) + '/relaunch';
    return _post(url).then(function (j) {
      if (!j || !j.needs_confirm) return j || {};
      return _askPastStep(name || jobId, j.step || '', j.step_seen).then(function (yes) {
        if (!yes) return { ok: false, asked: true, cancelled: true };
        return _post(url, { past_step: j.step }).then(function (k) { k.asked = true; return k; });
      });
    });
  }

  function _dismiss(jobId) {
    var el = _cards[jobId];
    if (!el) return;
    delete _cards[jobId];
    if (_needsCount !== null) _loadNeedsCount();   // an answered card changes the homepage count
    el.classList.remove('show');
    setTimeout(function () {
      try { el.remove(); } catch (e) {}
      _layout();
    }, 250);
  }

  // The session that launched a job: {session: {session_id, project, title},
  // project_name}, or null when it cannot be told (or the server predates
  // the lookup).
  function lookupSession(jobId) {
    return fetch('/api/jobs/' + encodeURIComponent(jobId) + '/session')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { return j && j.ok ? j : null; })
      .catch(function () { return null; });
  }

  // Open a session in its own project, switching to that project first.
  async function openSession(project, sid) {
    if (!sid) return;
    try {
      var current = null;
      try { current = localStorage.getItem('activeProject'); } catch (e) { /* no storage */ }
      if (project && typeof setProject === 'function' && current !== project) await setProject(project);
    } catch (e) { /* open it in the project on screen */ }
    if (typeof setViewMode === 'function') setViewMode('sessions');
    if (typeof openInGUI === 'function') openInGUI(sid);
  }

  // The needs-person card: where it came from, reason, progress,
  // Open session, Relaunch, Leave it.
  function showCard(data) {
    data = data || {};
    var jobId = data.job_id || '';
    if (!jobId) return null;
    if (_cards[jobId]) _dismiss(jobId);

    var el = document.createElement('div');
    el.className = 'vn-job-toast';
    el.setAttribute('data-job-id', jobId);
    el.setAttribute('data-vn-where', '1');   // drawn by a copy that names where it came from
    el.setAttribute('data-vn-ask', '1');     // and by a copy whose Relaunch asks before a step is repeated

    var head = document.createElement('div');
    head.className = 'vn-job-toast-head';
    var title = document.createElement('span');
    title.className = 'vn-job-toast-title';
    title.textContent = (data.state === 'failed' ? 'Job failed: ' : 'Job needs you: ') + (data.name || jobId);
    head.appendChild(title);
    var pct = _pct(data.progress);
    if (pct) {
      var badge = document.createElement('span');
      badge.className = 'vn-job-toast-pct';
      badge.textContent = pct;
      head.appendChild(badge);
    }
    el.appendChild(head);

    // Where it came from: the project and the session that launched it.
    // The push names the project; the session is looked up (older records
    // carry none, so the server finds it in the transcripts).
    var where = document.createElement('div');
    where.className = 'vn-job-toast-where';
    // Styled here too: a tab that loaded this file live keeps its old stylesheet.
    where.style.cssText = 'font-size:var(--fs-sm);opacity:.9;margin-bottom:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
    where.textContent = data.project ? data.project : '';
    if (!data.project) where.hidden = true;
    el.appendChild(where);

    var reason = document.createElement('div');
    reason.className = 'vn-job-toast-reason';
    reason.textContent = data.reason || '';
    el.appendChild(reason);

    var row = document.createElement('div');
    row.className = 'vn-job-toast-actions';
    var relaunch = document.createElement('button');
    relaunch.type = 'button';
    relaunch.className = 'vn-job-toast-btn vn-job-relaunch';
    relaunch.textContent = 'Relaunch';
    var leave = document.createElement('button');
    leave.type = 'button';
    leave.className = 'vn-job-toast-btn vn-job-leave';
    leave.textContent = 'Leave it';
    var open = document.createElement('button');
    open.type = 'button';
    open.className = 'vn-job-toast-btn vn-job-open';
    open.textContent = 'Open session';
    open.hidden = true;
    row.appendChild(open);
    row.appendChild(relaunch);
    row.appendChild(leave);
    el.appendChild(row);

    var _session = null;
    // The failure notice carries its session; an older server's does not,
    // so it is looked up.
    var known = data.session && data.session.session_id
      ? Promise.resolve({ ok: true, session: data.session, project_name: data.project || '' })
      : lookupSession(jobId);
    known.then(function (s) {
      if (!s || !s.session) return;
      _session = s.session;
      var parts = [];
      if (data.project || s.project_name) parts.push(data.project || s.project_name);
      parts.push(s.session.title || 'Untitled session');
      where.textContent = parts.join(' · ');
      where.hidden = false;
      open.hidden = false;
      _layout();
    });
    open.addEventListener('click', function (ev) {
      ev.stopPropagation();
      if (_session) openSession(_session.project, _session.session_id);
    });

    relaunch.addEventListener('click', function (ev) {
      ev.stopPropagation();
      relaunch.disabled = leave.disabled = true;
      _relaunch(jobId, data.name).then(function (j) {
        if (j.cancelled) {               // the person said no: the card stays as it was
          relaunch.disabled = leave.disabled = false;
          return;
        }
        if (typeof showToast === 'function') showToast(j.ok ? 'Relaunched ' + (data.name || jobId) : 'Relaunch failed: ' + (j.error || j._status), !j.ok);
        _dismiss(jobId);
      }).catch(function (e) {
        relaunch.disabled = leave.disabled = false;
        if (typeof showToast === 'function') showToast('Relaunch failed: ' + e.message, true);
      });
    });
    leave.addEventListener('click', function (ev) {
      ev.stopPropagation();
      relaunch.disabled = leave.disabled = true;
      _post('/api/jobs/' + encodeURIComponent(jobId) + '/leave').then(function () { _dismiss(jobId); })
        .catch(function () { _dismiss(jobId); });
    });

    document.body.appendChild(el);
    _cards[jobId] = el;
    _layout();
    requestAnimationFrame(function () { el.classList.add('show'); });
    return el;
  }

  // How many jobs need a person (needs_person or failed), for the homepage
  // strip (toolbar.js _hpStatusStrip).  Read from /api/jobs on first ask, and
  // after that re-read when a job_needs_person push arrives or a card is
  // answered.  Never fetched until something asks (no cost off the homepage).
  // null = not read yet.
  var _needsCount = null;
  var _needsLoading = false;
  function _loadNeedsCount() {
    if (_needsLoading) return;
    _needsLoading = true;
    fetch('/api/jobs').then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      var jobs = (j && j.ok && Array.isArray(j.jobs)) ? j.jobs : [];
      // A job the person dismissed (Leave it) no longer needs them.
      _needsCount = jobs.filter(function (x) { return x && !x.acknowledged && (x.state === 'needs_person' || x.state === 'failed'); }).length;
    }).catch(function () { _needsCount = 0; }).then(function () {
      _needsLoading = false;
      if (typeof viewMode !== 'undefined' && viewMode === 'homepage'
          && typeof _updateHomepageStats === 'function') _updateHomepageStats();
    });
  }
  function needsPersonCount() {
    if (_needsCount === null) _loadNeedsCount();
    return _needsCount || 0;
  }

  // Socket handlers (wired from socket.js).
  function onNeedsPerson(data) {
    data = data || {};
    showCard(data);
    if (_needsCount !== null) _loadNeedsCount();   // only once something has asked for it
    try {
      if (window.VNNotify && typeof window.VNNotify.attention === 'function') {
        window.VNNotify.attention({
          sessionId: 'job:' + (data.job_id || ''),
          sessionName: data.name || 'A job',
          title: data.state === 'failed' ? 'Job failed' : 'Job needs you',
          body: (data.name || 'A job') + ': ' + (data.reason || 'needs a decision'),
        });
      }
    } catch (e) { /* notify failures never break the card */ }
  }

  function onRegistryError(data) {
    data = data || {};
    if (typeof showToast === 'function') showToast('Durable Jobs registry unreadable: ' + (data.error || data.path || ''), true);
  }

  // ── System → Durable Jobs ────────────────────────────────────────────
  function _esc(s) {
    return String(s === undefined || s === null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function _ago(ts) {
    if (!ts) return '';
    var s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (s < 90) return s + 's ago';
    if (s < 5400) return Math.round(s / 60) + ' min ago';
    if (s < 172800) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' d ago';
  }

  function _num(n) {
    return (typeof n === 'number' && isFinite(n)) ? n.toLocaleString('en-US') : '';
  }

  function _ran(s) {
    if (s < 90) return Math.round(s) + ' s';
    if (s < 5400) return Math.round(s / 60) + ' min';
    return (Math.round(s / 360) / 10) + ' h';
  }

  // What a job's own result line reported, and how long it ran: plain text
  // for the row's small line.  A job without a result line adds only the time.
  function _measures(j) {
    // A job still running has no ending yet: counts kept from the launch
    // before it are not this launch's, so nothing is shown until it ends.
    if (j.state === 'running' || j.state === 'relaunched') return '';
    var r = j.result || {}, out = [];
    if (typeof r.processed === 'number') {
      out.push(_num(r.processed) + (typeof r.requested === 'number' ? ' of ' + _num(r.requested) : '') + ' processed');
    }
    if (r.errors) out.push(_num(r.errors) + (r.errors === 1 ? ' error' : ' errors'));
    if (typeof r.remaining === 'number') out.push(_num(r.remaining) + ' remaining');
    if (typeof r.cost_usd === 'number') out.push('$' + r.cost_usd.toFixed(2));
    if (typeof r.calls === 'number') out.push(_num(r.calls) + (r.calls === 1 ? ' call' : ' calls'));
    if (typeof r.tokens === 'number') out.push(_num(r.tokens) + ' tokens');
    if (typeof j.run_seconds === 'number' && j.run_seconds > 0) out.push('ran ' + _ran(j.run_seconds));
    return out.join(' \u00b7 ');
  }

  function jobRowHtml(j) {
    var p = j.progress_value || {};
    var pct = _pct(p);
    var bar = pct ? '<div class="vn-job-bar"><div class="vn-job-bar-fill" style="width:' + Math.round(p.pct) + '%"></div></div>' : '';
    var meta = [];
    if (pct) meta.push('<span class="vn-job-pct">' + pct + '</span>' + (p.text ? ' <span class="vn-job-ptext">' + _esc(p.text) + '</span>' : ''));
    if (j.last_seen_alive) meta.push('seen ' + _ago(j.last_seen_alive));
    if (j.relaunch_count) meta.push('relaunched ' + j.relaunch_count + '×');
    var measures = _measures(j);
    if (measures) meta.push(_esc(measures));
    if (j.project) meta.push(_esc(j.project));
    return '<div class="vn-job-row" data-job-id="' + _esc(j.id) + '">' +
      '<div class="vn-job-row-head"><span class="vn-job-state vn-job-state-' + _esc(j.state) + '">' + _esc(j.state.replace('_', ' ')) + '</span>' +
      '<span class="vn-job-name">' + _esc(j.name || j.id) + '</span></div>' +
      (j.reason ? '<div class="vn-job-reason">' + _esc(j.reason) + '</div>' : '') +
      bar + '<div class="vn-job-meta">' + meta.join(' · ') + '</div>' +
      '<div class="vn-job-cmd">' + _esc(j.command) + '</div>' +
      '<div class="vn-job-actions"><button type="button" class="vn-job-log-btn">Log</button>' +
      '<button type="button" class="vn-job-open-btn">Open session</button>' +
      (j.state !== 'finished' ? '<button type="button" class="vn-job-relaunch-btn">Relaunch</button>' : '') +
      '</div><pre class="vn-job-log" hidden></pre></div>';
  }

  function renderList(container, jobs) {
    if (Array.isArray(jobs)) {   // the list already read: keep the homepage count in step
      // A job the person dismissed (Leave it) no longer needs them.
      _needsCount = jobs.filter(function (x) { return x && !x.acknowledged && (x.state === 'needs_person' || x.state === 'failed'); }).length;
    }
    if (!jobs || !jobs.length) {
      container.innerHTML = '<div class="vn-job-empty">No durable jobs registered on this machine. The run-detached skill registers one for every long job it launches.</div>';
      return;
    }
    container.innerHTML = jobs.map(jobRowHtml).join('');
  }

  async function openDurableJobs() {
    var overlay = document.getElementById('pm-overlay');
    if (!overlay) return;
    // A dialog that just closed empties this window a moment later: stop
    // that, or the list opened right after an answer would be wiped.
    if (typeof _pmCloseTimer !== 'undefined' && _pmCloseTimer) { clearTimeout(_pmCloseTimer); _pmCloseTimer = null; }
    overlay.innerHTML = '<div class="pm-card pm-enter" style="max-width:640px;"><h2 class="pm-title">Durable Jobs</h2>' +
      '<div class="pm-body"><div class="vn-job-intro">Long jobs launched through VibeNode. They come back by themselves after a restart; one asks for you only when it cannot decide alone.</div>' +
      '<div id="vn-job-list"><span class="spinner"></span> Loading…</div></div>' +
      '<div class="pm-actions"><button type="button" onclick="if(typeof _closePm===\'function\')_closePm()">Close</button></div></div>';
    overlay.classList.add('show');
    requestAnimationFrame(function () { var c = overlay.querySelector('.pm-card'); if (c) c.classList.remove('pm-enter'); });
    overlay.onclick = function (e) { if (e.target === overlay && typeof _closePm === 'function') _closePm(); };
    var list = overlay.querySelector('#vn-job-list');
    list.addEventListener('click', function (e) {
      var row = e.target.closest('.vn-job-row');
      if (!row) return;
      var id = row.getAttribute('data-job-id');
      if (e.target.classList.contains('vn-job-log-btn')) {
        var pre = row.querySelector('.vn-job-log');
        if (!pre.hidden) { pre.hidden = true; return; }
        pre.hidden = false;
        pre.textContent = 'Loading…';
        fetch('/api/jobs/' + encodeURIComponent(id) + '/log').then(function (r) { return r.json(); })
          .then(function (j) { pre.textContent = (j.path ? j.path + '\n\n' : '') + (j.tail || '(empty)'); })
          .catch(function (err) { pre.textContent = 'Could not read the log: ' + err.message; });
      } else if (e.target.classList.contains('vn-job-open-btn')) {
        var btn = e.target;
        btn.disabled = true;
        lookupSession(id).then(function (s) {
          btn.disabled = false;
          if (!s || !s.session) {
            if (typeof showToast === 'function') showToast('Could not tell which session launched this job', true);
            return;
          }
          if (typeof _closePm === 'function') _closePm();
          openSession(s.session.project, s.session.session_id);
        });
      } else if (e.target.classList.contains('vn-job-relaunch-btn')) {
        e.target.disabled = true;
        var named = row.querySelector('.vn-job-name');
        _relaunch(id, named ? named.textContent : id).then(function (j) {
          if (!j.cancelled && typeof showToast === 'function') showToast(j.ok ? 'Relaunched' : 'Relaunch failed: ' + (j.error || ''), !j.ok);
          // The second question took this window's place: open the list again.
          return j.asked ? openDurableJobs() : refresh();
        });
      }
    });
    async function refresh() {
      try {
        var r = await fetch('/api/jobs');
        var j = await r.json();
        if (!j.ok) { list.innerHTML = '<div class="vn-job-empty">' + _esc(j.error || 'Could not read the registry') + '</div>'; return; }
        renderList(list, j.jobs);
      } catch (e) {
        list.innerHTML = '<div class="vn-job-empty">' + _esc(e.message) + '</div>';
      }
    }
    await refresh();
  }

  // A notice drawn by an older copy of this file (a tab open across an
  // update) has no project or session line, or a Relaunch button that does
  // not ask before a step is repeated: draw it again with this copy.
  function upgradeCards() {
    document.querySelectorAll('.vn-job-toast:not([data-vn-ask])').forEach(function (old) {
      var id = old.getAttribute('data-job-id');
      if (!id) return;
      fetch('/api/jobs/' + encodeURIComponent(id)).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
        var rec = j && j.ok && j.job;
        if (!old.isConnected) return;
        try { old.remove(); } catch (e) {}
        if (!rec || rec.acknowledged || (rec.state !== 'failed' && rec.state !== 'needs_person')) { _layout(); return; }
        var card = showCard({ job_id: rec.id, name: rec.name, state: rec.state, reason: rec.reason,
                              progress: rec.progress_value, project: rec.project, session_id: rec.session_id });
        if (card) card.classList.add('show');
      }).catch(function () { /* the old notice stays */ });
    });
  }

  window.VNJobs = { showCard: showCard, onNeedsPerson: onNeedsPerson, onRegistryError: onRegistryError,
                    renderList: renderList, jobRowHtml: jobRowHtml, dismiss: _dismiss,
                    needsPersonCount: needsPersonCount, refreshNeedsCount: _loadNeedsCount,
                    lookupSession: lookupSession, openSession: openSession, upgradeCards: upgradeCards };
  upgradeCards();
  window.openDurableJobs = openDurableJobs;
})();
