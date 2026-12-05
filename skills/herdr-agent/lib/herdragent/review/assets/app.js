'use strict';

(() => {
  const params = new URLSearchParams(location.search);
  const FIXTURE = params.get('fixture') === '1';
  const LS = {
    draft: 'herdr-review:fixture:draft',
    submitted: 'herdr-review:fixture:submitted',
    view: 'herdr-review:view',
    tapHint: 'herdr-review:hint:tap-line',
  };
  const STEP = 20;
  const SAVE_DELAY = 500;
  const RETRY_DELAY = 5000;
  const HL_LIMIT = 300000;
  const mqMobile = window.matchMedia('(max-width: 768px)');
  const mqWide = window.matchMedia('(min-width: 1024px)');
  const mqTouch = window.matchMedia('(hover: none)');

  const S = {
    data: null,
    files: [],
    byId: new Map(),
    draft: null,
    submitted: false,
    alreadySubmitted: false,
    resultFile: null,
    viewPref: readLS(LS.view),
    collapsed: new Set(),
    treeCollapsed: new Set(),
    newEditors: new Map(),
    editing: new Map(),
    focus: null,
    save: { timer: 0, retry: 0, inflight: null, dirty: false, state: 'idle', message: '' },
    popoverOpen: false,
    popoverTab: 'write',
    popoverError: '',
    submitting: false,
    drawerOpen: false,
    treeHidden: false,
    treeFilter: '',
    activeFile: null,
    lastMode: null,
  };
  const el = {};

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    chevron: '<path d="M4 6l4 4 4-4"/>',
    up: '<path d="M8 13V3.5M4.5 7 8 3.5 11.5 7"/>',
    down: '<path d="M8 3v9.5M4.5 9 8 12.5 11.5 9"/>',
    unfold: '<path d="M8 1.5v5M5.5 4 8 1.5 10.5 4M8 14.5v-5M5.5 12 8 14.5 10.5 12"/>',
    comment: '<path d="M2.5 3h11v7.5H8l-3 2.5v-2.5H2.5z"/>',
    file: '<path d="M4 1.5h5l3 3v10H4zM9 1.5v3h3"/>',
    folder: '<path d="M1.5 3h4.5l1.5 1.5h7v8.5h-13z"/>',
    check: '<path d="M3 8.5l3 3 7-7"/>',
    pencil: '<path d="M10.5 2.5l3 3-8 8h-3v-3z"/>',
    trash: '<path d="M2.5 4.5h11M6 4.5v-2h4v2M4 4.5l.8 9.5h6.4l.8-9.5"/>',
    sidebar: '<path d="M2 2.5h12v11H2zM6 2.5v11"/>',
    close: '<path d="M4 4l8 8M12 4l-8 8"/>',
    plus: '<path d="M8 3.5v9M3.5 8h9"/>',
    suggest: '<path d="M2.5 2.5h11v11h-11zM8 4.5v4M6 6.5h4M6 11h4"/>',
    added: '<path d="M2.5 2.5h11v11h-11zM8 5v6M5 8h6"/>',
    deleted: '<path d="M2.5 2.5h11v11h-11zM5 8h6"/>',
    modified: '<path d="M2.5 2.5h11v11h-11z"/><circle cx="8" cy="8" r="2" fill="currentColor" stroke="none"/>',
    renamed: '<path d="M2.5 2.5h11v11h-11zM4.5 8h6M8.5 5.5 11 8l-2.5 2.5"/>',
    binary: '<path d="M2.5 2.5h11v11h-11zM5.5 5.5v5M8 5.5h2v5H8z"/>',
    review: '<path d="M1.5 8s2.5-4.5 6.5-4.5 6.5 4.5 6.5 4.5-2.5 4.5-6.5 4.5S1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>',
  };

  const EXT_LANG = {
    js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript',
    ts: 'typescript', tsx: 'typescript', mts: 'typescript', cts: 'typescript',
    py: 'python', pyi: 'python', rb: 'ruby', go: 'go', rs: 'rust', java: 'java',
    kt: 'kotlin', kts: 'kotlin', swift: 'swift', c: 'c', h: 'c', cc: 'cpp', cpp: 'cpp',
    cxx: 'cpp', hpp: 'cpp', hh: 'cpp', cs: 'csharp', php: 'php', sh: 'bash', bash: 'bash',
    zsh: 'bash', json: 'json', jsonl: 'json', yml: 'yaml', yaml: 'yaml', toml: 'ini',
    ini: 'ini', cfg: 'ini', md: 'markdown', markdown: 'markdown', html: 'xml', htm: 'xml',
    xml: 'xml', svg: 'xml', vue: 'xml', css: 'css', scss: 'scss', less: 'less', sql: 'sql',
    lua: 'lua', pl: 'perl', pm: 'perl', r: 'r', m: 'objectivec', mm: 'objectivec',
    graphql: 'graphql', gql: 'graphql', mk: 'makefile', diff: 'diff', patch: 'diff',
    vb: 'vbnet', wat: 'wasm',
  };
  const NAME_LANG = { makefile: 'makefile', gnumakefile: 'makefile', dockerfile: 'bash', '.bashrc': 'bash', '.zshrc': 'bash' };

  // ---------- small helpers ----------

  function readLS(key) {
    try {
      const v = window.localStorage.getItem(key);
      return v == null ? null : JSON.parse(v);
    } catch (e) {
      return null;
    }
  }

  function writeLS(key, value) {
    try {
      if (value == null) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, JSON.stringify(value));
      return true;
    } catch (e) {
      return false;
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = v;
        else if (k === 'html') n.innerHTML = v;
        else if (k === 'dataset') {
          for (const [dk, dv] of Object.entries(v)) if (dv != null) n.dataset[dk] = String(dv);
        } else if (k === 'style') Object.assign(n.style, v);
        else if (k === 'value') n.value = v;
        else if (v === true) n.setAttribute(k, '');
        else n.setAttribute(k, String(v));
      }
    }
    for (const c of kids.flat(Infinity)) {
      if (c == null || c === false) continue;
      n.append(c instanceof Node ? c : String(c));
    }
    return n;
  }

  function icon(name, cls) {
    const s = document.createElementNS(SVG_NS, 'svg');
    s.setAttribute('viewBox', '0 0 16 16');
    s.setAttribute('width', '16');
    s.setAttribute('height', '16');
    s.setAttribute('class', 'octicon' + (cls ? ' ' + cls : ''));
    s.setAttribute('aria-hidden', 'true');
    s.setAttribute('focusable', 'false');
    s.innerHTML = ICONS[name] || '';
    return s;
  }

  function newId() {
    const bytes = new Uint8Array(10);
    if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
    else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    return 'c' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }

  function relTime(iso) {
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return '';
    const diff = Math.round((t - Date.now()) / 1000);
    const abs = Math.abs(diff);
    if (abs < 45) return 'now';
    let rtf;
    try {
      rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
    } catch (e) {
      return new Date(t).toLocaleString();
    }
    if (abs < 3600) return rtf.format(Math.round(diff / 60), 'minute');
    if (abs < 86400) return rtf.format(Math.round(diff / 3600), 'hour');
    if (abs < 86400 * 30) return rtf.format(Math.round(diff / 86400), 'day');
    return new Date(t).toLocaleDateString();
  }

  function shortSha(s) {
    return typeof s === 'string' ? s.slice(0, 7) : '';
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
  }

  function toast(msg, kind) {
    if (!el.toasts) return;
    const t = h('div', { class: 'toast' + (kind ? ' toast-' + kind : ''), role: 'status', text: msg });
    el.toasts.append(t);
    setTimeout(() => t.remove(), 5000);
  }

  // ---------- network ----------

  async function api(method, url, body) {
    const opts = { method, headers: { Accept: 'application/json' }, cache: 'no-store', credentials: 'same-origin' };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(url, opts);
    } catch (e) {
      const err = new Error('You appear to be offline.');
      err.offline = true;
      throw err;
    }
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) {
      let msg = data && (data.error || data.message);
      if (data && Array.isArray(data.problems) && data.problems.length && msg !== data.problems.join('; ')) {
        msg = `${msg ? msg + ': ' : ''}${data.problems.join('; ')}`;
      }
      const err = new Error(typeof msg === 'string' && msg ? msg : `Request failed (HTTP ${res.status}).`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function fetchFileLines(f, start, end) {
    if (FIXTURE) return fixtureLines(f, start, end);
    const q = `id=${encodeURIComponent(f.id)}&side=new&start=${start}&end=${end}`;
    return api('GET', `./api/file?${q}`);
  }

  async function fetchFileDiff(f) {
    if (FIXTURE) return fixtureFileDiff(f);
    return api('GET', `./api/filediff?id=${encodeURIComponent(f.id)}`);
  }

  function fixtureLines(f, start, end) {
    const b = (f.hunks || []).map(hunkBounds);
    const last = b.length ? b[b.length - 1].ne : 0;
    const total = last + 25;
    const lang = langFor(f);
    const prefix = lang === 'python' || lang === 'bash' || lang === 'yaml' || lang === 'ruby' ? '#' : '//';
    const lines = [];
    for (let n = Math.max(1, start); n <= Math.min(end, total); n++) lines.push(`${prefix} fixture context line ${n}`);
    return Promise.resolve({ lines, total });
  }

  function fixtureFileDiff(f) {
    if (f.status === 'binary') return Promise.resolve({ hunks: [] });
    const lines = [
      { type: 'context', old: 1, new: 1, text: '{' },
      { type: 'del', old: 2, new: null, text: '  "generated": "2026-11-01",' },
      { type: 'add', old: null, new: 2, text: '  "generated": "2026-12-05",' },
      { type: 'context', old: 3, new: 3, text: '  "rows": [' },
    ];
    return Promise.resolve({
      hunks: [{ header: '@@ -1,3 +1,3 @@', old_start: 1, old_lines: 3, new_start: 1, new_lines: 3, lines }],
    });
  }

  // ---------- draft persistence ----------

  function snapshotDraft() {
    const d = S.draft;
    return {
      verdict: d.verdict,
      score: d.score,
      body: d.body,
      comments: d.comments.map((c) => ({
        id: c.id,
        file_id: c.file_id,
        repo: c.repo,
        path: c.path,
        side: c.side,
        line: c.line,
        start_line: c.start_line,
        body: c.body,
        created_at: c.created_at,
        updated_at: c.updated_at,
      })),
      viewed: d.viewed.slice(),
    };
  }

  function scheduleSave() {
    if (S.submitted) return;
    S.save.dirty = true;
    setSaveState('saving');
    clearTimeout(S.save.timer);
    clearTimeout(S.save.retry);
    S.save.timer = setTimeout(() => {
      flushSave();
    }, SAVE_DELAY);
  }

  async function flushSave() {
    clearTimeout(S.save.timer);
    while (S.save.inflight) await S.save.inflight;
    if (!S.save.dirty || S.submitted) return;
    S.save.dirty = false;
    const payload = snapshotDraft();
    setSaveState('saving');
    const job = (async () => {
      try {
        if (FIXTURE) {
          if (!writeLS(LS.draft, payload)) throw new Error('Could not write to localStorage.');
          setSaveState('local');
          return;
        }
        await api('PUT', './api/draft', payload);
        if (!S.save.dirty) setSaveState('saved');
      } catch (e) {
        if (e.status === 409) {
          enterSubmitted(true);
          return;
        }
        if (e.status === 422 || e.status === 400 || e.status === 413) {
          setSaveState('error', e.message);
          return;
        }
        S.save.dirty = true;
        setSaveState('offline', e.offline ? '' : e.message);
        clearTimeout(S.save.retry);
        S.save.retry = setTimeout(() => {
          flushSave();
        }, RETRY_DELAY);
      }
    })();
    S.save.inflight = job;
    try {
      await job;
    } finally {
      if (S.save.inflight === job) S.save.inflight = null;
    }
    if (S.save.dirty && S.save.state !== 'offline') await flushSave();
  }

  function setSaveState(state, message) {
    S.save.state = state;
    S.save.message = message || '';
    renderSaveStatus();
  }

  // ---------- diff model ----------

  function hunkBounds(hk) {
    const os = hk.old_lines === 0 ? hk.old_start + 1 : hk.old_start;
    const ns = hk.new_lines === 0 ? hk.new_start + 1 : hk.new_start;
    return { os, ns, oe: os + hk.old_lines - 1, ne: ns + hk.new_lines - 1 };
  }

  function canExpand(f) {
    return (f.status === 'modified' || f.status === 'renamed') && f._loaded && (f.hunks || []).length > 0;
  }

  function ensureGaps(f) {
    const n = (f.hunks || []).length + 1;
    if (!f._gaps || f._gaps.length !== n) f._gaps = Array.from({ length: n }, () => ({ top: 0, bottom: 0 }));
  }

  function gapInfo(f, b, i) {
    const H = b.length;
    const st = f._gaps[i];
    const start = i === 0 ? 1 : b[i - 1].ne + 1;
    let end;
    if (i < H) end = b[i].ns - 1;
    else end = f._total != null ? f._total : Infinity;
    const delta = i < H ? b[i].os - b[i].ns : b[H - 1].oe - b[H - 1].ne;
    const size = end === Infinity ? Infinity : Math.max(0, end - start + 1);
    return { start, end, delta, size, top: st.top, bottom: st.bottom, remaining: size - st.top - st.bottom };
  }

  function hunkHeaderText(hk) {
    const head = typeof hk.header === 'string' ? hk.header : '';
    if (head.startsWith('@@')) return head;
    const base = `@@ -${hk.old_start},${hk.old_lines} +${hk.new_start},${hk.new_lines} @@`;
    return head ? `${base} ${head}` : base;
  }

  function ctxItem(f, i, n, delta, part) {
    return {
      kind: 'line',
      block: `g${i}${part}`,
      type: 'context',
      old: n + delta,
      new: n,
      text: f._ctx.get(n) || '',
      oldHtml: f._ctxHtml.get(n),
      newHtml: f._ctxHtml.get(n),
      expanded: true,
    };
  }

  function buildItems(f) {
    const hunks = f.hunks || [];
    const H = hunks.length;
    const items = [];
    if (!H) return items;
    ensureGaps(f);
    ensureHighlight(f);
    const b = hunks.map(hunkBounds);
    const expandable = canExpand(f);
    for (let i = 0; i <= H; i++) {
      const g = gapInfo(f, b, i);
      if (expandable) for (let n = g.start; n < g.start + g.top; n++) items.push(ctxItem(f, i, n, g.delta, 't'));
      const show = i < H ? !expandable || g.remaining > 0 : expandable && g.remaining > 0;
      if (show) items.push({ kind: 'gap', gap: i, g, expandable, header: i < H ? hunkHeaderText(hunks[i]) : '' });
      if (expandable && Number.isFinite(g.end)) {
        for (let n = g.end - g.bottom + 1; n <= g.end; n++) items.push(ctxItem(f, i, n, g.delta, 'b'));
      }
      if (i < H) {
        const hl = f._hl[i];
        hunks[i].lines.forEach((ln, j) => {
          items.push({
            kind: 'line',
            block: 'h' + i,
            type: ln.type,
            old: ln.old,
            new: ln.new,
            text: ln.text,
            oldHtml: hl.old[j],
            newHtml: hl.new[j],
            expanded: false,
          });
        });
      }
    }
    return items;
  }

  function langFor(f) {
    if (!window.hljs) return null;
    if (f._lang !== undefined) return f._lang;
    const cands = [];
    if (f.language) cands.push(String(f.language).toLowerCase());
    const name = String(f.path || '').split('/').pop().toLowerCase();
    if (NAME_LANG[name]) cands.push(NAME_LANG[name]);
    const dot = name.lastIndexOf('.');
    if (dot >= 0) {
      const ext = name.slice(dot + 1);
      if (EXT_LANG[ext]) cands.push(EXT_LANG[ext]);
      cands.push(ext);
    }
    f._lang = cands.find((c) => c && window.hljs.getLanguage(c)) || null;
    return f._lang;
  }

  function splitHtmlLines(html) {
    const out = [];
    const stack = [];
    let cur = '';
    const re = /(<span[^>]*>)|(<\/span>)|(\n)|([^<\n]+)|(<)/g;
    let m;
    while ((m = re.exec(html))) {
      if (m[1]) {
        stack.push(m[1]);
        cur += m[1];
      } else if (m[2]) {
        stack.pop();
        cur += m[2];
      } else if (m[3]) {
        cur += '</span>'.repeat(stack.length);
        out.push(cur);
        cur = stack.join('');
      } else if (m[4]) {
        cur += m[4];
      } else {
        cur += '&lt;';
      }
    }
    cur += '</span>'.repeat(stack.length);
    out.push(cur);
    return out;
  }

  function highlightLines(lines, lang) {
    if (!lines.length) return [];
    const text = lines.join('\n');
    if (lang && window.hljs && text.length <= HL_LIMIT) {
      try {
        const res = window.hljs.highlight(text, { language: lang, ignoreIllegals: true });
        const out = splitHtmlLines(res.value);
        if (out.length === lines.length) return out;
      } catch (e) {
        /* fall through to plain text */
      }
    }
    return lines.map(escapeHtml);
  }

  function ensureHighlight(f) {
    if (f._hl && f._hl.length === f.hunks.length) return;
    const lang = langFor(f);
    f._hl = f.hunks.map((hk) => {
      const oldIdx = [];
      const newIdx = [];
      const oldText = [];
      const newText = [];
      hk.lines.forEach((ln, j) => {
        if (ln.type === 'context' || ln.type === 'del') {
          oldIdx.push(j);
          oldText.push(ln.text);
        }
        if (ln.type === 'context' || ln.type === 'add') {
          newIdx.push(j);
          newText.push(ln.text);
        }
      });
      const o = highlightLines(oldText, lang);
      const n = highlightLines(newText, lang);
      const res = { old: new Array(hk.lines.length), new: new Array(hk.lines.length) };
      oldIdx.forEach((j, k) => {
        res.old[j] = o[k];
      });
      newIdx.forEach((j, k) => {
        res.new[j] = n[k];
      });
      return res;
    });
  }

  function storeContext(f, start, lines) {
    const html = highlightLines(lines, langFor(f));
    lines.forEach((t, k) => {
      f._ctx.set(start + k, t);
      f._ctxHtml.set(start + k, html[k]);
    });
  }

  async function expandGap(f, i, dir) {
    if (f._busy) return;
    const b = f.hunks.map(hunkBounds);
    ensureGaps(f);
    const g = gapInfo(f, b, i);
    let start;
    let end;
    if (dir === 'all') {
      start = g.start + g.top;
      end = g.end - g.bottom;
    } else if (dir === 'down') {
      start = g.start + g.top;
      end = Math.min(start + STEP - 1, g.end - g.bottom);
    } else {
      end = g.end - g.bottom;
      start = Math.max(end - STEP + 1, g.start + g.top);
    }
    if (!Number.isFinite(end)) end = start + STEP - 1;
    if (end < start) return;
    f._busy = true;
    try {
      const res = await fetchFileLines(f, start, end);
      const lines = Array.isArray(res && res.lines) ? res.lines.map(String) : [];
      if (res && Number.isInteger(res.total)) f._total = res.total;
      storeContext(f, start, lines);
      const st = f._gaps[i];
      if (dir === 'up') st.bottom += lines.length;
      else st.top += lines.length;
      if (i === f.hunks.length && f._total == null && lines.length < end - start + 1) f._total = start + lines.length - 1;
    } catch (e) {
      if (i === f.hunks.length && (e.status === 422 || e.status === 400 || e.status === 416)) f._total = g.start - 1;
      else toast(`Could not load lines: ${e.message}`, 'error');
    } finally {
      f._busy = false;
    }
    renderFile(f);
  }

  async function expandWholeFile(f) {
    if (!canExpand(f) || f._busy) return;
    const H = f.hunks.length;
    const b = f.hunks.map(hunkBounds);
    ensureGaps(f);
    f._busy = true;
    try {
      if (f._total == null) {
        const probe = b[H - 1].ne + 1;
        try {
          const res = await fetchFileLines(f, probe, probe);
          if (res && Number.isInteger(res.total)) f._total = res.total;
          else f._total = probe - 1 + ((res && res.lines && res.lines.length) || 0);
        } catch (e) {
          if (e.status === 422 || e.status === 400 || e.status === 416) f._total = probe - 1;
          else throw e;
        }
      }
      for (let i = 0; i <= H; i++) {
        const g = gapInfo(f, b, i);
        if (!(g.remaining > 0) || !Number.isFinite(g.remaining)) continue;
        const start = g.start + g.top;
        const end = g.end - g.bottom;
        const res = await fetchFileLines(f, start, end);
        const lines = Array.isArray(res && res.lines) ? res.lines.map(String) : [];
        storeContext(f, start, lines);
        f._gaps[i].top += lines.length;
      }
    } catch (e) {
      toast(`Could not expand the file: ${e.message}`, 'error');
    } finally {
      f._busy = false;
    }
    renderFile(f);
  }

  async function loadDiff(f) {
    if (f._busy) return;
    f._busy = true;
    renderFile(f);
    try {
      const res = await fetchFileDiff(f);
      f.hunks = Array.isArray(res && res.hunks) ? res.hunks : [];
      f._hl = null;
      f._gaps = null;
      f._total = null;
      f._ctx.clear();
      f._ctxHtml.clear();
      f._loaded = true;
    } catch (e) {
      toast(`Could not load the diff: ${e.message}`, 'error');
    } finally {
      f._busy = false;
    }
    renderFile(f);
  }

  function linesOfSide(f, side, start, end) {
    const map = new Map();
    for (const hk of f.hunks || []) {
      for (const ln of hk.lines) {
        if (side === 'new' && ln.type !== 'del' && ln.new != null) map.set(ln.new, ln.text);
        if (side === 'old' && ln.type !== 'add' && ln.old != null) map.set(ln.old, ln.text);
      }
    }
    if (side === 'new') for (const [n, t] of f._ctx) if (!map.has(n)) map.set(n, t);
    const out = [];
    for (let n = start; n <= end; n++) {
      if (!map.has(n)) return null;
      out.push(map.get(n));
    }
    return out;
  }

  // ---------- markdown ----------

  function renderInline(src) {
    const tokens = [];
    const keep = (html) => {
      tokens.push(html);
      return `\u0000${tokens.length - 1}\u0000`;
    };
    let s = String(src).replace(/\u0000/g, '');
    s = s.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, (m, ticks, code) => keep(`<code>${escapeHtml(code.trim() || code)}</code>`));
    s = s.replace(/\[([^\]\n]+)\]\(\s*([^()\s]+)\s*\)/g, (m, label, url) => {
      if (!/^https?:\/\//i.test(url)) return m;
      return keep(`<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${renderEmphasis(escapeHtml(label))}</a>`);
    });
    s = renderEmphasis(escapeHtml(s));
    return s.replace(/\u0000(\d+)\u0000/g, (m, i) => tokens[Number(i)]);
  }

  function renderEmphasis(s) {
    return s
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^\w])__(?=\S)([\s\S]*?\S)__(?!\w)/g, '$1<strong>$2</strong>')
      .replace(/\*(?=[^\s*])([^*]*?[^\s*])\*/g, '<em>$1</em>')
      .replace(/\*(?=[^\s*])([^*])\*/g, '<em>$1</em>')
      .replace(/(^|[^\w])_(?=[^\s_])([^_]*?[^\s_]|[^\s_])_(?!\w)/g, '$1<em>$2</em>')
      .replace(/~~(?=\S)([\s\S]*?\S)~~/g, '<del>$1</del>');
  }

  function renderSuggestion(code, opts) {
    const suggested = code.length ? code.split('\n') : [];
    const original = opts && Array.isArray(opts.original) ? opts.original : null;
    const lang = opts && opts.lang;
    const rows = [];
    if (original) {
      const hl = highlightLines(original, lang);
      hl.forEach((html) => rows.push(`<tr class="del"><td class="s-marker">-</td><td class="s-code">${html}</td></tr>`));
    }
    const hl = highlightLines(suggested, lang);
    hl.forEach((html) => rows.push(`<tr class="add"><td class="s-marker">+</td><td class="s-code">${html}</td></tr>`));
    if (!suggested.length) rows.push('<tr class="add"><td class="s-marker"></td><td class="s-code s-empty">Remove these lines</td></tr>');
    return `<div class="suggestion"><div class="suggestion-head">Suggested change</div><table class="suggestion-diff"><tbody>${rows.join('')}</tbody></table></div>`;
  }

  function renderMarkdown(src, opts) {
    const lines = String(src || '').replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0;
    const isBlockStart = (ln) =>
      /^\s*(`{3,}|~{3,})/.test(ln) || /^#{1,6}\s/.test(ln) || /^\s*>/.test(ln) ||
      /^\s*([-*+]|\d+[.)])\s+/.test(ln) || /^\s*([-*_])(\s*\1){2,}\s*$/.test(ln);
    while (i < lines.length) {
      const ln = lines[i];
      const fence = /^\s*(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/.exec(ln);
      if (fence) {
        const mark = fence[1];
        const info = fence[2].toLowerCase();
        const body = [];
        i++;
        while (i < lines.length && !new RegExp(`^\\s*${mark[0] === '`' ? '`' : '~'}{${mark.length},}\\s*$`).test(lines[i])) {
          body.push(lines[i]);
          i++;
        }
        i++;
        if (info === 'suggestion') out.push(renderSuggestion(body.join('\n'), opts));
        else out.push(`<pre><code>${escapeHtml(body.join('\n'))}</code></pre>`);
        continue;
      }
      if (/^\s*$/.test(ln)) {
        i++;
        continue;
      }
      const head = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(ln);
      if (head) {
        const lvl = head[1].length;
        out.push(`<h${lvl}>${renderInline(head[2])}</h${lvl}>`);
        i++;
        continue;
      }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(ln)) {
        out.push('<hr>');
        i++;
        continue;
      }
      if (/^\s*>/.test(ln)) {
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push(`<blockquote>${renderMarkdown(quote.join('\n'), opts)}</blockquote>`);
        continue;
      }
      const li = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(ln);
      if (li) {
        const ordered = /\d/.test(li[1]);
        const items = [];
        while (i < lines.length) {
          const m = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(lines[i]);
          if (m && /\d/.test(m[1]) === ordered) {
            items.push([m[2]]);
            i++;
          } else if (items.length && /^\s{2,}\S/.test(lines[i])) {
            items[items.length - 1].push(lines[i].trim());
            i++;
          } else break;
        }
        const tag = ordered ? 'ol' : 'ul';
        const body = items.map((it) => {
          const task = /^\[([ xX])\]\s+(.*)$/.exec(it[0]);
          if (task) {
            const rest = [task[2]].concat(it.slice(1));
            return `<li class="task-item"><input type="checkbox" disabled${task[1] === ' ' ? '' : ' checked'}> ${rest.map(renderInline).join('<br>')}</li>`;
          }
          return `<li>${it.map(renderInline).join('<br>')}</li>`;
        });
        out.push(`<${tag}>${body.join('')}</${tag}>`);
        continue;
      }
      const para = [];
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !(para.length && isBlockStart(lines[i]))) {
        para.push(lines[i]);
        i++;
      }
      out.push(`<p>${para.map(renderInline).join('<br>')}</p>`);
    }
    return out.join('');
  }

  function markdownOpts(f, side, start, end) {
    if (!f || side !== 'new' || start == null || end == null) return { lang: f ? langFor(f) : null };
    return { original: linesOfSide(f, 'new', start, end), lang: langFor(f) };
  }

  // ---------- comments ----------

  function fileComments(f) {
    return S.draft.comments.filter((c) => c.file_id === f.id);
  }

  function lineLabel(side, start, end) {
    if (side === 'file') return 'Comment on file';
    const p = side === 'old' ? '-' : '+';
    if (start != null && end != null && start !== end) return `Comment on lines ${p}${start} to ${p}${end}`;
    return `Comment on line ${p}${end}`;
  }

  function editorKey(f, side) {
    return side === 'file' ? `${f.id}#file` : f.id;
  }

  function candsFor(item, side) {
    if (side) return [{ side, line: side === 'old' ? item.old : item.new }];
    if (item.type === 'del') return [{ side: 'old', line: item.old }];
    if (item.type === 'add') return [{ side: 'new', line: item.new }];
    return [
      { side: 'new', line: item.new },
      { side: 'old', line: item.old },
    ];
  }

  function pickLine(f, item, side, shift) {
    if (S.submitted || !item || item.kind !== 'line' || item.type === 'meta') return;
    const cands = candsFor(item, side).filter((c) => Number.isInteger(c.line));
    if (!cands.length) return;
    const key = editorKey(f, 'line');
    const ed = S.newEditors.get(key);
    if (ed && ed.block === item.block && (shift || (ed.picks === 1 && !ed.body.trim()))) {
      for (const s of ['new', 'old']) {
        const a = ed.anchor.find((c) => c.side === s);
        const b = cands.find((c) => c.side === s);
        if (a && b && a.line !== b.line) {
          ed.side = s;
          ed.startLine = Math.min(a.line, b.line);
          ed.line = Math.max(a.line, b.line);
          ed.picks = 2;
          S.focus = { bind: 'new', key };
          renderFile(f);
          return;
        }
      }
      if (cands.some((c) => c.side === ed.side && c.line === ed.line && ed.startLine === ed.line)) return;
    }
    const c = cands[0];
    S.newEditors.set(key, {
      side: c.side,
      line: c.line,
      startLine: c.line,
      block: item.block,
      anchor: cands,
      picks: 1,
      body: ed ? ed.body : '',
      tab: 'write',
    });
    S.focus = { bind: 'new', key };
    renderFile(f);
  }

  function openFileComment(f) {
    if (S.submitted) return;
    const key = editorKey(f, 'file');
    if (!S.newEditors.has(key)) S.newEditors.set(key, { side: 'file', line: null, startLine: null, block: null, anchor: [], picks: 0, body: '', tab: 'write' });
    S.collapsed.delete(f.id);
    S.focus = { bind: 'new', key };
    renderFile(f);
  }

  function addComment(f, key) {
    const ed = S.newEditors.get(key);
    if (!ed || !ed.body.trim() || S.submitted) return;
    const now = new Date().toISOString();
    const isFile = ed.side === 'file';
    S.draft.comments.push({
      id: newId(),
      file_id: f.id,
      repo: f.repo,
      path: f.path,
      side: ed.side,
      line: isFile ? null : ed.line,
      start_line: isFile ? null : ed.startLine,
      body: ed.body.replace(/\s+$/, ''),
      created_at: now,
      updated_at: now,
    });
    S.newEditors.delete(key);
    scheduleSave();
    renderFile(f);
    renderCounts();
  }

  function updateComment(f, id) {
    const st = S.editing.get(id);
    const c = S.draft.comments.find((x) => x.id === id);
    if (!st || !c || !st.body.trim() || S.submitted) return;
    c.body = st.body.replace(/\s+$/, '');
    c.updated_at = new Date().toISOString();
    S.editing.delete(id);
    scheduleSave();
    renderFile(f);
  }

  function deleteComment(f, id) {
    if (S.submitted) return;
    if (!window.confirm('Are you sure you want to delete this comment?')) return;
    S.draft.comments = S.draft.comments.filter((c) => c.id !== id);
    S.editing.delete(id);
    scheduleSave();
    renderFile(f);
    renderCounts();
  }

  function insertSuggestion(f, key) {
    const ed = S.newEditors.get(key);
    if (!ed || ed.side !== 'new') return;
    const lines = linesOfSide(f, 'new', ed.startLine, ed.line) || [];
    const block = '```suggestion\n' + lines.join('\n') + '\n```\n';
    const ta = findTextarea('new', key);
    if (ta && ed.tab === 'write') {
      const pos = ta.selectionStart != null ? ta.selectionStart : ta.value.length;
      const before = ta.value.slice(0, pos);
      const prefix = before && !before.endsWith('\n') ? '\n' : '';
      ed.body = before + prefix + block + ta.value.slice(ta.selectionEnd != null ? ta.selectionEnd : pos);
      S.focus = { bind: 'new', key, caret: (before + prefix + block).length };
    } else {
      ed.body = (ed.body && !ed.body.endsWith('\n') ? ed.body + '\n' : ed.body) + block;
      S.focus = { bind: 'new', key };
    }
    ed.tab = 'write';
    renderFile(f);
  }

  function toggleViewed(f, on) {
    if (S.submitted) return;
    const set = new Set(S.draft.viewed);
    if (on) {
      set.add(f.id);
      S.collapsed.add(f.id);
    } else {
      set.delete(f.id);
      S.collapsed.delete(f.id);
    }
    S.draft.viewed = S.files.map((x) => x.id).filter((id) => set.has(id)).concat([...set].filter((id) => !S.byId.has(id)));
    scheduleSave();
    renderFile(f);
    renderTree();
    renderCounts();
  }

  // ---------- review submit ----------

  function needsBody(verdict) {
    return verdict === 'comment' || verdict === 'request_changes';
  }

  function canSubmit() {
    const d = S.draft;
    return !S.submitted && !S.submitting && !!d.verdict && Number.isInteger(d.score);
  }

  async function submitReview() {
    const d = S.draft;
    S.popoverError = '';
    if (!canSubmit()) {
      S.popoverError = !d.verdict ? 'Choose Comment, Approve or Request changes.' : 'Choose a score from 1 to 5.';
      renderPopover();
      return;
    }
    if (needsBody(d.verdict) && !d.body.trim() && !d.comments.length) {
      S.popoverError =
        d.verdict === 'request_changes'
          ? 'Request changes needs a summary or at least one comment.'
          : 'A comment review needs a summary or at least one comment.';
      renderPopover();
      return;
    }
    S.submitting = true;
    renderPopover();
    try {
      let res;
      if (FIXTURE) {
        S.save.dirty = true;
        await flushSave();
        writeLS(LS.submitted, { submitted_at: new Date().toISOString(), verdict: d.verdict, score: d.score });
        res = { ok: true, result_file: '' };
      } else {
        await flushSave();
        if (S.submitted) return;
        if (S.save.dirty || S.save.state === 'offline' || S.save.state === 'error') {
          throw new Error(S.save.state === 'error' ? `The draft was not saved: ${S.save.message}` : 'The draft could not be saved. Check the connection and try again.');
        }
        res = await api('POST', './api/submit', { verdict: d.verdict, score: d.score, body: d.body });
      }
      S.resultFile = res && typeof res.result_file === 'string' ? res.result_file : null;
      S.submitting = false;
      enterSubmitted(false);
      return;
    } catch (e) {
      if (e.status === 409) {
        S.submitting = false;
        enterSubmitted(true);
        return;
      }
      if (e.status === 422) S.popoverError = e.message;
      else if (e.offline) S.popoverError = 'You appear to be offline. The review was not submitted.';
      else S.popoverError = e.message;
    }
    S.submitting = false;
    renderPopover();
  }

  function enterSubmitted(already) {
    if (S.submitted && !already) return;
    S.submitted = true;
    S.alreadySubmitted = !!already && !S.resultFile;
    S.popoverOpen = false;
    S.newEditors.clear();
    S.editing.clear();
    clearTimeout(S.save.timer);
    clearTimeout(S.save.retry);
    S.save.dirty = false;
    renderAll();
  }

  // ---------- rendering: shell ----------

  function viewMode() {
    if (mqMobile.matches) return 'unified';
    if (S.viewPref === 'split' || S.viewPref === 'unified') return S.viewPref;
    return mqWide.matches ? 'split' : 'unified';
  }

  function totals() {
    let add = 0;
    let del = 0;
    for (const f of S.files) {
      add += Number(f.additions) || 0;
      del += Number(f.deletions) || 0;
    }
    return { add, del };
  }

  function isViewed(f) {
    return S.draft.viewed.includes(f.id);
  }

  function renderAll() {
    const app = document.getElementById('app');
    const t = totals();
    const repos = Array.isArray(S.data.repos) ? S.data.repos : [];
    S.lastMode = viewMode();

    const stateLabel = S.submitted
      ? h('span', { class: 'State State--submitted' }, icon('check'), 'Submitted')
      : h('span', { class: 'State State--open' }, icon('review'), 'In review');

    const repoLines = repos.map((r) =>
      h(
        'div',
        { class: 'pr-branch' },
        repos.length > 1 ? h('span', { class: 'repo-name', text: r.name }) : null,
        h('span', { class: 'branch-name', title: r.base_sha || '', text: r.base_ref || shortSha(r.base_sha) || 'base' }),
        h('span', { class: 'branch-arrow', text: '←', 'aria-label': 'from' }),
        h('span', { class: 'branch-name', text: r.head_ref || 'working tree' }),
        r.base_sha ? h('span', { class: 'sha', text: shortSha(r.base_sha) }) : null
      )
    );

    const header = h(
      'header',
      { class: 'pr-header container' },
      h('h1', { class: 'pr-title' }, h('span', { class: 'pr-title-text', text: S.data.title || 'Code review' })),
      h(
        'div',
        { class: 'pr-meta' },
        stateLabel,
        h('div', { class: 'pr-branches' }, repoLines.length ? repoLines : h('span', { class: 'muted', text: 'Working tree changes' }))
      ),
      h(
        'nav',
        { class: 'tabnav', 'aria-label': 'Review sections' },
        h('span', { class: 'tabnav-tab selected', 'aria-current': 'page' }, icon('file'), 'Files changed', h('span', { class: 'Counter', text: String(S.files.length) }))
      )
    );

    el.saveStatus = h('span', { class: 'save-status', role: 'status' });
    el.reviewCount = h('span', { class: 'Counter Counter--primary' });
    el.reviewBtn = h(
      'button',
      {
        type: 'button',
        class: 'btn btn-primary review-btn',
        'aria-haspopup': 'dialog',
        'aria-expanded': 'false',
        dataset: { act: 'toggle-review' },
        disabled: S.submitted,
      },
      h('span', { class: 'review-btn-label', text: S.submitted ? 'Review submitted' : 'Review changes' }),
      el.reviewCount,
      S.submitted ? null : icon('chevron', 'review-caret')
    );
    el.popover = h('div', { class: 'review-popover', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Finish your review', hidden: true });
    el.reviewBar = h('div', { class: 'review-bar' }, el.saveStatus, h('div', { class: 'review-anchor' }, el.reviewBtn, el.popover));

    el.viewedProgress = h('span', { class: 'viewed-progress' });
    const mode = viewMode();
    el.viewToggle = h(
      'div',
      { class: 'segmented view-toggle', role: 'group', 'aria-label': 'Diff view' },
      h('button', { type: 'button', class: 'segmented-btn' + (mode === 'split' ? ' selected' : ''), 'aria-pressed': String(mode === 'split'), dataset: { act: 'view', view: 'split' } }, 'Split'),
      h('button', { type: 'button', class: 'segmented-btn' + (mode === 'unified' ? ' selected' : ''), 'aria-pressed': String(mode === 'unified'), dataset: { act: 'view', view: 'unified' } }, 'Unified')
    );

    el.toolbar = h(
      'div',
      { class: 'toolbar' },
      h(
        'div',
        { class: 'toolbar-inner container' },
        h(
          'div',
          { class: 'toolbar-left' },
          h('button', { type: 'button', class: 'btn btn-sm files-btn', title: 'Toggle file tree', 'aria-label': 'Toggle file tree', dataset: { act: 'toggle-tree' } }, icon('sidebar'), h('span', { class: 'files-btn-label', text: 'Files' })),
          h(
            'span',
            { class: 'diff-summary' },
            h('span', { class: 'summary-files', text: plural(S.files.length, 'file', 'files') }),
            h('span', { class: 'text-add', text: `+${t.add}` }),
            h('span', { class: 'text-del', text: `−${t.del}` })
          ),
          el.viewedProgress,
          el.viewToggle
        ),
        el.reviewBar
      )
    );

    const banners = h('div', { class: 'container banners' });
    if (FIXTURE) {
      banners.append(
        h(
          'div',
          { class: 'flash flash-warn' },
          h('span', { text: 'Fixture mode: nothing is sent to a server. The draft is kept in this browser (localStorage).' }),
          h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'fixture-reset' } }, 'Reset fixture')
        )
      );
    }
    if (mqTouch.matches && !S.submitted && !readLS(LS.tapHint)) {
      banners.append(
        h(
          'div',
          { class: 'flash touch-hint' },
          h('span', { text: 'Tap a line number to comment' }),
          h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'dismiss-hint' } }, 'Dismiss')
        )
      );
    }
    if (S.submitted) {
      const d = S.draft;
      const verdictText = { approve: 'Approve', comment: 'Comment', request_changes: 'Request changes' }[d.verdict] || '';
      banners.append(
        h(
          'div',
          { class: 'flash flash-success submitted-banner' },
          icon('check'),
          h(
            'div',
            null,
            h('strong', { text: 'Review submitted' }),
            S.alreadySubmitted
              ? h('div', { text: 'This review was already submitted. Editing is locked.' })
              : h('div', { text: `${verdictText ? verdictText + ' · ' : ''}${d.score ? `score ${d.score}/5 · ` : ''}${plural(d.comments.length, 'comment', 'comments')}. The agent is processing your feedback; you can close this page.` }),
            S.resultFile ? h('div', { class: 'muted result-file', text: S.resultFile }) : null
          )
        )
      );
    }

    el.treeFilter = h('input', { type: 'search', class: 'form-control tree-filter', placeholder: 'Filter changed files', 'aria-label': 'Filter changed files', dataset: { bind: 'tree-filter' }, value: S.treeFilter });
    el.tree = h('nav', { class: 'tree', 'aria-label': 'Changed files' });
    el.sidebar = h(
      'aside',
      { class: 'file-tree', 'aria-label': 'File tree' },
      h('div', { class: 'tree-head' }, el.treeFilter, h('button', { type: 'button', class: 'btn-octicon drawer-close', 'aria-label': 'Close file tree', dataset: { act: 'close-drawer' } }, icon('close'))),
      el.tree
    );
    el.backdrop = h('div', { class: 'drawer-backdrop', dataset: { act: 'close-drawer' } });
    el.files = h('main', { class: 'files', 'aria-label': 'Diffs' });
    el.layout = h('div', { class: 'layout container' + (S.treeHidden ? ' tree-hidden' : '') + (S.drawerOpen ? ' drawer-open' : '') }, el.sidebar, el.backdrop, el.files);
    el.toasts = h('div', { class: 'toasts', 'aria-live': 'polite' });

    app.replaceChildren(header, el.toolbar, banners, el.layout, el.toasts);
    app.classList.toggle('is-submitted', S.submitted);

    if (!S.files.length) {
      el.files.append(h('div', { class: 'blankslate' }, h('h2', { text: 'No changes' }), h('p', { text: 'There is nothing to review.' })));
    }
    for (const f of S.files) {
      f._el = null;
      renderFile(f);
    }
    renderTree();
    renderCounts();
    renderSaveStatus();
    renderPopover();
    observeToolbar();
  }

  function renderCounts() {
    if (!el.reviewCount) return;
    const n = S.draft.comments.length;
    el.reviewCount.textContent = String(n);
    el.reviewCount.hidden = n === 0;
    const viewed = S.files.filter(isViewed).length;
    el.viewedProgress.replaceChildren(
      h('span', { class: 'progress-ring' + (viewed === S.files.length && viewed ? ' done' : '') }),
      `${viewed} / ${S.files.length} files viewed`
    );
  }

  function renderSaveStatus() {
    if (!el.saveStatus) return;
    const st = S.save.state;
    let text = '';
    if (S.submitted) text = '';
    else if (st === 'saving') text = 'Saving…';
    else if (st === 'saved') text = 'Saved';
    else if (st === 'local') text = 'Saved locally';
    else if (st === 'offline') text = 'Offline';
    else if (st === 'error') text = 'Not saved';
    el.saveStatus.textContent = text;
    el.saveStatus.dataset.state = st;
    el.saveStatus.title = S.save.message || (st === 'offline' ? 'Changes are kept in this tab and will be saved when the connection returns.' : '');
  }

  let toolbarObserver = null;
  function observeToolbar() {
    const apply = () => {
      if (el.toolbar) document.documentElement.style.setProperty('--toolbar-h', `${el.toolbar.offsetHeight}px`);
      if (el.reviewBar) document.documentElement.style.setProperty('--reviewbar-h', `${el.reviewBar.offsetHeight}px`);
    };
    apply();
    if (toolbarObserver) toolbarObserver.disconnect();
    if (window.ResizeObserver) {
      toolbarObserver = new ResizeObserver(apply);
      toolbarObserver.observe(el.toolbar);
      toolbarObserver.observe(el.reviewBar);
    }
  }

  // ---------- rendering: popover ----------

  function renderPopover() {
    if (!el.popover) return;
    el.reviewBtn.setAttribute('aria-expanded', String(S.popoverOpen));
    el.popover.hidden = !S.popoverOpen;
    el.reviewBar.classList.toggle('open', S.popoverOpen);
    if (!S.popoverOpen) {
      el.popover.replaceChildren();
      return;
    }
    const d = S.draft;
    const tab = S.popoverTab;
    const body =
      tab === 'write'
        ? h('textarea', { class: 'form-control review-body', placeholder: 'Leave a comment', 'aria-label': 'Review summary', dataset: { bind: 'review-body' }, value: d.body })
        : h('div', { class: 'markdown-body md-preview', html: d.body.trim() ? renderMarkdown(d.body, {}) : '<p class="muted">Nothing to preview</p>' });

    const verdicts = [
      ['comment', 'Comment', 'Submit general feedback without explicit approval.'],
      ['approve', 'Approve', 'Give your approval to merge these changes.'],
      ['request_changes', 'Request changes', 'Submit feedback that must be addressed before merging.'],
    ].map(([v, label, note]) =>
      h(
        'label',
        { class: 'verdict-option' },
        h('input', { type: 'radio', name: 'verdict', value: v, checked: d.verdict === v, dataset: { bind: 'verdict' } }),
        h('span', { class: 'verdict-text' }, h('strong', { text: label }), h('span', { class: 'note', text: note }))
      )
    );

    const scoreNames = ['', 'Needs rework', 'Major issues', 'Acceptable', 'Good', 'Excellent'];
    const scores = [1, 2, 3, 4, 5].map((n) =>
      h(
        'label',
        { class: 'score-option', title: `${n} — ${scoreNames[n]}` },
        h('input', { type: 'radio', name: 'score', value: String(n), checked: d.score === n, dataset: { bind: 'score' } }),
        h('span', { text: String(n) })
      )
    );

    const children = [
      h('div', { class: 'popover-head' }, h('h2', { class: 'popover-title', text: 'Finish your review' }), h('button', { type: 'button', class: 'btn-octicon', 'aria-label': 'Close', dataset: { act: 'close-review' } }, icon('close'))),
      h(
        'div',
        { class: 'md-editor' },
        h(
          'div',
          { class: 'md-tabs', role: 'group', 'aria-label': 'Review summary mode' },
          h('button', { type: 'button', class: 'md-tab' + (tab === 'write' ? ' selected' : ''), 'aria-pressed': String(tab === 'write'), dataset: { act: 'review-tab', tab: 'write' } }, 'Write'),
          h('button', { type: 'button', class: 'md-tab' + (tab === 'preview' ? ' selected' : ''), 'aria-pressed': String(tab === 'preview'), dataset: { act: 'review-tab', tab: 'preview' } }, 'Preview')
        ),
        h('div', { class: 'md-body' }, body)
      ),
      h('fieldset', { class: 'verdicts' }, h('legend', { class: 'sr-only', text: 'Verdict' }), verdicts),
      h(
        'fieldset',
        { class: 'score' },
        h('legend', { class: 'score-legend' }, h('strong', { text: 'Score' }), h('span', { class: 'note', text: '1 — needs rework · 5 — excellent' })),
        h('div', { class: 'segmented score-options' }, scores)
      ),
      S.popoverError ? h('div', { class: 'flash flash-error popover-error', role: 'alert', text: S.popoverError }) : null,
      h(
        'div',
        { class: 'popover-foot' },
        h('span', { class: 'note', text: d.comments.length ? `${plural(d.comments.length, 'pending comment', 'pending comments')} will be submitted.` : '' }),
        h('button', { type: 'button', class: 'btn btn-primary', dataset: { act: 'submit-review' }, disabled: !canSubmit() }, S.submitting ? 'Submitting…' : 'Submit review')
      ),
    ];
    el.popover.replaceChildren(...children.filter(Boolean));
  }

  function refreshSubmitButton() {
    if (!el.popover) return;
    const er = el.popover.querySelector('.popover-error');
    if (er) er.remove();
    const btn = el.popover.querySelector('[data-act="submit-review"]');
    if (btn) btn.disabled = !canSubmit();
  }

  // ---------- rendering: tree ----------

  function renderTree() {
    if (!el.tree) return;
    const q = S.treeFilter.trim().toLowerCase();
    const repoOrder = [];
    const byRepo = new Map();
    for (const r of S.data.repos || []) {
      if (!byRepo.has(r.name)) {
        byRepo.set(r.name, []);
        repoOrder.push(r.name);
      }
    }
    S.files.forEach((f) => {
      if (!byRepo.has(f.repo)) {
        byRepo.set(f.repo, []);
        repoOrder.push(f.repo);
      }
      if (!q || String(f.path).toLowerCase().includes(q) || String(f.old_path || '').toLowerCase().includes(q)) byRepo.get(f.repo).push(f);
    });
    const root = h('ul', { class: 'tree-list', role: 'tree' });
    let shown = 0;
    for (const repo of repoOrder) {
      const files = byRepo.get(repo);
      if (!files.length) continue;
      shown += files.length;
      const node = { dirs: new Map(), files: [] };
      for (const f of files) {
        const parts = String(f.path).split('/');
        let cur = node;
        for (const p of parts.slice(0, -1)) {
          if (!cur.dirs.has(p)) cur.dirs.set(p, { dirs: new Map(), files: [] });
          cur = cur.dirs.get(p);
        }
        cur.files.push(f);
      }
      const repoKey = `repo:${repo}`;
      const repoOpen = !S.treeCollapsed.has(repoKey);
      root.append(
        h(
          'li',
          { class: 'tree-repo', role: 'treeitem', 'aria-expanded': String(repoOpen) },
          h('button', { type: 'button', class: 'tree-row tree-repo-row', dataset: { act: 'tree-dir', key: repoKey } }, icon('chevron', 'tree-chevron'), h('span', { class: 'tree-label', text: repo })),
          repoOpen ? renderTreeNode(node, repoKey, 0) : null
        )
      );
    }
    if (!shown) root.append(h('li', { class: 'tree-empty muted', text: q ? 'No files match the filter.' : 'No changed files.' }));
    el.tree.replaceChildren(root);
  }

  function renderTreeNode(node, prefix, depth) {
    const ul = h('ul', { class: 'tree-list', role: 'group' });
    const dirs = [...node.dirs.entries()].sort((a, b) => a[0].localeCompare(b[0]));
    for (const [name, child] of dirs) {
      let label = name;
      let cur = child;
      while (cur.files.length === 0 && cur.dirs.size === 1) {
        const [n2, c2] = cur.dirs.entries().next().value;
        label += '/' + n2;
        cur = c2;
      }
      const key = `${prefix}/${label}`;
      const open = !S.treeCollapsed.has(key);
      ul.append(
        h(
          'li',
          { role: 'treeitem', 'aria-expanded': String(open) },
          h('button', { type: 'button', class: 'tree-row', style: { paddingLeft: `${8 + depth * 12}px` }, dataset: { act: 'tree-dir', key } }, icon('chevron', 'tree-chevron'), icon('folder', 'tree-folder'), h('span', { class: 'tree-label', text: label })),
          open ? renderTreeNode(cur, key, depth + 1) : null
        )
      );
    }
    const files = node.files.slice().sort((a, b) => String(a.path).localeCompare(String(b.path)));
    for (const f of files) {
      const name = String(f.path).split('/').pop();
      const st = f.status === 'binary' ? 'binary' : f.status;
      const count = fileComments(f).length;
      ul.append(
        h(
          'li',
          { role: 'treeitem' },
          h(
            'button',
            {
              type: 'button',
              class: 'tree-row tree-file' + (S.activeFile === f.id ? ' active' : '') + (isViewed(f) ? ' viewed' : ''),
              style: { paddingLeft: `${24 + depth * 12}px` },
              title: f.path,
              dataset: { act: 'goto', file: f._idx },
            },
            h('span', { class: 'tree-label', text: name }),
            count ? h('span', { class: 'tree-comments', title: plural(count, 'comment', 'comments') }, icon('comment'), String(count)) : null,
            isViewed(f) ? icon('check', 'tree-viewed') : null,
            icon(ICONS[st] ? st : 'modified', `tree-status status-${f.status}`)
          )
        )
      );
    }
    return ul;
  }

  // ---------- rendering: file ----------

  function diffstatBlocks(add, del) {
    const total = add + del;
    let g = 0;
    let r = 0;
    if (total > 0) {
      if (total < 5) {
        g = add;
        r = del;
      } else {
        g = Math.round((add / total) * 5);
        r = Math.min(5 - g, Math.round((del / total) * 5));
      }
    }
    const blocks = [];
    for (let i = 0; i < 5; i++) blocks.push(h('span', { class: 'diffstat-block ' + (i < g ? 'added' : i < g + r ? 'deleted' : 'neutral') }));
    return blocks;
  }

  function renderFile(f) {
    const node = buildFile(f);
    if (f._el && f._el.parentNode) f._el.replaceWith(node);
    else el.files.append(node);
    f._el = node;
    applyFocus(node);
  }

  function applyFocus(root) {
    if (!S.focus) return;
    const ta = [...root.querySelectorAll('textarea[data-bind]')].find((t) => t.dataset.bind === S.focus.bind && t.dataset.key === S.focus.key);
    if (!ta) return;
    const caret = S.focus.caret;
    S.focus = null;
    try {
      ta.focus({ preventScroll: true });
      const pos = caret != null ? caret : ta.value.length;
      ta.setSelectionRange(pos, pos);
      ta.scrollIntoView({ block: 'nearest' });
    } catch (e) {
      /* focus can fail on detached nodes */
    }
  }

  function findTextarea(bind, key) {
    return [...document.querySelectorAll('textarea[data-bind]')].find((t) => t.dataset.bind === bind && t.dataset.key === key) || null;
  }

  function buildFile(f) {
    const idx = f._idx;
    const viewed = isViewed(f);
    const collapsed = S.collapsed.has(f.id);
    const add = Number(f.additions) || 0;
    const del = Number(f.deletions) || 0;
    const pathNode =
      f.status === 'renamed' && f.old_path && f.old_path !== f.path
        ? h('span', { class: 'file-path' }, h('span', { class: 'old-path', text: f.old_path }), h('span', { class: 'rename-arrow', text: ' → ' }), h('span', { text: f.path }))
        : h('span', { class: 'file-path', text: f.path });

    const statusText = { added: 'Added', deleted: 'Deleted', renamed: 'Renamed', binary: 'Binary' }[f.status];
    const header = h(
      'div',
      { class: 'file-header' },
      h('button', { type: 'button', class: 'btn-octicon file-toggle', 'aria-expanded': String(!collapsed), 'aria-label': collapsed ? 'Expand file' : 'Collapse file', title: collapsed ? 'Expand file' : 'Collapse file', dataset: { act: 'toggle-file', file: idx } }, icon('chevron')),
      h(
        'div',
        { class: 'file-info' },
        h('span', { class: 'diffstat', title: `${add} additions & ${del} deletions` }, h('span', { class: 'text-add', text: `+${add}` }), h('span', { class: 'text-del', text: `−${del}` }), h('span', { class: 'diffstat-blocks' }, diffstatBlocks(add, del))),
        pathNode,
        statusText ? h('span', { class: `Label Label--${f.status}`, text: statusText }) : null,
        f.too_large ? h('span', { class: 'Label', text: 'Large' }) : null
      ),
      h(
        'div',
        { class: 'file-actions' },
        canExpand(f) && !collapsed
          ? h('button', { type: 'button', class: 'btn-octicon', title: 'Expand all', 'aria-label': 'Expand all lines', dataset: { act: 'expand-file', file: idx } }, icon('unfold'))
          : null,
        S.submitted ? null : h('button', { type: 'button', class: 'btn-octicon', title: 'Comment on this file', 'aria-label': 'Comment on this file', dataset: { act: 'file-comment', file: idx } }, icon('comment')),
        h(
          'label',
          { class: 'viewed-toggle' + (viewed ? ' checked' : '') },
          h('input', { type: 'checkbox', checked: viewed, disabled: S.submitted, dataset: { bind: 'viewed', file: idx } }),
          h('span', { text: 'Viewed' })
        )
      )
    );

    const root = h('section', { class: 'file' + (collapsed ? ' collapsed' : ''), id: `file-${idx}`, dataset: { fileId: f.id } }, header);
    if (collapsed) return root;

    const ctx = { byKey: new Map(), placed: new Set(), editorPlaced: false };
    const comments = fileComments(f).slice().sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
    for (const c of comments) {
      if (c.side === 'file') continue;
      const k = `${c.side}:${c.line}`;
      if (!ctx.byKey.has(k)) ctx.byKey.set(k, []);
      ctx.byKey.get(k).push(c);
    }

    const body = h('div', { class: 'file-body' });
    let content;
    if (!f._loaded) {
      content = h(
        'div',
        { class: 'diff-placeholder' },
        h('p', { text: f.status === 'binary' ? 'Binary file not shown.' : 'Large diffs are not rendered by default.' }),
        h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'load-diff', file: idx }, disabled: !!f._busy }, f._busy ? 'Loading…' : 'Load diff')
      );
    } else if (!(f.hunks || []).length) {
      const msg =
        f.status === 'binary'
          ? 'Binary file not shown.'
          : f.status === 'renamed'
            ? 'File renamed without changes.'
            : f.status === 'added'
              ? 'Empty file added.'
              : f.status === 'deleted'
                ? 'Empty file deleted.'
                : 'No changes to show.';
      content = h('div', { class: 'diff-placeholder' }, h('p', { text: msg }));
    } else {
      f._items = buildItems(f);
      content = h('div', { class: 'diff-scroll' }, viewMode() === 'split' ? buildSplit(f, ctx) : buildUnified(f, ctx));
    }

    const fileLevel = comments.filter((c) => c.side === 'file');
    const orphans = comments.filter((c) => c.side !== 'file' && !ctx.placed.has(c.id));
    const fileEd = S.newEditors.get(editorKey(f, 'file'));
    const lineEd = S.newEditors.get(editorKey(f, 'line'));
    const top = [];
    if (fileLevel.length || fileEd) {
      top.push(h('div', { class: 'thread file-thread' }, fileLevel.map((c) => commentNode(f, c, true)), fileEd ? editorNode(f, editorKey(f, 'file'), fileEd) : null));
    }
    if (orphans.length || (lineEd && !ctx.editorPlaced && f._loaded)) {
      top.push(
        h(
          'div',
          { class: 'thread orphan-thread' },
          h('div', { class: 'orphan-note muted', text: 'Comments on lines that are not shown in this diff' }),
          orphans.map((c) => commentNode(f, c, true)),
          lineEd && !ctx.editorPlaced && f._loaded ? editorNode(f, editorKey(f, 'line'), lineEd) : null
        )
      );
    }
    if (top.length) body.append(h('div', { class: 'file-comments' }, top));
    body.append(content);
    root.append(body);
    return root;
  }

  function numWidth(f) {
    let max = 1;
    for (const it of f._items || []) {
      if (it.kind !== 'line') continue;
      if (it.old != null && it.old > max) max = it.old;
      if (it.new != null && it.new > max) max = it.new;
    }
    return String(max).length;
  }

  function isSelected(f, item, side) {
    const ed = S.newEditors.get(editorKey(f, 'line'));
    if (!ed || ed.block !== item.block || ed.side !== side) return false;
    if (side === 'old' && item.type === 'add') return false;
    if (side === 'new' && item.type === 'del') return false;
    const n = side === 'old' ? item.old : item.new;
    return n != null && n >= ed.startLine && n <= ed.line;
  }

  function commentable(item) {
    return !S.submitted && item.kind === 'line' && item.type !== 'meta';
  }

  function numCell(f, k, item, side, n, sideParam) {
    const can = commentable(item) && n != null;
    return h('td', {
      class: 'blob-num' + (n == null ? ' blob-num-empty' : '') + (can ? ' js-pick' : ''),
      dataset: can ? { act: 'pick', file: f._idx, item: k, side: sideParam || null, num: n } : n != null ? { num: n } : null,
    });
  }

  function codeCell(f, k, item, html, marker, sideParam, cls) {
    const can = commentable(item);
    return h(
      'td',
      { class: 'blob-code ' + cls },
      can
        ? h('button', { type: 'button', class: 'add-line-comment', 'aria-label': 'Add a comment to this line', title: 'Add a comment to this line', dataset: { act: 'pick', file: f._idx, item: k, side: sideParam || null } }, icon('plus'))
        : null,
      h('span', { class: 'blob-marker', text: marker }),
      h('span', { class: 'blob-code-inner', html: html != null ? html : escapeHtml(item.text || '') })
    );
  }

  function gapCells(f, item, numSpan, textSpan) {
    const btns = [];
    if (item.expandable) {
      const g = item.g;
      const i = item.gap;
      const H = f.hunks.length;
      const mk = (dir, name, label) =>
        h('button', { type: 'button', class: 'expander', 'aria-label': label, title: label, dataset: { act: 'expand', file: f._idx, gap: i, dir }, disabled: !!f._busy }, icon(name));
      if (Number.isFinite(g.remaining) && g.remaining <= STEP) btns.push(mk('all', 'unfold', 'Expand all'));
      else {
        if (i > 0) btns.push(mk('down', 'down', 'Expand down'));
        if (i < H) btns.push(mk('up', 'up', 'Expand up'));
      }
    }
    return [
      h('td', { class: 'blob-num blob-num-hunk', colspan: numSpan }, h('div', { class: 'expanders' }, btns)),
      h('td', { class: 'blob-code blob-code-hunk', colspan: textSpan, text: item.header }),
    ];
  }

  function threadFor(f, side, n, ctx) {
    const nodes = [];
    const list = ctx.byKey.get(`${side}:${n}`);
    if (list) {
      for (const c of list) {
        ctx.placed.add(c.id);
        nodes.push(commentNode(f, c, c.start_line != null && c.start_line !== c.line));
      }
    }
    const key = editorKey(f, 'line');
    const ed = S.newEditors.get(key);
    if (ed && ed.side === side && ed.line === n && !ctx.editorPlaced) {
      ctx.editorPlaced = true;
      nodes.push(editorNode(f, key, ed));
    }
    return nodes;
  }

  function colgroup(widths) {
    return h('colgroup', null, widths.map((w) => h('col', w ? { style: { width: w } } : null)));
  }

  function buildUnified(f, ctx) {
    const digits = numWidth(f);
    const w = `max(calc(${digits}ch + 22px), var(--num-min, 0px))`;
    const tbody = h('tbody');
    const items = f._items;
    items.forEach((it, k) => {
      if (it.kind === 'gap') {
        tbody.append(h('tr', { class: 'hunk-row' }, gapCells(f, it, 2, 1)));
        return;
      }
      if (it.type === 'meta') {
        tbody.append(h('tr', { class: 'line-row meta' }, h('td', { class: 'blob-num', colspan: 2 }), h('td', { class: 'blob-code blob-code-meta', text: it.text })));
        return;
      }
      const cls = it.type === 'add' ? 'addition' : it.type === 'del' ? 'deletion' : 'context';
      const marker = it.type === 'add' ? '+' : it.type === 'del' ? '-' : ' ';
      const html = it.type === 'del' ? it.oldHtml : it.newHtml;
      const sel = isSelected(f, it, 'old') || isSelected(f, it, 'new');
      tbody.append(
        h(
          'tr',
          { class: `line-row ${cls}${sel ? ' selected' : ''}${it.expanded ? ' expanded' : ''}` },
          numCell(f, k, it, 'old', it.type === 'add' ? null : it.old, null),
          numCell(f, k, it, 'new', it.type === 'del' ? null : it.new, null),
          codeCell(f, k, it, html, marker, null, cls)
        )
      );
      const nodes = [];
      if (it.type !== 'add' && it.old != null) nodes.push(...threadFor(f, 'old', it.old, ctx));
      if (it.type !== 'del' && it.new != null) nodes.push(...threadFor(f, 'new', it.new, ctx));
      if (nodes.length) tbody.append(h('tr', { class: 'thread-row' }, h('td', { class: 'thread-cell', colspan: 3 }, h('div', { class: 'thread' }, nodes))));
    });
    return h('table', { class: 'diff-table diff-unified' }, colgroup([w, w, null]), tbody);
  }

  function splitRows(items) {
    const rows = [];
    let k = 0;
    while (k < items.length) {
      const it = items[k];
      if (it.kind === 'gap') {
        rows.push({ kind: 'gap', it });
        k++;
      } else if (it.type === 'meta') {
        rows.push({ kind: 'meta', it });
        k++;
      } else if (it.type === 'context') {
        rows.push({ kind: 'pair', left: it, right: it, lk: k, rk: k });
        k++;
      } else {
        const dels = [];
        const adds = [];
        while (k < items.length && items[k].kind === 'line' && items[k].type === 'del') dels.push(k++);
        while (k < items.length && items[k].kind === 'line' && items[k].type === 'add') adds.push(k++);
        const n = Math.max(dels.length, adds.length);
        for (let j = 0; j < n; j++) {
          rows.push({
            kind: 'pair',
            left: j < dels.length ? items[dels[j]] : null,
            right: j < adds.length ? items[adds[j]] : null,
            lk: j < dels.length ? dels[j] : null,
            rk: j < adds.length ? adds[j] : null,
          });
        }
      }
    }
    return rows;
  }

  function buildSplit(f, ctx) {
    const digits = numWidth(f);
    const w = `max(calc(${digits}ch + 22px), var(--num-min, 0px))`;
    const tbody = h('tbody');
    for (const row of splitRows(f._items)) {
      if (row.kind === 'gap') {
        tbody.append(h('tr', { class: 'hunk-row' }, gapCells(f, row.it, 1, 3)));
        continue;
      }
      if (row.kind === 'meta') {
        tbody.append(h('tr', { class: 'line-row meta' }, h('td', { class: 'blob-num' }), h('td', { class: 'blob-code blob-code-meta', colspan: 3, text: row.it.text })));
        continue;
      }
      const L = row.left;
      const R = row.right;
      const cells = [];
      if (L) {
        const cls = L.type === 'del' ? 'deletion' : 'context';
        const sel = isSelected(f, L, 'old');
        const lnum = numCell(f, row.lk, L, 'old', L.old, 'old');
        const lcode = codeCell(f, row.lk, L, L.oldHtml, L.type === 'del' ? '-' : ' ', 'old', cls);
        lnum.classList.add(cls);
        if (sel) {
          lnum.classList.add('selected');
          lcode.classList.add('selected');
        }
        cells.push(lnum, lcode);
      } else {
        cells.push(h('td', { class: 'blob-num empty-cell' }), h('td', { class: 'blob-code empty-cell' }));
      }
      if (R) {
        const cls = R.type === 'add' ? 'addition' : 'context';
        const sel = isSelected(f, R, 'new');
        const rnum = numCell(f, row.rk, R, 'new', R.new, 'new');
        const rcode = codeCell(f, row.rk, R, R.newHtml, R.type === 'add' ? '+' : ' ', 'new', cls);
        rnum.classList.add(cls);
        if (sel) {
          rnum.classList.add('selected');
          rcode.classList.add('selected');
        }
        cells.push(rnum, rcode);
      } else {
        cells.push(h('td', { class: 'blob-num empty-cell' }), h('td', { class: 'blob-code empty-cell' }));
      }
      const expanded = (L && L.expanded) || (R && R.expanded);
      tbody.append(h('tr', { class: 'line-row split' + (expanded ? ' expanded' : '') }, cells));
      const left = L && L.type !== 'add' && L.old != null ? threadFor(f, 'old', L.old, ctx) : [];
      const right = R && R.type !== 'del' && R.new != null ? threadFor(f, 'new', R.new, ctx) : [];
      if (left.length || right.length) {
        tbody.append(
          h(
            'tr',
            { class: 'thread-row' },
            h('td', { class: 'thread-cell' + (left.length ? '' : ' thread-empty'), colspan: 2 }, left.length ? h('div', { class: 'thread' }, left) : null),
            h('td', { class: 'thread-cell' + (right.length ? '' : ' thread-empty'), colspan: 2 }, right.length ? h('div', { class: 'thread' }, right) : null)
          )
        );
      }
    }
    return h('table', { class: 'diff-table diff-split' }, colgroup([w, null, w, null]), tbody);
  }

  function commentNode(f, c, showLabel) {
    const st = S.editing.get(c.id);
    if (st) return editorNode(f, c.id, st, c);
    const opts = markdownOpts(f, c.side, c.start_line, c.line);
    return h(
      'div',
      { class: 'review-comment', dataset: { commentId: c.id } },
      h(
        'div',
        { class: 'comment-head' },
        h('span', { class: 'avatar', 'aria-hidden': 'true', text: 'Y' }),
        h('strong', { class: 'author', text: 'You' }),
        h('span', { class: 'Label Label--pending', text: 'Pending' }),
        h('time', { class: 'muted comment-time', datetime: c.updated_at || c.created_at || '', title: c.updated_at || c.created_at || '', text: relTime(c.updated_at || c.created_at) }),
        S.submitted
          ? null
          : h(
              'span',
              { class: 'comment-actions' },
              h('button', { type: 'button', class: 'btn-octicon', 'aria-label': 'Edit comment', title: 'Edit', dataset: { act: 'edit-comment', file: f._idx, id: c.id } }, icon('pencil')),
              h('button', { type: 'button', class: 'btn-octicon btn-danger-icon', 'aria-label': 'Delete comment', title: 'Delete', dataset: { act: 'delete-comment', file: f._idx, id: c.id } }, icon('trash'))
            )
      ),
      showLabel ? h('div', { class: 'comment-range muted', text: lineLabel(c.side, c.start_line, c.line) }) : null,
      h('div', { class: 'markdown-body comment-body', html: renderMarkdown(c.body, opts) })
    );
  }

  function editorNode(f, key, st, existing) {
    const isEdit = !!existing;
    const bind = isEdit ? 'edit' : 'new';
    const side = isEdit ? existing.side : st.side;
    const start = isEdit ? existing.start_line : st.startLine;
    const end = isEdit ? existing.line : st.line;
    const tab = st.tab || 'write';
    const data = { file: f._idx, bind, key };
    const area =
      tab === 'write'
        ? h('textarea', { class: 'form-control comment-textarea', placeholder: 'Leave a comment', 'aria-label': lineLabel(side, start, end), dataset: { bind, key }, value: st.body })
        : h('div', { class: 'markdown-body md-preview', html: st.body.trim() ? renderMarkdown(st.body, markdownOpts(f, side, start, end)) : '<p class="muted">Nothing to preview</p>' });
    return h(
      'div',
      { class: 'comment-form' + (isEdit ? ' editing' : '') },
      h(
        'div',
        { class: 'md-tabs-row' },
        h(
          'div',
          { class: 'md-tabs', role: 'group', 'aria-label': 'Comment mode' },
          h('button', { type: 'button', class: 'md-tab' + (tab === 'write' ? ' selected' : ''), 'aria-pressed': String(tab === 'write'), dataset: Object.assign({ act: 'editor-tab', tab: 'write' }, data) }, 'Write'),
          h('button', { type: 'button', class: 'md-tab' + (tab === 'preview' ? ' selected' : ''), 'aria-pressed': String(tab === 'preview'), dataset: Object.assign({ act: 'editor-tab', tab: 'preview' }, data) }, 'Preview')
        ),
        !isEdit && side === 'new'
          ? h('button', { type: 'button', class: 'btn-octicon suggest-btn', title: 'Insert a suggestion', 'aria-label': 'Insert a suggestion', dataset: Object.assign({ act: 'insert-suggestion' }, data) }, icon('suggest'), h('span', { class: 'suggest-label', text: 'Insert suggestion' }))
          : null
      ),
      h('div', { class: 'comment-form-label muted', text: lineLabel(side, start, end) + (!isEdit && side !== 'file' && st.picks === 1 ? ' · shift-click or tap another line to select a range' : '') }),
      h('div', { class: 'md-body' }, area),
      h(
        'div',
        { class: 'form-actions' },
        h('button', { type: 'button', class: 'btn', dataset: Object.assign({ act: 'editor-cancel' }, data) }, 'Cancel'),
        h('button', { type: 'button', class: 'btn btn-primary', dataset: Object.assign({ act: 'editor-submit' }, data), disabled: !st.body.trim() }, isEdit ? 'Update comment' : 'Add review comment')
      )
    );
  }

  // ---------- events ----------

  function fileFrom(t) {
    const i = t.dataset.file;
    return i != null ? S.files[Number(i)] : null;
  }

  function onClick(e) {
    const t = e.target.closest('[data-act]');
    if (S.popoverOpen && !e.target.closest('.review-anchor')) {
      S.popoverOpen = false;
      renderPopover();
    }
    if (!t || t.disabled) return;
    const act = t.dataset.act;
    const f = fileFrom(t);
    switch (act) {
      case 'pick': {
        if (!f || !f._items) return;
        e.preventDefault();
        pickLine(f, f._items[Number(t.dataset.item)], t.dataset.side || null, e.shiftKey);
        break;
      }
      case 'expand':
        if (f) expandGap(f, Number(t.dataset.gap), t.dataset.dir);
        break;
      case 'expand-file':
        if (f) expandWholeFile(f);
        break;
      case 'load-diff':
        if (f) loadDiff(f);
        break;
      case 'toggle-file':
        if (!f) return;
        if (S.collapsed.has(f.id)) S.collapsed.delete(f.id);
        else S.collapsed.add(f.id);
        renderFile(f);
        break;
      case 'file-comment':
        if (f) openFileComment(f);
        break;
      case 'editor-tab': {
        const st = t.dataset.bind === 'edit' ? S.editing.get(t.dataset.key) : S.newEditors.get(t.dataset.key);
        if (!st || !f) return;
        st.tab = t.dataset.tab;
        if (st.tab === 'write') S.focus = { bind: t.dataset.bind, key: t.dataset.key };
        renderFile(f);
        if (st.tab === 'preview' && f._el) {
          const pv = [...f._el.querySelectorAll('[data-act="editor-tab"][data-tab="preview"]')].find((b) => b.dataset.key === t.dataset.key);
          if (pv) pv.focus();
        }
        break;
      }
      case 'editor-cancel': {
        if (!f) return;
        if (t.dataset.bind === 'edit') S.editing.delete(t.dataset.key);
        else {
          const ed = S.newEditors.get(t.dataset.key);
          if (ed && ed.body.trim() && !window.confirm('Are you sure you want to discard your unsaved changes?')) return;
          S.newEditors.delete(t.dataset.key);
        }
        renderFile(f);
        break;
      }
      case 'editor-submit':
        if (!f) return;
        if (t.dataset.bind === 'edit') updateComment(f, t.dataset.key);
        else addComment(f, t.dataset.key);
        break;
      case 'insert-suggestion':
        if (f) insertSuggestion(f, t.dataset.key);
        break;
      case 'edit-comment': {
        const c = S.draft.comments.find((x) => x.id === t.dataset.id);
        if (!c || !f || S.submitted) return;
        S.editing.set(c.id, { body: c.body, tab: 'write' });
        S.focus = { bind: 'edit', key: c.id };
        renderFile(f);
        break;
      }
      case 'delete-comment':
        if (f) deleteComment(f, t.dataset.id);
        break;
      case 'toggle-review':
        if (S.submitted) return;
        S.popoverOpen = !S.popoverOpen;
        S.popoverError = '';
        renderPopover();
        if (S.popoverOpen) {
          const first = el.popover.querySelector(mqMobile.matches ? '[data-act="close-review"]' : 'textarea');
          if (first) first.focus();
        }
        break;
      case 'close-review':
        S.popoverOpen = false;
        renderPopover();
        el.reviewBtn.focus();
        break;
      case 'review-tab': {
        S.popoverTab = t.dataset.tab;
        renderPopover();
        const tb = el.popover.querySelector(`[data-act="review-tab"][data-tab="${S.popoverTab}"]`);
        if (tb) tb.focus();
        break;
      }
      case 'submit-review':
        submitReview();
        break;
      case 'view':
        S.viewPref = t.dataset.view;
        writeLS(LS.view, S.viewPref);
        renderAll();
        break;
      case 'toggle-tree':
        if (mqMobile.matches) {
          setDrawer(!S.drawerOpen, true);
          break;
        }
        S.treeHidden = !S.treeHidden;
        el.layout.classList.toggle('tree-hidden', S.treeHidden);
        break;
      case 'close-drawer':
        setDrawer(false, true);
        break;
      case 'dismiss-hint':
        writeLS(LS.tapHint, true);
        t.closest('.touch-hint').remove();
        break;
      case 'tree-dir': {
        const key = t.dataset.key;
        if (S.treeCollapsed.has(key)) S.treeCollapsed.delete(key);
        else S.treeCollapsed.add(key);
        renderTree();
        break;
      }
      case 'goto':
        if (!f) return;
        S.activeFile = f.id;
        if (S.collapsed.has(f.id) && !isViewed(f)) {
          S.collapsed.delete(f.id);
          renderFile(f);
        }
        setDrawer(false, false);
        renderTree();
        f._el.scrollIntoView({ block: 'start' });
        break;
      case 'fixture-reset':
        writeLS(LS.draft, null);
        writeLS(LS.submitted, null);
        location.reload();
        break;
      case 'retry':
        load();
        break;
      default:
        break;
    }
  }

  function onInput(e) {
    const t = e.target;
    const bind = t.dataset && t.dataset.bind;
    if (!bind) return;
    if (bind === 'new') {
      const ed = S.newEditors.get(t.dataset.key);
      if (ed) ed.body = t.value;
    } else if (bind === 'edit') {
      const st = S.editing.get(t.dataset.key);
      if (st) st.body = t.value;
    } else if (bind === 'review-body') {
      S.draft.body = t.value;
      scheduleSave();
      return;
    } else if (bind === 'tree-filter') {
      S.treeFilter = t.value;
      renderTree();
      return;
    } else return;
    const form = t.closest('.comment-form');
    const btn = form && form.querySelector('[data-act="editor-submit"]');
    if (btn) btn.disabled = !t.value.trim();
  }

  function onChange(e) {
    const t = e.target;
    const bind = t.dataset && t.dataset.bind;
    if (bind === 'viewed') {
      const f = fileFrom(t);
      if (f) toggleViewed(f, t.checked);
    } else if (bind === 'verdict') {
      S.draft.verdict = t.value;
      S.popoverError = '';
      scheduleSave();
      refreshSubmitButton();
    } else if (bind === 'score') {
      S.draft.score = Number(t.value);
      S.popoverError = '';
      scheduleSave();
      refreshSubmitButton();
    }
  }

  function setDrawer(open, moveFocus) {
    S.drawerOpen = open;
    el.layout.classList.toggle('drawer-open', open);
    if (!moveFocus) return;
    const target = open ? el.sidebar.querySelector('.drawer-close') : document.querySelector('.files-btn');
    if (target) target.focus();
  }

  function onKeyDown(e) {
    if (e.key === 'Escape') {
      if (S.popoverOpen) {
        S.popoverOpen = false;
        renderPopover();
        el.reviewBtn.focus();
      } else if (S.drawerOpen) {
        setDrawer(false, true);
      }
      return;
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && e.target.matches && e.target.matches('textarea[data-bind]')) {
      e.preventDefault();
      if (e.target.dataset.bind === 'review-body') {
        submitReview();
        return;
      }
      const form = e.target.closest('.comment-form');
      const btn = form && form.querySelector('[data-act="editor-submit"]');
      if (btn && !btn.disabled) btn.click();
    }
  }

  function onModeChange() {
    if (!S.data) return;
    if (!mqMobile.matches && S.drawerOpen) {
      S.drawerOpen = false;
      el.layout.classList.remove('drawer-open');
    }
    if (viewMode() !== S.lastMode) renderAll();
    else observeToolbar();
  }

  function hasUnsaved() {
    if (S.submitted) return false;
    if (S.save.dirty || S.save.inflight) return true;
    for (const ed of S.newEditors.values()) if (ed.body.trim()) return true;
    for (const st of S.editing.values()) if (st.body.trim()) return true;
    return false;
  }

  // ---------- boot ----------

  function normalizeDraft(d) {
    const src = d && typeof d === 'object' ? d : {};
    return {
      verdict: ['approve', 'comment', 'request_changes'].includes(src.verdict) ? src.verdict : null,
      score: Number.isInteger(src.score) && src.score >= 1 && src.score <= 5 ? src.score : null,
      body: typeof src.body === 'string' ? src.body : '',
      comments: Array.isArray(src.comments) ? src.comments.filter((c) => c && typeof c === 'object').map((c) => Object.assign({}, c)) : [],
      viewed: Array.isArray(src.viewed) ? src.viewed.filter((x) => typeof x === 'string') : [],
    };
  }

  function init(data) {
    S.data = data || {};
    S.files = Array.isArray(S.data.files) ? S.data.files : [];
    S.byId = new Map();
    S.files.forEach((f, i) => {
      f._idx = i;
      f._ctx = new Map();
      f._ctxHtml = new Map();
      f._gaps = null;
      f._hl = null;
      f._total = null;
      f._busy = false;
      f.hunks = Array.isArray(f.hunks) ? f.hunks : [];
      f._loaded = !(f.too_large || (f.status === 'binary' && !f.hunks.length));
      S.byId.set(f.id, f);
    });
    S.draft = normalizeDraft(S.data.draft);
    S.submitted = !!S.data.submitted;
    S.alreadySubmitted = S.submitted;
    S.collapsed = new Set(S.draft.viewed.filter((id) => S.byId.has(id)));
    if (FIXTURE) S.save.state = 'local';
    else S.save.state = 'saved';
    document.title = `${S.data.title || 'Code review'} · Files changed`;
    renderAll();
  }

  async function load() {
    const app = document.getElementById('app');
    app.replaceChildren(h('div', { class: 'page-loading', text: 'Loading review…' }));
    try {
      let data;
      if (FIXTURE) {
        data = await api('GET', './assets/fixture.json');
        const saved = readLS(LS.draft);
        if (saved && typeof saved === 'object') data.draft = saved;
        if (readLS(LS.submitted)) data.submitted = true;
      } else {
        data = await api('GET', './api/review');
      }
      init(data);
    } catch (e) {
      app.replaceChildren(
        h(
          'div',
          { class: 'container' },
          h(
            'div',
            { class: 'flash flash-error load-error' },
            h('strong', { text: e.status === 404 ? 'This review link is not valid or the review server has stopped.' : 'Could not load the review.' }),
            h('div', { text: e.message }),
            h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'retry' } }, 'Try again')
          )
        )
      );
    }
  }

  document.addEventListener('click', onClick);
  document.addEventListener('input', onInput);
  document.addEventListener('change', onChange);
  document.addEventListener('keydown', onKeyDown);
  const listen = (mq) => (mq.addEventListener ? mq.addEventListener('change', onModeChange) : mq.addListener(onModeChange));
  listen(mqMobile);
  listen(mqWide);
  window.addEventListener('online', () => {
    if (S.save.dirty) flushSave();
  });
  window.addEventListener('beforeunload', (e) => {
    if (hasUnsaved()) {
      e.preventDefault();
      e.returnValue = '';
    }
  });

  load();
})();
