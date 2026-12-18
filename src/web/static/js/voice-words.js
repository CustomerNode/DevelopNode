/*
 * VNVoiceWords: dictation writes product and project names the way they are spelled.
 *
 * A speech recognizer hears a name made of joined words as its parts: a project
 * called "AlphaNode" comes out as "alpha node" or "alpha note". The server keeps
 * a word list (src/web/voice_words.py): names worked out from the project list
 * and a few public product names, plus the person's own entries. This file
 * applies that list to FINAL dictated text. voice.js calls fix() at the points
 * where a finished transcript goes into the box or is sent; live captions and
 * typed text are never touched.
 *
 *   VNVoiceWords.load()             fetch the list; resolves when it is in use (never rejects)
 *   VNVoiceWords.fix(text)          -> { text, fixes: [{ from, to, index }] }, synchronous;
 *                                      index is where `to` starts in the returned text
 *   VNVoiceWords.add(hear, write)   save an entry of the person's own -> { ok, error? }
 *   VNVoiceWords.remove(hear)       delete one -> { ok, removed, error? }
 *   VNVoiceWords.enabled()          the Preferences switch and this device's opt-out
 *   VNVoiceWords.entries()          the loaded list (a copy)
 *   VNVoiceWords.marks()            the fixed words underlined in the text box now:
 *                                      [{ from, to, start, end, mine }]
 *   VNVoiceWords.last               the last fix made: { before, after, fixes, at }, or null
 *
 * Every fix also fires 'vn:voice-fixed' on window with that same record as its
 * detail, so a later notice can show it and offer to undo it.
 *
 * What fix() does and does not do:
 *   - whole words only, any letter case, a hyphen or several spaces between the
 *     words of a heard phrase; the longest heard phrase wins;
 *   - punctuation around a phrase stays, and nothing else is recapitalised;
 *   - a word joined to others by "/", "\", "_" or "." (a link, a path, a file
 *     name, an identifier) is left alone;
 *   - an entry whose written form equals its heard form keeps the phrase as it
 *     was heard, and hides a shorter phrase inside it;
 *   - fixing fixed text changes nothing. A text whose result would be fixed
 *     again (one fix completing another heard phrase) is returned untouched.
 *
 * A server without the route (404) means the feature is absent: no entries, no
 * fixes, no error. Per-device opt-out: localStorage vnVoiceWords = 'off'.
 */
(function () {
  'use strict';
  if (window.VNVoiceWords) return;   // loaded twice: the first copy owns the listeners

  const URL = '/api/voice-words';
  const RELOAD_MS = 60000;           // a focus reloads the list at most this often
  const MAX_HOPS = 5;                // "a" writes "b", "b" writes "c": followed this far

  // Between the words of a heard phrase: spaces (never a line break), or one hyphen.
  const GAP = '[ \\t\\u00A0]';
  const SEP = '(?:' + GAP + '*[-\\u2010\\u2011]' + GAP + '*|' + GAP + '+)';
  const SEP_RE = new RegExp(SEP, 'g');
  // A letter, digit, combining mark or underscore next to a phrase means the
  // phrase is part of a longer word.
  const WORD_CHAR = '[\\p{L}\\p{N}\\p{M}_]';
  const ENDS_IN_WORD = new RegExp(WORD_CHAR + '$', 'u');
  const KEY_OK = /^[\p{L}\p{N}\p{M}' ]+$/u;
  // Sentence punctuation around a word is not part of it ("alpha node." ends a
  // sentence; "alpha.node" is a name with a dot in it).
  const LEAD = /^["'“‘(\[{<]+/;
  const TRAIL = /[.,;:!?…"'”’)\]}>]+$/;
  const JOINED = /[\/\\_.]/;

  let _entries = [];        // as the server sent them
  let _serverOn = true;     // the Preferences switch, as the server last reported it
  let _map = new Map();     // heard phrase (lower case, single spaces) -> written form
  let _mineKeys = new Set(); // heard phrases that come from the person's own entries
  let _re = null;           // every heard phrase, longest first; null when there are none
  let _loading = null;      // the load in flight
  let _lastTry = 0;
  let _warned = false;

  function _warnOnce(what, err) {
    if (_warned) return;
    _warned = true;
    try { console.warn('[voice-words] ' + what, err || ''); } catch (_) {}
  }

  // The form a heard phrase is stored and looked up in.
  function _key(s) {
    return String(s).toLowerCase().replace(SEP_RE, ' ').replace(/[’ʼ]/g, "'").trim();
  }

  function _wordPattern(word) {
    return word.replace(/[\\^$.*+?()[\]{}|\/]/g, (c) => '\\' + c).replace(/'/g, () => "['\\u2019]");
  }

  // One RegExp for the whole list, rebuilt on each load.
  function _use(list, on) {
    const entries = Array.isArray(list) ? list.filter((e) => e && typeof e.write === 'string' && e.write && Array.isArray(e.hear)) : [];
    const raw = new Map();
    const mineKeys = new Set();
    // The person's own entries first: one of theirs wins over a seed with the same heard form.
    for (const mine of [true, false]) {
      for (const e of entries) {
        if ((e.source === 'yours') !== mine) continue;
        for (const h of e.hear) {
          const k = _key(h);
          if (k && KEY_OK.test(k) && !raw.has(k)) {
            raw.set(k, e.write);
            if (mine) mineKeys.add(k);
          }
        }
      }
    }
    // "git hub" writes "github" and "github" writes "GitHub": write "GitHub" at once,
    // so one pass settles. Entries that write each other in a circle are dropped.
    const map = new Map();
    for (const [k, first] of raw) {
      let to = first;
      let hops = 0;
      for (; hops <= MAX_HOPS; hops++) {
        const next = raw.get(_key(to));
        if (next === undefined || next === to) break;
        to = next;
      }
      if (hops <= MAX_HOPS) map.set(k, to);
    }
    // Text that already reads as a written form of two or more words is kept
    // whole, so a fix is never fixed again from its middle: with "code" heard
    // as "Claude Code", the "Code" just written is not heard a second time.
    for (const to of new Set(map.values())) {
      const k = _key(to);
      if (k.indexOf(' ') > 0 && KEY_OK.test(k) && !map.has(k)) map.set(k, k);
    }
    const keys = Array.from(map.keys()).sort((a, b) => b.length - a.length || (a < b ? -1 : a > b ? 1 : 0));
    let re = null;
    if (keys.length) {
      const alt = keys.map((k) => k.split(' ').map(_wordPattern).join(SEP)).join('|');
      re = new RegExp('(?:' + alt + ')(?!' + WORD_CHAR + ')', 'giu');
    }
    _entries = entries;
    _serverOn = !!on;
    _map = map;
    _mineKeys = mineKeys;
    _re = re;
  }

  function _startsAWord(text, at) {
    return at === 0 || !ENDS_IN_WORD.test(text.slice(Math.max(0, at - 2), at));
  }

  // Whether any word the phrase touches is joined to others the way links,
  // paths, file names and identifiers are.
  function _inJoinedText(text, s, e) {
    let a = s;
    while (a > 0 && !/\s/.test(text[a - 1])) a--;
    let b = e;
    while (b < text.length && !/\s/.test(text[b])) b++;
    return text.slice(a, b).split(/\s+/).some((word) => JOINED.test(word.replace(LEAD, '').replace(TRAIL, '')));
  }

  // One pass over the text. No side effects.
  function _scan(text) {
    const fixes = [];
    let out = '';
    let done = 0;             // text before this is already in `out`
    let m;
    _re.lastIndex = 0;
    while ((m = _re.exec(text)) !== null) {
      const s = m.index;
      const e = s + m[0].length;
      const k = _key(m[0]);
      const to = (e > s && _startsAWord(text, s) && !_inJoinedText(text, s, e)) ? _map.get(k) : undefined;
      if (to === undefined) { _re.lastIndex = s + 1; continue; }   // not a phrase here: look again one character on
      if (to === k || to === m[0]) continue;                       // kept as heard, or already written right
      out += text.slice(done, s);
      fixes.push({ from: m[0], to: to, index: out.length });
      out += to;
      done = e;
    }
    return { text: out + text.slice(done), fixes: fixes };
  }

  function _optedOut() {
    try { return localStorage.getItem('vnVoiceWords') === 'off'; } catch (_) { return false; }
  }

  function enabled() { return _serverOn && !_optedOut(); }

  function fix(text) {
    const same = { text: text, fixes: [] };
    try {
      if (typeof text !== 'string' || !text || !enabled()) return same;
      // fix() is only called on final dictated words, so every call is also
      // what the text-box marks learn dictation from (_noteDictated).
      if (!_re) { _noteDictated(text, []); return same; }
      const fixed = _scan(text);
      if (!fixed.fixes.length) { _noteDictated(text, []); return same; }
      // Fixing must settle, or a text passed through twice would change twice.
      if (_scan(fixed.text).fixes.length) {
        _warnOnce('entries feed each other; this text was left as heard');
        _noteDictated(text, []);
        return same;
      }
      const record = { before: text, after: fixed.text, fixes: fixed.fixes.map((f) => ({ from: f.from, to: f.to, index: f.index })), at: Date.now() };
      api.last = record;
      try { window.dispatchEvent(new CustomEvent('vn:voice-fixed', { detail: record })); } catch (_) {}
      _noteDictated(fixed.text, record.fixes);
      return fixed;
    } catch (err) {
      // A fault here must never cost the person their dictation.
      _warnOnce('fix failed; text left as heard', err);
      return same;
    }
  }

  function load() {
    if (_loading) return _loading;
    _lastTry = Date.now();
    let request;
    try {
      request = fetch(URL, { headers: { Accept: 'application/json' } });
    } catch (err) {
      request = Promise.reject(err);
    }
    _loading = request.then((res) => {
      // No such route: an older server. The feature is absent, not broken.
      if (res.status === 404) { _use([], false); return null; }
      // Any other failure (a restart in progress, a dropped connection) keeps
      // the list already in use: nothing before the first good load.
      if (!res.ok) return null;
      return res.json().then((data) => {
        if (data && data.ok !== false && Array.isArray(data.entries)) _use(data.entries, data.enabled !== false);
      });
    }).catch(() => null).then(() => { _loading = null; return entries(); });
    return _loading;
  }

  function _send(method, body) {
    let request;
    try {
      request = fetch(URL, { method: method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    } catch (err) {
      request = Promise.reject(err);
    }
    return request.then((res) => res.json().catch(() => null).then((data) => {
      if (!res.ok || !data || data.ok === false) {
        return { ok: false, error: (data && typeof data.error === 'string' && data.error) || 'The word list could not be changed.' };
      }
      if (Array.isArray(data.entries)) _use(data.entries, data.enabled !== false);
      return data;
    })).catch(() => ({ ok: false, error: 'The word list could not be reached.' }));
  }

  function add(hear, write) { return _send('POST', { hear: hear, write: write }); }
  function remove(hear) { return _send('DELETE', { hear: hear }); }

  function entries() {
    return _entries.map((e) => ({ write: e.write, hear: e.hear.slice(), source: e.source }));
  }

  // ── Marks in the text box ──────────────────────────────────────────────
  // Each word dictation fixed gets a dotted underline in the text box; tapping
  // it offers Undo (and "Remove from my words" when the fix came from the
  // person's own list). A word the person retyped inside dictated text offers
  // "Remember this spelling" when they tap or select it.
  //
  // A textarea cannot style a range, so a mirror sits over it: a sibling with
  // the textarea's own font, padding, width and scroll, transparent text and
  // only the underlines visible. It has pointer-events: none, so typing,
  // selecting and every button under or near it work as if it were not there;
  // a tap is read from where the caret lands in the textarea itself.
  // Marks are found again by their exact written text, in order, on every
  // change: a mark whose word was edited or moved out of order is dropped.

  const MARK_POLL_MS = 300;      // while marks show: follow re-renders, the keyboard and layout
  const PENDING_MS = 2000;       // a final dictation must reach a box within this, or it is forgotten
  const WCH = new RegExp('^' + WORD_CHAR + '$', 'u');
  let _pending = null;           // { text, fixes, at }: final dictation not yet seen in a box
  let _box = null;               // the text box the marks belong to, see _boxFor
  let _pop = null;               // the open menu
  let _poll = null;
  let _ro = null;

  function _esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  }

  function _toast(msg) {
    try { if (typeof window.showToast === 'function') window.showToast(msg); } catch (_) {}
  }

  function _isWordChar(ch) { return !!ch && WCH.test(ch); }

  // `w` stands at `at` as a whole word.
  function _wordAt(v, at, w) {
    return at >= 0 && v.startsWith(w, at) && _startsAWord(v, at) && !_isWordChar(v.charAt(at + w.length));
  }

  function _findWord(v, w, from) {
    if (!w) return -1;
    for (let at = v.indexOf(w, from); at >= 0; at = v.indexOf(w, at + 1)) {
      if (_wordAt(v, at, w)) return at;
    }
    return -1;
  }

  function _noteDictated(text, fixes) {
    _pending = { text: text, fixes: fixes.map((f) => ({ from: f.from, to: f.to, index: f.index })), at: Date.now() };
    setTimeout(() => _adopt(null), 0);
  }

  function _composer() {
    const a = document.activeElement;
    return document.getElementById('live-input-ta') || document.getElementById('live-queue-ta')
      || (a && a.tagName === 'TEXTAREA' ? a : null);
  }

  // The final dictation just made shows up in a text box: give its fixes marks there.
  function _adopt(target) {
    const p = _pending;
    if (!p) return;
    if (Date.now() - p.at > PENDING_MS) { _pending = null; return; }
    const ta = (target && target.tagName === 'TEXTAREA') ? target : _composer();
    if (!ta || typeof ta.value !== 'string') return;
    const base = ta.value.lastIndexOf(p.text);
    if (base < 0) return;
    _pending = null;
    const box = _boxFor(ta, true);
    box.dictated.push(p.text);
    for (const f of p.fixes) {
      box.marks.push({ from: f.from, to: f.to, mine: _mineKeys.has(_key(f.from)), hint: base + f.index });
    }
    box.prev = ta.value;
    _paint();
  }

  // { ta, id, marks: [{ from, to, mine, hint }], retyped: [{ heard, written }], dictated: [text], prev, mirror }
  function _boxFor(ta, create) {
    if (_box && _box.ta === ta) return _box;
    // The bar re-rendered and put the same box back as a new element: keep the marks.
    if (_box && !_box.ta.isConnected && _box.id && ta.id === _box.id) { _rebind(ta); return _box; }
    if (!create) return null;
    _clear();
    _box = { ta: ta, id: ta.id || '', marks: [], retyped: [], dictated: [], prev: ta.value, mirror: null };
    _watchSize(ta);
    return _box;
  }

  function _rebind(ta) {
    if (_box.mirror) { _box.mirror.remove(); _box.mirror = null; }
    _box.ta = ta;
    _box.prev = ta.value;
    _watchSize(ta);
  }

  function _watchSize(ta) {
    try {
      if (_ro) _ro.disconnect();
      if (typeof ResizeObserver === 'function') { _ro = new ResizeObserver(() => _paint()); _ro.observe(ta); }
    } catch (_) {}
  }

  function _clear() {
    _closePop();
    if (_box && _box.mirror) _box.mirror.remove();
    _box = null;
    if (_poll) { clearInterval(_poll); _poll = null; }
    if (_ro) { try { _ro.disconnect(); } catch (_) {} _ro = null; }
  }

  // Where each mark's word is now, in order; marks that are gone are dropped.
  function _locate() {
    const v = _box.ta.value;
    const keep = [];
    const hits = [];
    let from = 0;
    for (const m of _box.marks) {
      const at = (m.hint >= from && _wordAt(v, m.hint, m.to)) ? m.hint : _findWord(v, m.to, from);
      if (at < 0) continue;
      m.hint = at;
      keep.push(m);
      hits.push({ mark: m, start: at, end: at + m.to.length });
      from = at + m.to.length;
    }
    _box.marks = keep;
    return hits;
  }

  const MIRRORED = ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'fontVariant', 'fontStretch', 'fontFeatureSettings',
    'lineHeight', 'letterSpacing', 'wordSpacing', 'textIndent', 'textTransform', 'tabSize', 'direction', 'textAlign',
    'whiteSpace', 'overflowWrap', 'wordBreak', 'paddingTop', 'paddingBottom', 'paddingLeft',
    'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth'];

  function _paint() {
    try {
      if (!_box) return;
      let ta = _box.ta;
      if (!ta.isConnected) {
        const n = _box.id ? document.getElementById(_box.id) : null;
        if (n && n.tagName === 'TEXTAREA') { _rebind(n); ta = n; } else { _clear(); return; }
      }
      if (!enabled() || !ta.value) { _clear(); return; }
      const hits = _locate();
      _box.retyped = _box.retyped.filter((r) => _findWord(ta.value, r.written, 0) >= 0);
      const tr = ta.getBoundingClientRect();
      if (!hits.length || !tr.width || !tr.height) {
        if (_box.mirror) { _box.mirror.remove(); _box.mirror = null; }
        if (_poll) { clearInterval(_poll); _poll = null; }
        if (!hits.length) _closeMarkPop();
        return;
      }
      let m = _box.mirror;
      if (!m || m.previousElementSibling !== ta) {
        if (m) m.remove();
        m = document.createElement('div');
        m.className = 'vn-vw-mirror';
        m.setAttribute('aria-hidden', 'true');
        ta.insertAdjacentElement('afterend', m);
        _box.mirror = m;
        m._key = '';
      }
      const cs = getComputedStyle(ta);
      for (const k of MIRRORED) m.style[k] = cs[k];
      // Wrap at the same width as the textarea's text: its scrollbar, if any, narrows it.
      const bl = parseFloat(cs.borderLeftWidth) || 0;
      const br = parseFloat(cs.borderRightWidth) || 0;
      const bar = Math.max(0, ta.offsetWidth - ta.clientWidth - bl - br);
      m.style.paddingRight = ((parseFloat(cs.paddingRight) || 0) + bar) + 'px';
      m.style.width = tr.width + 'px';
      m.style.height = tr.height + 'px';
      // Place it exactly on the textarea, whatever its containing block is.
      const mr = m.getBoundingClientRect();
      m.style.left = ((parseFloat(m.style.left) || 0) + tr.left - mr.left) + 'px';
      m.style.top = ((parseFloat(m.style.top) || 0) + tr.top - mr.top) + 'px';
      const v = ta.value;
      const key = v + '\u0000' + hits.map((h) => h.start).join(',');
      if (m._key !== key) {
        let html = '';
        let at = 0;
        hits.forEach((h, i) => {
          html += _esc(v.slice(at, h.start)) + '<mark data-i="' + i + '">' + _esc(v.slice(h.start, h.end)) + '</mark>';
          at = h.end;
        });
        m.innerHTML = html + _esc(v.slice(at)) + '​';
        m._key = key;
      }
      m.scrollTop = ta.scrollTop;
      m.scrollLeft = ta.scrollLeft;
      if (!_poll) _poll = setInterval(_paint, MARK_POLL_MS);
    } catch (err) {
      _warnOnce('text-box marks failed; marks hidden', err);
      try { _clear(); } catch (_) {}
    }
  }

  // A word the person retyped: the change between two versions of the box,
  // widened to whole words. Only real typing counts (an InputEvent with an
  // inputType); the app writing the box (dictation, a re-render) does not.
  function _noteEdit(ta, typed) {
    const a = _box.prev;
    const b = ta.value;
    _box.prev = b;
    if (!typed || a === b || _recording()) return;
    let p = 0;
    while (p < a.length && p < b.length && a[p] === b[p]) p++;
    let sa = a.length;
    let sb = b.length;
    while (sa > p && sb > p && a[sa - 1] === b[sb - 1]) { sa--; sb--; }
    while (p > 0 && _isWordChar(b[p - 1])) p--;
    while (sa < a.length && _isWordChar(a[sa])) sa++;
    sb = b.length - (a.length - sa);
    const heard = a.slice(p, sa).trim();
    const written = b.slice(p, sb).trim();
    if (!written || heard === written || /\s{2,}|\n/.test(written) || written.split(/\s+/).length > 3) return;
    // Typing a word letter by letter edits the previous step: keep what was there first.
    const prior = _box.retyped.find((r) => r.written === heard);
    if (prior) {
      if (_key(written) === _key(prior.heard)) _box.retyped.splice(_box.retyped.indexOf(prior), 1);
      else prior.written = written;
      return;
    }
    if (heard) _box.retyped.push({ heard: heard, written: written });
  }

  // Offered only for words that were dictated, really replaced (not just
  // extended or cut short), in a box where dictation is on.
  function _offerable(r) {
    const h = r.heard.toLowerCase();
    const w = r.written.toLowerCase();
    if (h.length < 2 || w.startsWith(h) || h.startsWith(w)) return false;
    return _box.dictated.some((d) => _findWord(d.toLowerCase(), h, 0) >= 0);
  }

  function _recording() {
    try {
      /* global _activeRecognition, _activeSpeechNode */
      return (typeof _activeRecognition !== 'undefined' && !!_activeRecognition)
        || (typeof _activeSpeechNode !== 'undefined' && !!_activeSpeechNode);
    } catch (_) { return false; }
  }

  function _closePop() {
    if (_pop) { _pop.remove(); _pop = null; }
  }

  function _closeMarkPop() {
    if (_pop && _pop._mark) _closePop();
  }

  // A small menu above the word, inside the window; it keeps the textarea's
  // focus (no tap on it blurs the box, so a phone keyboard stays up).
  function _popAt(where, html) {
    _closePop();
    const p = document.createElement('div');
    p.className = 'vn-vw-pop';
    p.setAttribute('role', 'dialog');
    p.innerHTML = html;
    document.body.appendChild(p);
    // Placed again whenever the box moves (the phone keyboard, a scroll, a resize).
    p._place = () => {
      const rect = where();
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - p.offsetWidth - 8));
      const top = Math.max(8, rect.top - 8 - p.offsetHeight);
      p.style.left = left + 'px';
      p.style.top = top + 'px';
    };
    p._place();
    p.addEventListener('mousedown', (e) => { if (!e.target.closest('input')) e.preventDefault(); });
    _pop = p;
    return p;
  }

  function _replacePop() {
    if (_pop && _pop._place) _pop._place();
  }

  function _markRect(i) {
    const el = _box.mirror && _box.mirror.querySelector('mark[data-i="' + i + '"]');
    const rs = el ? el.getClientRects() : [];
    return rs.length ? rs[0] : _box.ta.getBoundingClientRect();
  }

  // The textarea's own position of a span of text, measured in the mirror.
  function _spanRect(a, b) {
    const m = _box.mirror;
    if (!m) return _box.ta.getBoundingClientRect();
    const v = _box.ta.value;
    m.innerHTML = _esc(v.slice(0, a)) + '<span class="vn-vw-probe">' + _esc(v.slice(a, b)) + '</span>' + _esc(v.slice(b));
    m._key = '';
    const r = m.querySelector('.vn-vw-probe').getBoundingClientRect();
    _paint();
    return r;
  }

  // Replace a span the way typing would, so the app's own input handlers run.
  function _replace(start, end, text) {
    const ta = _box.ta;
    ta.setRangeText(text, start, end, 'end');
    _box.prev = ta.value;
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function _undo(hit) {
    const m = hit.mark;
    _box.marks = _box.marks.filter((x) => x !== m);
    _replace(hit.start, hit.end, m.from);
    _paint();
    _toast('Back to “' + m.from + '”');
  }

  function _tap() {
    if (!_box || !enabled()) return;
    _paint();                      // the mirror's marks match the text right now
    if (!_box) return;
    const ta = _box.ta;
    const s = ta.selectionStart;
    const e = ta.selectionEnd;
    const hits = _box.marks.length ? _locate() : [];
    for (let i = 0; i < hits.length; i++) {
      const h = hits[i];
      if (s < h.start || s > h.end) continue;
      const m = h.mark;
      const p = _popAt(() => (_box ? _markRect(i) : { left: 0, top: 0 }),
        '<div class="vn-vw-hd">Dictation heard “' + _esc(m.from) + '” and wrote <b>' + _esc(m.to) + '</b></div>' +
        '<div class="vn-vw-row"><button type="button" class="vn-vw-btn" data-a="undo">Undo</button>' +
        (m.mine ? '<button type="button" class="vn-vw-btn quiet" data-a="remove">Remove from my words</button>' : '') + '</div>');
      p._mark = true;
      p.querySelector('[data-a="undo"]').onclick = () => {
        _closePop();
        const now = _locate().find((x) => x.mark === m);
        if (now) _undo(now);
      };
      const rm = p.querySelector('[data-a="remove"]');
      if (rm) rm.onclick = () => {
        _closePop();
        remove(_key(m.from)).then((res) => {
          if (res && res.ok !== false) { m.mine = false; _toast('Removed “' + m.from + '” from your words'); }
          else _toast((res && res.error) || 'The word list could not be changed.');
        });
      };
      return;
    }
    // A word the person retyped: offer to remember its spelling.
    const v = ta.value;
    for (const r of _box.retyped) {
      const at = _findWord(v, r.written, 0);
      if (at < 0 || !_offerable(r)) continue;
      const end = at + r.written.length;
      if (!(s <= end && e >= at)) continue;
      const p = _popAt(() => (_box ? _spanRect(at, end) : { left: 0, top: 0 }),
        '<div class="vn-vw-hd">You changed “' + _esc(r.heard) + '” to <b>' + _esc(r.written) + '</b></div>' +
        '<label class="vn-vw-lbl">When I say</label><input class="vn-vw-in" value="' + _esc(r.heard.toLowerCase()) + '">' +
        '<div class="vn-vw-row"><button type="button" class="vn-vw-btn" data-a="save">Remember this spelling</button>' +
        '<button type="button" class="vn-vw-btn quiet" data-a="no">Not now</button></div>');
      p.querySelector('[data-a="save"]').onclick = () => {
        const hear = p.querySelector('input').value.trim().toLowerCase();
        if (!hear) return;
        _closePop();
        add(hear, r.written).then((res) => {
          if (res && res.ok !== false) {
            if (_box) _box.retyped = _box.retyped.filter((x) => x !== r);
            _toast('Saved: “' + hear + '” → ' + r.written);
          } else _toast((res && res.error) || 'The word list could not be changed.');
        });
      };
      p.querySelector('[data-a="no"]').onclick = () => {
        _closePop();
        if (_box) _box.retyped = _box.retyped.filter((x) => x !== r);
      };
      return;
    }
    _closePop();
  }

  // Every listener is on the document, so a box the bar re-renders is still covered.
  function _guard(fn) {
    return function (e) {
      try { fn(e); } catch (err) { _warnOnce('text-box marks failed', err); }
    };
  }
  document.addEventListener('input', _guard((e) => {
    const t = e.target;
    if (!t || t.tagName !== 'TEXTAREA') return;
    if (_pending) _adopt(t);
    const box = _box && _boxFor(t, false);
    if (!box) return;
    _closePop();
    _noteEdit(t, !!e.inputType);
    _paint();
  }), true);
  document.addEventListener('click', _guard((e) => {
    const t = e.target;
    if (_pop && _pop.contains(t)) return;
    if (_box && t === _box.ta) { _tap(); return; }
    _closePop();
  }), true);
  document.addEventListener('keyup', _guard((e) => {
    if (_box && e.target === _box.ta && (e.shiftKey || e.key === 'Shift')) _tap();
  }), true);
  document.addEventListener('select', _guard((e) => {
    if (_box && e.target === _box.ta && _box.ta.selectionEnd > _box.ta.selectionStart) _tap();
  }), true);
  document.addEventListener('keydown', _guard((e) => {
    if (_pop && e.key === 'Escape') _closePop();
  }), true);
  document.addEventListener('scroll', _guard((e) => {
    if (_box && e.target === _box.mirror) return;   // its own scroll, set by _paint
    if (_box && e.target === _box.ta) _paint();
    if (_pop && !_pop.contains(e.target)) _replacePop();
  }), true);
  window.addEventListener('resize', _guard(() => { _paint(); _replacePop(); }));
  try {
    if (window.visualViewport) window.visualViewport.addEventListener('resize', _guard(() => { _paint(); _replacePop(); }));
  } catch (_) {}

  // What the marks show now (for checks and a later notice): one entry per mark.
  function marks() {
    if (!_box) return [];
    return _locate().map((h) => ({ from: h.mark.from, to: h.mark.to, start: h.start, end: h.end, mine: h.mark.mine }));
  }

  const api = { load: load, fix: fix, add: add, remove: remove, enabled: enabled, entries: entries, marks: marks, last: null };
  window.VNVoiceWords = api;

  // Projects are added and renamed while the page is open: look again when the
  // person comes back to the window, at most once a minute.
  function _reloadIfStale() {
    try {
      if (document.visibilityState === 'hidden') return;
      if (Date.now() - _lastTry >= RELOAD_MS) load();
    } catch (_) {}
  }
  window.addEventListener('focus', _reloadIfStale);
  document.addEventListener('visibilitychange', _reloadIfStale);

  load();
})();
