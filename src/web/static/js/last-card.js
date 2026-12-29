/* last-card.js — the last-message card ("Report" layout).
 *
 * A session ends its turn with a fenced ```handoff block (JSON, enforced by
 * Smart termination, src/engine/handoff_rules.py).  markdown.js turns the block into a
 * `.vn-card-ph` placeholder holding the raw JSON; renderIn() replaces each
 * placeholder with the card.  Invalid JSON stays visible as code, never blank.
 *
 * Styles: src/web/static/css/last-card.css.  No .replace() with a computed
 * string anywhere.
 */
(function () {
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const inl = s => esc(s).replace(/\*\*(.+?)\*\*/g, (_, a) => '<b>' + a + '</b>').replace(/`([^`]+)`/g, (_, a) => '<code>' + a + '</code>');
  // Long text (a deliverable's body, an explain answer) is markdown: headings,
  // bullet and numbered lists, **bold**, *italic*, `code`.  Plain text draws
  // as paragraphs.
  const inlx = s => inl(s).replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, (_, a, b) => a + '<i>' + b + '</i>');
  // Tables (`| a | b |` + a `|---|---|` line), `---` rules and ``` fences
  // too.
  const _tblSep = /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/;
  const _cells = ln => {
    let t = ln.trim();
    if (t.startsWith('|')) t = t.slice(1);
    if (t.endsWith('|') && !t.endsWith('\\|')) t = t.slice(0, -1);
    return t.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, () => '|'));
  };
  function paras(s) {
    const out = [];
    let para = [], list = null;
    const endP = () => { if (para.length) out.push('<p>' + para.map(inlx).join('<br>') + '</p>'); para = []; };
    const endL = () => { if (list) out.push('<' + list.t + '>' + list.items.map(x => '<li>' + inlx(x) + '</li>').join('') + '</' + list.t + '>'); list = null; };
    const lines = String(s || '').replace(/\r\n?/g, () => '\n').split('\n');
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i];
      let m;
      if (!ln.trim()) { endP(); endL(); continue; }
      if ((m = /^\s{0,3}(`{3,}|~{3,})/.exec(ln))) {
        endP(); endL();
        const fence = m[1], code = [];
        for (i++; i < lines.length && !lines[i].trim().startsWith(fence); i++) code.push(lines[i]);
        out.push('<pre><code>' + esc(code.join('\n')) + '</code></pre>');
        continue;
      }
      if (ln.includes('|') && i + 1 < lines.length && lines[i + 1].includes('|') && lines[i + 1].includes('-') && _tblSep.test(lines[i + 1])) {
        endP(); endL();
        const head = _cells(ln);
        const align = _cells(lines[i + 1]).map(c => /^:-+:$/.test(c) ? 'center' : /-:$/.test(c) ? 'right' : '');
        const td = (tag, c, k) => '<' + tag + (align[k] ? ' style="text-align:' + align[k] + '"' : '') + '>' + inlx(c) + '</' + tag + '>';
        let h = '<div class="md-tbl"><table><thead><tr>' + head.map((c, k) => td('th', c, k)).join('') + '</tr></thead><tbody>';
        for (i += 2; i < lines.length && lines[i].trim() && lines[i].includes('|'); i++) {
          const cs = _cells(lines[i]);
          h += '<tr>' + head.map((_, k) => td('td', cs[k] || '', k)).join('') + '</tr>';
        }
        i--;
        out.push(h + '</tbody></table></div>');
        continue;
      }
      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(ln)) { endP(); endL(); out.push('<hr>'); continue; }
      if ((m = /^\s{0,3}(#{1,4})\s+(.+)$/.exec(ln))) { endP(); endL(); const n = m[1].length + 2; out.push('<h' + n + '>' + inlx(m[2].replace(/\s+#+\s*$/, () => '')) + '</h' + n + '>'); continue; }
      const ul = /^\s*[-*•]\s+(.+)$/.exec(ln), ol = !ul && /^\s*\d{1,3}[.)]\s+(.+)$/.exec(ln);
      if (ul || ol) {
        endP();
        const t = ul ? 'ul' : 'ol';
        if (!list || list.t !== t) { endL(); list = { t, items: [] }; }
        list.items.push((ul || ol)[1]);
        continue;
      }
      if (list && /^\s{2,}\S/.test(ln)) { list.items[list.items.length - 1] += ' ' + ln.trim(); continue; }
      endL(); para.push(ln);
    }
    endP(); endL();
    return out.join('');
  }

  const I = {
    check: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
    x: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    circ: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><circle cx="12" cy="12" r="8"/></svg>',
    dot: '<svg width="8" height="8" viewBox="0 0 8 8"><circle cx="4" cy="4" r="3" fill="currentColor"/></svg>',
    hand: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v6"/><path d="M12 16.5v.5"/></svg>',
    spin: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.2-8.56"/></svg>',
    block: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/></svg>',
    doc: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>',
    chat: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    alert: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="10"/><path d="M12 7v6M12 16.5v.1"/></svg>',
    info: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/></svg>',
    link: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/></svg>',
    file: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>',
    commit: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="12" cy="12" r="3.5"/><path d="M3 12h5.5M15.5 12H21"/></svg>',
    arrow: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7M8 7h9v9"/></svg>',
    copy: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>',
    chev: '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><polyline points="9 6 15 12 9 18"/></svg>',
    mail: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg>',
    eye: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
    expand: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>',
    pause: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="9.5"/><path d="M10 9v6"/><path d="M14 9v6"/></svg>',
    back: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg>',
    close: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    fwd: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
    dl: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10l5 5 5-5"/><path d="M5 20h14"/></svg>',
    pen: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg>',
    flag: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 22V4"/><path d="M5 4h12l-2.5 4.5L17 13H5"/></svg>',
    redo: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>',
    two: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 9a2 2 0 0 1-2 2H6l-4 4V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2z"/><path d="M18 9h2a2 2 0 0 1 2 2v11l-4-4h-6a2 2 0 0 1-2-2v-1"/></svg>',
    dots: '<span class="lm-sodots" aria-hidden="true"><i></i><i></i><i></i></span>',
  };

  /** The URL to show a review page in a frame, or '' when it can't be framed
   *  here: same-origin paths as they are; this machine's other ports as
   *  themselves when this page is open on this machine, else (the phone, which
   *  cannot reach them) through the preview proxy.
   *
   *  Framed as itself, another app on this machine keeps the person's sign-in
   *  and runs its own scripts. Through the proxy it can do neither: the proxy
   *  sends no cookies, and the page's script requests go to VibeNode, so a
   *  signed-in app would show only its login.  The address is
   *  framed as given, never renamed: a server listening only on ::1 (Vite
   *  under "localhost") refuses 127.0.0.1, and a sign-in belongs to the host
   *  name it was made at.  127.0.0.1 and localhost are different sites to the
   *  browser, so a signed-in app is named the way VibeNode is opened
   *  (127.0.0.1). VibeNode itself under its other
   *  name is this page's own path. */
  const _LOOPBACK = /^(localhost|127\.0\.0\.1|\[::1\])$/;
  function _reviewSrc(url) {
    url = String(url || '').trim();
    if (/^\/(?!\/)/.test(url)) return url;
    let u;
    try { u = new URL(url); } catch (_e) { return ''; }
    if (!/^https?:$/.test(u.protocol)) return '';
    // A link through this app's preview proxy, named by the Mobile Command
    // address: a card written for the phone.  Opened on the computer its host
    // differs from this page's; without this it would fall through to a new
    // tab instead of a popup.  What it points at decides, like any other page.
    if (u.pathname === '/api/preview/proxy' && (/\.ts\.net$/i.test(u.hostname) || _LOOPBACK.test(u.hostname))) {
      const inner = _reviewSrc(u.searchParams.get('u'));
      if (inner || /\.ts\.net$/i.test(u.hostname)) return inner;
    }
    if (typeof location !== 'undefined' && u.host === location.host) return u.pathname + u.search + u.hash;
    if (_LOOPBACK.test(u.hostname)) {
      if (typeof location !== 'undefined' && _LOOPBACK.test(location.hostname || '')) {
        return u.port === location.port ? u.pathname + u.search + u.hash : url;
      }
      return '/api/preview/proxy?u=' + encodeURIComponent(url);
    }
    // A page on the owner's tailnet (another app on this machine served to
    // the phone over Tailscale, e.g. https://<machine>.<tailnet>.ts.net:8796/):
    // every device that runs VibeNode reaches it, so it is framed as itself,
    // in the viewer, never a new tab.  Not through the proxy: that sends no
    // cookies and sends the page's own script requests to VibeNode.
    if (u.protocol === 'https:' && /\.ts\.net$/i.test(u.hostname)) return url;
    return '';
  }

  const TYPES = {
    done:        { cls: 't-done',        label: 'Check it',    icon: I.check },   // finished, and waiting on the person's review
    needs_you:   { cls: 't-needs',       label: 'Needs you',   icon: I.hand },
    working:     { cls: 't-working',     label: 'Working',     icon: I.spin },
    blocked:     { cls: 't-blocked',     label: 'Blocked',     icon: I.block },
    deliverable: { cls: 't-deliverable', label: 'Deliverable', icon: I.doc },
    explain:     { cls: 't-explain',     label: 'Answer',      icon: I.info },
  };

  // ── "Redo as…": every kind of card a session can end on, named the way the
  //    user sees them.  Word for word the list CARD_KINDS in
  //    src/engine/handoff_rules.py, which the end-of-turn check uses to hold
  //    the redone card to the kind picked; tests/test_card_redo.py fails when
  //    either list misses a type or a needs.kind, or when they differ.  And at
  //    run time a type in TYPES with no entry here still gets a plain tile
  //    (_redoKinds).
  const REDO_KINDS = [
    { k: 'explain',     type: 'explain',     needs: null,       name: 'Answer',      ds: 'Just answer my question' },
    { k: 'done',        type: 'done',        needs: null,       name: 'Done',        ds: 'Do the work, then show me what changed' },
    { k: 'decision',    type: 'needs_you',   needs: 'decision', name: 'Decide',      ds: 'Show me the options first, I pick' },
    { k: 'approve',     type: 'needs_you',   needs: 'approve',  name: 'Approve',     ds: 'Ask me yes or no before you go on' },
    { k: 'action',      type: 'needs_you',   needs: 'action',   name: 'To do',       ds: 'Tell me the one step only I can do' },
    { k: 'deliverable', type: 'deliverable', needs: null,       name: 'Deliverable', ds: 'Give me the text or file itself' },
    { k: 'working',     type: 'working',     needs: null,       name: 'Working',     ds: 'Keep going and tell me when it will be done' },
    { k: 'blocked',     type: 'blocked',     needs: null,       name: 'Blocked',     ds: 'Tell me what is stopping you and what you tried' },
  ];
  // A small drawing of each kind, in the kind's colour (the tile's --tone).
  const _SKF = '<svg viewBox="0 0 100 58" preserveAspectRatio="none" aria-hidden="true"';
  const REDO_SKETCH = {
    explain: _SKF + '><g fill="currentColor" opacity=".55"><rect x="10" y="12" width="70" height="5" rx="2.5"/><rect x="10" y="23" width="80" height="5" rx="2.5"/><rect x="10" y="34" width="62" height="5" rx="2.5"/><rect x="10" y="45" width="40" height="5" rx="2.5"/></g></svg>',
    done: _SKF + ' fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M10 17l4 4 7-8"/><path d="M10 37l4 4 7-8"/><g stroke-width="5" opacity=".5"><path d="M30 17h52"/><path d="M30 37h40"/></g></svg>',
    decision: _SKF + '><g fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="17" width="24" height="24" rx="5"/><rect x="38" y="17" width="24" height="24" rx="5" fill="currentColor" fill-opacity=".25"/><rect x="67" y="17" width="24" height="24" rx="5"/></g><g fill="currentColor" font-family="Inter,sans-serif" font-weight="700" font-size="12" text-anchor="middle"><text x="21" y="33">A</text><text x="50" y="33">B</text><text x="79" y="33">C</text></g></svg>',
    approve: _SKF + '><rect x="12" y="19" width="36" height="20" rx="10" fill="currentColor" fill-opacity=".85"/><rect x="54" y="19" width="34" height="20" rx="10" fill="none" stroke="currentColor" stroke-width="2"/><g font-family="Inter,sans-serif" font-weight="700" font-size="10" text-anchor="middle"><text x="30" y="32.5" fill="#15120c">Yes</text><text x="71" y="32.5" fill="currentColor">No</text></g></svg>',
    action: _SKF + '><circle cx="20" cy="29" r="10" fill="currentColor" fill-opacity=".85"/><text x="20" y="33" fill="#15120c" font-family="Inter,sans-serif" font-weight="700" font-size="11" text-anchor="middle">1</text><rect x="36" y="26" width="50" height="6" rx="3" fill="currentColor" opacity=".55"/></svg>',
    deliverable: _SKF + ' fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M36 8h20l10 10v32H36z"/><path d="M56 8v10h10"/><g stroke-width="3" stroke-linecap="round" opacity=".55"><path d="M42 27h18"/><path d="M42 34h18"/><path d="M42 41h12"/></g></svg>',
    working: _SKF + '><path d="M24 29a10 10 0 1 1-6.2-9.2" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"/><rect x="42" y="26" width="46" height="6" rx="3" fill="currentColor" opacity=".22"/><rect x="42" y="26" width="28" height="6" rx="3" fill="currentColor" opacity=".8"/></svg>',
    blocked: _SKF + ' fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><circle cx="21" cy="29" r="11"/><path d="M13.2 21.2l15.6 15.6"/><g stroke-width="5" opacity=".5"><path d="M42 22h44"/><path d="M42 36h30"/></g></svg>',
  };
  const _SK_PLAIN = _SKF + '><g fill="currentColor" opacity=".45"><rect x="10" y="18" width="80" height="6" rx="3"/><rect x="10" y="32" width="55" height="6" rx="3"/></g></svg>';
  /** REDO_KINDS, plus a plain tile for any card type it lacks. */
  function _redoKinds() {
    const out = REDO_KINDS.slice();
    Object.keys(TYPES).forEach(t => { if (!out.some(x => x.type === t)) out.push({ k: t, type: t, needs: null, name: TYPES[t].label, ds: '' }); });
    return out;
  }
  /** The REDO_KINDS entry a card is, or a stand-in named from its type. */
  function _redoKindOf(card) {
    const t = (card && card.type) || '', n = ((card && card.needs) || {}).kind || '';
    return _redoKinds().find(x => x.type === t && (!x.needs || x.needs === n)) ||
      { k: t, type: t, needs: null, name: (TYPES[t] || TYPES.explain).label, ds: '' };
  }
  const _an = w => (/^[AEIOU]/i.test(w) ? 'an ' : 'a ') + w;
  // The message the button sends as the user.  src/engine/handoff_rules.py
  // redo_wanted() reads the kind back out of it: keep the two in step.
  const REDO_PREFIX = 'Wrong kind of card:';
  function _redoMessage(card, want, note) {
    const was = _redoKindOf(card).name, ds = want.ds ? ': ' + want.ds.charAt(0).toLowerCase() + want.ds.slice(1) : '';
    return REDO_PREFIX + ' you ended on ' + _an(was) + ' card. I wanted ' + _an(want.name) + ' card' + ds + '. Redo your last reply that way.' +
      (note ? '\nWhat was off: ' + note : '');
  }
  // Flag's "redo it, same kind" message; a redo as another kind uses REDO_PREFIX.
  const FLAG_REDO_PREFIX = 'Flagged summary:';
  function _flagRedoMessage(card, reasons, note) {
    const why = reasons.map(k => (FLAG_REASONS.find(x => x[0] === k) || [k, k])[1].toLowerCase());
    return FLAG_REDO_PREFIX + ' your last ' + _redoKindOf(card).name + ' card was off' + (why.length ? ' (' + why.join(', ') + ')' : '') +
      '. Redo your last reply as the same kind of card, fixing that.' + (note ? '\nWhat was off: ' + note : '');
  }
  /** What the card's corner says once his message asked for a redo, or ''. */
  function _redoTag(text) {
    const want = _redoWantedName(text);
    if (want) return 'Redoing as ' + want;
    return String(text || '').trim().indexOf(FLAG_REDO_PREFIX) === 0 ? 'Redoing' : '';
  }
  /** The kind name a redo message asks for, or ''. */
  function _redoWantedName(text) {
    const t = String(text || '').trim();
    if (t.indexOf(REDO_PREFIX) !== 0) return '';
    const m = /\bI wanted (?:an?\s+)?(.+?) card\b/i.exec(t.split('\n')[0]);
    return m ? m[1].trim() : '';
  }

  function fmtDur(ms) {
    ms = Math.max(0, Math.round(ms / 1000));
    const h = Math.floor(ms / 3600), m = Math.floor(ms % 3600 / 60), sec = ms % 60;
    return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(sec).padStart(2, '0');
  }

  // Minutes a Working card promised.  The rules ask for needs.eta_minutes,
  // but cards also say it in words ("about 40 minutes", "1h 20m", "4:30 pm"):
  // without this the live Timing band would never draw for them.
  function etaMinutes(n, clockMs) {
    n = n || {};
    const num = Number(n.eta_minutes);
    if (isFinite(num) && num > 0) return num;
    const t = typeof n.eta === 'string' ? n.eta.toLowerCase().trim() : '';
    if (!t) return 0;
    const ck = t.replace(/^~\s*|^(by|at|around|about)\s+/g, '').match(/^(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?$|^(\d{1,2}):(\d{2})$/);
    if (ck && clockMs) {
      let h = Number(ck[1] || ck[4]); const mi = Number(ck[2] || ck[5] || 0), ap = ck[3];
      if (ap === 'p' && h < 12) h += 12; if (ap === 'a' && h === 12) h = 0;
      const d = new Date(clockMs); d.setHours(h, mi, 0, 0);
      let diff = (d.getTime() - clockMs) / 60000;
      if (!ap && diff < 0) diff += 720;
      if (diff < 0) diff += 1440;
      return diff > 0 && diff < 1440 ? diff : 0;
    }
    let mins = 0, hit = false;
    const num1 = '(\\d+(?:\\.\\d+)?)(?:\\s*(?:-|–|to)\\s*(\\d+(?:\\.\\d+)?))?';
    const take = (re, k) => { let m; const r = new RegExp(num1 + '\\s*' + re, 'g');
      while ((m = r.exec(t))) { mins += Number(m[2] || m[1]) * k; hit = true; } };
    take('(?:h|hr|hrs|hour|hours)(?![a-z])', 60);
    take('(?:m|min|mins|minute|minutes)(?![a-z])', 1);
    if (/half an hour/.test(t)) { mins += 30; hit = true; }
    else if (/\ban hour\b/.test(t)) { mins += 60; hit = true; }
    if (!hit && /\ba few minutes\b/.test(t)) return 5;
    return mins > 0 ? mins : 0;
  }

  // The live part of a Working summary.  The stages are the card's own
  // needs.stages / needs.stage; the feed and the stage reached are filled in
  // live from the job's events in the thread by _syncLive.
  function liveStages(n) {
    const st = Array.isArray(n && n.stages) ? n.stages.map(x => String(typeof x === 'string' ? x : (x && (x.name || x.label)) || '').trim()).filter(Boolean).slice(0, 8) : [];
    return st.length >= 2 ? st : [];
  }
  function liveBlock(n) {
    const st = liveStages(n);
    let at = -1;
    if (st.length && n.stage != null) {
      const k = Number(n.stage);
      at = isFinite(k) && String(n.stage).trim() !== '' ? Math.max(0, Math.min(st.length - 1, Math.round(k)))
        : st.findIndex(x => x.toLowerCase() === String(n.stage).toLowerCase().trim());
    }
    return '<div class="lm-live" data-at="' + at + '"><div class="lm-live-h">Live</div>' +
      (st.length ? '<div class="st-track">' + st.map((x, i) => '<div class="s' + (i < at ? ' done' : i === at ? ' now' : '') +
        '" data-i="' + i + '"><i></i><span>' + esc(x) + '</span></div>').join('') + '</div>' : '') +
      '<ul class="feed"><li class="empty"><span>Waiting for the first update from the job</span></li></ul></div>';
  }

  function row(o) {
    const tag = o.href ? 'a' : 'button';
    return '<' + tag + ' class="lm-row' + (o.cls ? ' ' + o.cls : '') + '"' + (o.href ? ' href="' + esc(o.href) + '" target="_blank" rel="noopener"' : ' type="button"') + (o.attrs || '') + '>' +
      '<span class="tile">' + o.tile + '</span><span class="tx"><span class="tt">' + o.title + (o.rec ? '<span class="rec">Recommended</span>' : '') + '</span>' +
      (o.sub ? '<span class="ts' + (o.mono ? ' mono' : '') + '">' + o.sub + '</span>' : '') + '</span>' +
      '<span class="vb">' + (o.verb || '') + '</span></' + tag + '>';
  }
  // Every link that can be shown here opens FULL SCREEN over the chat, on the
  // phone too (a localhost page goes through the preview proxy).
  // A screenshot is the same row with its picture as the tile.
  // A file to download (same list as handoff_rules._DOWNLOAD_FILE): framing
  // it full screen shows nothing, so an older card that still points at one
  // gets a Download link.
  const _DL_FILE = /\.(?:zip|tar|tgz|gz|bz2|xz|7z|rar|pdf|pptx?|key|odp|docx?|odt|rtf|xlsx?|ods|csv|tsv|epub|dmg|pkg|exe|msi|apk|deb|rpm|appimage|whl|iso|mp4|mov|m4v|webm|mkv|avi|mp3|m4a|wav|flac)(?:[?#].*)?$/i;
  const _isDownload = u => /^(\/(?!\/)|https?:\/\/)/.test(String(u || '').trim()) && _DL_FILE.test(String(u || '').trim());
  function dlRow(u, label, sub, cls) {
    u = String(u).trim();
    const name = decodeURIComponent((u.split(/[?#]/)[0].split('/').pop()) || 'file');
    return '<a class="lm-row lm-dlfile' + (cls ? ' ' + cls : '') + '" href="' + esc(u) + '" download="' + esc(name) + '">' +
      '<span class="tile">' + I.dl + '</span><span class="tx"><span class="tt">' + inl(label || name) + '</span>' +
      '<span class="ts mono">' + (sub == null ? esc(name) : sub) + '</span></span><span class="vb">' + I.dl + ' Download</span></a>';
  }
  function linkRow(l) {
    l = l || {};
    const title = l.label || l.url || '';
    if (!isImg(l) && _isDownload(l.url)) return dlRow(l.url, title);
    if (isImg(l)) {
      const src = _imgSrc(l.url);
      return row({ cls: 'shot', tile: '<img class="thumb" src="' + esc(src) + '" alt="" loading="lazy">', title: inl(title || 'Screenshot'),
        sub: 'Full screen', verb: 'View', attrs: ' data-view="' + esc(src) + '" data-img="1" data-title="' + esc(title || 'Screenshot') + '"' });
    }
    const ic = l.kind === 'file' ? I.file : l.kind === 'commit' ? I.commit : I.link;
    const view = _reviewSrc(l.url);
    if (view) {
      return row({ tile: ic, title: inl(title), sub: esc(l.url || ''), mono: true, verb: 'View',
        attrs: ' data-view="' + esc(view) + '" data-href="' + esc(l.url || '') + '" data-title="' + esc(title) + '"' });
    }
    return row({ tile: ic, title: inl(title), sub: esc(l.url || ''), mono: true, verb: 'Open ' + I.arrow, attrs: ' data-href="' + esc(l.url || '') + '"' });
  }
  // A screenshot or other picture in the card (links/look entry with kind
  // "image").  Only a page-relative or http(s) address is drawn.
  const isImg = l => !!(l && l.kind === 'image' && /^(\/(?!\/)|https?:\/\/|~\/|file:\/\/\/|[A-Za-z]:[\\/])/.test(String(l.url || '')));
  // Where the browser loads a card's picture from (a screenshot given as a
  // file path, "/tmp/shot.png", would otherwise draw as a broken image on every
  // device).  This app's own pages and API stay as they are; a file on this
  // machine goes through /api/card-image; another localhost port through the
  // preview proxy, so the phone can see it too.
  function _imgSrc(url) {
    url = String(url || '').trim();
    if (/^\/(api|static)\//.test(url)) return url;
    if (/^(\/(?!\/)|~\/|file:\/\/\/|[A-Za-z]:[\\/])/.test(url)) return '/api/card-image?path=' + encodeURIComponent(url);
    return _loopbackPic(url) || _reviewSrc(url) || url;
  }
  // A picture on another port of this machine comes through the proxy, on this
  // computer too (a page is framed as itself, see _reviewSrc): a picture needs
  // no sign-in, and a server that keeps its files to its own site
  // (Cross-Origin-Resource-Policy: same-origin, as some dev servers send)
  // refuses an <img> from VibeNode's port.
  function _loopbackPic(url) {
    let u;
    try { u = new URL(String(url || '').trim()); } catch (_e) { return ''; }
    if (!/^https?:$/.test(u.protocol) || !_LOOPBACK.test(u.hostname)) return '';
    if (typeof location !== 'undefined' && u.host === location.host) return '';
    return '/api/preview/proxy?u=' + encodeURIComponent(String(url).trim());
  }
  // Replies are real buttons in the card's colour, inside the "Review & respond"
  // band: the recommended one (else the first)
  // is filled, the others outlined.  The hidden .tile keeps the key and .tt
  // the label for the Review overlay, which reads them from these buttons.
  function replyButtons(replies) {
    const rs = (replies || []).map(r => r || {});
    const primary = Math.max(0, rs.findIndex(r => r.recommended));
    const wide = rs.some(r => r.detail);
    return '<div class="lm-rows lm-ctas' + (wide ? ' wide' : '') + '">' + rs.map((r, i) =>
      '<button type="button" class="lm-row reply cta' + (i === primary ? ' primary' : '') + '" data-reply="' + esc(r.reply || r.label) + '">' +
        '<span class="tile">' + esc(r.key || String.fromCharCode(65 + i)) + '</span>' +
        '<span class="tx"><span class="tt"><span class="ck">' + I.check + '</span>' + inl(r.label) +
          (r.recommended && rs.length > 1 ? '<span class="rec">Recommended</span>' : '') + '</span>' +
          (r.detail ? '<span class="ts">' + inl(r.detail) + '</span>' : '') + '</span></button>').join('') + '</div>';
  }
  function copyRow(c) {
    return row({ tile: c.icon || I.copy, title: c.mono ? '<span style="font:600 12.5px var(--font-mono,monospace)">' + esc(c.title) + '</span>' : inl(c.title), sub: c.sub ? inl(c.sub) : '',
      verb: c.verb || (I.copy + ' Copy'), href: c.href, attrs: c.text != null ? ' data-copy="' + esc(c.text) + '"' : '' });
  }
  function list(items, icon) {
    return '<ul class="lm-list">' + items.map(it => {
      const o = typeof it === 'string' ? { what: it } : (it || {});
      const st = o.ok === false ? 'bad' : (icon || 'ok');
      const ic = st === 'bad' ? I.x : st === 'todo' ? I.circ : st === 'dot' ? I.dot : I.check;
      return '<li><span class="ic ' + st + '">' + ic + '</span><span class="w">' + inl(o.what) + (o.why ? '<span class="y">' + inl(o.why) + '</span>' : '') + '</span></li>';
    }).join('') + '</ul>';
  }
  function compareBlock(c) {
    if (!c) return '';
    if (c.rows) {
      return '<div class="lm-cmp-rows"><div class="r hd"><div class="k"></div><div class="b">' + esc(c.before_label || 'Before') + '</div><div class="a">' + esc(c.after_label || 'After') + '</div></div>' +
        c.rows.map(r => '<div class="r"><div class="k">' + inl(r.topic) + '</div><div class="b">' + inl(r.before) + '</div><div class="a">' + inl(r.after) + '</div></div>').join('') + '</div>';
    }
    // A plain line for a side is one item (a string here crashed render and blanked the whole card).
    const _l = v => Array.isArray(v) ? v : v ? [v] : [];
    const b = _l(c.before), a = _l(c.after);
    return '<div class="lm-cmp"><div class="side"><div class="sl">' + esc(c.before_label || 'Before') + '</div><ul>' + b.map(x => '<li>' + inl(x) + '</li>').join('') + '</ul></div>' +
      '<div class="side"><div class="sl">' + esc(c.after_label || 'After') + '</div><ul>' + a.map(x => '<li>' + inl(x) + '</li>').join('') + '</ul></div></div>';
  }
  function deliverableBlock(d) {
    if (!d) return '';
    // meta is {"To": …, "Subject": …}; a plain line or a list of lines is
    // drawn as such (a string used to be split into one row per character).
    const mrows = !d.meta ? [] : typeof d.meta === 'string' ? [['', d.meta]] : Array.isArray(d.meta) ? d.meta.map(v => ['', v])
      : typeof d.meta === 'object' ? Object.entries(d.meta) : [['', d.meta]];
    const mval = v => esc(v && typeof v === 'object' ? JSON.stringify(v) : v);
    const meta = mrows.filter(([, v]) => v != null && String(v).trim()).map(([k, v]) => k
      ? '<span class="mk">' + esc(k) + '</span><span class="mv' + (k.toLowerCase() === 'subject' ? ' subj' : '') + '">' + mval(v) + '</span>'
      : '<span class="ml">' + mval(v) + '</span>').join('');
    const metaHtml = meta ? '<div class="dv-meta">' + meta + '</div>' : '';
    if (d.meta && (typeof d.meta !== 'object' || Array.isArray(d.meta))) d = Object.assign({}, d, { meta: null });
    const mailto = d.kind === 'email' && d.meta ? 'mailto:' + encodeURIComponent(d.meta.To || '') + '?subject=' + encodeURIComponent(d.meta.Subject || '') + '&body=' + encodeURIComponent(d.body || '') : '';
    const fmt = dvFormat(d);
    // Files to download: one Download button per file, a real link with the
    // download attribute (an archive framed full screen shows nothing).
    const files = (Array.isArray(d.files) ? d.files : []).filter(f => f && typeof f === 'object' && /^(\/(?!\/)|https?:\/\/)/.test(String(f.url || '').trim()));
    const fileRows = files.map(f => {
      const u = String(f.url).trim(), name = decodeURIComponent((u.split(/[?#]/)[0].split('/').pop()) || 'file');
      if (f.copy === true && /^\/static\/scratch\/[^?#]+\.(?:txt|md|json|py|js|css|html?|csv|log)$/i.test(u)) {
        return row({ cls: 'loading', tile: I.copy, title: inl(f.label || name), sub: [f.size, name].filter(x => x != null && String(x).trim()).map(x => esc(String(x))).join(' · '),
          verb: (_shareFiles() ? I.copy + ' Copy .txt' : I.dl + ' Save .txt'), attrs: ' data-copy-src="' + esc(u) + '" aria-disabled="true"' });
      }
      return dlRow(u, f.label || name, [f.size, name, f.note].filter(x => x != null && String(x).trim()).map(x => esc(String(x))).join(' · '));
    }).join('');
    const filesHtml = fileRows ? '<div class="lm-rows lm-dlfiles">' + fileRows + '</div>' : '';
    if (!String(d.body || '').trim()) return filesHtml + metaHtml;
    // A capped preview of the rendered deliverable IS the way in: tapping it
    // opens the full-screen view, with no separate Open button beside it.  HTML is
    // previewed in a frame with an empty sandbox: no scripts, no same-origin.
    const ttl = d.title || d.kind || 'Deliverable';
    const inner = fmt === 'html'
      ? '<iframe class="dv-pvframe" sandbox="" tabindex="-1" aria-hidden="true" srcdoc="' + esc(d.body || '') + '"></iframe>'
      : '<div class="dv-body">' + dvBodyHtml(fmt, d.body || '') + '</div>';
    const open = '<div class="dv dv-pv lm-dvopen dv-' + fmt + '" role="button" tabindex="0" aria-label="' + esc('Open ' + ttl + ' full screen') + '"' +
      ' data-dv="' + fmt + '" data-title="' + esc(ttl) + '">' +
      '<div class="dv-top"><span class="k">' + _DV_LABEL[fmt] + '</span><span class="n">' + inl(d.title || '') + '</span><span class="fx">' + I.expand + '</span></div>' +
      '<div class="dv-pvbox">' + inner + '</div></div>';
    // One box: address lines, the preview, then its actions, so the deliverable
    // stays its own sub-box beside anything else in the section.
    // Copy and, for an email, Draft in Gmail out front; the rarer ones under
    // More.  The box holds the body for the full-screen view and Word.
    const mtxt = d.meta && typeof d.meta === 'object' ? d.meta : {};
    const isMail = d.kind === 'email' || !!mtxt.To;
    const act = (k, ic, t, extra, cls) => '<button type="button" class="lm-dvact' + (cls ? ' ' + cls : '') + '" data-dvact="' + k + '"' + (extra || '') + '>' + ic + '<span>' + t + '</span></button>';
    const lnk = (k, ic, t, href) => '<a class="lm-dvact" data-dvact="' + k + '" href="' + esc(href) + '"' + (k === 'gmail' ? ' target="_blank" rel="noopener"' : '') + '>' + ic + '<span>' + t + '</span></a>';
    const more = [];
    if (mtxt.Subject) more.push(act('copy', I.copy, 'Copy with subject', ' data-copy="' + esc('Subject: ' + mtxt.Subject + '\n\n' + (d.body || '')) + '"'));
    if (mailto) more.push(lnk('mail', I.mail, 'Open in Mail app', mailto));
    if (fmt !== 'html') more.push(act('word', I.dl, 'Download for Word'));
    const bar = '<div class="lm-dvbar">' + act('copy', I.copy, fmt === 'html' ? 'Copy the HTML' : 'Copy', ' data-copy="' + esc(d.body || '') + '"', 'pri') +
      (isMail ? lnk('gmail', I.mail, 'Draft in Gmail', _gmailUrl(mtxt, d.body || '')) : '') +
      (more.length ? '<span class="lm-dvmore"><button type="button" class="lm-dvmore-b" aria-expanded="false"><span>More</span>' + I.chev + '</button>' +
        '<span class="lm-dvmenu" hidden>' + more.join('') + '</span></span>' : '') + '</div>';
    return filesHtml + '<div class="lm-dvbox" data-dvbody="' + esc(d.body || '') + '" data-dvtitle="' + esc(ttl) + '">' + metaHtml + open + bar + '</div>';
  }
  /** Gmail's own compose page, filled in.  A body too long for an address
   *  is left out; the click copies it instead (see the click handler). */
  function _gmailUrl(meta, body) {
    const q = ['view=cm', 'fs=1'];
    if (meta.To) q.push('to=' + encodeURIComponent(meta.To));
    if (meta.Cc) q.push('cc=' + encodeURIComponent(meta.Cc));
    if (meta.Subject) q.push('su=' + encodeURIComponent(meta.Subject));
    const b = encodeURIComponent(body);
    if (b.length <= _GMAIL_BODY_MAX) q.push('body=' + b);
    return 'https://mail.google.com/mail/?' + q.join('&');
  }
  const _GMAIL_BODY_MAX = 6000;
  /** A Word file of the deliverable: Word opens an HTML .doc as a document. */
  function _wordDownload(box) {
    const body = box.dataset.dvbody || '', title = box.dataset.dvtitle || 'Document';
    const html = '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"><head><meta charset="utf-8"><title>' + esc(title) +
      '</title></head><body style="font-family:Calibri,Arial,sans-serif;font-size:11pt">' + paras(body) + '</body></html>';
    const url = URL.createObjectURL(new Blob(['﻿', html], { type: 'application/msword' }));
    const a = document.createElement('a');
    a.href = url; a.download = (title.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'Document') + '.doc';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }
  function _closeDvMenus(except) {
    document.querySelectorAll('.lm-dvmenu:not([hidden])').forEach(m => {
      if (m === except) return;
      m.hidden = true;
      const b = m.previousElementSibling; if (b) b.setAttribute('aria-expanded', 'false');
    });
  }
  /** A deliverable's body drawn as its format, for the full-screen view.
   *  HTML is not drawn here: it goes in a sandboxed frame. */
  function dvBodyHtml(fmt, body) {
    return fmt === 'text' ? '<div class="dv-plain">' + esc(body) + '</div>' : paras(body);
  }
  /** "markdown" (the default), "html" or "text". */
  function dvFormat(d) {
    const f = String((d && d.format) || '').trim().toLowerCase();
    return f === 'html' ? 'html' : (f === 'text' || f === 'plaintext' || f === 'plain') ? 'text' : 'markdown';
  }
  const _DV_LABEL = { markdown: 'Formatted text', html: 'Web page', text: 'Plain text' };

  // A Review card's Next band ends with three answers, each saying what it
  // means.  Hidden until _syncDone() finds
  // it on the open session's newest card while that session waits for a
  // verdict.
  // Read (an answer, a report) or Send (a text to send) for a card with
  // nothing asked; the sidebar's own rule when session-verb.js is loaded.
  function _cardVerb(m) {
    const core = window.SessionVerbCore;
    if (core && typeof core.verbFromCard === 'function') return core.verbFromCard(m) || '';
    if (m.type === 'explain') return 'read';
    if (m.type === 'deliverable' && Array.isArray((m.deliverable || {}).files) && m.deliverable.files.length) return 'read';
    if (m.type === 'deliverable') return /report|doc|summary|notes|analysis|audit|findings|plan|research/i.test(String((m.deliverable || {}).kind || '')) ? 'read' : 'send';
    return '';
  }
  function verdictRows(offer, offerInfo) {
    // title: the meaning line, for the Your verdict chips that hide it.
    const r = (act, ic, t, s, attrs) => '<button type="button" class="v-' + act + '" data-verdict="' + act + '"' + (attrs || '') + ' title="' + esc(String(s).replace(/<[^>]*>/g, '')) + '"><span class="ic">' + ic + '</span>' +
      '<span><span class="tt">' + t + '</span><span class="ts">' + s + '</span></span><span class="go">' + I.chev + '</span></button>';
    // An answer (Read) and a text to send (Send) get their own rows, not the
    // finished-fix ones ("Problem: not done" makes no sense under an answer or
    // an email).  Read: Got it
    // / Do what it suggested (only with the card's "offer") / Ask more /
    // Standby.  Send: Sent it / Change it / Something else / Standby.
    offer = typeof offer === 'string' ? offer.trim() : '';
    // One rule for every set: the answer the card expects
    // first, other ways to keep going next, Standby last.  An offer is the
    // expected answer, so: Do what it suggested · Ask more · Got it · Standby.
    // Without one, Got it leads.  Got it is drawn exactly once.
    const gotit = r('gotit', I.check, 'Done', 'Answered. Put the session to sleep');
    // The suggestion's info button: beside the row, opening the
    // card's offer_info as Short / Plain words / Full right under it.  A
    // button cannot hold a button, so the row and the info sit in one wrap.
    const offerXp = offer ? depthPanel(offerInfo, 'v-offer-xp') : '';
    const offerRow = offer ? r('offer', I.fwd, 'Do what it suggested', inl(offer), ' data-offer="' + esc(offer) + '"') : '';
    const own = (offer ? (offerXp
        ? '<div class="v-offer-wrap">' + offerRow + '<button type="button" class="v-offer-info" aria-expanded="false" title="What this suggestion means" aria-label="Explain this suggestion">' + I.info + '</button></div>' + offerXp
        : offerRow) : gotit) +
      r('sent', I.check, 'Done', 'Put the session to sleep') +
      r('ask', I.chat, 'Ask more', 'A follow-up question in the chat box') +
      (offer ? gotit : '') +
      r('change', I.pen, 'Change it', 'Tell it what to change') +
      // Send: a text was not what the user wanted at all.
      r('other', I.chat, 'Something else', 'Not what I wanted: say what instead');
    // Which rows show depends on the session's status (_syncDone sets
    // data-state): "verdict" (Review / Read / Send), "question" (Decide /
    // Unblock: "Not answering now?"), "standby".  Standby comes after the
    // verdicts, never first.
    return '<div class="lm-finish" hidden><div class="lm-fq">Not answering now?</div><div class="lm-verdict">' + own +
      r('done', I.check, 'Done', 'Put the session to sleep') +
      r('next', I.chat, 'Something else', 'Done, but keep chatting') +
      r('bad', I.alert, 'Problem', 'Not done, needs remediation') +
      // Another way to keep going, so before Standby.  Finished work only
      // (the "verdict" state); CSS hides it on every other status.
      r('second', I.two, 'Second opinion', 'Another AI checks this work; you get where it agrees and disagrees') +
      r('standby', I.pause, 'Standby', 'Not now: keep it on my list. Chatting with it wakes it') +
      r('unpark', I.hand, 'Back to Needs you', 'Take it off Standby') + '</div>' +
      '<div class="lm-vdone">' + I.check + '<span>Session done</span><button type="button" class="u" data-verdict="undo">Undo</button></div></div>';
  }

  // "Left waiting": earlier work in the session that this card did not
  // finish, with one button that sends the session back to it.  Card field:
  // "back_to": {"label", "status", "reply"}.  Shown on the newest card only
  // (_syncDone).
  // A Details fold and a cross that hides it (for work already answered
  // elsewhere).  The fold shows
  // back_to.detail, or the message Back to it would send.  The cross hides
  // the strip on this card and every later one of the session, on this
  // device (_hiddenStrips), with an Undo; nothing is sent to the session.
  function backToStrip(b) {
    if (!b || typeof b !== 'object' || typeof b.label !== 'string' || !b.label.trim()) return '';
    const reply = (typeof b.reply === 'string' && b.reply.trim()) ? b.reply.trim() : 'That’s done. Back to ' + b.label.trim() + '.';
    const detail = (typeof b.detail === 'string' && b.detail.trim()) ? dvBodyHtml('markdown', b.detail.trim())
      : '<p>Back to it sends: “' + inl(reply) + '”</p>';
    return '<div class="lm-backto" data-strip="' + esc('b:' + b.label.trim()) + '"><span class="ic">' + I.back + '</span><span class="tx"><span class="tt">Left waiting: ' + inl(b.label) + '</span>' +
      (b.status ? '<span class="ts">' + inl(b.status) + '</span>' : '') +
      '<button type="button" class="lm-strip-det" aria-expanded="false">Details ' + I.chev + '</button></span>' +
      '<button type="button" class="go" data-back="' + esc(reply) + '">Back to it</button>' +
      '<button type="button" class="lm-strip-x" title="Hide this" aria-label="Hide Left waiting">' + I.x + '</button>' +
      '<div class="lm-strip-body" hidden>' + detail + '</div></div>';
  }

  // Strips the user hid with their cross, per session, on this device.
  const _HIDDEN_KEY = 'vnHiddenStrips';
  function _hiddenStrips() { try { return JSON.parse(localStorage.getItem(_HIDDEN_KEY) || '{}') || {}; } catch (_) { return {}; } }
  function _setStripHidden(sid, key, on) {
    const all = _hiddenStrips(), list = new Set(all[sid] || []);
    if (on) list.add(key); else list.delete(key);
    if (list.size) all[sid] = [...list]; else delete all[sid];
    try { localStorage.setItem(_HIDDEN_KEY, JSON.stringify(all)); } catch (_) {}
  }
  function _stripSid(el) {
    const c = el && el.closest('.lm');
    return (c && c.dataset.sid) || ((typeof liveSessionId !== 'undefined' && liveSessionId) ? liveSessionId : '');
  }
  function _isStripHidden(el) {
    const sid = _stripSid(el), key = el.dataset.strip;
    return !!(sid && key && (_hiddenStrips()[sid] || []).includes(key));
  }

  // "Also found": something the session noticed outside the user's ask that
  // it may not, or should not, act on alone (a permission rule it would have
  // to change, a risk in code it was not asked to touch).  Neither unfinished
  // work nor a decision, so it never has to be dressed up as either to pass
  // the end-of-turn check.  Card field: "finding": {"what", "risk", "recommend",
  // "reply"}.  One quiet band after Next, one button, "Deal with it", that
  // sends finding.reply (or a default naming the finding) as the user's
  // message.  The button acts only on the newest card (_syncDone), like the
  // verdict chips; the text stays on older cards.
  // A hidden panel with the summary's Short / Plain words / Full switch and
  // Copy, built from an object's answer / explained / full_answer, for an
  // info button to open (the Also found box, Do what it suggested).  It is
  // its own scope (.lm-depth-scope), so its switch never touches the
  // summary's tabs.  '' when there is nothing to explain.
  function depthPanel(o, cls) {
    if (!o || typeof o !== 'object') return '';
    const tx = k => typeof o[k] === 'string' && o[k].trim() ? o[k].trim() : '';
    const vers = [];
    if (tx('answer')) vers.push(['short', 'Short', paras(tx('answer')), tx('answer')]);
    if (tx('explained')) vers.push(['plain', 'Plain words', dvBodyHtml('markdown', tx('explained')), tx('explained')]);
    if (tx('full_answer')) vers.push(['full', 'Full', dvBodyHtml('markdown', tx('full_answer')), tx('full_answer')]);
    if (!vers.length) return '';
    return '<div class="' + cls + ' lm-depth-scope" hidden>' +
      '<div class="lm-depth-bar">' + (vers.length < 2 ? '' : '<div class="lm-depth" role="group" aria-label="How much to read">' + vers.map(([k, l], i) =>
          '<button type="button" class="lm-depth-b" data-depth="' + k + '" aria-pressed="' + (i ? 'false' : 'true') + '">' + l + '</button>').join('') + '</div>') +
        '<button type="button" class="lm-depth-copy" title="Copy what this tab says">' + I.copy + '<span>Copy</span></button></div>' +
      vers.map(([k, , body, raw], i) => '<div class="lm-depth-p" data-depth="' + k + '" data-raw="' + esc(raw) + '"' + (i ? ' hidden' : '') + '>' + body + '</div>').join('') +
      '</div>';
  }

  // A project's stop add-on (src/engine/stop_plugins) can make a card carry the
  // results of a check run, word for word as the add-on computed them from
  // the run's own record: the stop sends back a card whose block differs.
  // Drawn first in Checked, failures and anything not run before what held.
  function runBlock(r) {
    if (!r || typeof r !== 'object' || !r.file) return '';
    const ids = a => (Array.isArray(a) ? a : []).map(x => esc(String(x))).join(', ');
    const fails = r.fails && typeof r.fails === 'object' ? Object.keys(r.fails) : [];
    const bad = [];
    if (fails.length) bad.push('<li class="b"><span class="ic">' + I.x + '</span><span><span class="w">Failed: ' +
      fails.length + '</span><span class="y">' + fails.map(k => esc(k) + ' (' + esc(String((r.fails[k] || {}).violations)) +
      ' violations, ' + esc(String((r.fails[k] || {}).journeys)) + ' journeys)').join('; ') + '</span></span></li>');
    [['not_run', 'Not run'], ['changed_since_run', 'Changed since this run'], ['not_approved', 'Not approved']]
      .forEach(([k, label]) => { if (Array.isArray(r[k]) && r[k].length) bad.push('<li class="b"><span class="ic">' + I.x +
        '</span><span><span class="w">' + label + ': ' + r[k].length + '</span><span class="y">' + ids(r[k]) + '</span></span></li>'); });
    const held = Array.isArray(r.holds) ? r.holds.length : 0;
    return '<div class="lm-sub">Check run, read from its record</div>' +
      '<p class="lm-line">' + held + ' of ' + esc(String(r.live_rules)) + ' held · run ' + esc(String(r.at || '')) +
      ' · ' + esc(String(r.ran_by || '')) + (r.bundle ? ' · ' + esc(String(r.bundle)) : '') + '</p>' +
      (bad.length ? '<ul class="lm-list">' + bad.join('') + '</ul>' : '');
  }

  function regressionBlock(g) {
    if (!g || typeof g !== 'object' || !g.rule) return '';
    return '<div class="lm-sub">Regression check</div><p class="lm-line">' + esc(String(g.rule)) +
      ' failed in ' + esc(String(g.failed_run || '').split(/[\\/]/).pop()) + ' and holds in ' +
      esc(String(g.held_run || '').split(/[\\/]/).pop()) + '</p>';
  }

  // The bar the work was started with: what done means and what proves it.
  // The summary check reads it from the session's own history and puts it on
  // the card (src/engine/done_bar.py), so it is a record, never the session's
  // retelling.  Card field "bar": {means, checks: [{what, state: proven |
  // not_proven | dropped, added?}], late?, reworded?, unreadable?, changes:
  // [{what, reason, approved}]} or {missing: true}.  Drawn last inside
  // Checked, under a hairline, in the section's own quiet type: it is a recap,
  // and the one thing to act on (a proof it asks to leave out) is the Approve
  // band in Review & respond.
  function barBlock(b) {
    if (!b || typeof b !== 'object') return '';
    const s = v => (typeof v === 'string' ? v.trim() : '');
    const bare = v => s(v).replace(/[.\s]+$/, '');
    const wrap = inner => '<div class="lm-barin"><div class="lm-barlbl">Done means</div>' + inner + '</div>';
    if (b.missing) return wrap('<p class="lm-barnone">No bar was set for this work before its first edit.</p>');
    const checks = (Array.isArray(b.checks) ? b.checks : []).filter(c => c && typeof c === 'object' && s(c.what));
    if (!s(b.means) && !checks.length) return '';
    const dash = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 12h12"/></svg>';
    const rows = checks.map(c => {
      const st = c.state === 'proven' || c.state === 'dropped' ? c.state : 'not_proven';
      const kind = st === 'proven' ? 'ok' : st === 'dropped' ? 'dot' : 'todo';
      const ic = st === 'proven' ? I.check : st === 'dropped' ? dash : I.circ;
      const note = [c.added ? 'Added after the bar was set' : '',
        st === 'dropped' ? 'Left out, with your approval' : st === 'not_proven' ? 'Not shown since the last edit' : '']
        .filter(Boolean).join(' · ');
      return '<li class="' + st + '"><span class="ic ' + kind + '">' + ic + '</span><span class="w"><span class="t">' +
        inl(s(c.what)) + '</span>' + (note ? '<span class="y">' + note + '</span>' : '') + '</span></li>';
    }).join('');
    const quiet = t => '<p class="lm-barchg">' + t + '</p>';
    const bad = (Array.isArray(b.unreadable) ? b.unreadable : []).map(s).filter(Boolean);
    const changes = (Array.isArray(b.changes) ? b.changes : []).filter(c => c && typeof c === 'object' && s(c.what));
    return wrap(
      (s(b.means) ? '<p class="lm-barmeans">' + inl(s(b.means)) +
        (b.late ? ' <span class="late">(set after the first edit)</span>' : '') + '</p>' : '') +
      (rows ? '<ul class="lm-list lm-barrows">' + rows + '</ul>' : '') +
      (s(b.reworded) ? quiet('Later restated as: ' + inl(bare(b.reworded)) + '.') : '') +
      (bad.length ? quiet((bad.length === 1 ? 'One proof line no rule can settle: ' : bad.length + ' proof lines no rule can settle: ') +
        bad.map(x => inl(bare(x))).join('; ') + '.') : '') +
      changes.map(c => quiet((c.approved ? 'You approved leaving out ' : 'It asks to leave out ') + inl(bare(c.what)) + '. ' +
        (bare(c.reason) ? 'Reason given: ' + inl(bare(c.reason)) + '.' : 'No reason was given.') +
        (c.approved ? '' : ' That waits for your approval, further down.'))).join(''));
  }

  // An approval the session cannot give itself.  What is approved, an info button with
  // Short / Plain words / Full, and one Approve button that sends
  // "Approve <id>: <what>" as the user's own message; a project's stop add-on accepts
  // the approval only from that message (src/engine/stop_plugins).
  function approvalBand(a) {
    if (!a || typeof a !== 'object' || typeof a.id !== 'string' || typeof a.what !== 'string' || !a.what.trim()) return '';
    const reply = 'Approve ' + a.id.trim() + ': ' + a.what.trim();
    const xp = depthPanel(a, 'lm-find-xp');
    const ic = xp
      ? '<button type="button" class="ic lm-find-info" aria-expanded="false" title="What this means" aria-label="Explain what you are approving">' + I.info + '</button>'
      : '<span class="ic">' + I.info + '</span>';
    return '<div class="lm-dl lm-findband lm-approveband"><div class="dt">Approve</div><div class="dd">' +
      '<div class="lm-find">' + ic + '<span class="tx"><span class="tt">' + inl(a.what.trim()) + '</span></span>' +
      '<button type="button" class="go" data-find="' + esc(reply) + '">Approve</button></div>' + xp + '</div></div>';
  }

  // A general version of a regression check, offered for the user to approve
  // or rework, so a fix generalizes across the whole input instead of finding
  // problems one at a time.
  function generalBand(g) {
    if (!g || typeof g !== 'object' || typeof g.guarantee !== 'string' || !g.guarantee.trim()) return '';
    const spec = g.specific ? ' (generalizes ' + String(g.specific) + ')' : '';
    const yes = 'Approve the general check' + spec + ': ' + g.guarantee.trim();
    const iter = 'Iterate on the general check' + spec + ' before I approve it: ' + g.guarantee.trim();
    const catches = (Array.isArray(g.would_catch) ? g.would_catch : []).filter(x => typeof x === 'string');
    return '<div class="lm-dl lm-quiet lm-findband"><div class="dt">General version</div><div class="dd">' +
      '<div class="lm-find"><span class="ic">' + I.info + '</span><span class="tx"><span class="tt">' + inl(g.guarantee.trim()) + '</span>' +
      (typeof g.generalizes === 'string' ? '<span class="ts"><b>Covers:</b> ' + inl(g.generalizes) + '</span>' : '') +
      (catches.length ? '<span class="ts"><b>Would also catch:</b> ' + catches.map(inl).join('; ') + '</span>' : '') +
      '</span><button type="button" class="go" data-find="' + esc(yes) + '">Approve</button>' +
      '<button type="button" class="go" data-find="' + esc(iter) + '">Iterate</button></div></div></div>';
  }

  function findingBand(f) {
    if (!f || typeof f !== 'object' || typeof f.what !== 'string' || !f.what.trim()) return '';
    const what = f.what.trim();
    const reply = (typeof f.reply === 'string' && f.reply.trim()) ? f.reply.trim() : 'Deal with what you found: ' + what;
    // The info button opens the finding's own explanation, read like the
    // summary: Short / Plain words / Full, a Copy for the open tab.
    // Uses the summary's .lm-depth-* classes, so its switch and Copy are the
    // summary's own handlers.  A finding written before that has nothing to
    // explain, so its icon stays a plain icon.
    const xp = depthPanel(f, 'lm-find-xp');
    const ic = xp
      ? '<button type="button" class="ic lm-find-info" aria-expanded="false" title="What this means" aria-label="Explain this finding">' + I.info + '</button>'
      : '<span class="ic">' + I.info + '</span>';
    // Same shape as render()'s band(): a .lm-dl with its dt and dd.
    return '<div class="lm-dl lm-quiet lm-findband" data-strip="' + esc('f:' + what) + '"><div class="dt">Also found</div><div class="dd">' +
      '<div class="lm-find">' + ic + '<span class="tx"><span class="tt">' + inl(what) + '</span>' +
      (typeof f.risk === 'string' && f.risk.trim() ? '<span class="ts"><b>Risk:</b> ' + inl(f.risk.trim()) + '</span>' : '') +
      (typeof f.recommend === 'string' && f.recommend.trim() ? '<span class="ts"><b>Recommends:</b> ' + inl(f.recommend.trim()) + '</span>' : '') +
      '</span><button type="button" class="go" data-find="' + esc(reply) + '">Deal with it</button>' +
      '<button type="button" class="lm-strip-x" title="Hide this" aria-label="Hide Also found">' + I.x + '</button></div>' + xp + '</div></div>';
  }

  /** The approved Report card.  opts.clock: epoch ms the card was written. */
  // A commit or code page is the session's proof, not something for the user
  // to open (a private repo also 404s).
  // handoff_rules.proof_link_problems sends such cards back; older cards
  // already in a thread simply leave those rows out.
  const _CODE_PAGE = /^https?:\/\/[^/\s]+\/\S*?\/(?:-\/)?(?:commits?|compare|blob|tree|blame)(?:\/|$)/i;
  const _isProofLink = l => !!(l && typeof l === 'object' && (l.kind === 'commit' || _CODE_PAGE.test(String(l.url || '').trim())));
  function _dropProofLinks(m) {
    if (!m || typeof m !== 'object') return m;
    const out = Object.assign({}, m);
    if (Array.isArray(m.links)) out.links = m.links.filter(l => !_isProofLink(l));
    if (m.needs && Array.isArray(m.needs.look)) out.needs = Object.assign({}, m.needs, { look: m.needs.look.filter(l => !_isProofLink(l)) });
    if (m.validate && typeof m.validate === 'object' && _CODE_PAGE.test(String(m.validate.url || '').trim())) out.validate = null;
    return out;
  }
  const STANDS_WORDS = { applied: 'Applied', partly: 'Partly', proposed: 'Proposed' };

  // ── Smart Record rows (src/web/routes/records_api.py) ───────────────
  const _REC_ACT = { note: 'Note', create: 'Added task', update: 'Changed task', done: 'Finished task', delete: 'Removed task' };
  // The same key the stop keeps records under (stop_plugins.card_key): title, headline and
  // what-was-done, curly quotes, dashes and spacing evened out.
  function _recKey(m) {
    const even = (v) => String(v == null ? '' : v).replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"')
      .replace(/[\u2013\u2014]/g, '-').replace(/\u00a0/g, ' ').split(/\s+/).filter(Boolean).join(' ');
    return [m && m.title, m && m.headline, m && m.what_was_done].map(even).join('|');
  }
  function _recRow(r) {
    const act = _REC_ACT[String(r.action || '').toLowerCase()] || String(r.action || 'Note');
    if (r.status === 'held') return '<p class="lm-rec-held">' + esc(r.note || 'One entry was held back: it looked personal or off topic. Nothing about it left this computer.') + '</p>';
    if (r.status === 'failed') return '<p class="lm-rec-held">' + esc('Not written: ' + (r.note || 'the task list could not be reached.')) + '</p>';
    const btns = r.id ? '<span class="lm-rec-btns">' + (/^https?:\/\//i.test(String(r.view || '')) ? '<button type="button" class="lm-rec-view" data-rid="' + esc(r.id) + '">View</button>' : '') +
      '<button type="button" class="lm-rec-undo" data-rid="' + esc(r.id) + '">' + (r.status === 'undone' ? 'Redo' : 'Undo') + '</button></span>' : '';
    return '<div class="lm-rec' + (r.status === 'undone' ? ' undone' : '') + (r.status === 'pending' ? ' pending' : '') + '" data-rid="' + esc(r.id || '') + '"' +
      (/^https?:\/\//i.test(String(r.view || '')) ? ' data-view="' + esc(r.view) + '"' : '') + '>' +
      (r.task ? '<span class="lm-rec-task">' + esc(r.task) + '</span>' : '') + btns +
      '<span class="lm-rec-line"><span class="lm-rec-act">' + esc(act) + '</span><span class="lm-rec-entry">' + esc(r.entry || '') + '</span></span></div>';
  }
  function _syncRecords(el) {
    const box = el && el.querySelector && el.querySelector('.lm-recs');
    const sid = el && el.dataset && el.dataset.sid;
    if (!box || !sid || typeof fetch !== 'function') return;
    const key = box.getAttribute('data-rec-key') || '';
    const fill = (tries) => fetch('/api/records/' + encodeURIComponent(sid) + '?key=' + encodeURIComponent(key))
      .then(r => r.ok ? r.json() : null).then(d => {
        const recs = d && d.records && d.records[key];
        if (Array.isArray(recs) && recs.length) { box.innerHTML = recs.map(_recRow).join(''); return; }
        // Written just after the card passed: look again shortly.
        if (tries > 0) setTimeout(() => fill(tries - 1), 1500);
      }).catch(() => {});
    fill(4);
  }
  document.addEventListener('click', e => {
    const b = e.target && e.target.closest && e.target.closest('.lm-rec-view, .lm-rec-undo');
    if (!b) return;
    const row = b.closest('.lm-rec'), card = b.closest('.lm[data-sid]');
    if (!row || !card) return;
    e.preventDefault();
    if (b.classList.contains('lm-rec-view')) {
      const open = row.querySelector('.lm-rec-viewbox');
      if (open) { open.remove(); return; }
      const url = row.getAttribute('data-view') || '';
      row.insertAdjacentHTML('beforeend', '<div class="lm-rec-viewbox"><b>' + esc(row.querySelector('.lm-rec-entry')?.textContent || '') + '</b>' +
        '<span>' + esc(row.querySelector('.lm-rec-task')?.textContent || '') + '</span>' +
        (url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">Open where it was written</a>' : '') + '</div>');
      return;
    }
    const redo = row.classList.contains('undone');
    b.disabled = true;
    fetch('/api/records/' + encodeURIComponent(card.dataset.sid) + '/' + encodeURIComponent(b.dataset.rid) + '/' + (redo ? 'redo' : 'undo'),
      { method: 'POST', headers: { 'X-VN-Human': 'record' } })
      .then(r => r.json().then(d => ({ ok: r.ok, d })))
      .then(({ ok, d }) => {
        b.disabled = false;
        if (!ok || !d.record) { b.title = (d && d.error) || 'Could not change it'; return; }
        row.outerHTML = _recRow(d.record);
      }).catch(() => { b.disabled = false; });
  });

  function render(m, opts) {
    opts = opts || {};
    m = _dropProofLinks(m);
    // A Decide card shows its choices once: a picture labelled with a choice
    // ("A: …", "Option B", or the choice's own label) goes inside Decide with
    // that choice, not into a Screens band beside it, so the choices are shown
    // only once.
    const optImg = _optionImages(m);
    const t = Object.assign({}, TYPES[m.type] || TYPES.explain);
    // A late note means "still working, past the time I gave" only on a
    // Working card.  A finished card may carry the apology too; it stays Done
    // (or its own kind) and keeps its answer buttons, Standby included.
    const lateRun = !!(m.late && m.type === 'working');
    if (lateRun) { t.cls = 'tc-late'; t.label = 'Working · late'; }
    const band = (label, body, cls) => '<div class="lm-dl' + (cls ? ' ' + cls : '') + '"><div class="dt">' + label + '</div><div class="dd">' + body + '</div></div>';
    // A short title (at most 32 characters) drawn big, the headline under it
    // as the subtitle, the eyebrow only the status icon, label and time, and
    // no "Working on" line; scrolled past, a slim bar keeps the title and a
    // jump to the card's Next / Decide band.  A card without a title draws as before.
    const ti = typeof m.title === 'string' && m.title.trim() ? m.title.trim() : '';
    let h = '<div class="lm skim ' + t.cls + (ti ? ' lm-titled' : '') + '">';
    // The bar's jump goes to what the card asks of you, so only a card that
    // asks has one; a "Next" jump on a Done card would lead to "Nothing needed".
    const nk = (m.needs || {}).kind;
    const jl = nk && nk !== 'none' ? (({ decision: 'Decide', approve: 'Approve', action: 'To do' })[nk] || 'Needed from you') : '';
    // A card that asks nothing shows its status there instead.
    if (ti) h += '<div class="lm-stick" aria-hidden="true"><div class="in"><b>' + inl(ti) + '</b>' + (jl ? '<button type="button" class="jump" tabindex="-1">' + esc(jl) +
      ' <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round"><path d="M12 5v14M6 13l6 6 6-6"/></svg></button>'
      : '<span class="st">' + t.icon + esc(m.pill || t.label) + '</span>') + '</div></div>';
    // "Explain more": the same card written out in plain words with no length
    // limit, for when the short card is not enough: under the This task / Just
    // now lines, the card's quiet grey on every status, no icon.
    const ex = typeof m.explained === 'string' && m.explained.trim() ? m.explained.trim() : '';
    // A card with an answer draws its "explained" text as the answer's Plain
    // words version, in the Answer band's switch, not up here.
    const exH = ex && !m.answer ? '<div class="lm-xpl"><button type="button" class="lm-xpl-tg" aria-expanded="false">Explain more <span class="tg">▾</span></button>' +
      '<div class="lm-xpl-body"><div><div class="lm-xpl-in">' + dvBodyHtml('markdown', ex) + '</div></div></div></div>' : '';
    // The way to the thing the title names: the title is the last step of
    // the path, so the small line above it holds the steps before it.
    const pth = Array.isArray(m.path) ? m.path.filter(x => typeof x === 'string' && x.trim()).map(x => x.trim()) : [];
    // All projects view only: the session's project is the path's root.
    const apRoot = (window.VNAllProjects && VNAllProjects.pathRoot) ? VNAllProjects.pathRoot() : '';
    if (apRoot && pth[0] !== apRoot) pth.unshift(apRoot);
    const pathH = pth.length ? '<div class="lm-path">' + pth.map(x => '<span class="s">' + inl(x) + '</span><span class="sep">›</span>').join('') + '</div>' : '';
    // The time is gone from the corner; "Redo as…" sits there instead, shown
    // only on the open session's newest card (_syncRedo).
    // Where the user's things stand, one plain word after the status: whether
    // what was asked for is in place is otherwise left to be worked out from
    // the sentence.  Only the three known words are drawn.
    // The request box: the row right above Summary when it has words; with none
    // yet it waits hidden in the top block until _syncAsked finds the user's.
    const yaH = _youAskedBox(m), yaEmpty = / hidden>$/.test(yaH.slice(0, yaH.indexOf('>') + 1));
    const stWord = typeof m.stands === 'string' && Object.prototype.hasOwnProperty.call(STANDS_WORDS, m.stands) ? STANDS_WORDS[m.stands] : '';
    // The status line (Needs you, Check it · applied, Flag) leads, then the
    // path, title and sentence; the request the summary answers closes the top
    // block, directly above Summary.
    h += '<div class="lm-head"><div class="lm-pillrow"><span class="lm-pill">' + t.icon + esc(m.pill || t.label) + '</span>' +
      (stWord ? '<span class="lm-stands">' + stWord + '</span>' : '') +
      '<button type="button" class="lm-flag" title="Flag this summary as bad: this session redoes it, and a DevelopNode session fixes the summary rules" aria-haspopup="dialog">' + I.flag + 'Flag</button></div>' +
      (ti ? pathH + '<h3 class="lm-headline lm-title' + (/^[BDEFHIKLMNPRbhiklmnpr]/.test(ti) ? ' stem' : '') + '">' + inl(ti) + '</h3><p class="lm-subtitle">' + inl(m.headline) + '</p>'
          : '<h3 class="lm-headline">' + inl(m.headline) + '</h3>' + (m.context ? '<p class="lm-context"><b>Working on</b> ' + inl(m.context) + '</p>' : '')) +
      // Explain more belongs to the top block, with no rule above it.  The
      // request is the row right above Summary (below); a card with no Summary
      // keeps it as the last line of the top block.
      exH + (m.answer || (typeof m.freeform === 'string' && m.freeform.trim()) ? (yaEmpty ? yaH : '') : yaH) + '</div>';
    // One Answer band, one switch: Short (the "answer"), Full (the
    // "full_answer", markdown) and Plain words (the card's "explained"), shown
    // one at a time in the same spot, so the answer is never said several
    // times over.  Short is always first and open.
    //
    // Every summary reads the same: the order is Short, Plain
    // words, Full (simplest to most detailed), a deliverable's text is its
    // Full (Copy and full screen kept), and a small Copy copies the open tab.
    // The band is "Answer" on an answer and "Summary" on any other card,
    // and it sits right under the headline on every kind of summary.
    const fa = typeof m.full_answer === 'string' && m.full_answer.trim() ? m.full_answer.trim() : '';
    const dv = m.deliverable && typeof m.deliverable === 'object' ? m.deliverable : null;
    // Freeform: the optional fourth version, the reply the session would give as
    // a plain chat message.  It joins the MAIN Summary switch only (the info
    // popups keep three), shows whenever the card has the text (whatever the
    // session's switch says now), and is never trimmed.  Short stays the tab the
    // card opens on.
    const ff = typeof m.freeform === 'string' && m.freeform.trim() ? m.freeform : '';
    if (m.answer || ff) {
      const vers = [];
      if (m.answer) vers.push(['short', 'Short', paras(m.answer), String(m.answer)]);
      if (ex && m.answer) vers.push(['plain', 'Plain words', dvBodyHtml('markdown', ex), ex]);
      if (fa && m.answer) vers.push(['full', 'Full', dvBodyHtml('markdown', fa), fa]);
      if (ff) vers.push(['freeform', 'Freeform', dvBodyHtml('markdown', ff), ff]);
      // The Summary band draws the three depths as a horizontal Short /
      // Plain words / Full switch, one pane visible at a time, the same depth
      // shape as the info popups' depthPanel.  Like Details and Review &
      // respond it is a group: a "Summary" heading with Copy on its line,
      // then the switch (underline tabs) and the open pane on the 14px
      // indent, so every edge in the card lines up with the other groups.
      const cpy = '<button type="button" class="lm-depth-copy" title="Copy what this tab says">' + I.copy + '<span>Copy</span></button>';
      // What you asked comes first, right above the Summary switch: the
      // request, then the versions of the answer.  No row without words.
      if (!yaEmpty) h += band('What you asked', yaH, 'lm-sec lm-asked');
      h += band('Summary',
        '<div class="lm-sumhead"><span class="lm-sumh">Summary</span>' + cpy + '</div>' +
        '<div class="lm-depth-bar">' + (vers.length < 2 ? '' : '<div class="lm-depth" role="group" aria-label="How much to read">' + vers.map(([k, l], i) =>
            '<button type="button" class="lm-depth-b" data-depth="' + k + '" aria-pressed="' + (i ? 'false' : 'true') + '">' + l + '</button>').join('') + '</div>') + '</div>' +
          vers.map(([k, , body, raw], i) => '<div class="lm-depth-p" data-depth="' + k + '" data-raw="' + esc(raw) + '"' + (i ? ' hidden' : '') + '>' + body + '</div>').join(''), 'lm-sec lm-answer');
    }
    // Big picture / this task / just now: three lines under the title, drawn
    // as a nested dial ladder with the label on the same line.  The dial's filled part says
    // how far zoomed in the line is: outer ring, inner ring, centre dot.
    const zm = (m.zoom && typeof m.zoom === 'object') ? m.zoom : null;
    let histH = '';
    if (zm && (zm.big || zm.task || zm.now)) {
      const dial = lvl => '<svg class="zd" width="13" height="13" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"' + (lvl === 0 ? ' class="on"' : '') +
        '/><circle cx="12" cy="12" r="5.5"' + (lvl === 1 ? ' class="on"' : '') + '/><circle class="dot' + (lvl === 2 ? ' on' : '') + '" cx="12" cy="12" r="2.2"/></svg>';
      const zr = (k, label, lvl) => zm[k] ? '<div class="r z' + lvl + '"><div class="nst">' + dial(lvl) + '<span class="lbl">' + label + '</span><span class="t">' + inl(zm[k]) + '</span></div></div>' : '';
      // This task / Just now (with the earlier tasks and the queued-messages
      // line that attach to them) are drawn at the bottom of the card in a
      // Session history section;
      // Explain more stays at the top, under the sentence.
      histH = band('History', '<div class="lm-zoom">' + zr('big', 'Big picture', 0) + zr('task', 'This task', 1) + zr('now', 'Just now', 2) + '</div>', 'lm-hist');
    }

    // Six fixed sections on every summary, so the same question always draws
    // the same shape: Header · Summary · What was done · Checked · History · Your
    // move.  What was done and Checked are always drawn, with the session's
    // own plain line ("Answered from training data; no web search");  Review & respond
    // stacks every action that applies, in one fixed order.  The parts of Your
    // move keep their old section markup, nested, so their behaviour is
    // unchanged.
    const mv = [];
    if (m.late) {
      mv.push(band('Late', '<p class="lm-apol">' + inl(m.late.apology) + '</p><dl class="lm-kv">' +
        '<dt>Why</dt><dd>' + inl(m.late.why) + '</dd>' +
        (lateRun ? '<dt>New time</dt><dd><b>' + esc(m.late.new_eta_minutes) + ' more minutes</b>' + (m.late.confidence ? ' · ' + inl(m.late.confidence) : '') + '</dd>' : '') + '</dl>', 'lm-sec lm-late'));
    }
    const nn = m.needs || {};
    const etaMin = m.type === 'working' || nn.eta_minutes ? etaMinutes(nn, Number(opts.clock) || 0) : 0;
    if (etaMin && opts.clock) {
      const eta = Math.round(etaMin * 60000);
      mv.push(band('Timing', '<div class="tm" data-clock="' + esc(opts.clock) + '" data-eta="' + eta + '">' +
        '<div class="tm-figs"><div class="f"><span class="n" data-f="since">0:00</span><span class="l">' + (m.type === 'working' ? 'running for' : 'since it stopped') + '</span></div>' +
        '<div class="f"><span class="n">' + fmtDur(eta) + '</span><span class="l">it said it would take</span></div>' +
        '<div class="f dl"><span class="n" data-f="delta">' + fmtDur(eta) + '</span><span class="l" data-f="dlabel">left</span></div></div>' +
        '<div class="tm-bar"><i class="fill"></i><i class="over"></i><i class="mark"></i></div></div>' +
        (m.type === 'working' ? liveBlock(nn) : ''), 'lm-sec lm-timing'));
    }

    const st = Object.assign({}, m.status || {});
    if (m.did) st.done = (st.done || []).concat(m.did);
    const D = (st.done || []).length, L = (st.remaining || []).length, B = (st.broken || []).length;
    const item = (o, kind) => { o = typeof o === 'string' ? { what: o } : (o || {});
      const ic = kind === 'b' ? I.x : kind === 'l' ? I.circ : I.check;
      return '<li class="' + kind + '"><span class="ic">' + ic + '</span><span><span class="w">' + inl(o.what) + '</span>' + (o.why ? '<span class="y">' + inl(o.why) + '</span>' : '') + '</span></li>'; };
    const col = (label, arr, kind) => '<div class="col"><div class="ch">' + label + '</div><ul>' + arr.map(o => item(o, kind)).join('') + '</ul></div>';
    const line = v => typeof v === 'string' && v.trim() ? '<p class="lm-line">' + inl(v.trim()) + '</p>' : '';
    // What was done: the session's plain line, then its list.  A Done card
    // with nothing left or broken lists only what changed; otherwise the columns.
    let wd = line(m.what_was_done);
    if (D + L + B) {
      wd += (!L && !B)
        ? '<div class="lm-statcols one"><div class="col"><ul>' + st.done.map(o => item(o, 'd')).join('') + '</ul></div></div>'
        : '<div class="lm-statcols' + ((D ? 1 : 0) + (B ? 1 : 0) + (L ? 1 : 0) === 1 ? ' one' : '') + '">' +
          (D ? col('Done', st.done, 'd') : '') + (B ? col('Broken', st.broken, 'b') : '') + (L ? col('Not done yet', st.remaining, 'l') : '') + '</div>';
    }
    if (m.compare) wd += '<div class="lm-sub">' + esc(m.compare.label || 'Change') + '</div>' + compareBlock(m.compare);
    if (m.watch_for && m.watch_for.length) wd += '<div class="lm-sub">Worth knowing</div>' + list(m.watch_for, 'dot');
    if (m.details && m.details.length) wd += '<div class="lm-sub">Technical details</div>' + list(m.details, 'dot');
    h += band('What was done', wd || '<p class="lm-line lm-none">Nothing listed.</p>',
      'lm-sec lm-status lm-wdone' + (m.type === 'done' && !L && !B ? ' lm-changed' : ''));
    // Checked: the session's plain line, the checks it ran, the links it used.
    // Drawn as ONE summary line (at most two lines on screen) with everything
    // else behind a single Details fold: in full it ran a screen long.
    const vfd = (m.verified || []).filter(v => v && typeof v === 'object');
    const vBad = vfd.filter(v => v.ok === false).length;
    const ckSum = typeof m.checked === 'string' && m.checked.trim() ? m.checked.trim()
      : vfd.length ? vfd.length + (vfd.length === 1 ? ' check' : ' checks') + (vBad ? ', ' + vBad + ' failed' : ', all passed') : '';
    let ck = runBlock(m.proof_run) + regressionBlock(m.regression);
    if (vfd.length) ck += list(vfd.map(v => ({ what: v.check, why: v.result, ok: v.ok })), 'ok');
    // Review & respond holds ONE main thing (screenshots beside the main action
    // are confusing).  Screenshots are drawn only as Validate: beside a page to
    // try, as "Try it yourself / OR just look", or alone on a card whose job is
    // to be looked at.  A card that asks the user something (Decide, Approve, To
    // do), hands over a deliverable, or has a text to send draws no Validate and
    // no screenshots.  A picture labelled with a choice still goes into it.
    const nkd = (m.needs && m.needs.kind) || 'none';
    const otherEvent = nkd === 'decision' || nkd === 'approve' || nkd === 'action' || !!dv;
    let vl = !otherEvent && (m.validate && typeof m.validate === 'object') ? m.validate : null;
    const shots = otherEvent ? [] : [].concat(m.links || [], (m.needs && m.needs.look) || []).filter(isImg).filter(l => !optImg.has(l));
    // Screenshots with no Validate row, but a page of this app beside them in
    // the links: that page is the "Try it" half, so it is not listed twice.
    let tryLink = null;
    if (shots.length && !(vl && vl.how)) {
      tryLink = (m.links || []).find(l => l && !isImg(l) && !_isDownload(String(l.url || '')) && /^\/static\/scratch\/.+\.html?(#|\?|$)/.test(String(l.url || ''))) || null;
      if (tryLink) vl = { how: tryLink.label || 'Open the page', url: tryLink.url };
    }
    // A card that asks something (Decide, Approve, To do) with nothing in
    // needs.look: its links and pictures are what it asks about, so they are
    // drawn in its band, never folded under Checked or dropped (an Approve
    // "ship it?" showed nothing to look at).
    const askLook = otherEvent && !dv && !((m.needs && m.needs.look) || []).length
      ? (m.links || []).filter(l => l && !optImg.has(l) && (isImg(l) || !_isDownload(String(l.url || '')))) : [];
    const ckLinks = (m.links || []).filter(l => !isImg(l) && l !== tryLink && askLook.indexOf(l) < 0);
    // Inside the fold, quiet rows: drawn as full rows they look as loud as
    // Try it, the primary action.
    if (ckLinks.length) {
      ck += '<div class="lm-rows lm-ckrows">' + ckLinks.map(linkRow).join('') + '</div>';
    }
    // The bar the work was started with, last: the session's own checks
    // first, then what it had said would prove the work.
    ck += barBlock(m.bar);
    const ckBody = (ckSum ? '<p class="lm-line lm-cksum">' + inl(ckSum) + '</p>' : '') + (ck
      ? '<button type="button" class="lm-ckfold" aria-expanded="false"><span class="ch">›</span>Details</button>' +
        '<div class="lm-ckmore" hidden>' + ck + '</div>' : '');
    h += band('Checked', ckBody || '<p class="lm-line lm-none">Nothing listed.</p>', 'lm-sec lm-checked');
    // Smart Record: what the session wrote to its project's task list this turn
    // (a project add-on, src/engine/stop_plugins RECORDS).  Drawn from the card
    // first; _syncRecords then swaps in what was really written, with View and Undo.
    const recIn = Array.isArray(m.record) ? m.record.filter(r => r && typeof r === 'object' && (r.entry || r.name)) : [];
    if (recIn.length) {
      h += band('Smart Record', '<div class="lm-recs" data-rec-key="' + esc(_recKey(m)) + '">' +
        recIn.map(r => _recRow({ task: r.task || r.under || '', action: r.action || 'note', entry: r.entry || r.name || '', status: 'pending' })).join('') +
        '</div>', 'lm-sec lm-record');
    }
    h += histH;

    // "Validate": how the user checks the work, as a row to tap.  A page this
    // app can frame opens full screen; another web
    // address opens a tab; with no address it is a line of what to do.
    // A card with a Validate row draws its screenshots INSIDE that band, as
    // rows under "Try it", never as a Screens band beside it.
    const shotsInValidate = !!(vl && vl.how);
    // The "just look" tile: one screenshot opens with the whole tile, several
    // show as a picture and thumbnails.
    const seeTileFor = seeName => {
        const pic = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5L5 20"/></svg>';
        const shotAttrs = l => { const src = _imgSrc(l.url), t = l.label || 'Screenshot';
          return ' data-view="' + esc(src) + '" data-img="1" data-title="' + esc(t) + '"'; };
        const s0 = shots[0], more = shots.slice(1);
        // One screenshot: the whole tile opens it.  Several: each picture does.
        return !more.length
          ? '<button type="button" class="lm-row shot vt vt-see"' + shotAttrs(s0) + '><span class="vt-h">' + pic + seeName + '</span>' +
            '<span class="vt-pic"><img src="' + esc(_imgSrc(s0.url)) + '" alt="" loading="lazy"></span>' +
            '<span class="vt-act">View the screenshot</span></button>'
          : '<div class="vt vt-see"><span class="vt-h">' + pic + seeName + '</span>' +
          '<button type="button" class="lm-row shot vt-pic"' + shotAttrs(s0) + ' aria-label="' + esc('View ' + (s0.label || 'screenshot')) + '">' +
            '<img src="' + esc(_imgSrc(s0.url)) + '" alt="" loading="lazy"></button>' +
          (more.length ? '<span class="vt-more">' + more.map(l => '<button type="button" class="lm-row shot vt-thumb"' + shotAttrs(l) + ' title="' + esc(l.label || 'Screenshot') + '">' +
            '<img src="' + esc(_imgSrc(l.url)) + '" alt="" loading="lazy"></button>').join('') + '</span>' : '') +
          '<span class="vt-act">Tap a screenshot</span></div>';
    };
    if (vl && vl.how) {
      const vu = String(vl.url || '').trim(), vs = vu ? _reviewSrc(vu) : '';
      const vr = _isDownload(vu) ? dlRow(vu, inl(vl.how), null, 'lm-validate') : vs ? row({ cls: 'lm-validate', tile: I.eye, title: inl(vl.how), sub: esc(vu), mono: true, verb: 'Try it',
                            attrs: ' data-view="' + esc(vs) + '" data-href="' + esc(vu) + '" data-title="' + esc(vl.how) + '"' })
        : /^https?:\/\//.test(vu) ? row({ cls: 'lm-validate', tile: I.eye, title: inl(vl.how), sub: esc(vu), mono: true, verb: 'Open ' + I.arrow, attrs: ' data-href="' + esc(vu) + '"' })
        : row({ cls: 'lm-validate static', tile: I.eye, title: inl(vl.how), sub: vu ? esc(vu) : '', mono: !!vu });
      // When the real check comes later, the row opens a demo of it and the
      // real moment is a quiet line under it.
      const later = typeof vl.later === 'string' && vl.later.trim()
        ? '<div class="lm-vlater"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg><span>' + inl(vl.later) + '</span></div>' : '';
      // A page to try AND a screenshot: two tiles side by side, so it reads as
      // a choice, not two steps.  The OR is in the tile names, "Try it
      // yourself" / "OR just look", with no mark between them.  Stacks on a phone.
      const tryOpens = !_isDownload(vu) && (vs || /^https?:\/\//.test(vu));
      if (shots.length && tryOpens) {
        const play = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M7 4.5v15l13-7.5z"/></svg>';
        const tryTile = '<button type="button" class="lm-row lm-validate vt vt-try"' +
          (vs ? ' data-view="' + esc(vs) + '" data-href="' + esc(vu) + '" data-title="' + esc(vl.how) + '"' : ' data-href="' + esc(vu) + '"') + '>' +
          '<span class="vt-h">' + play + ' Try it yourself</span><span class="vt-d">' + inl(vl.how) + '</span>' +
          '<span class="vt-act">' + (vs ? 'Open the demo' : 'Open it') + ' ' + I.arrow + '</span></button>';
        mv.push(band('Validate', '<div class="lm-vpair">' + tryTile + seeTileFor(' <span class="vt-orw">OR</span> just look') + '</div>' + later, 'lm-sec'));
      } else
      mv.push(band('Validate', '<div class="lm-rows">' + vr + shots.map(linkRow).join('') + '</div>' + later, 'lm-sec'));
    }
    // Screenshots always live in Validate: with nothing to try, a Validate of
    // just the pictures.
    // With nothing to try it is the same tile alone, "Just look" (a list of
    // picture rows beside the main thing reads poorly).
    if (shots.length && !shotsInValidate) mv.push(band('Validate', '<div class="lm-vpair lm-vone">' + seeTileFor(' Just look') + '</div>', 'lm-sec lm-vshots'));
    // Files to download stay together, with their buttons in view.
    // The thing the session made sits here, where the user acts, never in the
    // Summary's Full tab: the summary is about the work, the artifact is
    // reviewed here.
    if (dv) mv.push(band('Deliverable', deliverableBlock(dv), 'lm-sec'));

    const n = m.needs || { kind: 'none' };
    if (n.kind === 'action' && n.tried && n.tried.length) {
      mv.push(band('Tried', '<ul class="lm-tried">' + n.tried.map(x => '<li><span class="ic">' + I.x + '</span><span><span class="w">' + inl(x.what) + '</span><span class="y">' + inl(x.result) + '</span></span></li>').join('') + '</ul>' +
        (n.only_you ? '<p class="lm-onlyyou"><b>Why only you:</b> ' + inl(n.only_you) + '</p>' : ''), 'lm-sec'));
    }
    // An answer or a text to send: the band is named for what the user does and
    // holds only its own buttons, no "Nothing needed".  A finished fix keeps
    // its Next band as it was.
    const vb = (!n.kind || n.kind === 'none') ? _cardVerb(m) : '';
    if (vb === 'read' || vb === 'send') {
      // "Your verdict", as chips, on every answer and text ("Send it" and "Sent
      // it" read as the same word, so it says Done, the status it sets).
      mv.push(band('Your verdict', backToStrip(m.back_to) + (!lateRun ? '<div class="lm-yv">' + verdictRows(m.offer, m.offer_info) + '</div>' : ''), 'lm-quiet lm-act'));
    } else if (!n.kind || n.kind === 'none') {
      // Still running: "Nothing needed until 11:40" when the time is a clock time.
      const clock = m.type === 'working' && typeof n.eta === 'string' && !n.eta_minutes &&
        /^~?\s*(\d{1,2}:\d{2}(\s*[ap]\.?m\.?)?|\d{1,2}\s*[ap]\.?m\.?)\s*$/i.test(n.eta.trim()) ? n.eta.trim().replace(/^~\s*/, '') : '';
      // Next says only what the session does next; the verdict chips get their
      // own "Your verdict" band under it, with no line above them, so "nothing
      // needed" is never drawn beside buttons that do need an answer.  "Nothing needed." stays only
      // while the chips are not shown (an older card, a working one); CSS
      // hides it and the empty band otherwise.
      mv.push(band('Next', (clock ? '<b>Nothing needed until ' + esc(clock) + '.</b> ' : '<b class="lm-nn">Nothing needed.</b> ') +
        '<span class="lm-nx">' + inl(n.next || n.why || '') + '</span>' +
        (n.eta && !(etaMin && opts.clock) && !clock ? '<span class="lm-eta">' + esc(n.eta) + '</span>' : '') +
        // The verdict chips sit right under the Next line, in the same band.  The
        // wrapper keeps the .lm-yv chip styles and hides itself while the chips
        // are hidden.
        // A "Left waiting" strip stays above the verdict.
        backToStrip(m.back_to) +
        // A finished card's offer gets the same "Do what it suggested" chip,
        // ahead of Done, so a suggested next step is something to tap.  CSS shows
        // it only in the "verdict" state.
        (m.type !== 'working' ? '<div class="lm-yv lm-yv-in">' + verdictRows(m.offer, m.offer_info) + '</div>' : ''), 'lm-quiet'));
    } else {
      let x = '<p class="lm-ask">' + inl(n.ask) + '</p>';
      // Pictures are kept here: an asking card draws no screenshots anywhere
      // else.  Only a picture tied to a Decide choice goes inside that choice.
      let look = [].concat(n.look || [], askLook).filter(l => !optImg.has(l));
      // A decision is ONE Decide button; the choices, the page to look at and
      // a box for your own answer live in a full-screen view, one choice at a
      // time.
      // A split-view template (a form, pairs): one button opens every item.
      const split = n.kind === 'decision' ? _splitOf(n) : null;
      // An Approve whose replies carry screens and that has nothing in Look
      // is a pick between mockups sent under the wrong kind: draw it as the
      // Decide popup, or the pictures it carries are never shown.
      const screened = n.kind === 'approve' && !look.length && (n.replies || []).some(r => r && Array.isArray(r.screens) && r.screens.length);
      const decide = !!split || ((n.kind === 'decision' || screened) && n.replies && n.replies.length);
      if (split) {
        const t = _SPLIT[split.key], data = { ask: n.ask || '', why: n.why || '', tpl: split.key, items: split.items };
        // The items live in the popup only: listed on the card, eight form
        // questions buried the one button that opens them, and the reader
        // asked never to see them there.  The button says how many.
        x += '<button type="button" class="lm-decide" data-decide="' + esc(JSON.stringify(data)) + '">' +
          esc(t.button(split.items.length)) + '<span class="go">' + I.chev + '</span></button>';
      } else if (decide) {
        const pi = look.findIndex(l => !isImg(l) && _reviewSrc((l || {}).url));
        const page = pi >= 0 ? look.splice(pi, 1)[0].url : '';
        const data = { ask: n.ask || '', why: n.why || '', page, replies: n.replies.map((r, i) => { r = r || {};
          const k = String(r.key || String.fromCharCode(65 + i));
          const pics = [...optImg].filter(([, key]) => key === k).map(([l]) => ({ label: l.label || '', url: l.url }));
          const rr = pics.length ? Object.assign({}, r, { screens: [].concat(r.screens || [], pics) }) : r;
          return Object.assign({ key: k, label: r.label || '', detail: r.detail || '', reply: r.reply || r.label || '', recommended: !!r.recommended }, _tplFields(rr)); }) };
        // The choices are named on the band, the recommended one tagged, so
        // "which do you recommend" is answered without opening anything.
        if (n.replies.length > 1 && n.replies.some(r => r && r.recommended))
          x += '<ul class="lm-dlist">' + data.replies.map(r => '<li><b>' + esc(r.key) + '</b> ' + inl(r.label) +
            (r.recommended ? '<span class="rec">Recommended</span>' : '') + '</li>').join('') + '</ul>';
        x += '<button type="button" class="lm-decide" data-decide="' + esc(JSON.stringify(data)) + '">' +
          // The band above already reads "Decide", so the button names what it
          // opens, in the band's tone, not an inverted fill.
          (n.replies.length > 1 ? 'See the ' + n.replies.length + ' choices' : 'See the choice') +
          '<span class="go">' + I.chev + '</span></button>';
      }
      // A choice with something to look at gets ONE Review button: it opens
      // the page full screen over the chat with the choices in a picker, so
      // there is no separate tab to go to and come back from.  Only for pages
      // this app can show in a frame.
      // A To do's page is where the job is done, not options to review: it is
      // a plain row that opens the page alone, full screen, with no choices
      // laid over the bottom half of it.
      if (!decide && n.kind !== 'action' && n.replies && n.replies.length && look.length && !isImg(look[0]) && _reviewSrc((look[0] || {}).url)) {
        const l0 = look.shift();
        x += '<button type="button" class="lm-review" data-review="' + esc(l0.url) + '"><span class="ic">' + I.eye + '</span>' +
          '<span class="tx"><span class="tt">' + (n.kind === 'approve' ? 'Look at it' : 'Review the options') + '</span><span class="ts">' + inl(l0.label || 'Opens here, full screen') + '</span></span>' +
          '<span class="go">' + I.chev + '</span></button>';
      }
      // Pictures as rows with their picture, so what is asked about is seen.
      const lookPics = look.filter(isImg), lookRest = look.filter(l => !isImg(l));
      // An approval answered on its own page: the page is the button, so it
      // comes first and no picture stands above it.
      const pageFirst = n.kind === 'approve' && !(n.replies && n.replies.length);
      const picsHtml = lookPics.length ? '<div class="lm-rows lm-lookpics">' + lookPics.map(linkRow).join('') + '</div>' : '';
      const restHtml = lookRest.length ? '<div class="lm-rows lm-chips">' + lookRest.map(linkRow).join('') + '</div>' : '';
      x += pageFirst ? restHtml + picsHtml : picsHtml + restHtml;
      if (n.steps && n.steps.length) x += '<div class="lm-rows lm-steps">' + n.steps.map((sp, i) => sp.command
        ? copyRow({ icon: '<span style="font:600 10px var(--font-mono,monospace)">&gt;_</span>', title: sp.command, mono: true, sub: sp.text, text: sp.command })
        : row({ tile: String(i + 1), title: inl(sp.text), cls: 'static' })).join('') + '</div>';
      if (!decide && n.replies && n.replies.length) x += replyButtons(n.replies);
      x += '<div class="lm-sent">' + I.check + '<span>Reply sent:</span><b class="v"></b></div>';
      if (n.why) x += '<p class="lm-whyask"><b>Why I’m asking:</b> ' + inl(n.why) + '</p>';
      if (n.next) x += '<p class="lm-next"><b>Then:</b> ' + inl(n.next) + '</p>';
      if ((n.kind === 'decision' || n.kind === 'action') && !lateRun) x += verdictRows();
      mv.push(band(({ decision: 'Decide', approve: 'Approve', action: 'To do' })[n.kind] || 'Needed from you', x, 'lm-sec lm-needs'));
    }
    // Last in Review & respond: a side finding and its one button.
    mv.push(approvalBand(m.approval));
    mv.push(generalBand(m.general_rule));
    mv.push(findingBand(m.finding));
    // When the only part is a Read it / Send it whose buttons are hidden (an
    // older summary), Review & respond says so instead of standing empty.
    const onlyAct = mv.every(x => !x || x.indexOf('lm-act') !== -1);
    h += band('Review &amp; respond', (onlyAct ? '<p class="lm-line lm-none lm-mv-none">Nothing to do here.</p>' : '') + mv.join(''),
      'lm-sec lm-move' + (n.kind && n.kind !== 'none' ? ' lm-move-needs' : ''));
    return h + '</div>';

  }

  // A deliverable file marked "copy": true is a Copy row.  The text is
  // fetched when the card renders, never on the tap: iOS copies only inside
  // the tap's own call stack (same rule as the copy cards in smart-copy.js).
  // Only this app's own static files, so a card cannot make the page fetch
  // anything else.
  // It is handed over as a .txt FILE, not pasted text.  A web page cannot put a file on the
  // clipboard, so on a phone the tap opens the share sheet with the .txt
  // (its Copy puts the file on the clipboard; ChatGPT, Files, Mail take it
  // directly).  Elsewhere the tap saves the .txt.  The text is already
  // loaded, so the share runs inside the tap as iOS requires.
  function _shareFiles() {
    try {
      return typeof navigator !== 'undefined' && typeof navigator.canShare === 'function' && typeof File === 'function' &&
        !!(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
    } catch (_e) { return false; }
  }
  function _copyAsFile(r) {
    const text = r.dataset.copy;
    if (text == null) return;
    const name = decodeURIComponent(r.dataset.copySrc.split('/').pop() || 'text.txt').replace(/\.[^.]+$/, '') + '.txt';
    const vb = r.querySelector('.vb'), old = vb.innerHTML;
    const done = label => { r.classList.add('copied'); vb.innerHTML = I.check + ' ' + label; setTimeout(() => { r.classList.remove('copied'); vb.innerHTML = old; }, 1600); };
    const file = new File([text], name, { type: 'text/plain' });
    if (_shareFiles() && navigator.canShare({ files: [file] })) {
      navigator.share({ files: [file], title: name }).then(() => done('Shared')).catch(() => {});
      return;
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(file); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    done('Saved');
  }
  function _syncCopySrc(root) {
    root.querySelectorAll('.lm-row[data-copy-src]:not([data-copy])').forEach(r => {
      if (r.dataset.copyLoading) return;
      r.dataset.copyLoading = '1';
      fetch(r.dataset.copySrc, { credentials: 'same-origin' })
        .then(res => res.ok ? res.text() : Promise.reject(res.status))
        .then(t => { r.dataset.copy = t; r.removeAttribute('aria-disabled'); r.classList.remove('loading'); })
        .catch(() => { const vb = r.querySelector('.vb'); if (vb) vb.textContent = 'Could not load'; });
    });
  }

  // ── The verdict bar: only on the open session's newest card, only while
  //    it waits for your verdict (Review); "Session done" once it sleeps.
  function _syncDone() {
    if (window.VNLastCard !== _api) return;
    _queueSoon();   // a state change can mean a queued message was just handled
    _syncEarlier();
    const log = document.getElementById('live-log');
    if (!log) return;
    const cards = log.querySelectorAll('.lm.skim');
    const last = cards.length ? cards[cards.length - 1] : null;
    // A "Left waiting" strip only on the newest card: an older one's way
    // back is out of date.
    log.querySelectorAll('.lm-backto').forEach(b => { b.hidden = !last || b.closest('.lm') !== last || _isStripHidden(b); });
    // Also found bands the user hid with their cross stay hidden on every card.
    log.querySelectorAll('.lm-findband[data-strip]').forEach(b => { if (_isStripHidden(b)) b.hidden = true; });
    // "Deal with it" acts only from the newest card; the finding's text stays.
    log.querySelectorAll('.lm-find .go').forEach(b => { b.hidden = !last || b.closest('.lm') !== last; });
    // A summary in the live chat drawn by a chat that does not stamp its
    // messages yet (a tab on the old live-panel.js) is the open session's:
    // the live chat is rebuilt whenever the open session changes.
    { const open = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
      if (open) log.querySelectorAll('.lm.skim:not([data-sid])').forEach(c => { c.dataset.sid = open; }); }
    _syncRedo(log, last);
    _syncFlags(log);
    _syncDelete(log, last);
    _syncCopySrc(log);
    const all = log.querySelectorAll('.lm-finish');
    if (!all.length) return;
    const sid = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
    // The newest summary on screen sets the session's status when nothing from
    // the user follows it (session-verb.js noteCard): a status left over from an
    // earlier summary would hide this one's answer buttons.
    const msgs = log.querySelectorAll('.msg');
    const core = window.SessionVerbCore || window.SessionVerb;
    if (last && sid && core && typeof core.noteCard === 'function' && msgs.length && last.closest('.msg') === msgs[msgs.length - 1]) {
      try { core.noteCard(sid, JSON.parse(last.getAttribute('data-card') || 'null')); } catch (_e) { /* drawing only */ }
    }
    let d = sid && window.SessionVerb ? window.SessionVerb.display(sid) : '';
    // Which verdict buttons fit is the newest card's own kind, not the
    // sidebar's guess: an answer would show Done · Something else · Problem
    // when the sidebar had no card for the session and fell back to Review.
    // Review / Read / Send only; Decide, Standby and Done keep
    // the status's own rows.
    if ((d === 'review' || d === 'read' || d === 'send') && last) {
      let own = '';
      try { own = _cardVerb(JSON.parse(last.getAttribute('data-card') || '{}') || {}); } catch (_e) { own = ''; }
      if (own === 'read' || own === 'send') d = own;
    }
    const state = { review: 'verdict', read: 'read', send: 'send', decide: 'question', unblock: 'question', standby: 'standby', done: 'done' }[d] || '';
    all.forEach(f => {
      // A tapped Second opinion keeps saying so, alone, while the session works
      // and until the next summary lands (a newer card makes this one not last).
      const asked = !!(last && f.closest('.lm') === last && f.dataset.asked);
      const mine = asked || !!(last && f.closest('.lm') === last && state);
      f.hidden = !mine;
      if (mine) { f.classList.toggle('done', !asked && d === 'done'); f.dataset.state = asked ? 'asked' : state; }
    });
  }
  // ── Delete the session from its newest summary. A quiet trash at the
  //    bottom right of the NEWEST summary only (every summary in a thread is
  //    the same session). Tapping it turns that spot into "Delete session?"
  //    Delete · Cancel, with Cancel where the trash was so a double-tap can
  //    never delete; left alone it goes back after 6 s.
  const _TRASH = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>';
  function _syncDelete(log, last) {
    const sid = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
    const can = !!(last && sid && typeof window.deleteSession === 'function');
    log.querySelectorAll('.lm.lm-hasdel').forEach(c => {
      if (c === last && can) return;
      c.classList.remove('lm-hasdel');
      c.querySelectorAll(':scope > .lm-del, :scope > .lm-delask').forEach(e => e.remove());
    });
    if (!can || last.querySelector(':scope > .lm-del')) return;
    last.classList.add('lm-hasdel');
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'lm-del';
    b.title = 'Delete session';
    b.setAttribute('aria-label', 'Delete session');
    b.innerHTML = _TRASH;
    b.addEventListener('click', ev => { ev.preventDefault(); ev.stopPropagation(); _askDelete(last, b, sid); });
    last.appendChild(b);
  }
  function _askDelete(card, b, sid) {
    if (card.querySelector(':scope > .lm-delask')) return;
    b.hidden = true;
    const ask = document.createElement('div');
    ask.className = 'lm-delask';
    ask.setAttribute('role', 'group');
    ask.setAttribute('aria-label', 'Delete session?');
    ask.innerHTML = '<span class="q">Delete session?</span>' +
      '<button type="button" class="yes">Delete</button><button type="button" class="no">Cancel</button>';
    card.appendChild(ask);
    const t = setTimeout(close, 6000);
    function close() { clearTimeout(t); ask.remove(); b.hidden = false; }
    ask.addEventListener('click', ev => ev.stopPropagation());
    ask.querySelector('.no').addEventListener('click', close);
    ask.querySelector('.yes').addEventListener('click', () => {
      clearTimeout(t);
      ask.remove();
      b.hidden = false;
      try { window.deleteSession(sid, { confirmed: true }); } catch (_e) { /* the toast reports a failure */ }
    });
    // preventScroll: a plain focus() scrolled the thread under the tap.
    try { ask.querySelector('.no').focus({ preventScroll: true }); } catch (_e) { /* no focus */ }
  }
  // ── "Redo as…": on the open session's newest card only, while nothing
  //    from the user follows it.  It opens a popup with a drawing of every
  //    kind of card; the pick (and an optional note) goes to the session as
  //    the user's message, and the send-back is saved (src/web/card_feedback.py)
  //    with the user's message before the card, the card, the kind wanted,
  //    and later the redone card, so the rules can be tuned on real use.  Once
  //    sent, the corner says "Redoing as …" instead, read back from that
  //    message so a reload keeps it.
  function _syncRedo(log, last) {
    const sid = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
    log.querySelectorAll('.lm .lm-pillrow').forEach(row => {
      const card = row.closest('.lm');
      const after = card === last ? _replyAfter(card) : null;
      const said = after ? ((after.querySelector('.msg-body') || after).textContent || '') : '';
      const tag = _redoTag(said);
      let note = row.querySelector('.lm-redone');
      if (card === last && tag) {
        if (!note) { note = document.createElement('span'); note.className = 'lm-redone'; row.appendChild(note); }
        note.innerHTML = I.redo + esc(tag);
      } else if (note) note.remove();
    });
    _redoCapture(log, last, sid);
    _redoFlush();
  }

  // ── The red flag: "this summary was bad" ──
  // Every summary in a session's thread has a quiet Flag beside its status.
  // It opens a popup: tick any reasons (FLAG_REASONS; the server keeps the
  // same keys in src/web/card_flags.py), add a note, Send to fix.  The server
  // keeps the flag and starts a session in the VibeNode project that reads
  // this session's transcript and patches the summary rules.  The user stays
  // where they are; the card then reads "Flagged" (remembered per card).
  const FLAG_REASONS = [
    ['technical', 'Unnecessary technical details'],
    ['focus', 'Lost focus on my task'],
    ['long', 'Too long or wordy'],
    ['unanswered', "Didn't answer my question"],
    ['kind', 'Wrong kind of card'],
    ['unclear', 'Hard to follow'],
    ['chore', 'Left me a job it could do'],
    ['unbacked', 'Claims not backed up'],
  ];
  function _flagKey(card) { return 'vnFlagged:' + _cardKey(card); }
  function _markFlagged(btn) {
    btn.disabled = true;
    btn.classList.add('on');
    btn.innerHTML = I.flag + 'Flagged';
    btn.title = 'Flagged: a DevelopNode session is fixing the summary rules';
  }
  function _syncFlags(log) {
    const sid = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
    log.querySelectorAll('.lm-flag').forEach(b => {
      b.hidden = !sid;
      if (b.disabled) return;
      const card = b.closest('.lm');
      let on = false;
      try { on = !!(card && localStorage.getItem(_flagKey(card))); } catch (_e) { /* private mode */ }
      if (on) _markFlagged(b);
    });
  }
  let _fl = null;
  function _closeFlag() {
    if (!_fl) return;
    const r = _fl; _fl = null;
    r.scrim.classList.remove('on'); r.box.classList.remove('on');
    document.removeEventListener('keydown', r.onKey, true);
    setTimeout(() => { r.scrim.remove(); r.box.remove(); }, 180);
    try { r.btn.focus({ preventScroll: true }); } catch (_e) { /* gone */ }
  }
  // The popup: what was wrong (several), then, on the newest summary with
  // nothing of his after it, how this session should redo it: the same kind
  // (picked first), another kind (ticks "Wrong kind of card"), or not at all.
  function _openFlag(card, btn) {
    _closeFlag();
    let c = null;
    try { c = JSON.parse(card.getAttribute('data-card') || 'null'); } catch (_e) { c = null; }
    const log = card.closest('#live-log') || document;
    const cards = log.querySelectorAll('.lm.skim');
    const canRedo = !!(c && cards.length && cards[cards.length - 1] === card && !_replyAfter(card));
    const cur = _redoKindOf(c || {}), kinds = _redoKinds();
    const scrim = document.createElement('div');
    scrim.className = 'lm-rd-scrim';
    const box = document.createElement('div');
    box.className = 'lm-rd lm-fl';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-labelledby', 'lm-fl-h');
    box.innerHTML = '<h3 id="lm-fl-h">' + I.flag + 'What was wrong with this summary?</h3>' +
      '<p class="sub">Pick any that fit.' + (canRedo ? ' This session redoes its reply, and a' : ' A') +
      ' session in your DevelopNode project reads this session and fixes the summary rules so it stops happening.</p>' +
      '<div class="lm-fl-why" role="group" aria-label="What was wrong">' + FLAG_REASONS.map(([k, t]) =>
        '<button type="button" class="fr" data-reason="' + esc(k) + '" aria-pressed="false">' + esc(t) + '</button>').join('') + '</div>' +
      (canRedo ? '<div class="nl lm-fl-rh">Redo it as <span>(this one is ' + _an(cur.name) + ')</span></div>' +
        '<div class="lm-rd-kinds" role="group" aria-label="Redo it as">' + kinds.map(x => {
          const mine = x.k === cur.k;
          return '<button type="button" class="rk" data-kind="' + esc(x.k) + '" data-type="' + esc(x.type) + '" aria-pressed="' + mine + '">' +
            '<span class="sk">' + (REDO_SKETCH[x.k] || _SK_PLAIN) + '</span>' +
            '<span class="nm">' + (mine ? 'Same kind, better' : esc(x.name)) + '</span>' + (mine ? '<span class="ds">Redo this ' + esc(x.name) + ' card</span>' : (x.ds ? '<span class="ds">' + esc(x.ds) + '</span>' : '')) + '</button>';
        }).join('') + '</div>' +
        '<label class="lm-fl-noredo"><input type="checkbox"> Don’t redo it, only fix the rules</label>' : '') +
      '<label class="nl" for="lm-fl-note">Anything else? <span>(optional)</span></label>' +
      '<textarea id="lm-fl-note" class="lm-rd-note" rows="3" placeholder="e.g. I only wanted to know if it works"></textarea>' +
      '<div class="act"><button type="button" class="cx">Cancel</button><button type="button" class="go" disabled>Pick a reason</button></div>';
    document.body.appendChild(scrim);
    document.body.appendChild(box);
    const r = _fl = { scrim, box, card, btn, c, cur, canRedo, want: canRedo ? cur : null };
    const go = box.querySelector('.go'), note = box.querySelector('.lm-rd-note'), noRedo = box.querySelector('.lm-fl-noredo input');
    const picks = () => [...box.querySelectorAll('.fr[aria-pressed="true"]')].map(x => x.dataset.reason);
    const upd = () => {
      const n = picks().length, ok = n || note.value.trim();
      box.querySelectorAll('.rk').forEach(x => x.setAttribute('aria-disabled', String(!r.want)));
      go.disabled = !ok;
      go.textContent = !ok ? 'Pick a reason' : (r.want ? (r.want === cur ? 'Redo and fix' : 'Redo as ' + r.want.name + ' and fix') : 'Send to fix') + (n ? ' (' + n + ')' : '');
    };
    note.addEventListener('input', upd);
    if (noRedo) noRedo.addEventListener('change', () => {
      r.want = noRedo.checked ? null : (kinds.find(x => x.k === (box.querySelector('.rk[aria-pressed="true"]') || {}).dataset?.kind) || cur);
      upd();
    });
    r.onKey = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); ev.preventDefault(); _closeFlag(); } };
    document.addEventListener('keydown', r.onKey, true);
    scrim.addEventListener('click', _closeFlag);
    box.addEventListener('click', ev => {
      ev.stopPropagation();
      const f = ev.target.closest('.fr');
      if (f) { f.setAttribute('aria-pressed', String(f.getAttribute('aria-pressed') !== 'true')); upd(); return; }
      const k = ev.target.closest('.rk');
      if (k) {
        if (noRedo && noRedo.checked) { noRedo.checked = false; }
        r.want = kinds.find(x => x.k === k.dataset.kind) || cur;
        box.querySelectorAll('.rk').forEach(x => x.setAttribute('aria-pressed', String(x === k)));
        // Another kind is the "wrong kind of card" reason.
        if (r.want !== cur) { const w = box.querySelector('.fr[data-reason="kind"]'); if (w) w.setAttribute('aria-pressed', 'true'); }
        upd();
        return;
      }
      if (ev.target.closest('.cx')) { _closeFlag(); return; }
      if (ev.target.closest('.go') && !go.disabled) _flagSend(r, picks(), note.value.trim());
    });
    upd();
    requestAnimationFrame(() => { scrim.classList.add('on'); box.classList.add('on'); });
    const first = box.querySelector('.fr');
    try { first && first.focus({ preventScroll: true }); } catch (_e) { /* ok */ }
  }
  async function _flagSend(r, reasons, note) {
    const go = r.box.querySelector('.go');
    go.disabled = true; go.textContent = 'Sending…';
    const sid = _targetSession(r.card) || '';
    let project = '';
    try { project = localStorage.getItem('activeProject') || ''; } catch (_e) { /* private mode */ }
    const yours = _yourMessageBefore(r.card);
    let d = null;
    const flagBody = { session: sid, project, reasons, note, card: r.c, your_message: yours };
    try {
      const res = await fetch('/api/card-flag', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(flagBody) });
      d = await res.json().catch(() => null);
      // A web server started before the flag route answers 404: the flag
      // waits in the outbox (posted once the server has the route) and the
      // redo below still goes to this session, so Send never fails for that.
      if (res.status === 404) { _redoQueue('/api/card-flag', flagBody); d = { id: 'queued', queued: true }; }
      else if (!res.ok && !(d && d.id)) d = null;
    } catch (_e) { d = null; }
    if (!d) {
      go.disabled = false; go.textContent = 'Try again';
      if (typeof showToast === 'function') showToast('Couldn’t send the flag. Try again.', true);
      return;
    }
    // This session redoes its reply: the same kind, or the kind he picked.
    let redone = '';
    if (r.want) {
      const why = reasons.map(k => (FLAG_REASONS.find(x => x[0] === k) || [k, k])[1]).filter(t => r.want === r.cur || t !== 'Wrong kind of card');
      const off = [why.join(', '), note].filter(Boolean).join('. ');
      const msg = r.want === r.cur ? _flagRedoMessage(r.c, reasons, note) : _redoMessage(r.c, r.want, off);
      if (_send(msg, r.card, true)) {
        redone = r.want === r.cur ? 'Redoing' : 'Redoing as ' + r.want.name;
        const id = 'rd-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
        _redoQueue('/api/card-feedback', { id, session: sid, project, your_message: yours, card: r.c, card_kind: r.cur.k,
          wanted: r.want.k, note: off, message: msg });
        try { localStorage.setItem('vnRedoPending:' + sid, JSON.stringify({ id, from: _cardKey(r.card) })); } catch (_e) { /* private mode */ }
        let tag = r.card.querySelector('.lm-pillrow .lm-redone');
        if (!tag) { tag = document.createElement('span'); tag.className = 'lm-redone'; r.card.querySelector('.lm-pillrow').appendChild(tag); }
        tag.innerHTML = I.redo + esc(redone);
      } else {
        _sendFail('Flag sent, but this session couldn’t be asked to redo it. Type it in the box below.');
      }
    }
    try { localStorage.setItem(_flagKey(r.card), d.id || '1'); } catch (_e) { /* private mode */ }
    _markFlagged(r.btn);
    _closeFlag();
    if (typeof showToast === 'function') {
      if (d.queued) showToast('Flagged. ' + (redone ? 'This session is redoing it. ' : '') + 'The summary-rules fix starts after the next web server restart.');
      else showToast(d.ok ? 'Flagged. ' + (redone ? 'This session is redoing it; a' : 'A') + ' DevelopNode session is fixing the summary rules: ' + (d.name || 'Fix summary')
        : 'Flag saved, but the fixing session didn’t start: ' + (d.error || 'unknown error'), !d.ok);
    }
  }
  /** The user's message the card answered: the nearest one above it. */
  function _yourMessageBefore(card) {
    for (let n = card.closest('.msg'); n && (n = n.previousElementSibling);) {
      if (n.classList.contains('msg') && n.classList.contains('user') && !n.classList.contains('vn-event-msg')) {
        return String((n.querySelector('.msg-body') || n).textContent || '').trim().slice(0, 20000);
      }
    }
    return '';
  }
  function _cardKey(card) {
    const s = card.getAttribute('data-card') || '';
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return s.length + ':' + h;
  }
  // The redone card joins the same record once it has landed: the newest
  // card, after the user's "Wrong kind of card" message, with the session no longer
  // working (a card sent back by the end-of-turn check is not the answer).
  function _redoCapture(log, last, sid) {
    if (!sid || !last) return;
    let p = null;
    try { p = JSON.parse(localStorage.getItem('vnRedoPending:' + sid) || 'null'); } catch (_e) { p = null; }
    if (!p || !p.id || _cardKey(last) === p.from) return;
    if (typeof sessionKinds !== 'undefined' && sessionKinds && sessionKinds[sid] === 'working') return;
    let asked = false;
    for (let n = last.closest('.msg'); n && (n = n.previousElementSibling);) {
      if (n.classList.contains('msg') && n.classList.contains('user') && !n.classList.contains('vn-event-msg')) {
        asked = !!_redoTag((n.querySelector('.msg-body') || n).textContent || '');
        break;
      }
    }
    if (!asked) return;
    let c = null;
    try { c = JSON.parse(last.getAttribute('data-card') || 'null'); } catch (_e) { c = null; }
    if (!c) return;
    try { localStorage.removeItem('vnRedoPending:' + sid); } catch (_e) { /* ok */ }
    _redoQueue('/api/card-feedback/' + encodeURIComponent(p.id) + '/redo', { redo_card: c, redo_kind: _redoKindOf(c).k });
  }
  // Records wait in this browser until the web server takes them (a server
  // not yet restarted onto the route answers 404), so none is lost.
  const _RD_OUTBOX = 'vnCardFeedbackOutbox';
  function _redoQueue(url, body) {
    let box = [];
    try { box = JSON.parse(localStorage.getItem(_RD_OUTBOX) || '[]') || []; } catch (_e) { box = []; }
    box.push({ url, body });
    try { localStorage.setItem(_RD_OUTBOX, JSON.stringify(box.slice(-50))); } catch (_e) { /* full: send it now anyway */ }
    _redoFlush(true);
  }
  let _rdFlushAt = 0, _rdFlushing = false, _rdPass = 0;
  function _redoFlush(now) {
    if (_rdFlushing || typeof fetch !== 'function') return;
    if (!now && Date.now() - _rdFlushAt < 60000) return;
    let box = [];
    try { box = JSON.parse(localStorage.getItem(_RD_OUTBOX) || '[]') || []; } catch (_e) { box = []; }
    if (!box.length) return;
    _rdFlushing = true; _rdFlushAt = Date.now();
    const item = box[0];
    fetch(item.url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(item.body) })
      .then(res => {
        _rdFlushing = false;
        // 400 / 413: a record the server will never take; drop it so it
        // cannot hold up the ones behind it.  Anything else waits.
        if (!res.ok && res.status !== 400 && res.status !== 413) {
          // A route this server does not have yet (404) goes to the back, so
          // it never holds up the records behind it; one pass per flush.
          let cur = [];
          try { cur = JSON.parse(localStorage.getItem(_RD_OUTBOX) || '[]') || []; } catch (_e) { cur = []; }
          if (res.status === 404 && (_rdPass = (_rdPass || 0) + 1) < cur.length) {
            const j = cur.findIndex(x => x.url === item.url && JSON.stringify(x.body) === JSON.stringify(item.body));
            if (j !== -1) cur.push(cur.splice(j, 1)[0]);
            try { localStorage.setItem(_RD_OUTBOX, JSON.stringify(cur)); } catch (_e) { /* ok */ }
            _redoFlush(true);
          } else _rdPass = 0;
          return;
        }
        _rdPass = 0;
        let cur = [];
        try { cur = JSON.parse(localStorage.getItem(_RD_OUTBOX) || '[]') || []; } catch (_e) { cur = []; }
        const i = cur.findIndex(x => x.url === item.url && JSON.stringify(x.body) === JSON.stringify(item.body));
        if (i !== -1) cur.splice(i, 1);
        try { localStorage.setItem(_RD_OUTBOX, JSON.stringify(cur)); } catch (_e) { /* ok */ }
        if (cur.length) _redoFlush(true);
      })
      .catch(() => { _rdFlushing = false; });
  }

  // Something else / Problem / Change it: the chat box opens with a starter
  // line; Ask more opens it empty.
  const _VERDICT_PREFIX = { next: 'That’s done. Next: ', bad: 'Problem: ', change: 'Change: ', other: 'Not that. Instead: ', ask: '' };
  function _verdictPrefix(kind) {
    const ta = document.getElementById('live-input-ta');
    if (!ta) return;
    const pre = _VERDICT_PREFIX[kind], cur = ta.value || '';
    const bare = !cur.trim() || Object.values(_VERDICT_PREFIX).some(p => cur === p);
    ta.value = bare ? pre : pre + cur;
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    try { ta.focus({ preventScroll: true }); } catch (_e) { ta.focus(); }
    try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (_e) { /* ok */ }
  }
  // ── Answered: a Needs-you card goes green once the user has replied.  A
  //    reply sent from the card marks it at once; any user message after the card in the
  //    thread marks it too, so a redraw or a reload keeps it green and an
  //    answer typed in the chat box counts.
  function _markAnswered(root, text) {
    if (!root || !root.classList || !root.classList.contains('t-needs') || root.classList.contains('lm-answered')) return;
    let kind = '';
    try { kind = ((JSON.parse(root.getAttribute('data-card') || '{}') || {}).needs || {}).kind || ''; } catch (_e) { kind = ''; }
    const label = kind === 'decision' ? 'Decided' : 'Answered';
    root.classList.add('lm-answered');
    const pill = root.querySelector('.lm-head .lm-pill');
    if (pill) pill.innerHTML = I.check + esc(label);
    const jump = root.querySelector('.lm-stick .jump');
    if (jump) { const st = document.createElement('span'); st.className = 'st'; st.innerHTML = I.check + esc(label); jump.replaceWith(st); }
    const t = String(text || '').trim();
    const short = t.length > 90 ? t.slice(0, 89) + '…' : t;
    const btn = root.querySelector('.lm-decide');
    if (btn && !btn.dataset.sent) {
      btn.dataset.sent = '1';
      btn.classList.add('sent');
      btn.innerHTML = I.check + '<span>' + (short ? 'Sent: “' + esc(short) + '”' : 'Answered') + '</span>';
    }
    const group = root.querySelector('.lm-rows .lm-row.reply') ? root.querySelector('.lm-row.reply').closest('.lm-rows') : null;
    if (group && !group.classList.contains('done')) {
      const hit = [...group.querySelectorAll('.lm-row.reply')].find(x => (x.dataset.reply || '').trim() === t);
      if (hit) group.querySelectorAll('.lm-row.reply').forEach(x => x.classList.toggle('picked', x === hit));
      group.classList.add('done');
    }
    const sent = root.querySelector('.lm-sent');
    if (sent && !btn && !sent.classList.contains('on') && short) { sent.querySelector('.v').textContent = '“' + short + '”'; sent.classList.add('on'); }
  }
  /** The user's first message after a card's own message, or null. */
  function _replyAfter(card) {
    const msg = card.closest('.msg');
    for (let n = msg && msg.nextElementSibling; n; n = n.nextElementSibling) {
      if (n.classList.contains('msg') && n.classList.contains('user') && !n.classList.contains('vn-event-msg')) return n;
    }
    return null;
  }
  // Does the user's message answer this card?  A reply's own words, its label, or
  // its key alone ("B", "go with B"); for an action, "done" / "I did it".
  // A question back or a change of topic leaves the card waiting on the user.
  // The card and the earlier-tasks rows both use this.
  const _norm = t => String(t || '').toLowerCase().replace(/\s+/g, ' ').trim();
  // The Decide popup's first tab, "Now", keeps things as they are.  Its
  // button is a choice the popup itself offers, so its words answer a
  // decision like any reply's (twin: NOW_REPLY in src/engine/handoff_evidence.py).
  const _NOW_LABEL = 'Keep it as it is', _NOW_REPLY = 'Keep it as it is: no change';
  function _answers(c, text) {
    const n = (c && c.needs) || {};
    const said = _norm(text);
    if (!said) return false;
    // A form is answered by the one message its popup sends.
    // A split-view template (a form, pairs) is answered by the one message its popup sends.
    if (Object.keys(_SPLIT).some(k => Array.isArray(n[k]) && n[k].length && said.indexOf(_norm(_SPLIT[k].prefix)) === 0)) return true;
    const rs = (Array.isArray(n.replies) ? n.replies : []).map(r => r || {});
    // The reply's own words (what its button sends) count wherever they sit.
    if (rs.some(r => { const v = _norm(r.reply); return v.length >= 3 && said.indexOf(v.slice(0, 40)) !== -1; })) return true;
    // A label or key counts only as the whole message, after an optional
    // "go with" / "pick": a message that only names a choice ("What does
    // Always a demo mean?", "not sure Always a demo fits") answers nothing.
    const pick = said.replace(/^(?:(?:go with|pick|choose|i pick|i choose|let's do|lets do|let's go with|lets go with)\s+)?(?:option\s+)?/, '')
      .replace(/[.!,]?(?:\s+(?:please|thanks))?[.!]?$/, '').trim();
    if (n.kind === 'decision' && (said.indexOf(_norm(_NOW_REPLY)) !== -1 || pick === _norm(_NOW_LABEL))) return true;
    if (rs.some(r => { const v = _norm(r.label).replace(/[.!]+$/, ''); return v.length >= 3 && pick === v; })) return true;
    const keys = rs.map((r, i) => String(r.key || String.fromCharCode(65 + i)).toLowerCase());
    if (/^[a-z0-9]$/.test(pick) && keys.indexOf(pick) !== -1) return true;
    // A key inside a sentence after a go word ("lets do f and ..."), the
    // twin of _KEY_IN_SENTENCE in src/engine/handoff_evidence.py.
    const named = new Set();
    said.replace(/(?:^|\b(?:do|go with|with|pick|choose|use|take|build|ship|prefer|want|like|love|option|variant)\s+)([a-z0-9])(?=\s*(?:$|[.!,;:]|\s(?:and|but|then|please|thanks|is|looks|it|for|now|however|though|except|with|instead|only|so|minus|plus)\b))/g,
      (m, k, off) => { if (keys.indexOf(k) === -1) return m;
        // judged by its own clause, like the stop check
        const rest = said.slice(off + m.length), stop = rest.match(/[,.;!?]/);
        if (!(stop ? stop[0] === '?' : /\?\s*$/.test(said))) named.add(k); return m; });
    if (named.size === 1) return true;
    if (n.kind === 'action' && /^(?:done|did it|i did it|i've done it|logged in|i logged in|finished)\b/.test(said) && !/\?\s*$/.test(said)) return true;
    return false;
  }
  function _syncAnswered() {
    if (window.VNLastCard !== _api) return;
    const log = document.getElementById('live-log');
    if (!log) return;
    log.querySelectorAll('.lm.skim.t-needs:not(.lm-answered)').forEach(card => {
      const u = _replyAfter(card);
      if (!u) return;
      const body = u.querySelector('.msg-body') || u;
      let c = null;
      try { c = JSON.parse(card.getAttribute('data-card') || 'null'); } catch (_e) { c = null; }
      if (!_answers(c, body.textContent || '')) return;
      _markAnswered(card, body.textContent || '');
    });
  }
  let _sockHooked = false;
  function _hookSocket() {
    if (_sockHooked || typeof socket === 'undefined' || !socket || !socket.on) return;
    _sockHooked = true;
    // Registered after socket.js's own handler, so the session's state is
    // already updated when this runs.
    socket.on('session_state', () => requestAnimationFrame(() => { _syncDone(); _syncAnswered(); }));
  }

  // ── Placeholders → cards ──
  function _when(ms) {
    if (!ms) return '';
    try { return new Date(ms).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); } catch (_e) { return ''; }
  }
  // ── A new card is aligned by its title when it arrives. The scrolling
  //    is ThreadScroll.landCard (thread-scroll.js). The TRIGGER is here as
  //    well, because this file reaches an open tab without a reload
  //    (live-assets.js) and the thread code does not: a tab left open can
  //    still run older thread code. A card drawn for a message that is
  //    not yet in the page is a live arrival (renderLiveEntry builds the
  //    message, then appends it); a redraw works on a connected one. One such
  //    draw in a frame is an arrival; several are a full render of the thread.
  let _fresh = 0, _freshEl = null, _freshRaf = 0;
  /** null: one more fresh draw this frame (card or not); an element: the card it drew. */
  function _noteFresh(el) {
    if (el) _freshEl = el; else _fresh++;
    if (_freshRaf) return;
    _freshRaf = requestAnimationFrame(() => {
      _freshRaf = 0;
      const n = _fresh, el = _freshEl;
      _fresh = 0; _freshEl = null;
      if (window.VNLastCard !== _api || n !== 1 || !el) return;
      const log = document.getElementById('live-log');
      const msg = el.closest && el.closest('.msg');
      if (!log || !msg || !log.contains(msg)) return;
      const msgs = log.querySelectorAll('.msg');
      if (msgs[msgs.length - 1] !== msg) return;
      _landCard(msg, log);
    });
  }
  function _landCard(msg, log) {
    if (window.ThreadScroll && typeof ThreadScroll.landCard === 'function') { ThreadScroll.landCard(msg); return; }
    // Older thread code on this tab (no landCard): land it here, its title
    // at the top of the thread's box.
    const go = () => {
      if (!msg.isConnected) return;
      const top = msg.getBoundingClientRect().top - log.getBoundingClientRect().top + log.scrollTop - 8;
      log.scrollTop = Math.max(0, top);
    };
    go(); requestAnimationFrame(go); setTimeout(go, 250);
  }

  // A card that passed the checks can still have a list written as a
  // sentence (the checks stop polishing after two send-backs).  Give every
  // list the shape render() expects instead of letting .map throw.
  function _shapeCard(card) {
    const m = Object.assign({}, card);
    const list = v => Array.isArray(v) ? v : (v == null || v === '' ? [] : [v]);
    const asCheck = v => (v && typeof v === 'object') ? v : { check: String(v), ok: true };
    m.verified = list(m.verified).map(asCheck);
    ['links', 'asks'].forEach(k => { if (k in m) m[k] = list(m[k]).filter(x => x && typeof x === 'object'); });
    if (m.compare && typeof m.compare === 'object') {
      m.compare = Object.assign({}, m.compare);
      if ('rows' in m.compare) m.compare.rows = list(m.compare.rows).filter(x => x && typeof x === 'object');
      ['before', 'after'].forEach(k => { if (k in m.compare) m.compare[k] = list(m.compare[k]).map(String); });
    } else if ('compare' in m) delete m.compare;
    if (m.status && typeof m.status === 'object') {
      m.status = Object.assign({}, m.status);
      ['done', 'remaining', 'broken'].forEach(k => { if (k in m.status) m.status[k] = list(m.status[k]); });
    } else if ('status' in m) delete m.status;
    if (m.needs && typeof m.needs === 'object') {
      m.needs = Object.assign({}, m.needs);
      ['look', 'steps', 'replies', 'tried'].forEach(k => { if (k in m.needs) m.needs[k] = list(m.needs[k]); });
    } else m.needs = { kind: 'none' };
    return m;
  }

  function _plainCard(card) {
    const s = v => (typeof v === 'string' ? v.trim() : '');
    const parts = [s(card.title), s(card.headline), s(card.answer)].filter(Boolean);
    return '<div class="lm skim lm-plain">' + parts.map((p, i) => (i ? '<p>' : '<h3 class="lm-title">') + inl(p) + (i ? '</p>' : '</h3>')).join('') + '</div>';
  }

  // ── The Short / Plain words / Full pick survives a redraw ─────────────
  // A session's thread is drawn again on live updates (a new message, a status
  // change), and every card used to come back on its first tab: someone reading
  // Plain words was flipped back to Short.  The pick is kept per card (its JSON)
  // and per switch on it, for this browser tab, and put back after each draw.
  const _DEPTH_KEY = 'vnDepthPick';
  let _depthPicks = null;
  function _depthStore() {
    if (_depthPicks) return _depthPicks;
    try { _depthPicks = JSON.parse(sessionStorage.getItem(_DEPTH_KEY) || '{}') || {}; } catch (_e) { _depthPicks = {}; }
    return _depthPicks;
  }
  function _depthHash(str) {
    let h = 5381;
    for (let i = 0; i < str.length; i++) h = ((h << 5) + h + str.charCodeAt(i)) | 0;
    return (h >>> 0).toString(36) + ':' + str.length;
  }
  function _depthScope(el) {
    return el.closest('.lm-depth-scope') || el.closest('.lm-answer');
  }
  // A card is told apart by its JSON, the session and the message it sits in
  // (the same card can be printed twice in one thread), and a switch on it by
  // its kind and which one of that kind it is (an approval and a finding on
  // one card share a class).
  function _depthScopeKey(scope) {
    const card = scope && scope.closest('[data-card]');
    const raw = card && card.getAttribute('data-card');
    if (!raw) return '';
    const msg = card.closest('.msg');
    const where = (card.dataset.sid || (msg && msg.dataset.sid) || '') + '@' + ((msg && msg.dataset.ts) || '');
    let name = 'answer';
    if (scope.classList.contains('lm-depth-scope')) {
      name = [...scope.classList].filter(c => c !== 'lm-depth-scope').sort().join('.');
      const same = [...card.querySelectorAll('.lm-depth-scope')].filter(x => x.className === scope.className);
      name += '#' + same.indexOf(scope);
    }
    return _depthHash(raw) + '|' + where + '|' + name;
  }
  // An explanation panel the person opened (a finding's, an approval's, a
  // suggestion's) is open again after a redraw, its button saying so.
  function _depthPanelButton(xp) {
    if (xp.classList.contains('v-offer-xp')) {
      const prev = xp.previousElementSibling;
      return prev && prev.querySelector('.v-offer-info');
    }
    const dd = xp.closest('.dd');
    return dd && dd.querySelector('.lm-find-info');
  }
  function _depthRememberOpen(xp) {
    try {
      const key = _depthScopeKey(xp);
      if (key) _depthSave(key + '|open', xp.hidden ? '' : '1');
    } catch (_e) { /* never in the way */ }
  }
  // One place writes the store: a value of '' removes the entry; the newest
  // 300 entries (tab picks and open panels alike) are kept.
  function _depthSave(key, value) {
    try {
      const st = _depthStore();
      delete st[key];
      if (value) st[key] = value;
      const keys = Object.keys(st);
      for (let i = 0; i < keys.length - 300; i++) delete st[keys[i]];
      sessionStorage.setItem(_DEPTH_KEY, JSON.stringify(st));
    } catch (_e) { /* never in the way */ }
  }
  function _depthRemember(btn) {
    try {
      const key = _depthScopeKey(_depthScope(btn));
      if (key) _depthSave(key, btn.dataset.depth);
    } catch (_e) { /* never in the way */ }
  }
  function _depthRestore(root) {
    try {
      const st = _depthStore();
      if (!root || !Object.keys(st).length) return;
      root.querySelectorAll('.lm-depth-scope, .lm-answer').forEach(scope => {
        const key = _depthScopeKey(scope);
        if (st[key + '|open'] && scope.classList.contains('lm-depth-scope') && scope.hidden) {
          scope.hidden = false;
          const b = _depthPanelButton(scope);
          if (b) b.setAttribute('aria-expanded', 'true');
        }
        const want = st[key];
        if (!want) return;
        const btns = [...scope.querySelectorAll('.lm-depth-b')].filter(b => _depthScope(b) === scope);
        if (!btns.some(b => b.dataset.depth === want)) return;
        btns.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.depth === want)));
        [...scope.querySelectorAll('.lm-depth-p')].filter(p => _depthScope(p) === scope)
          .forEach(p => { p.hidden = p.dataset.depth !== want; });
      });
    } catch (_e) { /* never in the way */ }
  }

  function renderIn(container) {
    if (!container || !container.querySelectorAll) return;
    const fresh = !container.isConnected;
    if (fresh) _noteFresh(null);   // counted even when nothing in it is a card: a full render is many draws
    container.querySelectorAll('.vn-card-ph').forEach(ph => {
      let card = null;
      try { card = JSON.parse(ph.getAttribute('data-card') || ''); } catch (_e) { card = null; }
      if (!card || typeof card !== 'object' || Array.isArray(card) || !card.headline) return;  // stays as code
      const msg = ph.closest('.msg');
      const ts = msg && msg.dataset.ts ? Number(msg.dataset.ts) * 1000 : 0;
      const wrap = document.createElement('div');
      // One card that cannot be drawn must never stop the thread: an
      // exception here would escape into the log render and every message after
      // it would vanish (e.g. a card whose "verified" is a sentence).
      // Draw it from a cleaned copy; if even that fails, draw its words.
      try {
        wrap.innerHTML = render(_shapeCard(card), { clock: ts ? String(ts) : '', when: _when(ts) });
      } catch (err) {
        try { console.warn('[last-card] could not draw a card, drawing its text', err); } catch (_e) { /* no console */ }
        wrap.innerHTML = _plainCard(card);
      }
      const el = wrap.firstElementChild;
      // Keep the card's JSON on it so live-assets.js can redraw it when
      // this file changes on disk (no page reload).
      if (el) {
        el.setAttribute('data-card', ph.getAttribute('data-card') || '');
        // The session that wrote it (live-panel.js stamps each message):
        // every button on it answers that session and no other.
        if (msg && msg.dataset.sid) el.dataset.sid = msg.dataset.sid;
        ph.replaceWith(el); if (fresh) _noteFresh(el);
        _syncRecords(el);
      }
    });
    _depthRestore(container);
    _syncCopySrc(container);
    _syncTiming();
    _tick();
    // A summary that arrives live is drawn before its message is on the page,
    // so the ticker above found no clock and never started: the summary sat on
    // "running for 0:00".  Start it again once the message is in the thread.
    if (fresh) { const again = () => { _syncTiming(); _tick(); }; setTimeout(again, 0); setTimeout(again, 400); setTimeout(again, 1500); }
    _hookSocket();
    requestAnimationFrame(() => { _syncDone(); _syncAnswered(); _queueSoon(); _syncEarlier(); _syncAsked(); _syncRides(); });
    _tabUse.observe(container);
  }

  // ── The request a summary answers, right above Summary ───────────────
  // A summary did not show the request it answers, so reading one meant
  // scrolling back for it.  It is drawn between the top block and the
  // Summary band (the depth switch), with no box of its own: the
  // session's short version of the request ("you_asked"), up to two lines.
  // A summary without one shows the user's own words there instead (the
  // message above it in the thread, else the card's This task line), so the
  // box never depends on the session.  Opened, it shows the whole message.
  function _youAskedBox(m) {
    const own = typeof m.you_asked === 'string' ? m.you_asked.replace(/\s+/g, ' ').trim() : '';
    const task = !own && m.zoom && typeof m.zoom.task === 'string' ? m.zoom.task.trim() : '';
    const text = own || task;
    // "own": no short version from the session, so _syncAsked() may put the
    // user's message itself here.  Drawn hidden when there are no words yet.
    return '<div class="lm-ya' + (own ? '' : ' own') + '" aria-expanded="false"' + (text ? '' : ' hidden') + '>' +
      '<span class="lm-ya-top"><span class="lm-ya-txt"><span class="lm-ya-l">What you asked</span><span class="lm-ya-s">' + esc(text) + '</span></span>' +
      '<span class="lm-ya-chev" aria-hidden="true"></span></span>' +
      '<span class="lm-ya-full"><span class="lm-ya-fl">Your full message</span><span class="lm-ya-ft"></span></span></div>';
  }
  /** The user's message a summary answers: the nearest bubble of theirs above
   *  it.  Automated messages are not `.msg.user`, and a line a script posted
   *  (`vn-event-msg`) is not the user's, so neither is taken. */
  function _askedSource(card, known) {
    const msg = card.closest('.msg');
    if (!msg) return null;
    if (known && known.isConnected && known.parentNode === msg.parentNode &&
        (known.compareDocumentPosition(msg) & Node.DOCUMENT_POSITION_FOLLOWING)) return known;
    for (let el = msg.previousElementSibling; el; el = el.previousElementSibling) {
      const c = el.classList;
      if (c && c.contains('msg') && c.contains('user') && !c.contains('vn-event-msg')) return el;
    }
    return null;
  }
  const _flat = s => String(s || '').replace(/\s+/g, ' ').trim();
  // The line the composer adds for an attached picture or file ("Image:
  // <saved path>") is an address on this machine, not something the user said.
  const _ATTACHED = /^[ \t]*(Image|File): (?:\/|~|[A-Za-z]:[\\/])\S.*$/gm;
  /** The user's message, two ways: `whole` names each attachment in place of
   *  its address, `words` is only what they wrote.  The thread cuts a long
   *  bubble, so the whole message is read from where the bubble keeps it. */
  function _askedText(src) {
    const body = src && src.querySelector('.msg-body');
    const raw = src && typeof src._vnFullText === 'string' ? src._vnFullText
      : body ? String(body.innerText || body.textContent || '') : '';
    const text = raw.replace(/ /g, ' ');
    return {whole: text.replace(_ATTACHED, (line, kind) => kind === 'Image' ? '(picture attached)' : '(file attached)').trim(),
            words: text.replace(_ATTACHED, '').replace(/\n{3,}/g, '\n\n').trim()};
  }
  function _syncAsked() {
    if (window.VNLastCard !== _api) return;
    document.querySelectorAll('#live-log .lm[data-card] .lm-ya').forEach(box => {
      const card = box.closest('.lm'), s = box.querySelector('.lm-ya-s'), ft = box.querySelector('.lm-ya-ft');
      if (!card || !s || !ft) return;
      const src = _askedSource(card, box._src), body = src && src.querySelector('.msg-body');
      const kept = src && typeof src._vnFullText === 'string' ? src._vnFullText.length : -1;
      const stamp = (body ? body.textContent.length : -1) + ':' + kept + ':' + box.clientWidth;
      if (box._src === src && box._stamp === stamp) return;   // nothing it reads has changed
      box._src = src; box._stamp = stamp;
      const said = _askedText(src), full = said.whole;
      const own = box.classList.contains('own');
      if (own) {
        // The words they wrote; a message that was only a picture keeps the
        // card's This task line, and names the attachment when there is none.
        if (box._task === undefined) box._task = s.textContent;
        const line = said.words || box._task || full;
        if (s.textContent !== line) s.textContent = line;
      }
      box.hidden = !s.textContent.trim();
      // Words found for a box that waited in the top block: it becomes the
      // row right above Summary, as a box drawn with words is.
      const sum = card.querySelector(':scope > .lm-answer');
      if (!box.hidden && sum && box.parentElement && box.parentElement.classList.contains('lm-head')) {
        const row = document.createElement('div'); row.className = 'lm-dl lm-sec lm-asked';
        row.innerHTML = '<div class="dt">What you asked</div><div class="dd"></div>';
        row.lastElementChild.appendChild(box); sum.insertAdjacentElement('beforebegin', row);
      }
      // A second block for the whole message only when it says more than the short line.
      const more = !own && !!full && _flat(full) !== _flat(s.textContent);
      if (more) { if (ft.textContent !== full) ft.textContent = full; } else ft.textContent = '';
      box.classList.toggle('has-full', more);
      // Something to open: the whole message, or a short line cut at two lines.
      const cut = box.classList.contains('open') ? box.classList.contains('can-open') && !more : s.scrollHeight - s.clientHeight > 2;
      const can = more || cut;
      box.classList.toggle('can-open', can);
      if (can) { box.setAttribute('role', 'button'); box.tabIndex = 0; }
      else { box.removeAttribute('role'); box.removeAttribute('tabindex'); box.classList.remove('open'); box.setAttribute('aria-expanded', 'false'); }
    });
  }
  function _toggleAsked(box) {
    if (!box || !box.classList.contains('can-open')) return;
    // Selecting words in the open box (to copy them) is not a tap to close it.
    const sel = typeof window.getSelection === 'function' ? window.getSelection() : null;
    if (box.classList.contains('open') && sel && !sel.isCollapsed && sel.anchorNode && box.contains(sel.anchorNode)) return;
    const open = box.classList.toggle('open');
    box.setAttribute('aria-expanded', String(open));
    _syncRides();   // the full-screen handle sits below the box, whatever its height
  }

  // ── Full screen: a large handle beside every summary ─────────────────
  // The handle sits in the thread's margin to the right of the summary and
  // rides down beside it as the thread scrolls (sticky), so it is always in
  // reach while any of the summary is on screen.  Where the margin is too
  // narrow for it (a phone, a narrow window) it sits inside the summary's
  // right edge, below the Flag row.  It is a SIBLING of the card, because the
  // card clips its own overflow (overflow: clip, for the sticky title bar).
  const _EXPAND = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>';
  const _RIDE_ROOM = 66;   // px the margin needs: 44px handle + gaps
  let _rideObs = null;
  function _syncRides() {
    if (window.VNLastCard !== _api) return;
    document.querySelectorAll('.lm-fs-ride').forEach(r => {
      const c = r.nextElementSibling;
      if (!c || !c.matches('.lm[data-card]')) r.remove();
    });
    document.querySelectorAll('.lm.skim[data-card]').forEach(card => {
      if (card.classList.contains('lm-full')) return;
      let r = card.previousElementSibling;
      if (!r || !r.classList.contains('lm-fs-ride')) {
        r = document.createElement('div');
        r.className = 'lm-fs-ride';
        r.innerHTML = '<button type="button" class="lm-fs" title="Full screen" aria-label="Open this summary full screen">' + _EXPAND + '</button>';
        card.before(r);
      }
      const box = card.closest('#live-log') || card.parentElement;
      const room = box ? box.getBoundingClientRect().right - card.getBoundingClientRect().right : 0;
      r.classList.toggle('in', room < _RIDE_ROOM);
    });
    const log = document.getElementById('live-log');
    if (log && typeof ResizeObserver === 'function' && (!_rideObs || _rideObs.el !== log)) {
      if (_rideObs) _rideObs.disconnect();
      let t = 0;
      _rideObs = new ResizeObserver(() => { clearTimeout(t); t = setTimeout(_syncRides, 120); });
      _rideObs.el = log;
      _rideObs.observe(log);
    }
  }
  /** The summary itself full screen: the same element, so every button on
   *  it keeps working as in the thread.  It is pinned over the window; if
   *  something in the page keeps a pinned element from covering the window,
   *  it is lifted into the body for as long as it is open and put back. */
  function _openFull(card) {
    if (!card || card.classList.contains('lm-full')) return;
    _closeAll();
    const all = [...document.querySelectorAll('#live-log .lm[data-card]')], i = all.indexOf(card);
    const back = document.createComment('lm-full');
    const x = document.createElement('button');
    x.type = 'button';
    x.className = 'lm-full-x';
    x.setAttribute('aria-label', 'Close full screen');
    x.title = 'Close (Esc)';
    x.innerHTML = I.close;
    card.prepend(x);
    card.classList.add('lm-full');
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    document.documentElement.classList.add('lm-ov-open');
    let moved = false;
    const hit = document.elementFromPoint(Math.max(0, innerWidth - 4), Math.max(0, innerHeight - 4));
    if (!hit || !card.contains(hit)) { card.replaceWith(back); document.body.appendChild(card); moved = true; }
    card.scrollTop = 0;
    try { x.focus({ preventScroll: true }); } catch (_e) { /* old browser */ }
    const onKey = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); _closeReview(); } };
    document.addEventListener('keydown', onKey, true);
    _ov = { el: card, onKey, restore() {
      card.classList.remove('lm-full');
      card.removeAttribute('role');
      card.removeAttribute('aria-modal');
      x.remove();
      if (moved && back.parentNode) back.replaceWith(card);
      _syncDone();
      _syncRides();
    } };
    _panelOpened(i >= 0 ? 'full:' + (all.length - i) : '');
  }
  // The quiet chat surfaces (css/quiet-chat.css) are linked by index.html; a tab
  // opened before that link existed gets it here, since this file reaches open
  // tabs without a reload (live-assets.js).
  if (typeof document.createElement === 'function' && document.head && !document.querySelector('link[href*="css/quiet-chat.css"]') &&
      document.querySelector('link[href*="css/hairline.css"]')) {
    const ql = document.createElement('link');
    ql.rel = 'stylesheet';
    ql.href = '/static/css/quiet-chat.css?v=' + Date.now();
    document.head.appendChild(ql);
  }
  if (typeof window.addEventListener === 'function') window.addEventListener('resize', () => { clearTimeout(_syncRides._t); _syncRides._t = setTimeout(() => { _syncAsked(); _syncRides(); }, 150); });

  // ── Also handled: queued messages the session sent and handled since the
  //    user last sent something directly.  One line under "Just
  //    now" on the open session's newest card, only when there is at least
  //    one; it opens the list, and Show it jumps to that message in the chat.
  //    Data: GET /api/queue-history/<sid> (src/web/queue_history.py). ──
  const _CLOCK = '<svg class="zq" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v4h4"/><path d="M12 8v4l3 2"/></svg>';
  let _qTimer = null, _qSeq = 0;
  function _queueSoon() { clearTimeout(_qTimer); _qTimer = setTimeout(_syncQueue, 250); }
  async function _syncQueue() {
    if (window.VNLastCard !== _api) return;
    const log = document.getElementById('live-log');
    const sid = (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
    if (!log) return;
    const cards = log.querySelectorAll('.lm.skim');
    const last = cards.length ? cards[cards.length - 1] : null;
    log.querySelectorAll('.lm-qwrap').forEach(x => { if (!last || x.closest('.lm') !== last) x.remove(); });
    if (!last || !sid) return;
    const seq = ++_qSeq;
    let d = null;
    try {
      const r = await fetch('/api/queue-history/' + encodeURIComponent(sid));
      if (r.ok) d = await r.json();
    } catch (_e) { d = null; }
    if (seq !== _qSeq || !last.isConnected || ((typeof liveSessionId !== 'undefined') ? liveSessionId : null) !== sid) return;
    // Only what was sent before this card was written belongs on it.
    const msg = last.closest('.msg');
    const cardAt = msg && msg.dataset.ts ? Number(msg.dataset.ts) : 0;
    const items = ((d && d.items) || []).filter(i => i && i.text && (!cardAt || (i.sent_at || 0) <= cardAt + 2));
    const key = items.map(i => i.sent_at).join(',');
    const had = last.querySelector('.lm-qwrap');
    if (had && had.dataset.key === key) return;
    if (had) had.remove();
    if (!items.length) return;
    const since = d.reviewed_at ? _when(d.reviewed_at * 1000) : '';
    const n = items.length;
    const wrap = document.createElement('div');
    wrap.className = 'lm-qwrap';
    wrap.dataset.key = key;
    wrap.innerHTML = '<button type="button" class="r lm-qline" aria-expanded="false"><div class="nst">' + _CLOCK + '<span class="lbl">Also handled</span><span class="t">' +
      n + ' queued message' + (n === 1 ? '' : 's') + (since ? ' since ' + esc(since) : '') + ' <span class="chev">' + I.chev + '</span></span></div></button>' +
      '<div class="lm-qx"><div><ul class="lm-ql">' + items.map((i, j) => '<li><span class="n">' + (j + 1) + '</span><span class="bd"><span class="tx">' + esc(_wordsOnly(i.text)) + '</span>' +
        '<span class="tm">' + (i.queued_at ? 'Queued ' + esc(_when(i.queued_at * 1000)) + ' · ' : '') + 'sent ' + esc(_when(i.sent_at * 1000)) + '</span></span>' +
        '<button type="button" class="go" data-qjump="' + j + '">Show it</button></li>').join('') + '</ul></div></div>';
    wrap._items = items;
    let zoom = last.querySelector('.lm-zoom');
    if (!zoom) {
      // A card without This task / Just now still gets a History section
      // for the line, above Next and More like everywhere else.
      const sec = document.createElement('div');
      sec.className = 'lm-dl lm-hist';
      sec.innerHTML = '<div class="dt">History</div><div class="dd"><div class="lm-zoom"></div></div>';
      const after = last.querySelector(':scope > .lm-dl.lm-move, :scope > .lm-dl.lm-quiet, :scope > .lm-dl.lm-needs, :scope > .lm-dl.lm-morebar');
      if (after) last.insertBefore(sec, after); else last.appendChild(sec);
      zoom = sec.querySelector('.lm-zoom');
    }
    zoom.appendChild(wrap);
  }
  // ── Earlier tasks: the ladder grows upward.  On the open session's newest
  //    summary, the two tasks before this one sit above "This task" as faint
  //    rows with their state; "+N earlier" opens the rest; a row jumps to that
  //    task's last summary.  Read from the summaries on the page (their
  //    data-card), so it needs nothing from the server. ──
  const _EMARK = {
    done: ['Done', '<path d="M20 6 9 17l-5-5"/>'],
    answered: ['Answered', '<path d="M20 6 9 17l-5-5"/>'],
    you: ['Needs you', '<path d="M12 6v7"/><path d="M12 17.5v.5"/>'],
    blocked: ['Blocked', '<path d="M6 6l12 12"/>'],
    working: ['Was working', '<circle cx="12" cy="12" r="3" fill="currentColor" stroke="none"/>'],
  };
  const _emark = st => '<span class="lm-emark ' + st + '" title="' + _EMARK[st][0] + '"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round">' + _EMARK[st][1] + '</svg></span>';
  function _cardTask(c) {
    const z = c && c.zoom && typeof c.zoom === 'object' ? c.zoom : {};
    return String(z.task || c.title || c.headline || '').trim();
  }
  function _earlierTasks(log, last) {
    const cards = [...log.querySelectorAll('.lm.skim[data-card]')];
    // Answered: the user's next message is one of the card's replies (a Decide
    // pick, an "I did it").  Moving on to something else leaves it waiting.
    // Same rule as the card itself (_answers): the first user message after it.
    const repliedAfter = (el, c) => {
      if (el.classList && el.classList.contains('lm-answered')) return true;
      const next = _replyAfter(el);
      if (!next) return false;
      return _answers(c, (next.querySelector('.msg-body') || next).textContent || '');
    };
    let cur = '';
    try { cur = _cardTask(JSON.parse(last.getAttribute('data-card') || '{}')).toLowerCase(); } catch (_e) { cur = ''; }
    const tasks = [];
    cards.forEach(el => {
      if (el === last) return;
      let c = null;
      try { c = JSON.parse(el.getAttribute('data-card') || ''); } catch (_e) { c = null; }
      const task = c && _cardTask(c);
      if (!task || task.toLowerCase() === cur) return;
      const st = c.type === 'blocked' ? 'blocked' : c.type === 'working' ? 'working'
        : c.type === 'needs_you' ? (repliedAfter(el, c) ? 'answered' : 'you') : 'done';
      const prev = tasks[tasks.length - 1];
      if (prev && prev.task.toLowerCase() === task.toLowerCase()) { prev.el = el; prev.st = st; return; }
      tasks.push({ task, st, el });
    });
    // Tasks that came back after a different one appear once, at their last place.
    const seen = new Set();
    return tasks.reverse().filter(t => { const k = t.task.toLowerCase(); if (seen.has(k)) return false; seen.add(k); return true; }).reverse();
  }
  function _syncEarlier() {
    if (window.VNLastCard !== _api) return;
    const log = document.getElementById('live-log');
    if (!log) return;
    const cards = log.querySelectorAll('.lm.skim');
    const last = cards.length ? cards[cards.length - 1] : null;
    log.querySelectorAll('.lm-earlier').forEach(x => { if (!last || x.closest('.lm') !== last) x.remove(); });
    if (!last) return;
    const zoom = last.querySelector('.lm-zoom');
    const tasks = zoom ? _earlierTasks(log, last) : [];
    const key = tasks.map(t => t.st + ':' + t.task).join('|');
    const had = last.querySelector('.lm-earlier');
    if (had && had.dataset.key === key) { had._tasks = tasks; return; }
    if (had) had.remove();
    if (!tasks.length) return;
    const shown = tasks.slice(-2), rest = tasks.slice(0, -2);
    const row = (t, j) => '<button type="button" class="lm-erow" data-ejump="' + j + '">' + _emark(t.st) + '<span class="lbl">Earlier</span><span class="t">' + inl(t.task) + '</span></button>';
    const w = document.createElement('div');
    w.className = 'lm-earlier';
    w.dataset.key = key;
    w.innerHTML = (rest.length ? '<button type="button" class="lm-emore" aria-expanded="false"><span class="t">+ ' + rest.length + ' earlier <span class="chev">' + I.chev + '</span></span></button>' +
        '<div class="lm-qx"><div>' + rest.map((t, j) => row(t, j)).join('') + '</div></div>' : '') +
      shown.map((t, k) => row(t, rest.length + k)).join('');
    w._tasks = tasks;
    zoom.insertBefore(w, zoom.firstChild);
  }

  /** The user's bubble in the chat for a queued message they sent. */
  function _queueBubble(text) {
    const log = document.getElementById('live-log');
    if (!log) return null;
    const want = String(text || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    const bubbles = [...log.querySelectorAll('.msg.user')];
    for (let k = bubbles.length - 1; k >= 0; k--) {
      if ((bubbles[k].textContent || '').replace(/\s+/g, ' ').indexOf(want) !== -1) return bubbles[k];
    }
    return null;
  }

  // ── Interactions (one delegated listener for every card) ──
  /** The session a summary belongs to: the id stamped on it when it was
   *  drawn in that session's chat.  A summary drawn anywhere else (the full
   *  history view, the project finder) has none. */
  function _cardSession(from) {
    const card = from && from.closest ? from.closest('.lm') : null;
    return card ? (card.dataset.sid || '') : '';
  }
  /** One session, under its launch id or the id it was renamed to. */
  function _sameSession(a, b) {
    if (!a || !b) return false;
    if (a === b) return true;
    const m = window._idRemaps || {};
    for (const [x, y] of [[a, b], [b, a]]) {
      let cur = x;
      for (let k = 0; k < 6 && m[cur]; k++) { cur = m[cur]; if (cur === y) return true; }
    }
    return false;
  }
  let _refused = false;
  // The Second opinion chip's message.  It starts with "second opinion", the
  // starting words of the second-opinion playbook (workforce/second-opinion.md).
  const SECOND_OPINION_ASK = 'second opinion: check this work with another AI and bring back where it agrees and disagrees';
  // A session reads the playbook list only when it starts a helper, so the
  // starting words alone left a long-running session free to improvise a
  // reviewer.  The chip therefore names the playbook and how to load it, and
  // forbids a stand-in: the point of the chip is a different vendor's AI.
  const SECOND_OPINION_NOTE = '\u27e6VN-NOTE\u27e7\n[VibeNode note: Second opinion button] The user tapped Second opinion on your ' +
    'summary. This starts the Second Opinion playbook (id second-opinion). Load it before anything else and follow only ' +
    'what the load returns: curl -s http://127.0.0.1:5050/api/playbooks/second-opinion . The reviewer is the ' +
    'user\u2019s own ChatGPT, reached the way the playbook says. Never stand in another reviewer (a helper agent, ' +
    'another Claude session, yourself) on your own: when ChatGPT cannot be reached, do what the playbook says, ' +
    'which leaves that choice to the user. If the playbook cannot be loaded, say so in one line and stop. Do not mention this note.\n\u27e6/VN-NOTE\u27e7';
  /** A failed send's own message, unless _send already said why it refused. */
  function _sendFail(text) {
    if (!_refused && typeof showToast === 'function') showToast(text, true);
  }
  /** The session a summary's button answers.  In the chat thread that is
   *  the open session (and the summary must be that session's).  A summary
   *  drawn anywhere else (the Workflow feed, feed.js) answers its OWN
   *  session, which is usually not the one the tab has open. */
  function _targetSession(from) {
    const inThread = !!(from && from.closest && from.closest('#live-log'));
    const own = _cardSession(from);
    if (!inThread && own) return own;
    return (typeof liveSessionId !== 'undefined') ? liveSessionId : null;
  }
  // A summary's button sends words the SESSION wrote (the reply text on its
  // own card).  Unmarked, the session reads them as the user's own words and
  // its framing confirms itself.  This hidden note says where they came from;
  // like the tone note it is a ⟦VN-NOTE⟧ block, so every bubble, title,
  // answer match and Smart termination check strips it (CARD_TAP_MARK lets
  // the bubble tell a card tap from a typed message).
  const CARD_TAP_MARK = '[VibeNode note: sent by a summary button]';
  const CARD_TAP_NOTE = '⟦VN-NOTE⟧\n' + CARD_TAP_MARK + ' The user did not type the message below. ' +
    'They tapped a button on the end-of-turn summary card you wrote, so these are the reply words YOU ' +
    'wrote for that button, sent on their behalf. Read it as the user picking that option and nothing ' +
    'more: it is not the user restating your reasoning, and it does not confirm any assumption the ' +
    'words carry. Where acting on it depends on something the user never actually said, check it ' +
    'against their own typed messages first. Do not mention this note.\n⟦/VN-NOTE⟧';
  // A split popup's answer mixes picks with words the user TYPED (a note,
  // "None of these: …", "Something else, about the whole set: …"); telling
  // the session every word was its own would bury the user's correction.
  const CARD_TAP_NOTE_TYPED = '⟦VN-NOTE⟧\n' + CARD_TAP_MARK + ' The user answered the picker on the summary card you ' +
    'wrote. The picks are the option labels YOU wrote, sent on their behalf; read each as that option picked and ' +
    'nothing more. The text after "Note:", "None of these:" and "Something else" is the user\'s own typed words: ' +
    'it outranks your options, and "None of these" or "Something else" means your options or their framing are ' +
    'wrong. Do not mention this note.\n⟦/VN-NOTE⟧';
  window.VN_CARD_TAP_MARK = CARD_TAP_MARK;
  /** A message without its hidden ⟦VN-…⟧ notes. */
  const _wordsOnly = t => String(t || '').replace(/⟦VN-(?:MOBILE|NOTE)⟧[\s\S]*?⟦\/VN-(?:MOBILE|NOTE)⟧\s*/g, '');
  // Every button on a summary sends through here, and only to the session
  // that wrote the summary, never to whatever session the tab has open.
  // `from` is the button or the card.
  // `plain`: send the words unmarked.  Only for messages that are the user's
  // own (a flag and its redo) or that a project's stop add-on matches word for
  // word (an Approve band's "Approve <id>: …").
  function _send(text, from, plain) {
    _refused = false;
    const sid = _targetSession(from);
    if (!sid || !text) return false;
    if (!_sameSession(_cardSession(from), sid)) {
      _refused = true;
      if (typeof showToast === 'function') showToast('That summary is from another session. Open that session to answer it.', true);
      return false;
    }
    const kind = (typeof sessionKinds !== 'undefined') ? sessionKinds[sid] : '';
    let sent = false;
    const marked = plain === 'typed' ? CARD_TAP_NOTE_TYPED + '\n\n' + text : plain ? text : CARD_TAP_NOTE + '\n\n' + text;
    if ((kind === 'idle' || kind === 'question' || !kind) && typeof _liveSubmitDirect === 'function') { _liveSubmitDirect(sid, marked); sent = true; }
    else if (typeof _addQueue === 'function') { _addQueue(sid, marked); sent = true; }
    // A card answer is a request to watch what it starts: follow the work
    // until the user scrolls, whatever Auto scroll is set to.
    if (sent && window.ThreadScroll && typeof ThreadScroll.followWork === 'function') {
      try { ThreadScroll.followWork(); } catch (_e) { /* scrolling is never worth a failed send */ }
    }
    return sent;
  }
  async function _copy(t) {
    if (typeof vnCopyText === 'function') { try { return (await vnCopyText(t)) !== false; } catch (_e) { /* fall through */ } }
    try { await navigator.clipboard.writeText(t); return true; } catch (_e) { return false; }
  }
  /** A deliverable's text as email-ready HTML: drawn like the card, with
   *  inline styles, since Gmail and Outlook drop the page's stylesheet. */
  function _mailHtml(fmt, body) {
    const box = document.createElement('div');
    box.innerHTML = dvBodyHtml(fmt, body);
    box.querySelectorAll('table').forEach(t => { t.setAttribute('cellpadding', '0'); t.style.cssText = 'border-collapse:collapse;margin:8px 0;'; });
    box.querySelectorAll('th, td').forEach(c => {
      c.style.cssText = 'border:1px solid #cfcfcf;padding:6px 8px;vertical-align:top;text-align:left;' + (c.tagName === 'TH' ? 'background:#f2f2f2;font-weight:bold;' : '');
    });
    box.querySelectorAll('h1, h2, h3, h4').forEach(h => { h.style.cssText = 'margin:16px 0 6px;'; });
    box.querySelectorAll('[class]').forEach(x => x.removeAttribute('class'));
    return '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.45;color:#202124">' + box.innerHTML + '</div>';
  }
  /** Copy a deliverable so it pastes formatted (tables, headings, bold) into
   *  an email or a doc, and as its own text into a plain box.  Plain text
   *  deliverables and web pages ("Copy the HTML") copy as text. */
  async function _copyRich(fmt, body) {
    if (fmt !== 'markdown') return _copy(body);
    const html = _mailHtml(fmt, body);
    let ok = false;
    const put = e => { e.clipboardData.setData('text/html', html); e.clipboardData.setData('text/plain', body); e.preventDefault(); ok = true; };
    document.addEventListener('copy', put, true);
    try { document.execCommand('copy'); } catch (_e) { /* tried the next way below */ }
    document.removeEventListener('copy', put, true);
    if (ok) return true;
    try {
      await navigator.clipboard.write([new ClipboardItem({
        'text/html': new Blob([html], { type: 'text/html' }), 'text/plain': new Blob([body], { type: 'text/plain' }) })]);
      return true;
    } catch (_e) { return _copy(body); }
  }
  /** Send one reply of a card and mark it picked (the card's buttons and the
   *  review overlay's Choose both come here). */
  function _choose(root, reply) {
    const group = reply.closest('.lm-rows');
    if (!group || group.classList.contains('done')) return false;
    if (!_send(reply.dataset.reply, reply)) return false;
    group.querySelectorAll('.lm-row.reply').forEach(x => x.classList.toggle('picked', x === reply));
    group.classList.add('done');
    const sent = root.querySelector('.lm-sent');
    if (sent) { sent.querySelector('.v').textContent = '“' + reply.dataset.reply + '”'; sent.classList.add('on'); }
    _markAnswered(root, reply.dataset.reply);
    return true;
  }

  // ── Review overlay: the page full screen, the card's choices in a picker ──
  // The choices are read from the card's own reply buttons, so the overlay
  // and the card can never disagree.  Picking a choice scrolls the page to
  // that option when the page has an element whose id is the choice's key
  // (a, b, c…) or [data-option="<key>"]; Choose sends it like the card does.
  // Find an option on a page however it is labelled (a pick that finds
  // nothing looks like a dead button).  In order: the contract
  // [data-option="A"], an id (a, A, v-a, option-a, opt-a), then a heading
  // that starts with the key ("A ·", "A.", "A:", "Option A").
  function _findOption(d, k) {
    const lo = k.toLowerCase(), safe = k.replace(/["\\]/g, '');
    let t = d.querySelector('[data-option="' + safe + '" i]');
    if (!t) for (const id of [lo, k, 'v-' + lo, 'option-' + lo, 'opt-' + lo]) { t = d.getElementById(id); if (t) break; }
    if (!t) {
      const re = new RegExp('^\\s*(?:option\\s+)?' + safe.replace(/[.*+?^${}()|[\]]/g, m => '\\' + m) + '\\s*(?:[·.:)\\-\\u2013\\u2014]|\\s)', 'i');
      const heads = [...d.querySelectorAll('h1, h2, h3, h4, legend, summary')];
      const h = heads.find(x => re.test(x.textContent || '')) ||
        // "<h2><b>A</b>Name</h2>": the key in its own tag at the start
        heads.find(x => x.firstElementChild && (x.firstElementChild.textContent || '').trim().toUpperCase() === k.toUpperCase());
      if (h) t = h.closest('section, article, fieldset, details, [class*="variant"], [class*="option"]') || h;
    }
    return t;
  }

  // ── Decide: the decision full screen, one choice at a time ──
  // The page shows only the option on the current tab: its title, intro and
  // control bar and every other option are hidden.  Returns false when the
  // page marks no option for this key (the whole page then stays visible).
  // Hide everything on the page except `els` and their ancestors.
  // Returns a function that undoes it, so a frame can show another option of
  // the same page without loading it again (_switchInPlace).
  function _isolate(d, els, padTop) {
    if (!els.length) return () => {};
    const anc = new Set([d.body]), undo = [];
    els.forEach(o => { for (let p = o.parentElement; p && p !== d.documentElement; p = p.parentElement) anc.add(p); });
    anc.forEach(a => [...a.children].forEach(ch => {
      // [data-keep]: the one copy of the live app a variants page shares
      // between its options; hiding it would leave every option blank.
      if (anc.has(ch) || els.includes(ch) || ch.matches('script, style, link, [data-keep]') || els.some(o => ch.contains(o))) return;
      undo.push([ch, 'display', ch.style.display]);
      ch.style.display = 'none';
    }));
    els.forEach(o => { undo.push([o, 'marginTop', o.style.marginTop]); o.style.marginTop = '0'; });
    undo.push([d.body, 'paddingTop', d.body.style.paddingTop]);
    d.body.style.paddingTop = padTop + 'px';
    return () => undo.reverse().forEach(([e, k, v]) => { e.style[k] = v; });
  }
  function _solo(frame, keys, key) {
    let d;
    try { d = frame.contentDocument; } catch (_e) { return false; }
    if (!d || !d.body) return false;
    if (!frame._vnOpts) {
      const map = new Map();
      keys.forEach(k => { const t = _findOption(d, k); if (t) map.set(k, t); });
      d.querySelectorAll('[data-option]').forEach(t => { if (![...map.values()].includes(t)) map.set('~' + t.getAttribute('data-option'), t); });
      frame._vnOpts = map;
      _isolate(d, [...map.values()], 52);
    }
    const target = frame._vnOpts.get(key);
    frame._vnOpts.forEach(t => { t.style.display = (!target || t === target) ? '' : 'none'; });
    try { frame.contentWindow.scrollTo(0, 0); } catch (_e) { /* ignore */ }
    return !!target;
  }
  // A page opened over the chat takes the app's theme as it is right now.  Same-origin pages
  // (this app's own pages, the preview proxy) get data-theme set on load, whatever
  // their own theme script decided; a static page also gets ?theme= so it
  // paints in the right theme from its first frame.
  function _appTheme() { return document.documentElement.getAttribute('data-theme') || 'dark'; }
  // The query goes BEFORE any #fragment: appended after it, "page.html#v-a"
  // becomes "#v-a?theme=dark", the anchor matches nothing, and every screen
  // of a decision shows the top of the same page.
  // Another app on this machine, framed as itself (_reviewSrc), gets ?theme=
  // too: it is another origin, so data-theme cannot be set inside it, and the
  // address is the only way to tell it.
  function _themedSrc(src) {
    if (!/^(\/static\/|https?:\/\/)/.test(src)) return src;
    const h = src.indexOf('#'), path = h === -1 ? src : src.slice(0, h), frag = h === -1 ? '' : src.slice(h);
    if (/[?&]theme=/.test(path)) return src;
    return path + (path.indexOf('?') === -1 ? '?' : '&') + 'theme=' + encodeURIComponent(_appTheme()) + frag;
  }
  function _matchTheme(frame) {
    const apply = () => {
      try {
        const d = frame.contentDocument;
        if (d && d.documentElement) d.documentElement.setAttribute('data-theme', _appTheme());
      } catch (_e) { /* another origin: its own look */ }
    };
    frame.addEventListener('load', apply);
    return apply;
  }
  // ── Decide templates ──
  // A reply may carry a design-choice read-out (strengths / weaknesses /
  // opportunities / risks, effort / undo / risk, "pick this if") and screens
  // (pages this app can frame, shown in a Web or Phone frame).  They are drawn
  // only inside the popup; a reply without them keeps the plain slide.
  const _SWOT = [['strengths', 'q-s', '+', 'Strengths'], ['weaknesses', 'q-w', '−', 'Weaknesses'], ['opportunities', 'q-o', '↗', 'Opportunities'], ['risks', 'q-r', '!', 'Risks']];
  const _LEVEL = { none: 0, small: 1, low: 1, easy: 1, medium: 2, moderate: 2, large: 3, big: 3, high: 3, hard: 3 };
  const _DEV = { web: [1280, 800], phone: [390, 844] };
  function _tplFields(r) {
    const o = {};
    const strs = v => (Array.isArray(v) ? v : []).filter(x => typeof x === 'string' && x.trim()).slice(0, 6);
    _SWOT.forEach(q => { const a = strs(r[q[0]]); if (a.length) o[q[0]] = a; });
    ['effort', 'undo', 'risk', 'fit'].forEach(k => { const v = typeof r[k] === 'string' ? r[k].trim().slice(0, k === 'fit' ? 300 : 40) : ''; if (v) o[k] = v; });
    // What the choice is, what it gains, and why it is (or is not) the one
    // recommended: drawn under its label (_explainHTML).
    ['what', 'gain', 'verdict'].forEach(k => { const v = typeof r[k] === 'string' ? r[k].trim().slice(0, 600) : ''; if (v) o[k] = v; });
    const sc = (Array.isArray(r.screens) ? r.screens : []).filter(s => s && typeof s.url === 'string' && _reviewSrc(s.url)).slice(0, 8)
      .map(s => {
        const o = { label: String(s.label || ''), url: s.url, device: s.device === 'phone' || s.device === 'both' ? s.device : 'web' };
        const im = _screenImage(s.image);
        if (im) o.image = im;
        return o;
      });
    if (sc.length) o.screens = sc;
    return o;
  }
  // A screen's "image": its picture, drawn where its page cannot be shown live
  // (the phone, for another app on this machine: _tplStage).  A picture, or one
  // per device {"web", "phone"}, each a picture or one per theme {"light", "dark"}.
  // Only an address the card can load counts (as isImg): a relative path or a
  // file:// with two slashes drew a broken picture.  src/engine/handoff_rules.py
  // _screen_image_ok holds the same shapes.
  function _screenImage(v) {
    const pic = x => (typeof x === 'string' && _isPic(x.trim()) && /^(\/(?!\/)|https?:\/\/|~\/|file:\/\/\/|[A-Za-z]:[\\/])/.test(x.trim()) ? x.trim() : '');
    const keep = (x, keys, inner) => {
      if (!x || typeof x !== 'object') return '';
      const o = {};
      keys.forEach(k => { const y = inner(x[k]); if (y) o[k] = y; });
      return Object.keys(o).length ? o : '';
    };
    const themed = x => pic(x) || keep(x, ['light', 'dark'], pic);
    return pic(v) || keep(v, ['web', 'phone'], themed);
  }
  function _screenPic(s, dev) {
    let v = s && s.image;
    if (v && typeof v === 'object') v = v[dev === 'phone' ? 'phone' : 'web'] || v.web || v.phone;
    if (v && typeof v === 'object') v = v[_appTheme()] || v.light || v.dark;
    return typeof v === 'string' ? v : '';
  }
  // A choice whose body is only its screens (no read-out): its frames can be
  // kept when the next choice shows the same pages.
  function _onlyScreens(r) { return !!(r && !r.other && r.screens && !(r.fit || r.effort || r.undo || r.risk || _SWOT.some(q => r[q[0]]))); }
  // Switch the live pages of another app to the next choice WITHOUT loading
  // them again, so its splash screen is not shown on every switch.
  // Only when every frame would load the same page (origin and path) with
  // another query: the page is asked to rewrite its own address
  // ({type: 'vn:set-address', url}) and
  // answers 'vn:set-address:ok'; a page that does not answer within
  // _SET_ADDRESS_MS is loaded at the new address as before.
  const _SET_ADDRESS_MS = 1500;
  function _switchInPlace(stage, r, dev, shot) {
    const s = r.screens[Math.min(shot, r.screens.length - 1)];
    const next = _reviewSrc(s.url);
    const frames = [...stage.querySelectorAll('iframe')];
    const want = (dev || s.device) === 'both' ? 2 : 1;
    if (_isPic(s.url) || frames.length !== want) return false;
    // A page of this app (a mockup with one section per choice): the same
    // page, another section.  Shown by re-isolating the loaded page, never by
    // loading it again, so switching choices has no blank frame and no reload.
    let abs = next;
    if (next.charAt(0) === '/' && next.charAt(1) !== '/') {
      const h = next.indexOf('#'), page = h === -1 ? next : next.slice(0, h);
      // The same page of this app with another query (the app itself with
      // another ?chrome= look): asked to change its own address below, like
      // another app's live page.
      if (!frames.every(f => f._vnPage === page && f._vnShow)) {
        try { abs = new URL(next, location.href).href; } catch (_e) { return false; }
      } else {
        let frag = '';
        try { frag = h === -1 ? '' : decodeURIComponent(next.slice(h + 1)); } catch (_e) { frag = next.slice(h + 1); }
        frames.forEach(f => { f._vnPick = { frag, key: r.key }; if (f._vnLoaded) f._vnShow(); });
        stage.querySelectorAll('.chrome span').forEach(sp => { sp.textContent = s.label || s.url; });
        return true;
      }
    }
    if (!/^https?:\/\//.test(abs)) return false;
    let to;
    try { to = new URL(_themedSrc(abs)); } catch (_e) { return false; }
    for (const f of frames) {
      let at;
      try { at = new URL(f._vnUrl || ''); } catch (_e) { return false; }
      if (at.origin !== to.origin || at.pathname !== to.pathname) return false;
    }
    frames.forEach(f => {
      if (f._vnUrl === to.href) return;
      f._vnUrl = to.href;
      if (f._vnWait) f._vnWait();
      let timer = 0;
      const onMsg = e => {
        if (e.source !== f.contentWindow || !e.data || e.data.type !== 'vn:set-address:ok') return;
        f._vnWait();
      };
      f._vnWait = () => { clearTimeout(timer); window.removeEventListener('message', onMsg); f._vnWait = null; };
      window.addEventListener('message', onMsg);
      timer = setTimeout(() => { if (f._vnWait) { f._vnWait(); f.src = to.href; } }, _SET_ADDRESS_MS);
      try { f.contentWindow.postMessage({ type: 'vn:set-address', url: to.pathname + to.search + to.hash }, to.origin); } catch (_e) { /* answered by the timer */ }
    });
    stage.querySelectorAll('.chrome span').forEach(sp => { sp.textContent = s.label || s.url; });
    return true;
  }
  // A page of this app (a scratch variants page) whose next choice is another
  // section of the SAME page: the loaded page is kept and only the section
  // shown changes, so a page that frames the live app does not boot it again
  // (its splash screen) on every switch.  False when a frame is not that page
  // yet or the page has no such section: the choice is then loaded as before.
  function _switchOwnPage(stage, r, dev, s) {
    const frames = [...stage.querySelectorAll('iframe')];
    if (frames.length !== ((dev || s.device) === 'both' ? 2 : 1)) return false;
    const src = _reviewSrc(s.url), h = src.indexOf('#');
    let to, frag = '';
    try { to = new URL(h === -1 ? src : src.slice(0, h), location.href); } catch (_e) { return false; }
    if (h !== -1) { try { frag = decodeURIComponent(src.slice(h + 1)); } catch (_e) { frag = src.slice(h + 1); } }
    const hits = [];
    for (const f of frames) {
      let at, d;
      try { at = new URL(f._vnUrl || f.src, location.href); d = f.contentDocument; } catch (_e) { return false; }
      if (at.origin !== to.origin || at.pathname !== to.pathname || !d || !d.body || d.readyState === 'loading') return false;
      const t = _screenOption(d, frag, r.key);
      if (!t) return false;
      hits.push([f, d, t]);
    }
    hits.forEach(([f, d, t]) => {
      for (let p = t; p && p !== d.body; p = p.parentElement) if (p.style && p.style.display === 'none') p.style.display = '';
      _isolate(d, [t], 16);
      try { f.contentWindow.scrollTo(0, 0); } catch (_e) { /* ignore */ }
    });
    stage.querySelectorAll('.chrome span').forEach(sp => { sp.textContent = s.label || s.url; });
    return true;
  }
  // Each choice explained on its own: what it is, what advantage it has, and
  // why the recommended one is recommended.  The verdict of a choice that is not recommended says why
  // the recommended one wins over it, named.  src/engine/handoff_rules.py
  // choice_explain_problems requires all three on a decision.
  function _explainHTML(r, rs) {
    if (!r || r.other || r.now || !(r.what || r.gain || r.verdict)) return '';
    const rec = (rs || []).find(x => x && x.recommended);
    const vh = r.recommended ? 'Why it’s recommended'
      : rec ? 'Why ' + esc(rec.key ? rec.key + ' · ' : '') + inl(rec.label || 'the other choice') + ' is recommended instead'
        : 'How it compares';
    // The heading names the recommended choice, so a verdict that opens on that
    // name again ("Oct 29 app is recommended instead: here ...") loses the echo,
    // so the words are not repeated.
    let verdict = r.verdict;
    if (verdict && !r.recommended && rec && rec.label) {
      const lab = String(rec.label).trim();
      if (lab && verdict.toLowerCase().startsWith(lab.toLowerCase())) {
        const rest = verdict.slice(lab.length).replace(/^\s*(?:is\s+(?:the\s+one\s+)?recommended(?:\s+instead)?)?\s*[:;,.—–-]*\s*/i, '');
        if (rest) verdict = _cap1(rest);
      }
    }
    const sec = (h, v, c) => v ? '<div class="xp-s' + (c ? ' ' + c : '') + '"><div class="xp-h">' + h + '</div><div class="xp-b">' + inl(v) + '</div></div>' : '';
    return '<div class="xp">' + sec('What it is', r.what) + sec('What it gets you', r.gain) +
      sec(vh, verdict, r.recommended ? 'rec' : 'alt') + '</div>';
  }
  function _hasTpl(r) { return !!(r && !r.other && (r.screens || r.fit || r.effort || r.undo || r.risk || _SWOT.some(q => r[q[0]]))); }
  function _cap1(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); }
  // Pictures in links / needs.look that belong to one of a Decide card's
  // choices: Map(link -> reply key).  Empty for any other card.
  const _OPT_LABEL = /^\s*(?:option\s+|choice\s+|variant\s+)?([A-Za-z0-9]{1,3})\s*(?:[:.)\u00b7\-\u2013\u2014]|$)/i;
  function _optionImages(m) {
    const out = new Map(), n = (m && m.needs) || {};
    if (n.kind !== 'decision' || !Array.isArray(n.replies) || !n.replies.length) return out;
    const keys = n.replies.map((r, i) => [String((r && r.key) || String.fromCharCode(65 + i)), String((r && r.label) || '').toLowerCase()]);
    [].concat(m.links || [], n.look || []).filter(isImg).forEach(l => {
      const label = String(l.label || ''), mm = _OPT_LABEL.exec(label);
      const hit = keys.find(([k, lab]) => (mm && mm[1].toUpperCase() === k.toUpperCase()) || (lab && label.toLowerCase().indexOf(lab) !== -1));
      if (hit) out.set(l, hit[0]);
    });
    return out;
  }
  const _isPic = u => /\.(?:png|jpe?g|webp|gif)(?:[?#]|$)/i.test(String(u || ''));
  function _tplStage(r, dev, shot) {
    const s = r.screens[Math.min(shot, r.screens.length - 1)];
    if (_isPic(s.url)) return '<div class="fr pic"><img alt="' + esc(s.label || 'Screen') + '" src="' + esc(_loopbackPic(s.url) || _reviewSrc(s.url)) + '"></div>';
    const d = dev || s.device, devs = d === 'both' ? ['web', 'phone'] : [d];
    // Its page would reach this browser only through the preview proxy (the
    // phone, for another app on this machine), which cannot sign in to it or
    // run it: its picture for that device instead.
    if (s.image && /^\/api\/preview\/proxy\?/.test(_reviewSrc(s.url))) {
      return devs.map(k => '<div class="fr pic"><img alt="' + esc(s.label || 'Screen') + '" src="' + esc(_imgSrc(_screenPic(s, k))) + '"></div>').join('');
    }
    return devs.map(k => {
      const wh = _DEV[k], ifr = '<iframe title="' + esc(s.label || 'Screen') + '" data-src="' + esc(_reviewSrc(s.url)) + '"></iframe>';
      return k === 'web'
        ? '<div class="fr web" data-w="' + wh[0] + '" data-h="' + wh[1] + '"><div class="chrome"><i></i><i></i><i></i><span>' + esc(s.label || s.url) + '</span></div><div class="scr">' + ifr + '</div></div>'
        : '<div class="fr phone" data-w="' + wh[0] + '" data-h="' + wh[1] + '"><div class="scr">' + ifr + '</div></div>';
    }).join('');
  }
  // The Web / Phone / Both switch (and a switch per screen when a choice has
  // several) sit in the popup's top bar, beside the choices and Choose, so
  // the wrapper is clearly apart from what is reviewed and a web screen can
  // use the full size.
  function _tplBar(r, dev, shot) {
    if (!r || !r.screens) return '';
    const s = r.screens[Math.min(shot, r.screens.length - 1)], cur = dev || s.device;
    const pics = r.screens.every(x => _isPic(x.url));
    return (pics ? '' : '<span class="tp-seg">' + [['web', 'Web'], ['phone', 'Phone'], ['both', 'Both']].map(v =>
      '<button type="button" data-dev="' + v[0] + '" class="' + (cur === v[0] ? 'on' : '') + '">' + v[1] + '</button>').join('') + '</span>') +
      (r.screens.length > 1 ? '<span class="tp-seg">' + r.screens.map((x, j) => '<button type="button" data-shot="' + j + '" class="' + (j === shot ? 'on' : '') + '">' +
        esc(x.label || 'Screen ' + (j + 1)) + '</button>').join('') + '</span>' : '');
  }
  /** The body of a choice with a read-out or screens.  The question, the
   *  choice's key, label and detail are in the top bar, not here: the body is
   *  only what is being reviewed, and a screen fills it. */
  function _tplHTML(d, r, n, dev, shot) {
    let h = '<div class="tp' + (r.screens ? ' has-stage' : '') + '">';
    if (r.screens) {
      const s = r.screens[Math.min(shot, r.screens.length - 1)], cur = dev || s.device;
      h += '<div class="tp-stage' + (cur === 'both' ? ' both' : '') + '">' + _tplStage(r, dev, shot) + '</div>';
    }
    const lv = v => _LEVEL[String(v || '').toLowerCase()];
    const m = [];
    if (r.effort) m.push('<span class="m">Effort' + (lv(r.effort) != null ? ' <span class="dots">' + [1, 2, 3].map(j => '<i class="' + (j <= lv(r.effort) ? 'f' : '') + '"></i>').join('') + '</span>' : '') + ' <b>' + esc(_cap1(r.effort)) + '</b></span>');
    if (r.undo) m.push('<span class="m">Easy to undo <b>' + esc(_cap1(r.undo)) + '</b></span>');
    if (r.risk) m.push('<span class="m">Risk <b>' + esc(_cap1(r.risk)) + '</b></span>');
    if (m.length) h += '<div class="tp-meters">' + m.join('') + '</div>';
    const qs = _SWOT.filter(q => r[q[0]]);
    if (qs.length) h += '<div class="tp-swot">' + qs.map(q => '<div class="q ' + q[1] + '"><div class="qh"><span class="g">' + q[2] + '</span>' + q[3] + '</div><ul>' +
      r[q[0]].map(x => '<li>' + inl(x) + '</li>').join('') + '</ul></div>').join('') + '</div>';
    if (r.fit) h += '<div class="tp-fit"><b>Pick this if</b> ' + inl(r.fit) + '</div>';
    h += _explainHTML(r, d && d.replies);
    return h + '</div>';
  }
  // Each screen shows ONLY its own option, not the whole page: the frame
  // finds the option named by the url's #fragment (an id or data-option),
  // else the reply's key ([data-option="A"], v-a, a heading "A ·"…), and
  // hides everything around it, as the Decide page's own tabs do (_solo).
  // A page with no such option is shown whole.
  function _screenOption(d, frag, key) {
    let t = null;
    if (frag) {
      t = d.getElementById(frag) || d.querySelector('[data-option="' + frag.replace(/["\\]/g, '') + '" i]');
      if (!t) t = _findOption(d, frag.replace(/^(?:v|option|opt)-/i, ''));
    }
    return t || (key ? _findOption(d, key) : null);
  }
  function _loadFrames(scope, key) {
    scope.querySelectorAll('iframe[data-src]').forEach(f => {
      _matchTheme(f);
      const src = f.dataset.src, h = src.indexOf('#');
      let frag = '';
      try { frag = h === -1 ? '' : decodeURIComponent(src.slice(h + 1)); } catch (_e) { frag = src.slice(h + 1); }
      // A page of this app is loaded WITHOUT its #fragment: the option is
      // found and shown by _screenOption / _isolate below.  Loaded with it
      // ("standby-bar.html#v-d", where id="v-d" is the last section), the
      // browser scrolled to that section, in the page and in the popup
      // around the frame, so a choice would open scrolled to the bottom.
      const own = h !== -1 && src.charAt(0) === '/' && src.charAt(1) !== '/';
      const top = d => {
        try { f.contentWindow.scrollTo(0, 0); } catch (_e) { /* ignore */ }
        if (d && d.querySelectorAll) d.querySelectorAll('*').forEach(x => { if (x.scrollTop) x.scrollTop = 0; });
        for (let p = f.parentElement; p; p = p.parentElement) {
          if (p.classList.contains('lm-dz')) break;
          if (p.scrollTop) p.scrollTop = 0;
        }
      };
      // The option to show; _switchInPlace changes it and calls f._vnShow
      // again, so another option of the same page needs no reload.
      f._vnPick = { frag, key };
      f._vnShow = () => {
        let d;
        try { d = f.contentDocument; } catch (_e) { return; }
        if (!d || !d.body) return;
        if (f._vnUndo) f._vnUndo();
        const t = _screenOption(d, f._vnPick.frag, f._vnPick.key);
        f._vnUndo = t ? _isolate(d, [t], 16) : null;
        // again once late content (fonts, frames inside the page) has laid out
        top(d);
        requestAnimationFrame(() => top(d));
        setTimeout(() => top(d), 400);
      };
      f.addEventListener('load', () => { f._vnUndo = null; f._vnLoaded = true; f._vnShow(); });
      if (src.charAt(0) === '/' && src.charAt(1) !== '/') f._vnPage = h === -1 ? src : src.slice(0, h);
      f.src = _themedSrc(own ? src.slice(0, h) : src);
      f._vnUrl = f.src;
      f.removeAttribute('data-src');
    });
    _fitFrames(scope);
  }
  // A screen is laid out at its device's real width and scaled to its frame.
  // In the Decide popup the stage fills the window under the top bar: a web
  // screen takes the whole width and height (laid out at 1280px, shrunk only
  // as far as the width needs, and showing as much of the page as fits), a
  // phone the full height.  Stacked (Both on a phone) it falls back to fitting
  // by width.
  function _fitFrames(scope) {
    scope.querySelectorAll('.fr').forEach(f => {
      const scr = f.querySelector('.scr'), ifr = f.querySelector('iframe'), w = +f.dataset.w, h = +f.dataset.h;
      if (!scr || !ifr || !w) return;
      const stage = f.closest('.tp.has-stage .tp-stage');
      const fill = stage && getComputedStyle(stage).flexDirection !== 'column';
      if (fill && f.classList.contains('web')) {
        const s = Math.min(1, scr.clientWidth / w);
        if (!s) return;
        scr.style.height = '';
        ifr.style.width = (scr.clientWidth / s) + 'px'; ifr.style.height = (scr.clientHeight / s) + 'px'; ifr.style.transform = 'scale(' + s + ')';
        return;
      }
      if (fill) {
        const cs = getComputedStyle(stage), room = stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom) - 18;
        const s = Math.min(1, room / h);
        if (!(s > 0)) return;
        f.style.width = Math.round(w * s + 18) + 'px';
        ifr.style.width = w + 'px'; ifr.style.height = h + 'px'; ifr.style.transform = 'scale(' + s + ')';
        scr.style.height = Math.round(h * s) + 'px';
        return;
      }
      f.style.width = '';
      const s = scr.clientWidth / w;
      if (!s) return;
      ifr.style.width = w + 'px'; ifr.style.height = h + 'px'; ifr.style.transform = 'scale(' + s + ')';
      scr.style.height = Math.round(h * s) + 'px';
    });
  }

  // ── Decide motion ──
  // The popup grows out of the button that opened it and folds back into it;
  // the chat dims behind it; a choice slides in the direction you move; the
  // tab highlight glides; Choose shows a check before the fold.  Reduced
  // motion gets a short fade.  Nothing here waits on an animation to work:
  // the reply is sent before any of it runs.
  const _EXPO = 'cubic-bezier(.16,1,.3,1)', _IN = 'cubic-bezier(.4,0,1,1)', _INOUT = 'cubic-bezier(.65,0,.35,1)';
  const _rm = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  function _anim(el, kf, o) {
    if (!el || !el.animate) return Promise.resolve();
    if (_rm()) {
      const op = k => (k.opacity == null ? 1 : k.opacity);
      kf = [{ opacity: op(kf[0]) }, { opacity: op(kf[kf.length - 1]) }];
      o = Object.assign({}, o, { duration: 140, delay: 0 });
    }
    const a = el.animate(kf, Object.assign({ fill: 'backwards' }, o));
    return a.finished.then(() => a, () => a);
  }
  // The button's box as a clip-path, or '' when it is not on screen.
  function _btnClip(btn) {
    if (!btn || !btn.isConnected) return '';
    const r = btn.getBoundingClientRect(), W = document.documentElement.clientWidth || window.innerWidth, H = window.innerHeight;
    if (!r.width || !r.height || r.bottom < 0 || r.top > H) return '';
    const p = v => Math.max(0, Math.round(v)) + 'px';
    return 'inset(' + p(r.top) + ' ' + p(W - r.right) + ' ' + p(H - r.bottom) + ' ' + p(r.left) + ' round 9px)';
  }
  const _FULL = 'inset(0px 0px 0px 0px round 0px)';
  function _stagger(pane, from, base, step) {
    pane.querySelectorAll('.slide > *, .tp > *').forEach((k, j) =>
      _anim(k, [Object.assign({ opacity: 0 }, from), { opacity: 1, transform: 'none' }], { duration: 420, delay: base + j * step, easing: _EXPO }));
  }

  let _dz = null;
  /** Close the Decide popup.  `animate` folds it back into its button
   *  (Close, Escape, Choose); without it, it goes at once (a new popup,
   *  a Review overlay, a newer copy of this file). */
  function _closeDecide(animate, sent) {
    if (!_dz) return;
    const z = _dz;
    _dz = null;
    _panelClosed();
    document.removeEventListener('keydown', z.onKey, true);
    window.removeEventListener('resize', z.onResize);
    const done = () => {
      z.el.remove(); if (z.scrim) z.scrim.remove();
      if (!_dz && !_ov) document.documentElement.classList.remove('lm-ov-open');
      if (sent && z.btn && z.btn.isConnected) _anim(z.btn, [{ opacity: 0, transform: 'scale(.92)' }, { opacity: 1, transform: 'none' }], { duration: 460, easing: _EXPO });
    };
    if (!animate) { done(); return; }
    z.el.style.pointerEvents = 'none';
    const clip = _btnClip(z.btn);
    z.el.querySelectorAll('.body, .top').forEach(x => _anim(x, [{ opacity: 1 }, { opacity: 0 }], { duration: 150, easing: _IN, fill: 'forwards' }));
    if (z.scrim) _anim(z.scrim, [{ opacity: 1 }, { opacity: 0 }], { duration: 420, delay: 60, fill: 'forwards' });
    (clip
      ? _anim(z.el, [{ clipPath: _FULL }, { clipPath: clip }], { duration: 420, delay: 70, easing: _INOUT, fill: 'forwards' })
      : _anim(z.el, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.98)' }], { duration: 220, easing: _IN, fill: 'forwards' })
    ).then(done);
  }
  /** One full-screen panel at a time.  Every opener calls this first.  It
   *  closes this copy's panel without
   *  touching history (the opener replaces the ?panel entry), tells every
   *  other copy of this file to close theirs (live-assets.js loads a newer
   *  copy beside the old one, and each keeps its own slot), and then removes
   *  any panel still in the page: a Decide popup still folding shut, or one
   *  drawn by a copy from before this rule. */
  const _CLOSE_ALL = 'vn-lm-close-panels';
  function _closeAll() {
    _switching = true;
    try { _closeDecide(); _closeReview(); } finally { _switching = false; }
    try { document.dispatchEvent(new CustomEvent(_CLOSE_ALL, { detail: _api })); } catch (_e) { /* no CustomEvent */ }
    document.querySelectorAll('body > .lm-ov, body > .lm-dz, body > .lm-dz-scrim').forEach(x => x.remove());
  }
  document.addEventListener(_CLOSE_ALL, e => {
    if (e.detail === _api) return;
    _navClosing = true;   // the copy that is opening owns the URL now
    try { _closeDecide(); _closeReview(); } finally { _navClosing = false; }
  });
  // ── Split-view templates: several items answered in one go ───────────
  // A decision may carry, instead of needs.replies, a list the popup shows in
  // ONE split view: the items down the left with their answer, the open one on
  // the right, and one Send that returns every answer in a single message
  // starting with the template's prefix.  SPLIT_TEMPLATES in
  // src/engine/handoff_rules.py is the server's twin of this table
  // (tests/test_split_templates.py holds them together).  An entry gives:
  //   parse(n)        the card's items, cleaned, or null when nothing to answer
  //   status(x, st)   its line under the title in the left panel
  //   pane(x, i, k)   the right side; [data-pick="v"] sets st.pick[x.id] = v,
  //                   [data-when="v"] shows only while that is the pick,
  //                   textarea[data-note] keeps st.note[x.id], [data-next] moves on
  //   advance(v)      true when picking v moves to the next unanswered item
  //   line(x, st)     its part of the message
  const _str = v => (typeof v === 'string' ? v : '');
  const _PAIR_URL = /^(?:\/(?!\/)|https?:\/\/\S)/i;
  function _pairSide(x, other, fallback) {
    let body;
    if (x.kind === 'image') body = _PAIR_URL.test(x.url) ? '<img alt="" src="' + esc(x.url) + '">' : '<p class="nf">This picture cannot be shown here.</p>';
    else if (x.kind === 'page') { const src = _PAIR_URL.test(x.url) ? _reviewSrc(x.url) : '';
      body = src ? '<iframe title="' + esc(x.label || fallback) + '" data-src="' + esc(src) + '"></iframe>' : '<p class="nf">This page cannot be shown here.</p>'; }
    // an html side is a frame with an EMPTY sandbox: no scripts, no access to the app
    else if (x.kind === 'html') body = '<iframe sandbox="" title="' + esc(x.label || fallback) + '" srcdoc="' + esc(x.html) + '"></iframe>';
    else {
      // text: mark where it starts to differ from the other side
      const t = x.text, o = (other && other.kind === 'text') ? other.text : null;
      let k = 0;
      if (o !== null) while (k < t.length && t[k] === o[k]) k++;
      body = '<pre>' + (o === null || (k === t.length && t.length === o.length) ? esc(t) : esc(t.slice(0, k)) + '<mark>' + esc(t.slice(k)) + '</mark>') + '</pre>';
    }
    return '<div class="lm-pr-side k-' + x.kind + '"><div class="ph">' + esc(x.label || fallback) + '</div><div class="pc">' + body + '</div></div>';
  }
  // Every template lets the person refuse its frame: an item can be answered
  // "None of these" with what they want instead (_OTHER), and the left panel
  // ends on "Something else", a box for when the questions themselves are
  // wrong, which can be sent without picking anything.
  const _OTHER = '~other';
  const _otherHTML = () => '<div class="lm-sp-other"><button type="button" class="lm-fm-cd lm-sp-none" data-pick="' + _OTHER + '">' +
    '<span class="ol">None of these</span><span class="li">Say what is wrong with them and what you want instead</span></button>' +
    '<div class="lm-sp-why" data-when="' + _OTHER + '" hidden><textarea data-other placeholder="What is wrong with these, and what do you want instead?"></textarea></div></div>';
  const _otherStatus = (x, st) => st.pick[x.id] === _OTHER ? '<span class="rp no">None of these</span>' : '';
  const _otherLine = (x, st) => { if (st.pick[x.id] !== _OTHER) return '';
    const w = String(st.other[x.id] || '').trim(); return 'None of these' + (w ? ': ' + w : ''); };
  const _SPLIT = {
    form: {
      prefix: 'My answers to the', min: 2, one: 'question', many: 'questions', cls: '', hint: 'answer each, then send them together',
      button: n => 'Answer the ' + n + ' questions', send: 'Send answers', sent: n => 'Sent your answers to the ' + n + ' questions',
      parse: n => (Array.isArray(n.form) ? n.form : []).filter(q => q && typeof q === 'object').map((q, i) => ({
        id: _str(q.id) || 'q' + (i + 1), question: _str(q.question), context: _str(q.context),
        options: (Array.isArray(q.options) ? q.options : []).filter(o => o && typeof o === 'object').map((o, j) => ({
          key: _str(o.key) || String.fromCharCode(65 + j), label: _str(o.label), gain: _str(o.gain), verdict: _str(o.verdict), recommended: o.recommended === true,
          // A picture of the choice (an address this app shows), drawn atop its card.
          image: /^(?:\/(?!\/)|https?:\/\/\S)/i.test(_str(o.image)) ? _str(o.image) : '' })),
      })).filter(q => q.question && q.options.length >= 2),
      title: q => q.question,
      status: (q, st) => { const o = q.options.find(x => x.key === st.pick[q.id]); return _otherStatus(q, st) || (o ? '<span class="rp ok">' + I.check + inl(o.label) + '</span>' : '<span class="rp">Not answered</span>'); },
      other: true,
      pane: (q, i, k) => (q.context ? '<p class="ctx">' + inl(q.context) + '</p>' : '') +
        '<div class="lm-fm-cards">' + q.options.map((o, j) => (o.image ? '<div class="lm-fm-op">' : '') + '<button type="button" class="lm-fm-cd' + (o.image ? ' pic' : '') + '" data-pick="' + esc(o.key) + '">' +
          (o.image ? '<img class="oi" alt="" loading="lazy" title="See it full screen" data-full="' + j + '" src="' + esc(o.image) + '">' : '') +
          '<span class="ol">' + inl(o.label) + (o.recommended ? '<span class="rec">Recommended</span>' : '') + '</span>' +
          (o.gain ? '<span class="li"><b>Gets you</b> ' + inl(o.gain) + '</span>' : '') +
          (o.verdict ? '<span class="li"><b>' + (o.recommended ? 'Why it wins' : 'Why not') + '</b> ' + inl(o.verdict) + '</span>' : '') + '</button>' +
          (o.image ? '<button type="button" class="lm-fm-full" data-full="' + j + '" aria-label="' + esc('See ' + o.label + ' full screen') + '">' + I.expand + 'Full screen</button></div>' : '')).join('') + '</div>' +
        _otherHTML() + '<textarea data-note placeholder="Add a note (optional)"></textarea>' +
        (i < k - 1 ? '<button type="button" class="lm-fm-next" data-next>Next question' + I.chev + '</button>' : ''),
      advance: () => false,
      line: (q, st) => { const o = q.options.find(x => x.key === st.pick[q.id]), nt = String(st.note[q.id] || '').trim();
        return q.question + '\n   ' + (_otherLine(q, st) || (o ? o.label + (o.recommended ? ' (recommended)' : '') : 'No answer')) + (nt ? '\n   Note: ' + nt : ''); },
    },
    matrix: {
      prefix: 'My picks for the', min: 2, one: 'axis', many: 'axes', cls: 'lm-mx', hint: 'pick each part; the page shows them together',
      button: n => 'Pick across the ' + n + ' parts', send: 'Send picks', sent: n => 'Sent your picks for the ' + n + ' parts',
      parse: n => { const page = _str(n.matrix_page);
        if (!_PAIR_URL.test(page)) return [];
        return (Array.isArray(n.matrix) ? n.matrix : []).filter(a => a && typeof a === 'object').map((a, i) => ({
          id: _str(a.id) || 'a' + (i + 1), question: _str(a.question), param: _str(a.param), page,
          anchor: /^[A-Za-z][\w-]*$/.test(_str(a.anchor)) ? _str(a.anchor) : '',
          options: (Array.isArray(a.options) ? a.options : []).filter(o => o && typeof o === 'object').map((o, j) => ({
            key: _str(o.key) || String.fromCharCode(65 + j), label: _str(o.label), value: _str(o.value) })).filter(o => o.value),
        })).filter(a => a.question && /^[A-Za-z][\w-]*$/.test(a.param) && a.options.length >= 2); },
      title: a => a.question,
      status: (a, st) => { const o = a.options.find(x => x.key === st.pick[a.id]); return _otherStatus(a, st) || (o ? '<span class="rp ok">' + I.check + inl(o.label) + '</span>' : '<span class="rp">' + inl(a.options[0].label) + ' (not picked)</span>'); },
      other: true,
      pane: a => '<div class="lm-mx-opts">' + a.options.map(o => '<button type="button" class="lm-mx-op" data-pick="' + esc(o.key) + '">' +
          '<span class="ok">' + esc(o.key) + '</span>' + inl(o.label) + '</button>').join('') +
          '<button type="button" class="lm-mx-op lm-sp-none" data-pick="' + _OTHER + '"><span class="ok">?</span>None of these</button></div>' +
          '<div class="lm-sp-why" data-when="' + _OTHER + '" hidden><textarea data-other placeholder="What is wrong with these, and what do you want instead?"></textarea></div>' +
          '<textarea data-note class="lm-mx-note" placeholder="Add a note on this part (optional)"></textarea>',
      stage: _matrixStage,
      advance: () => false,
      line: (a, st) => { const o = a.options.find(x => x.key === st.pick[a.id]), nt = String(st.note[a.id] || '').trim();
        return a.question + '\n   ' + (_otherLine(a, st) || (o ? o.key + ': ' + o.label : 'No pick')) + (nt ? '\n   Note: ' + nt : ''); },
    },
    pairs: {
      prefix: 'My review of the', min: 1, one: 'pair', many: 'pairs', cls: 'lm-pr', hint: 'mark each Same or Not the same',
      button: n => 'Review the ' + (n > 1 ? n + ' pairs' : 'pair'), send: 'Send review', sent: n => 'Sent your review of ' + (n > 1 ? 'the ' + n + ' pairs' : 'the pair'),
      parse: n => { const side = x => { x = x && typeof x === 'object' ? x : {};
          return { kind: ['image', 'page', 'html', 'text'].indexOf(x.kind) >= 0 ? x.kind : '', url: _str(x.url), html: _str(x.html), text: _str(x.text), label: _str(x.label) }; };
        return (Array.isArray(n.pairs) ? n.pairs : []).filter(p => p && typeof p === 'object').map((p, i) => ({
          id: _str(p.id) || 'p' + (i + 1), title: _str(p.title), a: side(p.a), b: side(p.b) })).filter(p => p.title && p.a.kind && p.b.kind); },
      title: p => p.title,
      status: (p, st) => st.pick[p.id] === 'same' ? '<span class="rp ok">' + I.check + 'Same</span>'
        : st.pick[p.id] === 'diff' ? '<span class="rp no">Not the same</span>' : '<span class="rp">Not reviewed</span>',
      pane: p => '<div class="lm-pr-pair">' + _pairSide(p.a, p.b, 'Before') + _pairSide(p.b, p.a, 'After') + '</div>' +
        '<div class="lm-pr-marks"><button type="button" class="lm-pr-ok" data-pick="same">' + I.check + 'Same</button>' +
        '<button type="button" class="lm-pr-no" data-pick="diff">Not the same</button></div>' +
        '<div class="lm-pr-why" data-when="diff" hidden><textarea data-note placeholder="What is different?"></textarea></div>',
      advance: v => v === 'same',
      line: (p, st) => { const m = st.pick[p.id], nt = String(st.note[p.id] || '').trim();
        return p.title + ': ' + (m === 'same' ? 'same' : m === 'diff' ? 'NOT the same' + (nt ? ' (' + nt + ')' : '') : 'not reviewed'); },
    },
  };
  // ── Matrix: several parts of one page varied together ────────────────
  // Each axis is one part of the page, switched by a word in its address
  // (?aiLook=b).  The pane shows the open axis's options; under it ONE live
  // page carries the pick of every axis at once (an axis not yet picked shows
  // its first option, how it is today), so any combination can be seen.
  function _matrixUrl(items, st, cur) {
    const page = items.length ? items[0].page : '';
    let u;
    try { u = new URL(page, location.href); } catch (_e) { return ''; }
    items.forEach(a => {
      const o = a.options.find(x => x.key === st.pick[a.id]) || a.options[0];
      if (o) u.searchParams.set(a.param, o.value);
    });
    // The open axis's part of the page, when it names one: the page scrolls to it.
    const open = items[cur || 0];
    if (open && open.anchor) u.hash = open.anchor;
    return /^\/(?!\/)/.test(page) ? u.pathname + u.search + u.hash : u.href;
  }
  function _matrixStage(stage, items, st, cur) {
    let f = stage.querySelector('iframe');
    if (!f) {
      stage.innerHTML = '<div class="lm-mx-bar"><span class="lm-mx-combo"></span>' +
        '<span class="lm-mx-dev" role="group" aria-label="Screen size"><button type="button" data-dev="web" class="on">Web</button><button type="button" data-dev="phone">Phone</button></span>' +
        '<button type="button" class="lm-mx-full" data-stage-full aria-pressed="false">' + I.expand + '<span>Full screen</span></button></div>' +
        '<div class="lm-mx-view"><iframe title="The page with every pick applied"></iframe></div>';
      f = stage.querySelector('iframe');
      _matchTheme(f);
    }
    // Each part is a button: full screen hides the left panel, and this is the way between parts there.
    stage.querySelector('.lm-mx-combo').innerHTML = items.map((a, i) => {
      const o = a.options.find(x => x.key === st.pick[a.id]) || a.options[0];
      const head = '<button type="button" data-part="' + i + '" aria-pressed="' + (i === cur) + '" class="c' + (i === cur ? ' on' : '');
      if (st.pick[a.id] === _OTHER) return head + '">' + inl(a.question) + ': <b>None of these</b> <span class="d">(showing ' + inl(a.options[0].label) + ')</span></button>';
      return head + (st.pick[a.id] ? '' : ' d') + '">' + inl(a.question) + ': <b>' + inl(o ? o.label : '') + '</b></button>';
    }).join('');
    const src = _reviewSrc(_matrixUrl(items, st, cur));
    const next = src ? _themedSrc(src) : 'about:blank';
    if (f.dataset.at !== next) { f.dataset.at = next; f.src = next; }
  }
  // ── A question's pictures, full screen ───────────────────────────────
  // The option cards show each picture small.  This fills the popup with one
  // of them, flips through the question's other options (tabs, arrow keys)
  // and can pick the one on screen.  It is a layer INSIDE the popup, not the
  // chat's viewer: that one closes the popup, and every answer given so far
  // with it.  A click on the picture enlarges it around that point.
  function _optionViewer(host, q, start, picked, onPick, onClose) {
    const opts = q.options.filter(o => o.image);
    let at = Math.max(0, opts.indexOf(q.options[start]));
    const back = document.activeElement;
    const el = document.createElement('div');
    el.className = 'lm-fz';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', q.question);
    el.innerHTML = '<div class="lm-fz-top"><div class="lm-fz-tabs" role="tablist">' +
        opts.map((o, i) => '<button type="button" role="tab" data-at="' + i + '">' + inl(o.label) + '</button>').join('') + '</div>' +
      '<button type="button" class="lm-fz-pick"></button>' +
      '<button type="button" class="xf lm-fz-x" aria-label="Back to the question">' + I.close + '</button></div>' +
      '<div class="lm-fz-view" tabindex="-1"><img alt=""></div>';
    const view = el.querySelector('.lm-fz-view'), img = view.querySelector('img'), pick = el.querySelector('.lm-fz-pick');
    const zoom = ev => {
      const was = img.getBoundingClientRect();
      if (!was.width) return;
      if (view.classList.contains('big')) { view.classList.remove('big'); img.style.width = ''; return; }
      const fx = (ev.clientX - was.left) / was.width, fy = (ev.clientY - was.top) / was.height;
      img.style.width = Math.round(Math.min(Math.max(img.naturalWidth, was.width * 2), was.width * 3)) + 'px';
      view.classList.add('big');
      view.scrollLeft = fx * img.offsetWidth - view.clientWidth / 2;
      view.scrollTop = fy * img.offsetHeight - view.clientHeight / 2;
    };
    const show = i => {
      at = (i + opts.length) % opts.length;
      const o = opts[at], on = o.key === picked;
      view.classList.remove('big');
      img.style.width = '';
      img.alt = o.label;
      img.src = o.image;
      el.querySelectorAll('[data-at]').forEach((b, j) => { b.classList.toggle('on', j === at); b.setAttribute('aria-selected', String(j === at)); });
      const tab = el.querySelector('[data-at].on');
      if (tab && tab.scrollIntoView) tab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      pick.innerHTML = I.check + (on ? 'Picked' : 'Pick this one');
    };
    const close = () => { el.remove(); onClose(); if (back && back.isConnected && back.focus) back.focus({ preventScroll: true }); };
    el.addEventListener('click', ev => {
      ev.stopPropagation();   // the popup under it reads .xf as its own Close
      const tab = ev.target.closest('[data-at]');
      if (tab) show(Number(tab.dataset.at));
      else if (ev.target === img) zoom(ev);
      else if (ev.target.closest('.lm-fz-pick')) { const k = opts[at].key; close(); onPick(k); }
      else if (ev.target.closest('.lm-fz-x')) close();
    });
    host.appendChild(el);
    show(at);
    view.focus({ preventScroll: true });
    return { close, step: n => show(at + n) };
  }
  /** The split-view template a card uses and its items, or null. */
  function _splitOf(n) {
    for (const key of Object.keys(_SPLIT)) {
      if (!n || !(key in n)) continue;
      const items = _SPLIT[key].parse(n);
      return items.length >= _SPLIT[key].min ? { key, items } : null;
    }
    return null;
  }
  function _splitMessage(t, items, st) {
    const whole = String(st.whole || '').trim();
    return t.prefix + ' ' + items.length + ' ' + (items.length > 1 ? t.many : t.one) + ':\n' +
      items.map((x, i) => (i + 1) + '. ' + t.line(x, st)).join('\n') +
      (whole ? '\nSomething else, about the whole set: ' + whole : '');
  }
  function _openSplit(btn, d) {
    const t = _SPLIT[d.tpl], items = d.items, st = { pick: {}, note: {}, other: {}, whole: '' };
    let cur = 0;
    const el = document.createElement('div');
    el.className = 'lm-dz lm-fm' + (t.cls ? ' ' + t.cls : '');
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.innerHTML = '<div class="top"><div class="txt"><p class="q"' + (d.why ? ' title="' + esc(d.why) + '"' : '') + '>' + inl(d.ask) + '</p><div class="lab"></div></div>' +
      '<span class="cnt"></span><button type="button" class="go">' + esc(t.send) + '</button>' +
      '<button type="button" class="xf" aria-label="Close">' + I.close + '</button></div>' +
      '<div class="body"><div class="lm-fm-split"><div class="lm-fm-rail" role="tablist"></div><div class="lm-fm-pane"></div></div></div>';
    const top = el.querySelector('.top'), rail = el.querySelector('.lm-fm-rail'), pane = el.querySelector('.lm-fm-pane'),
      go = el.querySelector('.go'), cnt = top.querySelector('.cnt'), lab = top.querySelector('.lab');
    // A template with a stage (the matrix's one live page) keeps it under the
    // pane for the whole popup, so moving between items never reloads it.
    let stage = null;
    if (t.stage) {
      const col = document.createElement('div');
      col.className = 'lm-mx-col';
      pane.replaceWith(col);
      stage = document.createElement('div');
      stage.className = 'lm-mx-stage';
      col.append(pane, stage);
    }
    const drawStage = () => { if (stage) t.stage(stage, items, st, cur); };
    let full = null;   // the full-screen picture of an option, when one is open
    // The live page full screen is the same frame given the whole window, so it never reloads.
    const stageFull = on => {
      el.classList.toggle('lm-mx-isfull', on);
      const b = stage.querySelector('[data-stage-full]');
      b.setAttribute('aria-pressed', String(on));
      b.querySelector('span').textContent = on ? 'Exit full screen' : 'Full screen';
    };
    const done = () => items.filter(x => st.pick[x.id]).length;
    const drawRail = () => {
      rail.innerHTML = items.map((x, i) => '<button type="button" role="tab" class="lm-fm-ri' + (i === cur ? ' on' : '') + '" data-q="' + i + '" aria-selected="' + (i === cur) + '">' +
        '<span class="rq">' + inl(t.title(x)) + '</span>' + t.status(x, st) + '</button>').join('') +
        '<button type="button" role="tab" class="lm-fm-ri lm-sp-whole' + (cur === items.length ? ' on' : '') + '" data-q="' + items.length + '" aria-selected="' + (cur === items.length) + '">' +
        '<span class="rq">Something else</span>' + (String(st.whole).trim() ? '<span class="rp no">Said what is wrong</span>' : '<span class="rp">These ' + esc(t.many) + ' miss the point?</span>') + '</button>';
      cnt.textContent = done() + ' of ' + items.length;
      lab.innerHTML = '<b>' + items.length + ' ' + (items.length > 1 ? t.many : t.one) + '</b><span class="dt"> · ' + esc(t.hint) + '</span>';
      go.disabled = done() < items.length && !String(st.whole).trim();
    };
    // Picks change classes in place, so a page shown in the pane never reloads.
    const syncPane = focusNote => {
      const x = items[cur];
      if (!x) return;
      const v = st.pick[x.id];
      pane.querySelectorAll('[data-pick]').forEach(b => { const on = b.dataset.pick === v; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); });
      pane.querySelectorAll('[data-when]').forEach(w => { w.hidden = w.dataset.when !== v; });
      // "None of these" has its own box; the optional note would be a second one
      pane.querySelectorAll('textarea.lm-mx-note').forEach(n => { n.hidden = v === _OTHER; });
      const ta = pane.querySelector(v === _OTHER ? 'textarea[data-other]' : 'textarea[data-note]');
      if (ta && focusNote && !ta.closest('[hidden]')) setTimeout(() => ta.focus({ preventScroll: true }), 0);
    };
    const drawPane = () => {
      const x = items[cur];
      if (!x) {
        pane.innerHTML = '<div class="k">Something else</div><h3 class="qt">The ' + esc(t.many) + ' themselves are wrong</h3>' +
          '<p class="ctx">Say what is off about how this was framed and what you want instead. You can send this without answering the rest.</p>' +
          '<textarea data-whole class="lm-sp-wholebox" placeholder="What is wrong here, and what do you want instead?"></textarea>';
        const tw = pane.querySelector('textarea[data-whole]');
        tw.value = st.whole;
        tw.addEventListener('input', () => { const had = !!st.whole.trim(); st.whole = tw.value; if (had !== !!st.whole.trim()) drawRail(); });
        setTimeout(() => tw.focus({ preventScroll: true }), 0);
        pane.scrollTop = 0;
        return;
      }
      pane.innerHTML = '<div class="k">' + t.one[0].toUpperCase() + t.one.slice(1) + ' ' + (cur + 1) + ' of ' + items.length + '</div>' +
        '<h3 class="qt">' + inl(t.title(x)) + '</h3>' + t.pane(x, cur, items.length);
      pane.querySelectorAll('iframe[data-src]').forEach(f => { _matchTheme(f); f.src = _themedSrc(f.dataset.src); });
      const ta = pane.querySelector('textarea[data-note]');
      if (ta) { ta.value = st.note[x.id] || ''; ta.addEventListener('input', () => { st.note[x.id] = ta.value; }); }
      const to = pane.querySelector('textarea[data-other]');
      if (to) { to.value = st.other[x.id] || ''; to.addEventListener('input', () => { st.other[x.id] = to.value; }); }
      syncPane(false);
      pane.scrollTop = 0;
    };
    const goTo = i => { if (i < 0 || i > items.length || i === cur) return; cur = i; drawRail(); drawPane(); drawStage();
      const on = rail.querySelector('.lm-fm-ri.on');
      if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      _stagger(pane, { transform: 'translateY(8px)' }, 0, 25); };
    el.addEventListener('click', ev => {
      if (ev.target.closest('.xf')) { _closeDecide(true); return; }
      const ri = ev.target.closest('.lm-fm-ri');
      if (ri) { goTo(Number(ri.dataset.q)); return; }
      const dv = ev.target.closest('[data-dev]');
      if (dv && stage) {
        stage.querySelectorAll('[data-dev]').forEach(b => b.classList.toggle('on', b === dv));
        stage.classList.toggle('phone', dv.dataset.dev === 'phone');
        return;
      }
      if (stage && ev.target.closest('[data-stage-full]')) { stageFull(!el.classList.contains('lm-mx-isfull')); return; }
      const part = ev.target.closest('[data-part]');
      if (part) { goTo(Number(part.dataset.part)); return; }
      const fl = ev.target.closest('[data-full]');
      if (fl) {
        const x = items[cur];
        full = _optionViewer(el, x, Number(fl.dataset.full), st.pick[x.id],
          k => { st.pick[x.id] = k; drawRail(); syncPane(false); }, () => { full = null; });
        return;
      }
      const pk = ev.target.closest('[data-pick]');
      if (pk) {
        const x = items[cur], v = pk.dataset.pick;
        st.pick[x.id] = v;
        drawRail(); syncPane(true); drawStage();
        if (t.advance(v)) {
          const nx = items.findIndex(y => !st.pick[y.id]), me = _dz;
          if (nx >= 0) setTimeout(() => { if (_dz === me && items[cur] === x) goTo(nx); }, _rm() ? 0 : 280);
        }
        return;
      }
      if (ev.target.closest('[data-next]')) { goTo(cur + 1); return; }
      if (ev.target.closest('.go') && !go.disabled) {
        const text = _splitMessage(t, items, st);
        const typed = !!String(st.whole).trim() || items.some(x => String(st.note[x.id] || '').trim() || (st.pick[x.id] === _OTHER && String(st.other[x.id] || '').trim()));
        if (!_send(text, btn, typed ? 'typed' : false)) { _sendFail('Couldn’t send that. Try again.'); return; }
        btn.dataset.sent = '1';
        btn.classList.add('sent');
        btn.innerHTML = I.check + '<span>' + esc(t.sent(items.length)) + '</span>';
        _markAnswered(btn.closest('.lm'), text);
        go.disabled = true;
        go.innerHTML = I.check + '<span>Sent</span>';
        const me = _dz;
        setTimeout(() => { if (_dz === me) _closeDecide(true, true); }, _rm() ? 0 : 520);
      }
    });
    const onKey = ev => {
      // Escape steps out one level: full screen first, then the popup.
      if (ev.key === 'Escape') {
        ev.stopPropagation();
        if (full) full.close(); else if (el.classList.contains('lm-mx-isfull')) stageFull(false); else _closeDecide(true);
        return;
      }
      if (full) {
        if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') { ev.preventDefault(); full.step(ev.key === 'ArrowRight' ? 1 : -1); }
        return;
      }
      if (ev.target && ev.target.tagName === 'TEXTAREA') return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { ev.preventDefault(); goTo(cur + (ev.key === 'ArrowDown' ? 1 : -1)); }
    };
    const onResize = () => el.style.setProperty('--dz-top', top.offsetHeight + 'px');
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onResize);
    const scrim = document.createElement('div');
    scrim.className = 'lm-dz-scrim';
    document.body.appendChild(scrim);
    document.body.appendChild(el);
    document.documentElement.classList.add('lm-ov-open');
    _dz = { el, onKey, onResize, btn, scrim };
    const dl = [...document.querySelectorAll('#live-log .lm-decide')], di = dl.indexOf(btn);
    _panelOpened(di >= 0 ? 'decide:' + (dl.length - di) : '');
    drawRail(); drawPane(); drawStage(); onResize();
    const clip = _btnClip(btn);
    if (clip) _anim(el, [{ clipPath: clip }, { clipPath: _FULL }], { duration: 560, easing: _EXPO });
    else _anim(el, [{ opacity: 0, transform: 'scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 320, easing: _EXPO });
    _anim(scrim, [{ opacity: 0 }, { opacity: 1 }], { duration: 420, easing: 'ease-out' });
    _anim(top, [{ opacity: 0, transform: 'translateY(-12px)' }, { opacity: 1, transform: 'none' }], { duration: 440, delay: 200, easing: _EXPO });
  }
  function _openDecide(root, btn) {
    _closeAll();
    let d = null;
    try { d = JSON.parse(btn.dataset.decide || ''); } catch (_e) { d = null; }
    if (d && _SPLIT[d.tpl] && Array.isArray(d.items) && d.items.length) { _openSplit(btn, d); return; }
    const rs = (d && d.replies) || [];
    if (!rs.length) return;
    const src = d.page ? _reviewSrc(d.page) : '';
    // With a page, the first tab is "Now": the page's [data-option="now"]
    // section, how it is today, so every option can be compared with it and
    // kept.
    const NOW = { key: 'Now', now: true, label: _NOW_LABEL, reply: _NOW_REPLY };
    // Every choice is one section of the page itself: Now is shown the same
    // way (its section of that page), so moving between Now and a choice
    // keeps the one loaded page instead of loading it again (_switchOwnPage).
    const _base = u => String(u || '').replace(/[?#].*$/, '');
    const onePage = !!src && rs.every(r => r && _onlyScreens(r) && r.screens.length === 1 &&
      !_isPic(r.screens[0].url) && _base(r.screens[0].url) === _base(d.page));
    if (onePage) NOW.screens = [{ label: 'Now', url: _base(d.page) + '#now', device: 'web' }];
    const all = (src ? [NOW] : []).concat(rs, [{ key: 'Other', other: true }]);
    const keys = rs.map(r => r.key);
    let i = (src ? 1 : 0) + Math.max(0, rs.findIndex(r => r.recommended));
    const el = document.createElement('div');
    el.className = 'lm-dz';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    // Everything that frames the choice is in ONE top bar: the question, the
    // choice's key, label and detail, the choices, Web / Phone / Both, Choose
    // and Close.  The body below is only what is being reviewed.
    el.innerHTML = '<div class="top"><span class="key"></span><div class="txt"><p class="q"' + (d.why ? ' title="' + esc(d.why) + '"' : '') + '>' + inl(d.ask) + '</p><div class="lab"></div></div>' +
      '<div class="tabs"><span class="pill" aria-hidden="true"></span>' + all.map((r, j) =>
        '<button type="button" class="tab' + (r.other ? ' other' : '') + '" data-j="' + j + '">' + esc(r.key) + '</button>').join('') + '</div>' +
      '<span class="ctl"></span><button type="button" class="go"></button>' +
      '<button type="button" class="xf" aria-label="Close">' + I.close + '</button></div>' +
      '<div class="body">' + (src && !onePage ? '<iframe title="Decide"></iframe>' : '') + '</div>';
    const frame = el.querySelector('iframe'), body = el.querySelector('.body'), go = el.querySelector('.go'), cap = el.querySelector('.top .lab'), pill = el.querySelector('.pill');
    const top = el.querySelector('.top'), keyEl = top.querySelector('.key'), ctl = top.querySelector('.ctl');
    const sizeTop = () => el.style.setProperty('--dz-top', top.offsetHeight + 'px');
    // Screens open on the size the card's screens name: every screen a phone
    // screen opens on Phone (a phone design framed at desktop width shows the
    // desktop page), every one "both" on Both; mixed or none, Web. The switch
    // stays a tap away.
    const _devs = [...new Set(rs.flatMap(r => (r && r.screens) || []).map(s => s.device))];
    let ready = false, typed = '', dev = _devs.length === 1 && (_devs[0] === 'phone' || _devs[0] === 'both') ? _devs[0] : 'web', shot = 0;
    const head = d.why ? '<p class="why">' + inl(d.why) + '</p>' : '';   // the question itself is in the top bar
    const usesFrame = r => !!frame && !r.other && !_hasTpl(r);
    const placePill = instant => {
      const t = el.querySelectorAll('.tab')[i];
      if (!t) return;
      pill.style.transitionDuration = instant || _rm() ? '0ms' : '';
      pill.style.width = t.offsetWidth + 'px';
      pill.style.transform = 'translateX(' + t.offsetLeft + 'px)';
    };
    const solo = () => {
      const r = all[i];
      if (ready && usesFrame(r) && !_solo(frame, keys, r.now ? '~now' : r.key)) cap.innerHTML += ' <span class="nf">(not marked on this page)</span>';
    };
    const paneHTML = r => {
      if (r.other) return '<div class="slide">' + head + '<textarea placeholder="What do you want instead?"></textarea></div>';
      if (_hasTpl(r)) return _tplHTML(d, r, rs.length, dev, shot);
      // A choice with nothing to look at: its words ARE what is reviewed.
      return '<div class="slide"><div class="k">Choice ' + esc(r.key) + ' of ' + rs.length + '</div>' +
        '<div class="l">' + inl(r.label) + (r.recommended ? '<span class="rec">Recommended</span>' : '') + '</div>' +
        (r.detail ? '<div class="d">' + inl(r.detail) + '</div>' : '') +
        // The card's one "why" would read under every choice, so a choice that is
        // not recommended would show the recommended one's reason as its own.  A
        // choice with its own verdict shows that instead.
        (r.verdict ? _explainHTML(r, rs) : _explainHTML(r, rs) + head) + '</div>';
    };
    const wirePane = (pane, r) => {
      if (r.screens) _loadFrames(pane, r.key);
      const ta = pane.querySelector('textarea');
      if (!ta) return;
      ta.value = typed;
      ta.addEventListener('input', () => { typed = ta.value; go.disabled = !typed.trim(); });
      // Same send key as the chat composer: the saved Enter / Ctrl+Enter
      // choice, and Enter is a new line on a touch keyboard (_shouldSend, utils.js).
      ta.addEventListener('keydown', ev => {
        if (ev.isComposing) return;
        const send = typeof _shouldSend === 'function' ? _shouldSend(ev) : (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey));
        if (!send) return;
        ev.preventDefault();
        if (!go.disabled) go.click();
      });
      setTimeout(() => ta.focus({ preventScroll: true }), 0);
    };
    // dir: +1 / -1 for a move to the next / previous choice, 0 for a redraw;
    // `opening` draws without a swap (the open animation runs instead).
    const show = (dir, opening) => {
      const r = all[i];
      el.querySelectorAll('.tab').forEach((t, j) => t.classList.toggle('on', j === i));
      keyEl.textContent = r.other ? '?' : r.now ? 'Now' : r.key;
      cap.innerHTML = r.other ? '<b>Something else</b><span class="dt"> · say what you want instead</span>'
        : r.now ? '<b>Keep it as it is</b><span class="dt"> · how it is today</span>'
        : '<b>' + inl(r.label) + '</b>' + (r.recommended ? '<span class="rec">Recommended</span>' : '') + (r.detail ? '<span class="dt"> · ' + inl(r.detail) + '</span>' : '');
      ctl.innerHTML = _hasTpl(r) ? _tplBar(r, dev, shot) : '';
      placePill(opening);
      sizeTop();
      if (!opening) _anim(top.querySelector('.txt'), [{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
      go.disabled = r.other ? !typed.trim() : false;
      go.textContent = r.other ? 'Send' : r.now ? 'Keep it as it is' : 'Choose ' + r.key;
      const old = body.querySelector('.pane:not(.leaving)');
      // The same live pages with another choice on: switched in place, no reload.
      const oldStage = old && old._vnOnlyScreens && old.querySelector('.tp-stage');
      if (!opening && oldStage && _onlyScreens(r) && _switchInPlace(oldStage, r, dev, shot)) {
        old._vnKey = r.key;
        // the kept pane's words follow the choice now on screen
        const tp = old.querySelector('.tp'), xp = tp && tp.querySelector(':scope > .xp');
        if (xp) xp.remove();
        if (tp) tp.insertAdjacentHTML('beforeend', _explainHTML(r, rs));
        return;
      }
      if (old) {
        if (opening) old.remove();
        else {
          old.classList.add('leaving');
          old.style.top = (-body.scrollTop) + 'px';
          _anim(old, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: dir ? 'translateX(' + (-28 * dir) + 'px)' : 'translateY(-8px)' }],
            { duration: 170, easing: _IN, fill: 'forwards' }).then(() => old.remove());
        }
      }
      if (usesFrame(r)) {
        frame.style.display = '';
        body.scrollTop = 0;
        solo();
        if (!opening) _anim(frame, [{ opacity: 0, transform: dir ? 'translateX(' + (24 * dir) + 'px)' : 'none' }, { opacity: 1, transform: 'none' }], { duration: 380, delay: 60, easing: _EXPO });
        return;
      }
      if (frame) frame.style.display = 'none';
      const pane = document.createElement('div');
      pane.className = 'pane';
      pane.innerHTML = paneHTML(r);
      pane._vnOnlyScreens = _onlyScreens(r);
      body.appendChild(pane);
      body.scrollTop = 0;
      wirePane(pane, r);
      if (!opening) _stagger(pane, { transform: dir ? 'translateX(' + (32 * dir) + 'px)' : 'translateY(10px)' }, 90, 30);
    };
    const move = j => {
      j = (j + all.length) % all.length;
      if (j === i) return;
      const dir = j > i ? 1 : -1;
      // Switching choice keeps the page being viewed, so a reviewer comparing
      // one page across choices never has to pick it again; a choice with
      // fewer pages shows its last one (every reader clamps with Math.min).
      i = j;
      show(dir);
    };
    const restage = () => {
      const pane = body.querySelector('.pane:not(.leaving)'), r = all[i];
      const stg = pane && pane.querySelector('.tp-stage');
      if (!stg || !r.screens) return;
      const cur = dev || r.screens[Math.min(shot, r.screens.length - 1)].device;
      el.querySelectorAll('[data-dev]').forEach(b => b.classList.toggle('on', b.dataset.dev === cur));
      el.querySelectorAll('[data-shot]').forEach(b => b.classList.toggle('on', +b.dataset.shot === shot));
      stg.classList.toggle('both', cur === 'both');
      stg.innerHTML = _tplStage(r, dev, shot);
      _loadFrames(stg, r.key);
      stg.querySelectorAll('.fr').forEach((f, j) => _anim(f, [{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }], { duration: 420, delay: j * 50, easing: _EXPO }));
    };
    if (frame) {
      frame.addEventListener('load', () => { frame._vnOpts = null; ready = true; setTimeout(() => { if (_dz && _dz.el === el) solo(); }, 30); });
      _matchTheme(frame);
      frame.src = _themedSrc(src);
    }
    el.addEventListener('click', ev => {
      if (ev.target.closest('.xf')) { _closeDecide(true); return; }
      const t = ev.target.closest('.tab');
      if (t) { move(Number(t.dataset.j)); return; }
      const dv = ev.target.closest('[data-dev]');
      if (dv) { dev = dv.dataset.dev; restage(); return; }
      const sh = ev.target.closest('[data-shot]');
      if (sh) { shot = Number(sh.dataset.shot); restage(); return; }
      if (ev.target.closest('.go') && !go.disabled) {
        const r = all[i], text = r.other ? typed.trim() : r.reply;
        if (!text) return;
        // "Something else" is the user's own words: sent unmarked, never as words the session wrote.
        if (!_send(text, btn, !!r.other)) { _sendFail('Couldn’t send that. Type your choice in the box below.'); return; }
        btn.dataset.sent = '1';
        btn.classList.add('sent');
        btn.innerHTML = I.check + '<span>Sent: “' + esc(text) + '”</span>';
        _markAnswered(btn.closest('.lm'), text);
        go.disabled = true;
        go.innerHTML = I.check + '<span>Sent</span>';
        _anim(go, [{ transform: 'scale(1)' }, { transform: 'scale(.94)' }, { transform: 'scale(1.04)' }, { transform: 'scale(1)' }], { duration: 380, easing: 'ease-out' });
        const me = _dz;
        setTimeout(() => { if (_dz === me) _closeDecide(true, true); }, _rm() ? 0 : 520);
      }
    });
    const onKey = ev => {
      if (ev.key === 'Escape') { ev.stopPropagation(); _closeDecide(true); return; }
      if (ev.target && ev.target.tagName === 'TEXTAREA') return;
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') move(i + (ev.key === 'ArrowRight' ? 1 : -1));
    };
    const onResize = () => { placePill(true); sizeTop(); _fitFrames(el); };
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onResize);
    const scrim = document.createElement('div');
    scrim.className = 'lm-dz-scrim';
    document.body.appendChild(scrim);
    document.body.appendChild(el);
    document.documentElement.classList.add('lm-ov-open');
    _dz = { el, onKey, onResize, btn, scrim };
    const dl = [...document.querySelectorAll('#live-log .lm-decide')], di = dl.indexOf(btn);
    _panelOpened(di >= 0 ? 'decide:' + (dl.length - di) : '');
    show(0, true);
    // the open: grow out of the button (measured after the page lost its scrollbar)
    const clip = _btnClip(btn);
    if (clip) _anim(el, [{ clipPath: clip }, { clipPath: _FULL }], { duration: 560, easing: _EXPO });
    else _anim(el, [{ opacity: 0, transform: 'scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 320, easing: _EXPO });
    _anim(scrim, [{ opacity: 0 }, { opacity: 1 }], { duration: 420, easing: 'ease-out' });
    _anim(top, [{ opacity: 0, transform: 'translateY(-12px)' }, { opacity: 1, transform: 'none' }], { duration: 440, delay: 200, easing: _EXPO });
    const p0 = body.querySelector('.pane');
    if (p0) _stagger(p0, { transform: 'translateY(14px)' }, 170, 40);
    else if (frame) _anim(frame, [{ opacity: 0 }, { opacity: 1 }], { duration: 400, delay: 160, easing: _EXPO });
  }

  let _ov = null;
  function _closeReview() {
    if (!_ov) return;
    _panelClosed();
    if (_ov.off) _ov.off();
    if (_ov.restore) _ov.restore(); else _ov.el.remove();   // a full-screen summary goes back into the thread
    document.documentElement.classList.remove('lm-ov-open');
    document.removeEventListener('keydown', _ov.onKey, true);
    _ov = null;
  }
  /** A link or screenshot full screen over the chat, with Close and a way out
   *  to a real tab.  Shares the review overlay's slot, Escape and styles. */
  /** A page in the overlay may be a review page: a list of items to look at
   *  one by one, each flagged with a note and handed to the session in a
   *  batch.  Such a page says so by posting `vn-review:state` to its parent
   *  (the item on screen, its flag and note, the answer on it, how many notes
   *  wait to be sent).  The overlay then carries the review controls in its
   *  own bar, so the page inside stays the product alone; every press is
   *  posted back as `vn-review:do` and the page keeps the notes.  Returns the
   *  listener's remover. */
  function _reviewBridge(el, frame) {
    let bar = null, st = null, origin = '', typing = 0, noteTimer = 0;
    const post = msg => { if (frame.contentWindow && origin) frame.contentWindow.postMessage(Object.assign({ type: 'vn-review:do' }, msg), origin); };
    const build = () => {
      bar = document.createElement('div');
      bar.className = 'lm-rv';
      bar.innerHTML =
        '<div class="lm-rv-row">' +
          '<div class="lm-rv-where"><span class="g"></span><span class="n"></span></div>' +
          '<div class="lm-rv-seg" role="group" aria-label="Screen">' +
            '<button type="button" data-size="desktop">Laptop</button><button type="button" data-size="phone">Phone</button></div>' +
          '<div class="lm-rv-step"><button type="button" data-move="-1" aria-label="Previous item">&#8592;</button>' +
            '<button type="button" data-move="1" aria-label="Next item">&#8594;</button></div>' +
          '<button type="button" class="lm-rv-flag" aria-pressed="false">Flag</button>' +
          '<input class="lm-rv-note" type="text" maxlength="4000" placeholder="What is wrong here, or what you want instead">' +
          '<button type="button" class="lm-rv-send" disabled>Send to Claude</button>' +
        '</div>' +
        '<div class="lm-rv-answer" hidden><span class="h"></span><span class="a"></span>' +
          '<button type="button" class="ok">Looks right</button><button type="button" class="no">Still wrong</button></div>';
      // In the title's own row, in place of the title: one bar, not two.
      const top = el.querySelector('.lm-ov-top');
      top.classList.add('lm-ov-top-rv');
      top.insertBefore(bar, top.querySelector('.nt, .x'));
      bar.addEventListener('click', ev => {
        const b = ev.target.closest('button');
        if (!b || !st) return;
        if (b.dataset.size) post({ action: 'size', size: b.dataset.size });
        else if (b.dataset.move) post({ action: 'move', dir: Number(b.dataset.move) });
        else if (b.classList.contains('lm-rv-flag')) post({ action: 'flag', id: st.item.id, flag: !st.note.flag });
        else if (b.classList.contains('lm-rv-send')) post({ action: 'send' });
        else if (b.classList.contains('ok')) post({ action: 'accept', id: st.item.id });
        else if (b.classList.contains('no')) { const i = bar.querySelector('.lm-rv-note'); i.value = ''; i.placeholder = 'What is still wrong. Send hands it back.'; i.focus(); }
      });
      const input = bar.querySelector('.lm-rv-note');
      input.addEventListener('input', () => {
        typing = Date.now();
        clearTimeout(noteTimer);
        const id = st && st.item.id, text = input.value;
        noteTimer = setTimeout(() => post({ action: 'note', id, text }), 500);
      });
      input.addEventListener('keydown', ev => { ev.stopPropagation(); if (ev.key === 'Enter') input.blur(); });
    };
    const draw = () => {
      if (!bar) build();
      bar.querySelector('.g').textContent = st.item.group ? st.item.group + (st.item.place ? ' · ' + st.item.place : '') : (st.item.place || '');
      bar.querySelector('.n').textContent = st.item.name || '';
      bar.querySelectorAll('[data-size]').forEach(b => b.classList.toggle('on', b.dataset.size === st.size));
      const flag = bar.querySelector('.lm-rv-flag');
      flag.setAttribute('aria-pressed', String(!!st.note.flag));
      flag.textContent = st.note.flag ? 'Flagged' : 'Flag';
      const input = bar.querySelector('.lm-rv-note');
      if (input.dataset.id !== st.item.id || (document.activeElement !== input && Date.now() - typing > 1500)) {
        input.value = st.note.text || '';
        input.dataset.id = st.item.id;
        input.placeholder = 'What is wrong here, or what you want instead';
      }
      const send = bar.querySelector('.lm-rv-send');
      send.disabled = !st.canSend || !st.unsent;
      send.textContent = st.unsent ? 'Send ' + st.unsent + ' to Claude' : (st.canSend ? 'Nothing to send' : 'No session listening');
      const ans = bar.querySelector('.lm-rv-answer');
      ans.hidden = !st.answer;
      if (st.answer) {
        ans.querySelector('.h').textContent = st.answer.head || 'Claude';
        ans.querySelector('.a').textContent = st.answer.text || '';
        ans.querySelector('.ok').hidden = ans.querySelector('.no').hidden = !st.answer.check;
      }
    };
    const onMsg = ev => {
      if (ev.source !== frame.contentWindow) return;
      const d = ev.data;
      if (!d || d.type !== 'vn-review:state' || !d.item || !d.note) return;
      origin = ev.origin;
      st = d;
      draw();
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }
  function _openViewer(title, src, isImage, href) {
    _closeAll();
    if (!src) return;
    const el = document.createElement('div');
    el.className = 'lm-ov lm-view';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.innerHTML = '<div class="lm-ov-top"><span class="t">' + esc(title) + '</span>' +
      // The home-screen app has no tabs: "new tab" there replaces the app with the bare page and no way back.
      (_iosHomeScreen() ? '' : '<a class="nt" href="' + esc(href || src) + '" target="_blank" rel="noopener" aria-label="Open in a new tab" title="Open in a new tab">' + I.arrow + '</a>') +
      '<button type="button" class="x" aria-label="Close">' + I.close + '</button></div>' +
      (isImage ? '<div class="lm-view-img"><img alt="' + esc(title) + '"></div>' : '<iframe class="lm-ov-frame" title="' + esc(title) + '"></iframe>');
    document.body.appendChild(el);
    document.documentElement.classList.add('lm-ov-open');
    const vf = el.querySelector('iframe');
    if (vf) { _matchTheme(vf); vf.src = _themedSrc(src); _noteStoppedServer(vf, src); } else el.querySelector('img').src = src;
    el.addEventListener('click', ev => { if (ev.target.closest('.x')) _closeReview(); });
    const onKey = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); _closeReview(); } };
    document.addEventListener('keydown', onKey, true);
    _ov = { el, onKey, off: vf ? _reviewBridge(el, vf) : null };
    _panelOpened((isImage ? 'img:' : 'page:') + src);
  }
  // A page on another port of this machine that does not answer framed as a
  // blank: say so, and keep trying.  A dev server that reloads itself when a
  // session edits code (Django, Vite) refuses for a few seconds while it
  // restarts; one refusal used to replace the page for good with "stopped",
  // in every open summary at once.  Now the note waits for the server, loads
  // the page the moment it answers, and has Try again.  It stops trying when
  // the viewer closes.
  //
  // The question goes to this app's preview proxy (a HEAD, so nothing but the
  // headers moves), never straight to the port: a server that sends
  // Cross-Origin-Resource-Policy: same-origin (CustomerNode does) makes the
  // browser reject a direct no-cors fetch exactly as if nothing listened, so
  // a running server showed "Waiting" forever.  The proxy marks a reply it
  // made up because nothing answered with X-VN-Proxy-Down; any reply the
  // server itself sent, a 404 or 405 included, means it is up.
  function _noteStoppedServer(frame, src) {
    let u;
    try { u = new URL(String(src || ''), location.href); } catch (_e) { return; }
    if (!_LOOPBACK.test(u.hostname) || u.host === location.host || typeof fetch !== 'function') return;
    const probe = () => fetch('/api/preview/proxy?u=' + encodeURIComponent(u.href), { method: 'HEAD', cache: 'no-store' })
      .then(r => !r.headers.get('X-VN-Proxy-Down'), () => true);   // DevelopNode itself unreachable: say nothing, its own check covers that
    probe().then(ok => {
      if (ok || !frame.isConnected) return;
      const n = document.createElement('div');
      n.className = 'lm-view-gone';
      n.innerHTML = '<b>Waiting for ' + esc(u.host) + '</b><span>It is not answering right now, usually because it is restarting after a code change. ' +
        'The page opens by itself as soon as it is back.</span><button type="button" class="lm-view-retry">Try again</button>';
      const host = frame.parentNode;
      frame.style.display = 'none';
      host.insertBefore(n, frame);
      let busy = false, timer = 0;
      const back = () => {
        clearInterval(timer);
        if (!frame.isConnected) return;
        n.remove();
        frame.style.display = '';
        frame.src = frame.src;   // reload what the frame showed while it was down
      };
      const tryNow = () => {
        if (busy) return;
        if (!frame.isConnected) { clearInterval(timer); return; }
        busy = true;
        probe().then(up => { busy = false; if (up) back(); });
      };
      timer = setInterval(tryNow, 1500);
      n.querySelector('.lm-view-retry').addEventListener('click', tryNow);
    });
  }
  /** A deliverable full screen, drawn as its format says, with Copy.  HTML
   *  goes in a sandboxed frame (no scripts, no same-origin): the page is the
   *  session's text, so it must never reach the app or its API. */
  function _openDeliverable(btn) {
    const dd = btn.closest('.dd') || btn.closest('.lm');
    const box = btn.closest('.lm-dvbox');
    const src = box || (dd && dd.querySelector('.lm-row[data-copy]:not([data-copy-src])'));
    if (!src) return;
    _closeAll();
    const body = (box ? box.dataset.dvbody : src.dataset.copy) || '', fmt = btn.dataset.dv || 'markdown', title = btn.dataset.title || 'Deliverable';
    const el = document.createElement('div');
    el.className = 'lm-ov lm-view lm-dvview';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.innerHTML = '<div class="lm-ov-top"><span class="t">' + esc(title) + '</span>' +
      '<button type="button" class="cp">' + I.copy + ' <span>Copy</span></button>' +
      '<button type="button" class="x" aria-label="Close">' + I.close + '</button></div>' +
      (fmt === 'html' ? '<iframe class="lm-ov-frame lm-dvframe" sandbox="allow-popups allow-popups-to-escape-sandbox" title="' + esc(title) + '"></iframe>'
        : '<div class="lm-dv-scroll"><div class="dv-body lm-dv-full">' + dvBodyHtml(fmt, body) + '</div></div>');
    document.body.appendChild(el);
    document.documentElement.classList.add('lm-ov-open');
    if (fmt === 'html') el.querySelector('iframe').srcdoc = body;
    el.addEventListener('click', async ev => {
      if (ev.target.closest('.x')) { _closeReview(); return; }
      const cp = ev.target.closest('.cp');
      if (cp && await _copyRich(fmt, body)) {
        cp.classList.add('done'); cp.querySelector('span').textContent = 'Copied';
        setTimeout(() => { cp.classList.remove('done'); cp.querySelector('span').textContent = 'Copy'; }, 1400);
      }
    });
    const onKey = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); _closeReview(); } };
    document.addEventListener('keydown', onKey, true);
    _ov = { el, onKey };
    const all = [...document.querySelectorAll('#live-log .lm-dvopen')], i = all.indexOf(btn);
    _panelOpened(i >= 0 ? 'dv:' + (all.length - i) : '');
  }
  function _openReview(root, btn) {
    _closeAll();
    const src = _reviewSrc(btn.dataset.review);
    if (!src) return;
    const replies = [...root.querySelectorAll('.lm-rows .lm-row.reply')];
    const done = replies.length && replies[0].closest('.lm-rows').classList.contains('done');
    const headline = (root.querySelector('.lm-headline') || {}).textContent || '';
    const ask = (root.querySelector('.lm-ask') || {}).textContent || '';
    const el = document.createElement('div');
    el.className = 'lm-ov';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.innerHTML =
      '<div class="lm-ov-top"><span class="t">' + esc(headline) + '</span>' +
        '<button type="button" class="x" aria-label="Close">' + I.close + '</button></div>' +
      '<iframe class="lm-ov-frame" title="Review"></iframe>' +
      '<div class="lm-ov-pick">' +
        (ask ? '<div class="q">' + esc(ask) + '</div>' : '') +
        '<div class="opts">' + replies.map((r, i) => {
          const key = (r.querySelector('.tile') || {}).textContent || String.fromCharCode(65 + i);
          const tt = r.querySelector('.tt');
          const label = tt ? [...tt.childNodes].filter(n => !(n.classList && n.classList.contains('rec'))).map(n => n.textContent).join('').trim() : r.dataset.reply;
          const rec = !!(tt && tt.querySelector('.rec'));
          return '<button type="button" class="opt' + (r.classList.contains('picked') ? ' on' : '') + '" data-i="' + i + '" data-key="' + esc(key) + '">' +
            '<span class="k">' + esc(key) + '</span><span class="l">' + esc(label) + (rec ? '<span class="rec">Recommended</span>' : '') + '</span></button>';
        }).join('') + '</div>' +
        // the button comes right after the choices so it shares their row;
        // the note spans the row below (before it, the button fell to a row
        // of its own and stretched the full width)
        '<button type="button" class="send" disabled>' + (done ? 'Already sent' : 'Pick one above') + '</button>' +
        '<div class="lm-ov-note"></div>' +
      '</div>';
    // style the overlay in the card's colour
    const tone = getComputedStyle(root).getPropertyValue('--tone');
    if (tone) el.style.setProperty('--tone', tone);
    document.body.appendChild(el);
    document.documentElement.classList.add('lm-ov-open');
    const frame = el.querySelector('iframe');
    _matchTheme(frame);
    frame.src = _themedSrc(src);
    const send = el.querySelector('.send');
    let picked = -1;
    const findOption = _findOption;
    const scrollTo = key => {
      let found = false;
      try {
        const d = frame.contentDocument;
        const k = String(key || '').trim();
        const t = d && k && findOption(d, k);
        if (t) {
          found = true;
          t.scrollIntoView({ behavior: 'smooth', block: 'start' });
          t.animate([{ outline: '2px solid rgb(' + (tone || '96,158,255') + ')', outlineOffset: '4px' }, { outline: '2px solid transparent', outlineOffset: '4px' }], { duration: 1400 });
        }
      } catch (_e) { /* a page we can't reach into: the pick still works */ }
      return found;
    };
    el.addEventListener('click', ev => {
      if (ev.target.closest('.x')) { _closeReview(); return; }
      const o = ev.target.closest('.opt');
      if (o && !done) {
        picked = Number(o.dataset.i);
        el.querySelectorAll('.opt').forEach(x => x.classList.toggle('on', x === o));
        send.disabled = false;
        send.textContent = 'Choose ' + o.dataset.key;
        const note = el.querySelector('.lm-ov-note');
        if (note) note.textContent = scrollTo(o.dataset.key) ? '' : 'This page doesn’t mark option ' + o.dataset.key + '; it is on the page above.';
        return;
      }
      if (ev.target.closest('.send') && picked >= 0 && replies[picked]) {
        if (_choose(root, replies[picked])) _closeReview();
        else _sendFail('Couldn’t send that. Type your choice in the box below.');
      }
    });
    const onKey = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); _closeReview(); } };
    document.addEventListener('keydown', onKey, true);
    _ov = { el, onKey, off: _reviewBridge(el, frame) };
    _panelOpened('review:' + btn.dataset.review);
  }

  // ── Full-screen panels have a URL, so browser Back / Forward and refresh
  //    work.  Opening one adds
  //    ?panel=<kind>:<what> as a new history entry; Back closes it, Forward
  //    and a refresh open it again.  Kinds: decide:<n> (the n-th Decide
  //    button from the end of the thread), review:<url>, img:<src>,
  //    page:<src>.  A URL only reopens what a card in the open thread shows,
  //    so a crafted link can never frame some other page in the app.
  //    It reopens ONLY on the history entry this file wrote when the user opened it,
  //    in the same chat (state.vnPanel + state.vnChat): Back / Forward, or a
  //    reload of that entry.  A ?panel carried into another session's address,
  //    a pasted link or a fresh load opens nothing: decide:1 means the newest
  //    Decide of whatever session is open, so a carried ?panel would open
  //    another session's card.
  const _P = 'panel';
  const _hasHistory = typeof history !== 'undefined' && typeof location !== 'undefined' && !!location.href && typeof window.addEventListener === 'function';
  const _bootState = _hasHistory ? history.state : null;   // read before app.js / workspace.js replace it
  let _curKey = '';      // the panel on screen
  let _urlKey = _hasHistory ? (new URL(location.href).searchParams.get(_P) || '') : '';   // the panel in the URL, as last known
  let _lastBase = '';    // the URL without ?panel when this file last wrote a panel entry
  let _switching = false, _navClosing = false;
  const _BACK_GRACE_MS = 1500;   // how long a step back may take before _panelClosed drops ?panel itself
  function _panelUrl(key) {
    const u = new URL(location.href);
    if (key) u.searchParams.set(_P, key); else u.searchParams.delete(_P);
    return u;
  }
  const _chatOf = () => (typeof location !== 'undefined' && location.href ? new URL(location.href).searchParams.get('chat') || '' : '');
  // The entry is ours, for this panel, in the chat on screen.
  const _ownEntry = (st, key) => !!(st && st.vnPanel === key && (st.vnChat || '') === _chatOf());
  function _panelOpened(key) {
    _curKey = key || '';
    if (!_hasHistory || !key || (_urlKey === key && _ownEntry(history.state, key))) return;   // reopened from its own entry
    const st = Object.assign({}, history.state || {}, { vnPanel: key, vnChat: _chatOf() });
    if (_urlKey && history.state && history.state.vnPanel) history.replaceState(st, '', _panelUrl(key));
    else history.pushState(st, '', _panelUrl(key));
    _urlKey = key;
    _lastBase = _panelUrl(null).href;
  }
  function _panelClosed() {
    _curKey = '';
    if (_switching || _navClosing || !_urlKey) return;
    // Our own entry: step back over it, so Forward reopens the panel (the
    // popstate handler sees ?panel go and keeps the app's handlers out).  A
    // pasted link has no entry of ours behind it: drop the parameter in place.
    // Chrome can drop that step back (seen under heavy load, with the
    // review's frame still loading): the panel closed but ?panel stayed, and
    // a refresh of that entry reopened it.  If no popstate has taken the
    // panel out of the URL a moment later, drop it in place.
    if (history.state && history.state.vnPanel) {
      const key = _urlKey;
      _lastBase = _panelUrl(null).href;
      history.back();
      setTimeout(() => {
        if (window.VNLastCard !== _api || _curKey || _urlKey !== key) return;   // stepped back, or a panel is open again
        if ((new URL(location.href).searchParams.get(_P) || '') !== key) return;
        _dropPanelParam();
      }, _BACK_GRACE_MS);
      return;
    }
    _urlKey = '';
    const st = Object.assign({}, history.state || {});
    delete st.vnPanel;
    history.replaceState(st, '', _panelUrl(null));
  }
  function _findPanel(key) {
    const log = document.getElementById('live-log');
    if (!log) return null;
    const i = key.indexOf(':'), kind = key.slice(0, i), arg = key.slice(i + 1);
    if (kind === 'img' || kind === 'page') {
      const r = [...log.querySelectorAll('.lm-row[data-view]')].reverse().find(x => x.dataset.view === arg && (x.dataset.img === '1') === (kind === 'img'));
      return r && (() => _openViewer(r.dataset.title || '', arg, kind === 'img', r.dataset.href || arg));
    }
    if (kind === 'review') {
      const b = [...log.querySelectorAll('.lm-review')].reverse().find(x => x.dataset.review === arg);
      return b && (() => _openReview(b.closest('.lm'), b));
    }
    if (kind === 'decide') {
      const l = [...log.querySelectorAll('.lm-decide')], b = l[l.length - Number(arg)];
      return b && !b.dataset.sent && (() => _openDecide(b.closest('.lm'), b));
    }
    if (kind === 'dv') {
      const l = [...log.querySelectorAll('.lm-dvopen')], b = l[l.length - Number(arg)];
      return b && (() => _openDeliverable(b));
    }
    if (kind === 'full') {
      const l = [...log.querySelectorAll('.lm[data-card]')], c = l[l.length - Number(arg)];
      return c && (() => _openFull(c));
    }
    return null;
  }
  // The thread renders after the session opens, so wait for the card.
  function _dropPanelParam() {
    _urlKey = '';
    const st = Object.assign({}, history.state || {});
    delete st.vnPanel; delete st.vnChat;
    history.replaceState(st, '', _panelUrl(null));
  }
  function _restorePanel(key, tries, st) {
    if (window.VNLastCard !== _api || _urlKey !== key || _curKey === key) return;
    if (!_ownEntry(st, key)) { _dropPanelParam(); return; }   // not opened here: open nothing
    const open = _findPanel(key);
    if (open) {
      // After a refresh, app.js rewrote this entry's state; mark it ours again
      // BEFORE opening, so _panelOpened sees its own entry and pushes no
      // second one (marked after, a refresh would leave two ?panel entries and
      // Back would have to be pressed twice to close a Decide).
      if (!_ownEntry(history.state, key))
        history.replaceState(Object.assign({}, history.state || {}, { vnPanel: key, vnChat: _chatOf() }), '', location.href);
      open();
      _lastBase = _panelUrl(null).href;
      return;
    }
    if ((tries || 0) < 60) { setTimeout(() => _restorePanel(key, (tries || 0) + 1, st), 300); return; }
    _urlKey = '';
    history.replaceState(history.state, '', _panelUrl(null));   // nothing to show: drop it
  }
  // Capture phase on window runs before the app's own popstate handlers, so a
  // move that only opens or closes a panel never re-routes the chat, the
  // folder or the Workflow view underneath.
  if (_hasHistory) window.addEventListener('popstate', e => {
    if (window.VNLastCard !== _api) return;
    const key = new URL(location.href).searchParams.get(_P) || '';
    const base = _panelUrl(null).href;
    if (key !== _urlKey && base === _lastBase) e.stopImmediatePropagation();
    _urlKey = key;
    _lastBase = base;
    if (_curKey && _curKey !== key) {
      _navClosing = true;
      try { _closeDecide(); _closeReview(); } finally { _navClosing = false; }
    }
    if (key && key !== _curKey) _restorePanel(key, 0, e.state);
  }, true);
  // At load: only a reload of the entry it was opened on (history.state lives
  // through a reload; a link or a new tab has none).
  if (_urlKey) setTimeout(() => _restorePanel(_urlKey, 0, _bootState), 0);

  // ── The sticky title bar (titled cards).  The card's head scrolls away
  //    normally; once it has, the slim .lm-stick bar (sticky, zero height,
  //    so it never moves the layout) fades in at the top of the thread until
  //    the card's end leaves too.  One passive capture listener for every
  //    scroller, at most one pass per frame.
  function _scrollerOf(el) {
    for (let p = el.parentElement; p; p = p.parentElement) {
      const o = getComputedStyle(p).overflowY;
      if (o === 'auto' || o === 'scroll') return p;
    }
    return document.scrollingElement || document.documentElement;
  }
  // How far the bar sits below the scroller's top: 0, or below the "you asked" pill (--vn-stick-top, last-card.css).
  function _stickOffset(sc) {
    return sc && sc.nodeType === 1 ? (parseFloat(getComputedStyle(sc).getPropertyValue('--vn-stick-top')) || 0) : 0;
  }
  function _stickSync(sc) {
    const cards = sc.querySelectorAll ? sc.querySelectorAll('.lm.lm-titled') : [];
    if (!cards.length) return;
    const top = (sc === document.scrollingElement || sc === document.documentElement ? 0 : sc.getBoundingClientRect().top) + _stickOffset(sc);
    cards.forEach(lm => {
      const hd = lm.querySelector('.lm-head');
      if (!hd) return;
      const r = lm.getBoundingClientRect(), hb = hd.getBoundingClientRect().bottom;
      lm.classList.toggle('stuck', hb < top + 4 && r.bottom > top + 72);
    });
  }
  let _stickRaf = 0;
  const _stickPending = new Set();
  document.addEventListener('scroll', e => {
    if (window.VNLastCard !== _api) return;
    const sc = e.target === document ? (document.scrollingElement || document.documentElement) : e.target;
    if (!sc || !sc.querySelector || !sc.querySelector('.lm.lm-titled')) return;
    _stickPending.add(sc);
    if (_stickRaf) return;
    _stickRaf = requestAnimationFrame(() => { _stickRaf = 0; _stickPending.forEach(_stickSync); _stickPending.clear(); });
  }, { capture: true, passive: true });
  function _stickJump(root, toAction) {
    const sc = _scrollerOf(root);
    const target = toAction ? (root.querySelector('.lm-needs, .lm-quiet') || root) : root;
    const top = (sc === document.scrollingElement || sc === document.documentElement ? 0 : sc.getBoundingClientRect().top) + _stickOffset(sc);
    sc.scrollBy({ top: target.getBoundingClientRect().top - top - (toAction ? 52 : 8), behavior: 'smooth' });
  }

  // The deliverable preview is a role=button div: Enter / Space open it too.
  document.addEventListener('keydown', e => {
    if (window.VNLastCard !== _api || (e.key !== 'Enter' && e.key !== ' ')) return;
    const dvo = e.target && e.target.closest && e.target.closest('.lm-dvopen');
    if (dvo && dvo === e.target) { e.preventDefault(); _openDeliverable(dvo); }
    // So is the request box that opens a summary.
    const yab = e.target && e.target.classList && e.target.classList.contains('lm-ya') ? e.target : null;
    if (yab && yab.classList.contains('can-open')) { e.preventDefault(); _toggleAsked(yab); }
  });

  // A summary's picture that no longer loads (a session deleted, moved or
  // renamed it after the summary passed) is drawn from the copy
  // saved when the summary passed (src/shared/card_pictures.py, GET
  // /api/card-picture). One try per picture; with no copy it stays broken.
  function _origPicUrl(src) {
    src = String(src || '');
    const m = src.match(/^\/api\/(card-image\?path|preview\/proxy\?u)=([^&]*)/);
    if (m) { try { return decodeURIComponent(m[2]); } catch (_e) { return ''; } }
    if (/^\/api\/card-picture/.test(src)) return '';
    return src;
  }
  document.addEventListener('error', e => {
    if (window.VNLastCard !== _api) return;
    const img = e.target;
    if (!img || img.tagName !== 'IMG' || img.dataset.vnSaved || !img.closest('.lm, .lm-ov, .lm-dz')) return;
    const orig = _origPicUrl(img.getAttribute('src'));
    if (!orig) return;
    img.dataset.vnSaved = '1';
    let t = '', h = '';
    const holder = img.closest('[data-card]');
    if (holder) { try { const c = JSON.parse(holder.getAttribute('data-card') || '{}') || {}; t = c.title || ''; h = c.headline || ''; } catch (_e) { /* newest copy */ } }
    img.src = '/api/card-picture?u=' + encodeURIComponent(orig) + '&t=' + encodeURIComponent(t) + '&h=' + encodeURIComponent(h);
  }, true);

  // A download in the home-screen app (iOS standalone) must not replace the app.
  // A plain <a download> there swaps the whole app for iOS's file viewer, which
  // has no Back button or address bar, leaving the user stuck on an
  // "Open in… / More…" page. Open it in a separate browser view instead, so
  // the app stays where it was. Synchronous, inside the tap.
  //
  // That separate view does not save files either, so where the share sheet
  // takes files it is used instead: its "Save to Files" is what works in the
  // home-screen app.  iOS opens the
  // sheet only inside the tap itself, never after a fetch, so the first tap
  // fetches the file and the button reads "Tap again to save"; the next tap
  // opens the sheet with the file already in hand.
  const _iosHomeScreen = () => window.navigator.standalone === true;
  const _dlReady = new Map();   // href -> File, fetched on the first tap
  function _dlLabel(a, text) {
    const vb = a.querySelector('.vb');
    if (vb) vb.innerHTML = I.dl + ' ' + esc(text);
  }
  function _shareFile(a, f) {
    navigator.share({ files: [f], title: f.name }).then(
      () => _dlLabel(a, 'Saved'),
      err => { if (!err || err.name !== 'AbortError') _dlLabel(a, 'Tap again to save'); });
  }
  document.addEventListener('click', e => {
    if (window.VNLastCard !== _api || !_iosHomeScreen()) return;
    const a = e.target && e.target.closest && e.target.closest('a[download], a.lm-dlfile');
    if (!a || !a.href || e.defaultPrevented) return;
    e.preventDefault();
    e.stopPropagation();
    const href = a.href;
    const ready = _dlReady.get(href);
    if (ready) { _shareFile(a, ready); return; }
    if (!navigator.canShare || a.dataset.dlState === 'fetching') {
      if (!navigator.canShare) window.open(href, '_blank');
      return;
    }
    a.dataset.dlState = 'fetching';
    _dlLabel(a, 'Getting it ready…');
    const name = a.getAttribute('download') || decodeURIComponent(href.split(/[?#]/)[0].split('/').pop() || 'file');
    fetch(href, { credentials: 'same-origin' }).then(r => {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.blob();
    }).then(b => {
      const f = new File([b], name, { type: b.type || 'application/octet-stream' });
      if (!navigator.canShare({ files: [f] })) { delete a.dataset.dlState; _dlLabel(a, 'Download'); window.open(href, '_blank'); return; }
      _dlReady.set(href, f);
      a.dataset.dlState = 'ready';
      _dlLabel(a, 'Tap again to save');
    }).catch(() => { delete a.dataset.dlState; _dlLabel(a, 'Download'); window.open(href, '_blank'); });
  }, true);

  // The same trap for any link to this app's own server (a picture, a scratch
  // page) in the home-screen app: iOS keeps a same-site "new tab" inside the
  // app, so the picture replaces DevelopNode with no Back or Close.  Open it
  // in the in-app viewer instead, which has a Close button.
  const _OWN_PIC = /^\/api\/(?:preview\/(?:asset|thumb)|card-picture)\b|\.(?:png|jpe?g|gif|webp|svg|bmp|heic)$/i;
  document.addEventListener('click', e => {
    if (window.VNLastCard !== _api || !_iosHomeScreen() || e.defaultPrevented) return;
    const a = e.target && e.target.closest && e.target.closest('a[href]');
    if (!a || a.hasAttribute('download') || a.closest('.lm-ov')) return;
    let u;
    try { u = new URL(a.href, location.href); } catch (_e) { return; }
    if (u.origin !== location.origin || u.pathname === '/' || /^#/.test(a.getAttribute('href') || '')) return;
    if (a.target !== '_blank' && !_OWN_PIC.test(u.pathname)) return;   // in-app routes keep working
    e.preventDefault();
    e.stopPropagation();
    const title = (a.getAttribute('title') || a.textContent || '').trim().slice(0, 80) || (_OWN_PIC.test(u.pathname) ? 'Picture' : 'Page');
    _openViewer(title, u.pathname + u.search + u.hash, _OWN_PIC.test(u.pathname), u.href);
  }, true);

  document.addEventListener('click', async e => {
    if (window.VNLastCard !== _api) return;   // a newer copy of this file took over (live-assets.js)
    const fsb = e.target.closest && e.target.closest('.lm-fs-ride .lm-fs');
    if (fsb) { _openFull(fsb.parentElement.nextElementSibling); return; }
    const root = e.target.closest && e.target.closest('.lm');
    if (!root) return;
    if (e.target.closest('.lm-full-x')) { _closeReview(); return; }
    const sk = e.target.closest('.lm-stick .in');
    if (sk) { _stickJump(root, !!e.target.closest('.jump')); return; }
    const flb = e.target.closest('.lm-flag');
    if (flb) { if (!flb.disabled) _openFlag(root, flb); return; }
    const yab = e.target.closest('.lm-ya');
    if (yab) { _toggleAsked(yab); return; }
    const em = e.target.closest('.lm-emore');
    if (em) {
      const w = em.closest('.lm-earlier'), open = !w.classList.contains('open');
      w.classList.toggle('open', open);
      em.setAttribute('aria-expanded', String(open));
      return;
    }
    const ej = e.target.closest('[data-ejump]');
    if (ej) {
      const w = ej.closest('.lm-earlier'), t = w && w._tasks && w._tasks[Number(ej.dataset.ejump)];
      if (t && t.el && t.el.isConnected) {
        t.el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        t.el.classList.add('lm-eflash');
        setTimeout(() => t.el.classList.remove('lm-eflash'), 1600);
      }
      return;
    }
    const ql = e.target.closest('.lm-qline');
    if (ql) {
      const w = ql.closest('.lm-qwrap'), open = !w.classList.contains('open');
      w.classList.toggle('open', open);
      ql.setAttribute('aria-expanded', String(open));
      return;
    }
    const qj = e.target.closest('[data-qjump]');
    if (qj) {
      const w = qj.closest('.lm-qwrap'), it = w && w._items && w._items[Number(qj.dataset.qjump)];
      const bub = it && _queueBubble(it.text);
      if (bub) {
        bub.scrollIntoView({ behavior: 'smooth', block: 'center' });
        bub.classList.add('lm-qflash');
        setTimeout(() => bub.classList.remove('lm-qflash'), 1600);
      } else if (typeof showToast === 'function') showToast('That message is further up than this chat has loaded.');
      return;
    }
    const dc = e.target.closest('.lm-decide');
    if (dc) { if (!dc.dataset.sent) _openDecide(root, dc); return; }
    const vd = e.target.closest('[data-verdict]');
    if (vd) {
      const sid = _targetSession(vd);
      const act = vd.dataset.verdict;
      if (!sid) return;
      // Done, Standby, Undo… mark the session that wrote this summary, never
      // another one the tab has open now.
      if (!_sameSession(_cardSession(vd), sid)) {
        if (typeof showToast === 'function') showToast('That summary is from another session. Open that session to answer it.', true);
        return;
      }
      if ((act === 'done' || act === 'gotit' || act === 'sent') && window.SessionVerdict) window.SessionVerdict.accept(sid);
      // Do what it suggested: says yes to the card's offer.
      else if (act === 'offer') {
        if (!vd.disabled && _send('Yes, do that: ' + (vd.dataset.offer || ''), vd)) {
          vd.disabled = true; const tt = vd.querySelector('.tt'); if (tt) tt.textContent = 'Sent: do what it suggested';
        }
        return;
      }
      // Second opinion: starts the second-opinion playbook with its own
      // starting words, sent as fixed words (not reply words the session wrote).
      else if (act === 'second') {
        const fin = vd.closest('.lm-finish');
        if (!vd.disabled && !(fin && fin.dataset.asked) && _send(SECOND_OPINION_NOTE + '\n\n' + SECOND_OPINION_ASK, vd, true)) {
          vd.disabled = true;
          if (fin) fin.dataset.asked = '1';
          const tt = vd.querySelector('.tt'), ic = vd.querySelector('.ic');
          if (tt) tt.textContent = 'Second opinion asked';
          if (ic) ic.innerHTML = I.dots;
        } else if (!vd.disabled) _sendFail('Couldn’t send that. Type “second opinion” in the box below.');
        _syncDone();
        return;
      }
      else if (act === 'standby' && window.SessionVerdict && window.SessionVerdict.standby) window.SessionVerdict.standby(sid);
      else if (act === 'unpark' && window.SessionVerdict && window.SessionVerdict.unpark) window.SessionVerdict.unpark(sid);
      // Undo wakes it again: the sidebar's own double-tap wakes a sleeping session.
      else if (act === 'undo') {
        // Undo a Done: clear the mark and wake it (a double-click on Done now
        // means Standby, so the card calls the plain wake).
        if (window.SessionVerb && window.SessionVerb.holdOf && window.SessionVerb.holdOf(sid) === 'done') window.SessionVerb.setHold(sid, null);
        if (typeof window._sleepOrWake === 'function') window._sleepOrWake(sid, null);
        else if (typeof window._dblclickSleepIfIdle === 'function') window._dblclickSleepIfIdle(sid, null);
      }
      else if (Object.prototype.hasOwnProperty.call(_VERDICT_PREFIX, act)) _verdictPrefix(act);
      _syncDone(); requestAnimationFrame(_syncDone);
      return;
    }
    const ckf = e.target.closest('.lm-ckfold');
    if (ckf) {
      const list = ckf.nextElementSibling;
      if (list) { list.hidden = !list.hidden; ckf.setAttribute('aria-expanded', String(!list.hidden)); ckf.classList.toggle('open', !list.hidden); }
      return;
    }
    const rv = e.target.closest('.lm-review');
    if (rv) { _openReview(root, rv); return; }
    const reply = e.target.closest('.lm-row.reply');
    if (reply) { _choose(root, reply); return; }
    // Left waiting → Details opens the fold.
    const sd = e.target.closest('.lm-strip-det');
    if (sd) {
      const body = sd.closest('.lm-backto') && sd.closest('.lm-backto').querySelector('.lm-strip-body');
      if (body) { body.hidden = !body.hidden; sd.setAttribute('aria-expanded', String(!body.hidden)); }
      return;
    }
    // Left waiting / Also found → the cross hides it for this session, with Undo.
    const sx = e.target.closest('.lm-strip-x');
    if (sx) {
      const strip = sx.closest('[data-strip]'), sid = _stripSid(sx);
      if (!strip || !sid) return;
      _setStripHidden(sid, strip.dataset.strip, true);
      strip.hidden = true;
      const note = document.createElement('div');
      note.className = 'lm-strip-hid';
      note.innerHTML = (strip.classList.contains('lm-findband') ? 'Also found' : 'Left waiting') +
        ' hidden. <button type="button" class="u">Undo</button>';
      note.querySelector('.u').addEventListener('click', ev => {
        ev.stopPropagation();
        _setStripHidden(sid, strip.dataset.strip, false);
        note.remove(); strip.hidden = false; _syncDone();
      });
      strip.after(note);
      return;
    }
    const bk = e.target.closest('.lm-backto .go');
    if (bk) {
      if (bk.disabled) return;
      if (_send(bk.dataset.back, bk)) { bk.disabled = true; bk.textContent = 'Sent'; bk.closest('.lm-backto').classList.add('sent'); }
      else _sendFail('Couldn’t send that. Type it in the box below.');
      return;
    }
    // Also found → the info button opens and closes the finding's explanation.
    // Do what it suggested → its info button opens the suggestion's panel.
    const oi = e.target.closest('.v-offer-info');
    if (oi) {
      const xp = oi.parentElement && oi.parentElement.nextElementSibling;
      if (xp && xp.classList.contains('v-offer-xp')) { xp.hidden = !xp.hidden; oi.setAttribute('aria-expanded', String(!xp.hidden)); _depthRememberOpen(xp); }
      return;
    }
    const fi = e.target.closest('.lm-find-info');
    if (fi) {
      const xp = fi.closest('.dd') && fi.closest('.dd').querySelector('.lm-find-xp');
      if (xp) { xp.hidden = !xp.hidden; fi.setAttribute('aria-expanded', String(!xp.hidden)); _depthRememberOpen(xp); }
      return;
    }
    // Also found → Deal with it: sends the finding's reply as the user's message.
    const fd = e.target.closest('.lm-find .go');
    if (fd) {
      if (fd.disabled) return;
      if (_send(fd.dataset.find, fd, !!fd.closest('.lm-approveband'))) { fd.disabled = true; fd.textContent = 'Sent'; fd.closest('.lm-find').classList.add('sent'); }
      else _sendFail('Couldn’t send that. Type it in the box below.');
      return;
    }
    const dvo =e.target.closest('.lm-dvopen');
    if (dvo) { _openDeliverable(dvo); return; }
    const vw = e.target.closest('.lm-row[data-view]');
    if (vw) { e.preventDefault(); _openViewer(vw.dataset.title || '', vw.dataset.view, vw.dataset.img === '1', vw.dataset.href || vw.dataset.view); return; }
    const link = e.target.closest('.lm-row[data-href]');
    if (link) {
      e.preventDefault();
      const u = link.dataset.href || '';
      if (/^(https?:|\/)/.test(u)) window.open(u, '_blank', 'noopener');
      else if (u && await _copy(u) && typeof showToast === 'function') showToast('Path copied: ' + u);
      return;
    }
    const cf = e.target.closest('.lm-row[data-copy-src]');
    if (cf) { _copyAsFile(cf); return; }
    // The deliverable box's actions (Copy, Draft in Gmail, More).
    const mb = e.target.closest('.lm-dvmore-b');
    if (mb) {
      const menu = mb.nextElementSibling, open = menu.hidden;
      _closeDvMenus(menu);
      menu.hidden = !open; mb.setAttribute('aria-expanded', String(open));
      // Fixed, so the card's clipped edge never cuts the menu off.
      if (open) { const r = mb.getBoundingClientRect(); menu.style.left = Math.max(8, Math.min(r.left, innerWidth - 240)) + 'px'; menu.style.top = (r.bottom + 6) + 'px'; }
      return;
    }
    const dva = e.target.closest('.lm-dvact[data-dvact]');
    if (dva) {
      const k = dva.dataset.dvact, box = dva.closest('.lm-dvbox');
      _closeDvMenus();
      if (k === 'copy') {
        e.preventDefault();
        const dvo = box && box.querySelector('.lm-dvopen');
        if (!(await _copyRich((dvo && dvo.dataset.dv) || 'markdown', dva.dataset.copy || ''))) return;
        const sp = dva.querySelector('span'), old = sp.textContent;
        dva.classList.add('copied'); sp.textContent = 'Copied';
        setTimeout(() => { dva.classList.remove('copied'); sp.textContent = old; }, 1400);
      } else if (k === 'word' && box) { e.preventDefault(); _wordDownload(box); }
      else if (k === 'gmail' && box && !/[?&]body=/.test(dva.getAttribute('href') || '')) {
        // Too long for Gmail's address: the letter goes on the clipboard and
        // the draft opens with To, Cc and Subject filled in.
        const gvo = box.querySelector('.lm-dvopen');
        if (await _copyRich((gvo && gvo.dataset.dv) || 'markdown', box.dataset.dvbody || '') && typeof showToast === 'function') showToast('Letter copied: paste it into the Gmail draft');
      }
      return;
    }
    if (!e.target.closest('.lm-dvmenu')) _closeDvMenus();
    const cp = e.target.closest('.lm-row[data-copy]');
    if (cp) {
      if (!(await _copy(cp.dataset.copy))) return;
      const vb = cp.querySelector('.vb'), old = vb.innerHTML;
      cp.classList.add('copied'); vb.innerHTML = I.check + ' Copied';
      setTimeout(() => { cp.classList.remove('copied'); vb.innerHTML = old; }, 1400);
      return;
    }
    const exp = e.target.closest('.dv-expand');
    if (exp) {
      const dv = exp.closest('.dv'); dv.classList.toggle('open'); exp.classList.toggle('open');
      exp.querySelector('span').textContent = dv.classList.contains('open') ? 'Show less' : 'Show all';
      return;
    }
    const more = e.target.closest('.lm-more');
    if (more && more.nextElementSibling) { more.classList.toggle('open'); more.nextElementSibling.classList.toggle('open'); }
  });

  // ── One promise, one countdown ──
  // A Working session is woken by each event from its background job and
  // writes the card again with the same estimate.  If each copy started its
  // own clock at 0:00, the countdown would never run out or show "overdue".
  // A Working card that repeats the card right before it (same task, same
  // estimate, nothing from the user in between) keeps that card's
  // start; a card that a later card replaced stops its clock there.
  function _cardOf(el) { try { return JSON.parse(el.getAttribute('data-card') || ''); } catch (_e) { return null; } }
  function _syncTiming() {
    const cards = [...document.querySelectorAll('.lm[data-card]')];
    const said = [...document.querySelectorAll('.msg.user:not(.vn-event-msg)')];
    let prev = null, prevCard = null;
    cards.forEach(el => {
      const c = _cardOf(el), tm = el.querySelector('.tm[data-clock]');
      if (prev && prevCard) {
        const ptm = prev.querySelector('.tm[data-clock]');
        const between = said.some(u => (prev.compareDocumentPosition(u) & 4) && (u.compareDocumentPosition(el) & 4));
        const msg = el.closest('.msg'), at = msg && msg.dataset.ts ? String(Number(msg.dataset.ts) * 1000) : '';
        if (ptm && !ptm.dataset.stop) ptm.dataset.stop = (tm && tm.dataset.own) || at || (tm && tm.dataset.clock) || String(Date.now());
        const same = c && c.type === 'working' && prevCard.type === 'working' && !between &&
          ((c.zoom || {}).task || '') === ((prevCard.zoom || {}).task || '') &&
          String((c.needs || {}).eta_minutes || (c.needs || {}).eta || '') === String((prevCard.needs || {}).eta_minutes || (prevCard.needs || {}).eta || '');
        el._chainStart = el;
        if (tm && ptm && same) {
          el._chainStart = prev._chainStart || prev;
          if (!tm.dataset.own) tm.dataset.own = tm.dataset.clock;
          tm.dataset.clock = ptm.dataset.clock;
          tm.dataset.eta = ptm.dataset.eta;
        }
      }
      prev = el; prevCard = c || {};
    });
  }

  // ── The live feed: the job's events since this promise began ──
  // Only the newest summary on the page is live; an older one hides its feed.
  const _DONE_WORD = /\b(pass(ed|es)?|ok|clean|done|finished|complete(d)?|succeeded|green|live)\b/i;
  function _eventText(a) {
    const raw = (a.dataset.event || (a.querySelector('.vn-auto-body, .msg-body') || {}).textContent || '').trim();
    const m = raw.match(/^=*\s*(\d{1,2}:\d{2}(?::\d{2})?)?\s*(\[[^\]]*\])?\s*([\s\S]*)$/);
    const ts = Number(a.dataset.ts) || 0;
    return { text: (m ? m[3] : raw).replace(/\s+/g, ' ').trim() || raw, at: ts ? (ts < 1e12 ? ts * 1000 : ts) : 0,
      clock: (a.querySelector('.vn-auto-time, .msg-time') || {}).textContent || (m && m[1]) || '' };
  }
  // ── One live Working summary at the bottom of the thread ──
  // Each job notice wakes the session: it runs a few steps, writes a line or
  // two, then a fresh Working summary.  Drawn as they come, the steps landed
  // UNDER the summary and every wake added another copy of it.  While the
  // newest summary is a Working one, everything automatic after it (steps,
  // job notices, the session's short notes, send-back lines) and the earlier
  // Working summaries of the same task with their in-between work are folded
  // away; the summary's Live part says what the session is doing now and the
  // feed lists the job's events.  Nothing is moved, only hidden, and a
  // message from the user ends the fold.
  const _FOLDABLE = '.vn-trail, .live-entry, .vn-auto-msg, .msg.user.vn-event-msg, .vn-sent-back, .vn-sb-group';
  function _foldable(el) {
    return el.matches(_FOLDABLE) || (el.matches('.msg.assistant') && !el.querySelector('.lm, .vn-card-ph'));
  }
  function _foldUnderWorking(newest) {
    const log = newest && newest.closest('#live-log');
    const folded = new Set();
    let now = '';
    const card = newest ? (_cardOf(newest) || {}) : {};
    const msg = newest && newest.closest('.msg');
    if (log && msg && msg.parentElement === log && card.type === 'working') {
      const task = (card.zoom || {}).task || '';
      for (let el = msg.nextElementSibling; el; el = el.nextElementSibling) {
        if (el.matches('.vn-jump-wrap, .vn-thread-sentinel, .vn-verdict-strip')) continue;
        if (!_foldable(el)) break;
        folded.add(el);
        if (el.matches('.vn-trail')) {
          const t = (el.querySelector('.vt-lab') || {}).textContent || '';
          if (t.trim()) now = t.trim();
        } else if (el.matches('.msg.assistant')) {
          const t = ((el.querySelector('.msg-body') || {}).textContent || '').replace(/\s+/g, ' ').trim();
          if (t) now = t;
        }
      }
      let pending = [];
      for (let el = msg.previousElementSibling; el; el = el.previousElementSibling) {
        if (_foldable(el)) { pending.push(el); continue; }
        const lm = el.matches('.msg.assistant') ? el.querySelector('.lm[data-card]') : null;
        const c = lm ? _cardOf(lm) : null;
        if (c && c.type === 'working' && ((c.zoom || {}).task || '') === task) {
          folded.add(el); pending.forEach(x => folded.add(x)); pending = [];
          continue;
        }
        break;
      }
    }
    document.querySelectorAll('.lm-folded').forEach(x => { if (!folded.has(x)) x.classList.remove('lm-folded'); });
    folded.forEach(x => { if (!x.classList.contains('lm-folded')) x.classList.add('lm-folded'); });
    return now;
  }
  function _paintNow(lv, text) {
    const sid = typeof liveSessionId !== 'undefined' ? liveSessionId : '';
    const kinds = typeof sessionKinds !== 'undefined' ? sessionKinds : {};
    const working = !!(sid && kinds && kinds[sid] === 'working');
    let el = lv.querySelector('.lm-now');
    const want = working ? (text || 'Checking on the job') : '';
    if (!want) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement('div'); el.className = 'lm-now'; el.innerHTML = '<b>Now</b><span></span>';
      const after = lv.querySelector('.st-track') || lv.querySelector('.lm-live-h'); after.after(el); }
    const sp = el.querySelector('span');
    if (sp.textContent !== want) sp.textContent = want;
  }

  let _liveSig = '';
  function _syncLive() {
    const cards = [...document.querySelectorAll('.lm[data-card]')];
    const newest = cards[cards.length - 1];
    const nowText = _foldUnderWorking(newest);
    const lives = [...document.querySelectorAll('.lm .lm-live')];
    if (!lives.length) { _liveSig = ''; return; }
    // A job's updates: background-job notices AND the lines a local script
    // posts through the message hook (a release page's events).
    const autos = [...document.querySelectorAll('.vn-auto-msg, .msg.user.vn-event-msg')];
    const now = Date.now();
    lives.forEach(lv => { if ((!newest || !newest.contains(lv)) && !lv.hidden) lv.hidden = true; });
    const lv = newest && newest.querySelector('.lm-live');
    if (!lv) return;
    if (lv.hidden) lv.hidden = false;
    _paintNow(lv, nowText);
    const sig = cards.length + ':' + autos.length + ':1:' + (lv._running ? lv._running.at : 0);
    if (sig !== _liveSig || !lv.dataset.filled) {
      _liveSig = sig; lv.dataset.filled = '1';
      // The feed starts at the user's last message, not at this summary: each
      // event wakes the session, which writes a new Working summary right after
      // it, so counting only what came after the summary (or after a chain of
      // identical ones, broken whenever the estimate was revised) would leave
      // the feed on "Waiting for the first update".
      const said = [...document.querySelectorAll('.msg.user:not(.vn-event-msg)')]
        .filter(u => u.compareDocumentPosition(newest) & 4);
      const from = said.length ? said[said.length - 1] : null;
      const evs = autos.filter(a => !from || (from.compareDocumentPosition(a) & 4)).map(_eventText).filter(e => e.text)
        .filter(e => !/^\[?monitor expired/i.test(e.text));
      const card = _cardOf(newest) || {}, st = liveStages(card.needs || {});
      let at = Number(lv.dataset.at), done = at;
      // What the running job prints moves the stages too: a job that logs
      // "== build" is at Build long before its notice arrives.
      const printed = ((lv._running && lv._running.items) || []).reduce((a, it) => a.concat((it.lines || []).map(t => ({ text: String(t) }))), []);
      evs.concat(printed).forEach(e => {
        const low = e.text.toLowerCase();
        for (let i = st.length - 1; i >= 0; i--) {
          if (low.indexOf(st[i].toLowerCase()) < 0) continue;
          if (i >= at) at = i;
          if (_DONE_WORD.test(e.text) && i >= done) done = i + 1;
          break;
        }
      });
      if (done > at) at = Math.min(done, st.length - 1);
      lv.querySelectorAll('.st-track .s').forEach(s => { const i = Number(s.dataset.i);
        s.className = 's' + (i < done ? ' done' : i === at ? ' now' : ''); });
      const feed = lv.querySelector('.feed');
      const fh = evs.slice(-3).reverse().map(e =>
        '<li data-at="' + e.at + '"><time>' + esc(e.clock) + '</time><span>' + esc(e.text) + '</span><em class="ago"></em></li>').join('');
      // Redraw only when the events changed: a redraw every 5 s made the summary flicker.
      if (evs.length && feed.dataset.html !== fh) { feed.dataset.html = fh; feed.innerHTML = fh; }
    }
    _pollRunning(newest, lv, now);
    const first = lv.querySelector('.feed li[data-at]');
    if (first) { const a = Number(first.dataset.at), g = first.querySelector('.ago');
      if (a && g) { const s = Math.max(0, Math.round((now - a) / 1000)); g.textContent = s < 60 ? s + 's ago' : Math.floor(s / 60) + ' min ago'; } }
  }

  // What the background work is printing right now.  A background command
  // reports to the session only when it ends, so the feed above would sit on
  // "Waiting for the first update" for the whole run.  Every 5 s, while the
  // open session's newest summary is a live Working one, ask the server for
  // the last lines of each running job (GET /api/session-live/<sid>).
  let _runAt = 0, _runBusy = false, _runSid = '';
  function _pollRunning(card, lv, now) {
    const sid = typeof liveSessionId !== 'undefined' ? liveSessionId : '';
    if (!sid || typeof fetch !== 'function') return;
    if (sid !== _runSid) { _runSid = sid; _runAt = 0; }
    if (_runBusy || now - _runAt < 5000) { _paintRunAgo(lv, now); return; }
    _runBusy = true; _runAt = now;
    fetch('/api/session-live/' + encodeURIComponent(sid)).then(r => r.ok ? r.json() : null).catch(() => null).then(d => {
      _runBusy = false;
      if (!d || !Array.isArray(d.running) || !lv.isConnected) return;
      lv._running = { at: Date.now(), items: d.running };
      _paintRunning(lv);
      try { _syncLive(); } catch (_e) { /* the stages catch up on the next tick */ }
    });
  }
  function _paintRunning(lv) {
    const st = lv._running; if (!st) return;
    let box = lv.querySelector('.lm-run');
    if (!box) { box = document.createElement('div'); box.className = 'lm-run'; lv.insertBefore(box, lv.querySelector('.feed')); }
    const html = st.items.length ? st.items.map(it => '<div class="r" data-quiet="' + Number(it.quiet_s || 0) + '"' + (it.no_log || (it.foreground && !(it.lines || []).length) ? ' data-nolog="1"' : '') + '><div class="h"><i class="pulse"></i><b>' +
        esc(it.what || 'Background job') + '</b><em class="ago"></em></div>' +
        // Always three line slots, so the box never changes height.
        (it.lines || []).slice(-3).concat(['', '', '']).slice(0, 3).map(l => '<code>' + esc(l) + '</code>').join('') + '</div>').join('')
      : '<div class="r none"><div class="h"><b>Nothing running in the background right now</b></div></div>';
    // Same text, same box: rebuilding it every poll restarted the pulse and shook the layout.
    const same = html.replace(/ data-quiet="\d+"/g, '');
    if (box.dataset.html !== same) { box.dataset.html = same; box.innerHTML = html; }
    else box.querySelectorAll('.r[data-quiet]').forEach((r, i) => { const q = String(Number((st.items[i] || {}).quiet_s || 0)); if (r.dataset.quiet !== q) r.dataset.quiet = q; });
    const empty = lv.querySelector('.feed li.empty');
    if (empty) empty.hidden = st.items.length > 0 || lv.querySelectorAll('.feed li[data-at]').length > 0;
    _paintRunAgo(lv, Date.now());
  }
  function _paintRunAgo(lv, now) {
    const st = lv._running; if (!st) return;
    lv.querySelectorAll('.lm-run .r[data-quiet]').forEach(r => {
      const s = Number(r.dataset.quiet) + Math.max(0, Math.round((now - st.at) / 1000));
      const g = r.querySelector('.ago');
      // A foreground command with no log of its own prints nothing anyone can
      // read until it ends: say how long it has run, never a made-up "last output".
      if (r.dataset.nolog) { if (g) g.textContent = 'running ' + (s < 60 ? s + 's' : Math.floor(s / 60) + ' min') + ', output when it ends'; return; }
      if (g) g.textContent = s < 5 ? 'printing now' : s < 60 ? 'last output ' + s + 's ago' : 'quiet ' + Math.floor(s / 60) + ' min';
      r.classList.toggle('quiet', s >= 120);
    });
  }

  // When the open session stopped running, or 0 while it runs.  A Working
  // summary's clock counts only while its session can do the work: after a
  // shutdown or crash it kept counting, "21 hours overdue" for a session that
  // had done nothing since the computer went off.  The stop is the newest
  // timestamp in the thread, the last thing the session wrote.
  function _haltedAt() {
    const sid = typeof liveSessionId !== 'undefined' ? liveSessionId : '';
    if (!sid || typeof getSessionStatus !== 'function') return 0;
    try { if (getSessionStatus(sid) !== 'sleeping') return 0; } catch (_e) { return 0; }
    let m = 0;
    document.querySelectorAll('#live-log [data-ts]').forEach(e => { const v = Number(e.dataset.ts) || 0; if (v > m) m = v; });
    return m ? (m < 1e12 ? m * 1000 : m) : 0;
  }

  // ── Live timing: one shared ticker, only while a timing card is on the page ──
  let _timer = null;
  function _tick() {
    const els = document.querySelectorAll('.lm .tm[data-clock]');
    if (!els.length) { if (_timer) { clearInterval(_timer); _timer = null; } return; }
    if (!_timer) _timer = setInterval(_tick, 1000);
    try { _syncLive(); } catch (_e) { /* the clock keeps going */ }
    const now = Date.now(), halted = _haltedAt();
    els.forEach(el => {
      const start = Number(el.dataset.clock), eta = Number(el.dataset.eta);
      if (!start || !eta) return;
      const own = Number(el.dataset.stop), end = own || (halted > start ? halted : 0) || now;
      const t = Math.max(0, Math.min(now, end) - start), over = t > eta;
      el.querySelector('[data-f="since"]').textContent = fmtDur(t);
      el.querySelector('[data-f="delta"]').textContent = (over ? '+' : '') + fmtDur(Math.abs(eta - t));
      el.querySelector('[data-f="dlabel"]').textContent = (over ? 'overdue' : 'left') + (!own && end !== now ? ', then it stopped' : '');
      el.classList.toggle('is-over', over);
      const scale = Math.max(eta * 1.25, t * 1.06);
      el.querySelector('.fill').style.width = (Math.min(t, eta) / scale * 100) + '%';
      el.querySelector('.over').style.left = (eta / scale * 100) + '%';
      el.querySelector('.over').style.width = (over ? (t - eta) / scale * 100 : 0) + '%';
      el.querySelector('.mark').style.left = (eta / scale * 100) + '%';
    });
  }

  // ── Which Summary tab is used (src/web/summary_tab_use.py) ──────────────
  // Three kinds of event, only about the MAIN Summary switch: an impression (a
  // card with the switch on screen, at least half of it or half the window for
  // a second: the denominator), a tab the person switched to, and a Copy.  An
  // event holds an enum, a flag and short hashes, never any of the card's text.
  // Sent in small batches with a beacon: it never delays a draw or a click, and
  // any failure is swallowed.
  const _tabUse = (function () {
    const queue = [], seen = new Set();
    let timer = 0, io = null;
    function hash(str, n) {   // a short stable hash (not secret: it only tells cards apart)
      let h1 = 0xdeadbeef ^ 0, h2 = 0x41c6ce57 ^ 0;
      for (let i = 0; i < str.length; i++) {
        const c = str.charCodeAt(i);
        h1 = Math.imul(h1 ^ c, 2654435761); h2 = Math.imul(h2 ^ c, 1597334677);
      }
      h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
      h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
      return ((h2 >>> 0).toString(16).padStart(8, '0') + (h1 >>> 0).toString(16).padStart(8, '0')).slice(0, n);
    }
    function flush() {
      timer = 0;
      if (!queue.length) return;
      const events = queue.splice(0, 50);
      try {
        const body = JSON.stringify({ events });
        const url = '/api/summary-tab-use';
        if (navigator.sendBeacon && navigator.sendBeacon(url, new Blob([body], { type: 'application/json' }))) return;
        fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, keepalive: true }).catch(() => {});
      } catch (_e) { /* never in the way */ }
    }
    function push(ev) {
      try {
        queue.push(ev);
        if (queue.length >= 20) flush();
        else if (!timer) timer = setTimeout(flush, 2500);
      } catch (_e) { /* never in the way */ }
    }
    function ids(card) {
      const raw = card && card.getAttribute && card.getAttribute('data-card');
      if (!raw) return null;
      return { card: hash(raw, 12), sid: card.dataset.sid ? hash(card.dataset.sid, 8) : '', ff: !!card.querySelector('.lm-answer .lm-depth-b[data-depth="freeform"]') };
    }
    /** A tab switch or a Copy on the main Summary switch. */
    function note(kind, el, tabName) {
      try {
        if (!el.closest('.lm-answer')) return;   // the info popups are not the Summary
        const card = el.closest('.lm[data-card]'), id = ids(card);
        if (!id) return;
        const tab = tabName || el.dataset.depth || '';
        push({ k: kind, tab, ff: id.ff, card: id.card, sid: id.sid, ts: Date.now() });
      } catch (_e) { /* never in the way */ }
    }
    function visible(en) {
      const vh = (en.rootBounds && en.rootBounds.height) || window.innerHeight || 0;
      return en.isIntersecting && (en.intersectionRatio >= 0.5 || (vh && en.intersectionRect.height >= vh * 0.5));
    }
    /** Watch every card with a Summary switch under ``root`` for its impression. */
    function observe(root) {
      try {
        if (typeof IntersectionObserver !== 'function' || !root || !root.querySelectorAll) return;
        if (!io) {
          io = new IntersectionObserver(entries => entries.forEach(en => {
            const card = en.target;
            if (visible(en)) {
              if (card._vnImpT || card._vnImpDone) return;
              card._vnImpT = setTimeout(() => {
                card._vnImpT = 0;
                const id = ids(card);
                if (!id || seen.has(id.card)) { card._vnImpDone = true; return; }
                seen.add(id.card); card._vnImpDone = true;
                push({ k: 'impression', tab: '', ff: id.ff, card: id.card, sid: id.sid, ts: Date.now() });
              }, 1000);
            } else if (card._vnImpT) { clearTimeout(card._vnImpT); card._vnImpT = 0; }
          }), { threshold: [0, 0.25, 0.5, 0.75, 1] });
          document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });
          window.addEventListener('pagehide', flush);
        }
        root.querySelectorAll('.lm[data-card] .lm-answer').forEach(a => {
          const card = a.closest('.lm[data-card]');
          if (card && !card._vnImpWatched) { card._vnImpWatched = true; io.observe(card); }
        });
      } catch (_e) { /* never in the way */ }
    }
    return { note, observe, _flushForTest: flush };
  })();

  // "Explain more" opens and closes in place (its own listener, so it never
  // depends on the order of the card's other click handling).
  document.addEventListener('click', e => {
    if (window.VNLastCard !== _api) return;
    // The Answer band's Short / Full / Plain words switch: one version at a time.
    const db = e.target && e.target.closest && e.target.closest('.lm-depth-b');
    if (db) {
      // A tab the person switched to counts as a choice; the one the card opened on, never.
      if (db.getAttribute('aria-pressed') !== 'true') _tabUse.note('tab', db);
      _depthRemember(db);
      const dd = db.closest('.lm-depth-scope') || db.closest('.dd') || db.parentElement.parentElement;
      dd.querySelectorAll('.lm-depth-b').forEach(b => b.setAttribute('aria-pressed', String(b === db)));
      dd.querySelectorAll('.lm-depth-p').forEach(p => { p.hidden = p.dataset.depth !== db.dataset.depth; });
      return;
    }
    // Copy: the text of the tab that is open (Short, Plain words or Full).
    const dc = e.target && e.target.closest && e.target.closest('.lm-depth-copy');
    if (dc) {
      const dd = dc.closest('.lm-depth-scope') || dc.closest('.dd'), p = dd && [...dd.querySelectorAll('.lm-depth-p')].find(x => !x.hidden);
      if (!p) return;
      _tabUse.note('copy', dc, p.dataset.depth);
      _copy(p.dataset.raw || p.innerText || '').then(ok => {
        if (!ok) return;
        const lb = dc.querySelector('span'), old = lb.textContent;
        dc.classList.add('copied'); lb.textContent = 'Copied';
        setTimeout(() => { dc.classList.remove('copied'); lb.textContent = old; }, 1400);
      });
      return;
    }
    const xm = e.target && e.target.closest && e.target.closest('.lm-xpl-tg');
    if (!xm) return;
    const o = xm.parentElement.classList.toggle('open');
    xm.setAttribute('aria-expanded', String(o));
  });
  const _api = { tabUse: _tabUse, render, renderIn, recRow: _recRow, recKey: _recKey, syncRecords: _syncRecords, _answersForTest: _answers, shapeCard: _shapeCard, openReview: _openReview, closeReview: _closeReview, reviewSrc: _reviewSrc, openViewer: _openViewer,
    openDecide: _openDecide, closeDecide: _closeDecide, syncDone: _syncDone, syncAnswered: _syncAnswered, markAnswered: _markAnswered, themedSrc: _themedSrc, screenOption: _screenOption, explainHTML: _explainHTML, tplStage: _tplStage, switchInPlace: _switchInPlace, deliverableBody: dvBodyHtml,
    flagReasons: FLAG_REASONS, openFlag: _openFlag, closeFlag: _closeFlag, redoKinds: _redoKinds, redoMessage: (card, key, note) => _redoMessage(card || {}, _redoKinds().find(x => x.k === key), note || ''), redoWantedName: _redoWantedName, redoTag: _redoTag, flagRedoMessage: (card, reasons, note) => _flagRedoMessage(card || {}, reasons || [], note || '') };
  window.VNLastCard = _api;
})();

/* A tab opened before the DevelopNode rename notice (rebrand.js) existed
   picks up this file through live-assets.js; bring the notice along so that
   tab gets it too.  Does nothing on a page that already loads it. */
(function () {
  // On a page still being parsed, its own <script src="…rebrand.js"> may come
  // after this file: wait for the parse, or the notice is loaded twice.
  function bring() {
    try {
      // A tab that already has the notice asks again: a Not now may have been cleared since it looked.
      if (window.VNRebrand) { if (window.VNRebrand.check) window.VNRebrand.check(); return; }
      if (!document.head || document.querySelector('script[src*="js/rebrand.js"]')) return;
      const s = document.createElement('script');
      s.src = '/static/js/rebrand.js?v=' + Date.now();
      document.head.appendChild(s);
    } catch (e) { /* not a full page (tests): nothing to bring */ }
  }
  try {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bring, { once: true });
    else bring();
  } catch (e) { /* not a full page (tests) */ }
})();

/* A tab whose live-assets.js only reloads stale code while hidden never
   reloads if its window stays on screen all day.  Such a tab picks up this
   file through live-assets.js; bring the newer live-assets.js along, which
   also reloads a stale tab after a minute with no input and nothing to lose,
   and turns a project switch on a stale tab into a reload onto the new code.
   Does nothing on a page that already runs it. */
(function () {
  function bring() {
    try {
      if (!document.head || !window.VNLiveAssets || window.VNLiveAssets.switchReload) return;
      if (document.querySelector('script[data-vn-live-assets-upgrade]')) return;
      const s = document.createElement('script');
      s.src = '/static/js/live-assets.js?v=' + Date.now();
      s.setAttribute('data-vn-live-assets-upgrade', '');
      document.head.appendChild(s);
    } catch (e) { /* not a full page (tests): nothing to bring */ }
  }
  try {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bring, { once: true });
    else bring();
  } catch (e) { /* not a full page (tests) */ }
})();
