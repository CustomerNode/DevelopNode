/* smart-copy.js — auto-detect copyable content blocks and add copy buttons */

// SVG icons
const _COPY_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
const _CHECK_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><polyline points="20 6 9 17 4 12"/></svg>';

/**
 * Scan a DOM element for copyable content blocks and add copy buttons.
 * Call this after inserting rendered markdown into the page.
 * @param {HTMLElement} container - the .msg-body or .msg-content element
 * @param {string} rawText - the original markdown source (for extracting raw content)
 */
function addSmartCopyButtons(container, rawText) {
  if (!container) return;

  // 0. The session's last-message card (last-card.js) replaces its ```handoff
  // code block first, so no copy button is put on the raw JSON.
  if (window.VNLastCard) window.VNLastCard.renderIn(container);

  // 1. Code blocks
  _addCodeCopyButtons(container);

  // 2. Email blocks
  _addEmailCopyButton(container, rawText || '');

  // 3. Tables
  _addTableCopyButtons(container);

  // 4. Copy cards (```copyfile blocks)
  _hydrateCopyExports(container);
}

// -----------------------------------------------------------------------
// Copy cards: a long text the agent wrote to ~/.claude/copy-exports, shown as
// a name, a size and a Copy button, never as the text itself.
// -----------------------------------------------------------------------
const _FILE_ICON = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="14" y2="17"/></svg>';
const _copyExportCache = new Map();   // path -> {at, promise}; re-renders reuse one fetch
const _COPY_EXPORT_TTL_MS = 5000;

function _fetchCopyExport(path) {
  const hit = _copyExportCache.get(path);
  if (hit && Date.now() - hit.at < _COPY_EXPORT_TTL_MS) return hit.promise;
  const promise = fetch('/api/copy-export?path=' + encodeURIComponent(path))
    .then(r => r.json().catch(() => ({ ok: false, error: 'Could not read the file (' + r.status + ')' })))
    .catch(() => ({ ok: false, error: 'Could not reach DevelopNode' }));
  _copyExportCache.set(path, { at: Date.now(), promise });
  return promise;
}

function _fmtBytes(n) {
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  return (n / (1024 * 1024)).toFixed(1) + ' MB';
}

function _hydrateCopyExports(container) {
  container.querySelectorAll('.vn-copy-export').forEach(card => {
    if (card.dataset.hydrated) return;
    card.dataset.hydrated = '1';
    const path = card.dataset.path || '';
    const name = card.dataset.label || path.split(/[/\\]/).pop() || 'Export';
    card.title = path;
    card.innerHTML =
      '<span class="vn-copy-export-icon">' + _FILE_ICON + '</span>' +
      '<span class="vn-copy-export-text"><span class="vn-copy-export-name"></span>' +
      '<span class="vn-copy-export-meta">Loading…</span></span>' +
      '<button class="vn-copy-export-btn" type="button" disabled>' + _COPY_ICON + '<span>Copy</span></button>';
    card.querySelector('.vn-copy-export-name').textContent = name;
    const meta = card.querySelector('.vn-copy-export-meta');
    const btn = card.querySelector('.vn-copy-export-btn');
    const label = btn.querySelector('span');
    let text = null;
    // The text is fetched BEFORE the tap: iOS only copies inside the tap's own
    // call stack, so a fetch started by the tap would lose the gesture.
    _fetchCopyExport(path).then(d => {
      if (!d || !d.ok) {
        card.classList.add('unavailable');
        meta.textContent = (d && d.error) || 'Not available';
        return;
      }
      text = d.text;
      meta.textContent = _fmtBytes(d.bytes) + ' · ' + Number(d.chars).toLocaleString() + ' characters';
      btn.disabled = false;
    });
    btn.onclick = (e) => {
      e.stopPropagation();
      e.preventDefault();
      if (text == null) return;
      vnCopyText(text).then(() => {
        label.textContent = 'Copied';
        btn.classList.add('copied');
        setTimeout(() => { label.textContent = 'Copy'; btn.classList.remove('copied'); }, 1500);
      }).catch(() => { label.textContent = 'Copy failed'; });
    };
  });
}

// The instruction every new session gets, so agents use copy cards instead of
// pasting a long text into the chat (app.js and kanban.js add it).
function _buildCopyExportNote() {
  return 'When the user asks for something to copy that is too long to read in the chat ' +
    '(a context export, a pack for another AI, a long document), do not paste it. Write it to ' +
    'a file in ~/.claude/copy-exports/ (create the folder if needed) and put a fenced code block ' +
    'with the language copyfile in your reply: first line the file\'s absolute path, optional ' +
    'second line a short label. DevelopNode shows it as a card with the size and a Copy button, ' +
    'without displaying the text.';
}
window._buildCopyExportNote = _buildCopyExportNote;

// -----------------------------------------------------------------------
// Code blocks
// -----------------------------------------------------------------------
function _addCodeCopyButtons(container) {
  container.querySelectorAll('pre').forEach(pre => {
    if (pre.querySelector('.smart-copy-btn')) return;
    const code = pre.querySelector('code');
    const text = (code || pre).textContent;
    if (!text.trim()) return;

    pre.style.position = 'relative';
    const btn = _makeCopyBtn(text, 'Copy code');
    btn.style.top = '6px';
    btn.style.right = '6px';
    pre.appendChild(btn);

    // Touch screens get a full-width "Copy code" button under the block: the
    // corner icon is small and faint, easy to miss with a finger.  Shown only
    // where nothing hovers (CSS), so the desktop thread is unchanged.
    const next = pre.nextElementSibling;
    if (!(next && next.classList.contains('code-copy-row'))) {
      const row = document.createElement('div');
      row.className = 'code-copy-row';
      row.appendChild(_makeCopyBar(text));
      row.appendChild(_makeDownloadBar(text, code));
      pre.insertAdjacentElement('afterend', row);
    }
  });
}

// File extension for a code block, from the language markdown.js tagged it with.
const _CODE_EXT = { python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts',
  bash: 'sh', sh: 'sh', shell: 'sh', zsh: 'sh', powershell: 'ps1', ps1: 'ps1', json: 'json', html: 'html',
  css: 'css', yaml: 'yml', yml: 'yml', sql: 'sql', markdown: 'md', md: 'md', java: 'java', go: 'go',
  rust: 'rs', c: 'c', cpp: 'cpp', csharp: 'cs', ruby: 'rb', swift: 'swift', kotlin: 'kt', xml: 'xml', toml: 'toml' };

function _codeFileName(code) {
  const m = code && /(?:^|\s)lang-([\w+#-]+)/.exec(code.className || '');
  const lang = m ? m[1].toLowerCase() : '';
  return 'code.' + (_CODE_EXT[lang] || 'txt');
}

// Saves the block as a file.  iOS Safari honours <a download> on a blob link
// (it offers Files / Downloads); a text/plain type keeps it from opening as a page.
// The home-screen app saves nothing from a link (vnHomeScreenApp in utils.js),
// and a fresh blob link per tap never matches the one that app's rule is
// holding, so there the text goes to the share sheet, inside the tap.
function _makeDownloadBar(text, code) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'code-copy-bar code-download-bar';
  btn.textContent = 'Download';
  btn.onclick = (e) => {
    e.stopPropagation();
    e.preventDefault();
    if (typeof vnHomeScreenApp === 'function' && vnHomeScreenApp()
        && vnShareFile(new File([text], _codeFileName(code), { type: 'text/plain' }))) return;
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = _codeFileName(code);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  };
  return btn;
}

function _makeCopyBar(text) {
  const bar = document.createElement('button');
  bar.type = 'button';
  bar.className = 'code-copy-bar';
  bar.textContent = 'Copy code';
  bar.onclick = (e) => {
    e.stopPropagation();
    e.preventDefault();
    vnCopyText(text).then(() => {
      bar.textContent = 'Copied';
      bar.classList.add('copied');
      setTimeout(() => { bar.textContent = 'Copy code'; bar.classList.remove('copied'); }, 1500);
    }).catch(() => { bar.textContent = 'Copy failed'; });
  };
  return bar;
}

// -----------------------------------------------------------------------
// Email detection
// -----------------------------------------------------------------------

// Greeting patterns (start of email)
const _EMAIL_GREETINGS = /^(Hi|Hello|Hey|Dear|Good morning|Good afternoon|Good evening|Greetings)\b[^.!?\n]{0,40}[,:]?\s*$/;

// Sign-off patterns (formal closings)
const _EMAIL_SIGNOFFS = /^(Best|Best regards|Regards|Kind regards|Warm regards|Thanks|Thank you|Many thanks|Cheers|Sincerely|Yours truly|All the best|Take care|Looking forward|With appreciation|Respectfully|Cordially)[,.]?\s*$/;

// Claude's outro lines that come AFTER the email (not part of it)
const _CLAUDE_OUTRO = /^(Let me know|Feel free|I can adjust|Would you like|Want me to|Happy to|Shall I|I hope this|Does this|Should I|Here's what I|Note:|---)/;

function _addEmailCopyButton(container, rawText) {
  if (!rawText) return;

  const email = _extractEmail(rawText);
  if (!email) return;

  // Find the DOM element containing the greeting line
  const firstLine = email.split('\n')[0].trim();
  const startEl = _findNodeContaining(container, firstLine);
  if (!startEl) return;

  // Create wrapper container for the email
  const wrap = document.createElement('div');
  wrap.className = 'smart-copy-email-wrap';

  // Insert wrapper before the first email element
  startEl.parentNode.insertBefore(wrap, startEl);

  // Add label inside wrapper
  const label = document.createElement('div');
  label.className = 'smart-copy-email-label';
  label.innerHTML = '<span>Email</span>';
  wrap.appendChild(label);

  // Move email elements into wrapper
  const lastLine = email.split('\n').filter(l => l.trim()).pop() || '';
  let el = wrap.nextSibling;
  while (el && el.parentNode === wrap.parentNode) {
    const next = el.nextSibling;
    const isTarget = el.nodeType === 1 || (el.nodeType === 3 && el.textContent.trim());
    if (isTarget) wrap.appendChild(el);
    else { wrap.appendChild(el); }
    if (el.textContent && el.textContent.includes(lastLine.trim())) break;
    el = next;
  }

  // Add copy button (absolutely positioned in top-right of wrapper)
  const btn = _makeCopyBtn(email, 'Copy email');
  btn.style.top = '6px';
  btn.style.right = '6px';
  wrap.appendChild(btn);
}

function _extractEmail(rawText) {
  const lines = rawText.split('\n');

  // Find greeting line
  let startIdx = -1;
  for (let i = 0; i < lines.length; i++) {
    if (_EMAIL_GREETINGS.test(lines[i].trim())) {
      startIdx = i;
      break;
    }
  }
  if (startIdx < 0) return null;

  // Find the end of the email. Strategy:
  // 1. Look for a formal sign-off (Best, Regards, etc.)
  // 2. If found, include up to 3 lines after it (for the name)
  // 3. If no formal sign-off, scan backwards from the end for Claude's
  //    outro lines and stop just before them. The last non-empty line
  //    before the outro (often just a name) is the email end.

  let endIdx = -1;

  // Try formal sign-off first (search from end)
  for (let i = lines.length - 1; i > startIdx; i--) {
    if (_EMAIL_SIGNOFFS.test(lines[i].trim())) {
      // Include sign-off + scan forward for the name (1-2 non-blank lines)
      endIdx = i;
      for (let j = i + 1; j <= Math.min(i + 3, lines.length - 1); j++) {
        const t = lines[j].trim();
        if (!t) continue; // skip blanks between sign-off and name
        if (_CLAUDE_OUTRO.test(t)) break; // Claude is talking again
        endIdx = j; // include this line (the name)
      }
      break;
    }
  }

  // No formal sign-off? Look for where Claude's commentary starts
  if (endIdx < 0) {
    // Find where Claude's outro begins
    let outroStart = lines.length;
    for (let i = startIdx + 1; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (trimmed && _CLAUDE_OUTRO.test(trimmed)) {
        outroStart = i;
        break;
      }
    }
    // Email ends just before the outro (trim trailing blanks)
    endIdx = outroStart - 1;
    while (endIdx > startIdx && !lines[endIdx].trim()) endIdx--;
  }

  if (endIdx <= startIdx) return null;

  const emailLines = lines.slice(startIdx, endIdx + 1);
  // Must be at least 2 lines (greeting + something)
  if (emailLines.length < 2) return null;

  return emailLines.join('\n').trim();
}

function _findNodeContaining(container, text) {
  const searchText = text.slice(0, 30);
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    if (node.textContent.includes(searchText)) {
      let el = node.parentElement;
      while (el && el !== container && !['P', 'DIV', 'BLOCKQUOTE', 'UL', 'OL'].includes(el.tagName)) {
        el = el.parentElement;
      }
      return el !== container ? el : null;
    }
  }
  return null;
}

// -----------------------------------------------------------------------
// Tables
// -----------------------------------------------------------------------
function _addTableCopyButtons(container) {
  container.querySelectorAll('table').forEach(table => {
    if (table.parentElement && table.parentElement.querySelector('.smart-copy-btn')) return;
    const rows = [];
    table.querySelectorAll('tr').forEach(tr => {
      const cells = [];
      tr.querySelectorAll('th, td').forEach(td => cells.push(td.textContent.trim()));
      rows.push(cells.join('\t'));
    });
    const tsv = rows.join('\n');
    if (!tsv.trim()) return;

    const wrap = document.createElement('div');
    wrap.className = 'smart-copy-table-wrap';
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);

    const btn = _makeCopyBtn(tsv, 'Copy table');
    btn.style.top = '4px';
    btn.style.right = '4px';
    wrap.appendChild(btn);
  });
}

// -----------------------------------------------------------------------
// Shared: create a copy button
// -----------------------------------------------------------------------

// Copy plain text to the clipboard.
//
// Tries a hidden-textarea `execCommand('copy')` first and only falls back to
// `navigator.clipboard.writeText`. The order is deliberate: on iOS,
// writeText() hands the string to the system pasteboard, which re-types any
// text that parses as a URL (anything shaped like "word: more words") as a
// URL and percent-encodes it — the paste comes out as "Note:%20some%20text".
// A selection copy from a textarea is always stored as plain text. The
// textarea path also works on non-HTTPS origins, where navigator.clipboard
// does not exist at all.
function vnCopyText(text) {
  text = String(text == null ? '' : text);
  let ok = false;
  const prev = document.activeElement;
  const ta = document.createElement('textarea');
  try {
    ta.value = text;
    ta.setAttribute('readonly', '');           // no on-screen keyboard
    ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;padding:0;border:0;opacity:0;font-size:16px;';
    document.body.appendChild(ta);
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, text.length);      // iOS needs the explicit range
    ok = document.execCommand('copy');
  } catch (e) { ok = false; }
  ta.remove();
  if (prev && prev.focus) { try { prev.focus({ preventScroll: true }); } catch (e) {} }
  if (ok) return Promise.resolve();
  if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(text);
  return Promise.reject(new Error('clipboard unavailable'));
}
window.vnCopyText = vnCopyText;

function _makeCopyBtn(textToCopy, tooltip) {
  const btn = document.createElement('button');
  btn.className = 'smart-copy-btn';
  btn.title = tooltip || 'Copy';
  btn.innerHTML = _COPY_ICON;
  btn.onclick = (e) => {
    e.stopPropagation();
    e.preventDefault();
    vnCopyText(textToCopy).then(() => {
      btn.innerHTML = _CHECK_ICON;
      btn.classList.add('copied');
      btn.title = 'Copied!';
      setTimeout(() => {
        btn.innerHTML = _COPY_ICON;
        btn.classList.remove('copied');
        btn.title = tooltip || 'Copy';
      }, 1500);
    }).catch(() => { btn.title = 'Copy failed'; });
  };
  return btn;
}
