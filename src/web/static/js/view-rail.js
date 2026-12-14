/* The view button on the rail: one button that opens every place to go.
 *
 * It sits among the rail's bottom icons, under the cloud (Update, Publish,
 * Sync) and above Settings, and always shows the same stacked-layers icon.  A press opens a menu in the look of the
 * Settings menu beside it:
 *
 *  - Projects, above a line: the project tree as its own page
 *    (openProjectOverlay({page: true})), ticked while it is open; choosing
 *    any other view closes it.
 *  - Home: setViewMode('homepage').
 *  - Sessions: setViewMode('sessions').
 *  - Tasks: the Workflow view on its task columns (VNFeed.setMode('tasks')).
 *  - Workflow: the Workflow view on its feed (VNFeed.setMode('feed')).
 *  - Workforce: setViewMode('workplace'), the agent library.
 *  - Subsessions: setViewMode('compose').
 *  - Where agents are: the 3D file tree (js/agent-fleet.js), which is drawn
 *    over the app, so picking another view closes it first.
 *  - Needs you, under a line: the panel that slides in beside whatever view is
 *    open (js/doomscroll.js).  It is not a view, so it is marked while open
 *    and a second pick closes it.
 *
 * The view on screen has a tick.  This is the one list of places to go: the
 * session list's options menu no longer repeats them.  On a phone there is no rail: the button is
 * hidden and these entries are in the More menu beside the session counts
 * (topbar.js).
 */
(function () {
  'use strict';
  const svg = p => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + p + '</svg>';
  const LAYERS = svg('<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5"/>');
  const VIEWS = [
    ['projects', 'Projects', svg('<path d="M3 6a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>')],
    ['home', 'Home', svg('<path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/>')],
    ['sessions', 'Sessions', svg('<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>')],
    ['tasks', 'Tasks', svg('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18M15 3v18"/>')],
    ['workflow', 'Workflow', svg('<path d="M4 6h16M4 12h10M4 18h6"/>')],
    ['workforce', 'Workforce', svg('<circle cx="9" cy="8" r="3"/><path d="M3 20a6 6 0 0 1 12 0"/><path d="M16 5a3 3 0 0 1 0 6M21 20a6 6 0 0 0-4-5.6"/>')],
    ['subsessions', 'Subsessions', svg('<rect x="3" y="4" width="18" height="6" rx="1.5"/><path d="M7 10v4h4M7 14v4h4"/><rect x="11" y="12" width="10" height="4" rx="1"/><rect x="11" y="17" width="10" height="4" rx="1"/>')],
    ['fleet', 'Where agents are', svg('<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/>')],
    ['doom', 'Needs you', svg('<rect width="18" height="18" x="3" y="3" rx="2"/><path d="m9 8 6 4-6 4Z"/>')],
  ];
  let box = null;

  function fleetOpen() { return !!(window.VNAgentFleet && window.VNAgentFleet.isOpen()); }
  function feedOpen() { try { return window.VNDoom.state().state === 'open'; } catch (_e) { return false; } }
  /** The view on screen, as one of the menu's keys ('' for any other view). */
  function projectsPage() {
    const o = document.getElementById('project-overlay');
    return !!(o && o.classList.contains('show') && o.classList.contains('as-page'));
  }
  function current() {
    if (projectsPage()) return 'projects';
    if (fleetOpen()) return 'fleet';
    const m = (typeof viewMode !== 'undefined') ? viewMode : 'sessions';
    if (m === 'kanban') return (window.VNFeed && VNFeed.mode && VNFeed.mode() !== 'tasks') ? 'workflow' : 'tasks';
    return { sessions: 'sessions', homepage: 'home', workplace: 'workforce', compose: 'subsessions' }[m] || '';
  }
  function sync() {
    if (!box) return;
    const at = current(), feed = feedOpen();
    box.querySelectorAll('[data-view]').forEach(b => {
      const v = b.getAttribute('data-view'), on = v === 'doom' ? feed : v === at;
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    });
  }
  function close() { if (box) { box.classList.remove('open'); box.querySelector('.vv-trg').setAttribute('aria-expanded', 'false'); } }
  function open() { if (!box) return; sync(); box.classList.add('open'); box.querySelector('.vv-trg').setAttribute('aria-expanded', 'true'); }
  const MODES = { home: 'homepage', sessions: 'sessions', workforce: 'workplace', subsessions: 'compose' };
  function go(view) {
    // Projects is a page over the others: going anywhere else closes it.
    if (view !== 'projects' && view !== 'doom' && projectsPage() && typeof closeProjectOverlay === 'function') closeProjectOverlay();
    if (view === 'projects') {
      if (fleetOpen()) window.VNAgentFleet.close();
      if (typeof openProjectOverlay === 'function') openProjectOverlay({ page: true });
    } else if (view === 'doom') {
      if (!window.VNDoom) return;
      if (feedOpen()) window.VNDoom.close();
      else { if (fleetOpen()) window.VNAgentFleet.close(); window.VNDoom.open(); }
    } else if (view === 'fleet') {
      if (!fleetOpen() && typeof openAgentFleet === 'function') openAgentFleet();
    } else {
      if (fleetOpen()) window.VNAgentFleet.close();
      if (typeof setViewMode !== 'function') return;
      if (view === 'tasks' || view === 'workflow') {
        setViewMode('kanban');
        if (window.VNFeed && VNFeed.setMode) VNFeed.setMode(view === 'tasks' ? 'tasks' : 'feed');
      } else setViewMode(MODES[view] || 'sessions');
    }
    sync();
  }
  function mount() {
    // Under the cloud buttons, above Settings: Settings' own place in the rail's order, one step earlier.
    const first = document.querySelector('header .hdr-sys');
    if (!first || document.getElementById('vn-views')) return;
    box = document.createElement('div');
    box.id = 'vn-views';
    box.innerHTML = '<button type="button" class="vv-trg" title="Views" aria-label="Views" aria-haspopup="true" aria-expanded="false">' + LAYERS + '</button>'
      + '<div class="vv-menu" role="menu">' + VIEWS.map(v => (v[0] === 'doom' || v[0] === 'home' ? '<div class="vv-sep"></div>' : '')
        + '<button type="button" data-view="' + v[0] + '" role="menuitemcheckbox" aria-checked="false">' + v[2] + '<span>' + v[1] + '</span></button>').join('') + '</div>';
    box.addEventListener('click', e => {
      const b = e.target.closest('[data-view]');
      if (b) { close(); go(b.getAttribute('data-view')); return; }
      if (e.target.closest('.vv-trg')) { if (box.classList.contains('open')) close(); else open(); }
    });
    document.addEventListener('click', e => { if (box.classList.contains('open') && !e.target.closest('#vn-views')) close(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
    first.parentNode.insertBefore(box, first);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount); else mount();
  window.VNViews = { sync, go, current, open, close };
})();
