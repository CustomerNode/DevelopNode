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
    // The person's own entries first: one of theirs wins over a seed with the same heard form.
    for (const mine of [true, false]) {
      for (const e of entries) {
        if ((e.source === 'yours') !== mine) continue;
        for (const h of e.hear) {
          const k = _key(h);
          if (k && KEY_OK.test(k) && !raw.has(k)) raw.set(k, e.write);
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
      if (typeof text !== 'string' || !text || !_re || !enabled()) return same;
      const fixed = _scan(text);
      if (!fixed.fixes.length) return same;
      // Fixing must settle, or a text passed through twice would change twice.
      if (_scan(fixed.text).fixes.length) {
        _warnOnce('entries feed each other; this text was left as heard');
        return same;
      }
      const record = { before: text, after: fixed.text, fixes: fixed.fixes.map((f) => ({ from: f.from, to: f.to, index: f.index })), at: Date.now() };
      api.last = record;
      try { window.dispatchEvent(new CustomEvent('vn:voice-fixed', { detail: record })); } catch (_) {}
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

  const api = { load: load, fix: fix, add: add, remove: remove, enabled: enabled, entries: entries, last: null };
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
