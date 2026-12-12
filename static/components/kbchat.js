/* kbchat.js — the knowledge-base chat core, shared by every chat surface.
 *
 * One core, two layouts:
 *   variant 'embed' — conversation list on the left, scope selectors on top
 *                     (the Home page card).
 *   variant 'dock'  — compact: conversation list in a slide-over drawer, a
 *                     removable "Context: <client>" chip (chat-dock.js, the
 *                     floating chat on every page).
 *
 * Both talk to the same backend (routers/chat.py): chat sessions for history,
 * POST /api/chat with stream:true, then /api/chat/progress/{id} for the live
 * "thinking" events and the final answer. Pi backend only.
 *
 * Answers are LLM/agent text and therefore untrusted: they reach the page only
 * through renderMarkdown() (safe-markdown.js). Everything else is escaped or
 * set with textContent.
 *
 *   const chat = initKbChat({
 *     mount: 'homeChat',          // element or id
 *     variant: 'embed',           // or 'dock'
 *     scopeClients: [{name}],     // or loadClients: true to fetch /api/clients
 *     me: {id},                   // with persist: true, the current conversation
 *     persist: true,              //   and scope are shared across pages/surfaces
 *     contextClient: 'Bosch',     // dock: page context, shown as a chip
 *     height: '520px',
 *     hint: 'Ctrl+K opens…',      // dock: a line under the empty-thread text
 *     onBusy: busy => {},         // a reply is pending / done
 *   });
 *   chat.newChat(); chat.focus(); chat.toggleHistory(); chat.setScope(name);
 *
 * Optional response field (chat control tools): actions: [{tool, summary, ok}]
 * on the /api/chat or /api/chat/progress answer, or on a stored ai message, is
 * shown as a ✓/✗ chip per action under the answer. Absent → nothing.
 */
(function () {
  const TOKEN_KEY = 'wk_token';
  const STATE_PREFIX = 'wk_chat_state:';        // + user id → {sessionId, scope}
  const CTX_DISMISSED = 'wk_chat_ctx_dismissed'; // sessionStorage: client chip removed
  const authHeaders = () => {
    const t = localStorage.getItem(TOKEN_KEY);
    return t ? { 'Authorization': 'Bearer ' + t } : {};
  };
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const md = a => (typeof renderMarkdown === 'function') ? renderMarkdown(a || '') : esc(a || '').replace(/\n/g, '<br>');

  function readState(key) {
    if (!key) return {};
    try { const v = JSON.parse(localStorage.getItem(key) || '{}'); return v && typeof v === 'object' ? v : {}; }
    catch (_) { return {}; }
  }
  function writeState(key, patch) {
    if (!key) return;
    try { localStorage.setItem(key, JSON.stringify(Object.assign(readState(key), patch))); } catch (_) {}
  }

  function injectStyles() {
    if (document.getElementById('kbc-styles')) return;
    const css = `
    .kbc { display: flex; border: 1px solid var(--c-line, #262626); border-radius: 10px; overflow: hidden; background: var(--c-bg2, #1a1a1a); position: relative; }
    .kbc-side { width: 210px; flex-shrink: 0; border-right: 1px solid #242424; display: flex; flex-direction: column; background: var(--c-bg3, #181818); }
    .kbc-new { margin: 0.6rem; background: var(--c-accenttint, #1a3a2e); border: 1px solid var(--c-accentline, #2d5a48); color: var(--c-accent, #4ec9b0); border-radius: 6px; padding: 0.45rem; font-size: 0.8rem; font-weight: 600; cursor: pointer; }
    .kbc-new:hover { background: var(--c-accenttint2, #1f4a38); }
    .kbc-sessions { flex: 1; overflow-y: auto; }
    .kbc-srow { display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; width: 100%; padding: 0.45rem 0.7rem; border: none; border-left: 2px solid transparent; background: none; cursor: pointer; font: inherit; font-size: 0.78rem; color: var(--c-text3, #bbb); text-align: left; }
    .kbc-srow:hover, .kbc-srow:focus-visible { background: var(--c-bg, #1e1e1e); outline: none; }
    .kbc-srow.active { border-left-color: var(--c-accent, #4ec9b0); background: var(--c-postint, #0d2a1a); color: var(--c-accent, #4ec9b0); }
    .kbc-stitle { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; }
    .kbc-sdate { font-size: 0.6rem; color: var(--c-faint2, #444); flex-shrink: 0; }
    .kbc-empty { font-size: 0.74rem; color: var(--c-faint2, #444); font-style: italic; padding: 0.5rem 0.7rem; }
    .kbc-main { flex: 1; display: flex; flex-direction: column; min-width: 0; }
    .kbc-scoperow { display: flex; align-items: center; gap: 0.5rem; padding: 0.5rem 0.8rem; border-bottom: 1px solid #242424; }
    .kbc-scoperow select { background: var(--c-ink, #111); border: 1px solid var(--c-line2, #333); color: var(--c-text, #d4d4d4); border-radius: 5px; font-size: 0.78rem; padding: 0.3rem 0.45rem; max-width: 240px; }
    .kbc-scoperow select.kbc-scope { flex: 1; min-width: 0; max-width: none; }
    .kbc-scoperow select.kbc-filter { flex-shrink: 0; }
    .kbc-scopehint { color: var(--c-muted2, #666); font-size: 0.74rem; }
    .kbc-thread { flex: 1; overflow-y: auto; padding: 0.9rem 1rem; display: flex; flex-direction: column; gap: 0.7rem; }
    .kbc-ph { color: var(--c-faint, #555); font-size: 0.85rem; font-style: italic; margin: auto; text-align: center; }
    .kbc-hint { display: block; margin-top: 0.5rem; font-size: 0.72rem; font-style: normal; color: var(--c-faint2, #444); }
    .kbc-wrap { display: flex; flex-direction: column; gap: 0.3rem; animation: kbcFade 0.2s ease; }
    .kbc-wrap.user { align-items: flex-end; } .kbc-wrap.ai { align-items: flex-start; }
    @keyframes kbcFade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
    .kbc-bubble { max-width: 80%; border-radius: 10px; padding: 0.55rem 0.8rem; font-size: 0.85rem; line-height: 1.55; overflow-wrap: anywhere; }
    .kbc-u { background: #243447; color: #dbeafe; white-space: pre-wrap; } .kbc-a { background: #202020; color: var(--c-text, #d4d4d4); }
    .kbc-think { color: var(--c-accent, #4ec9b0); font-size: 0.8rem; font-style: italic; padding: 0.3rem 0; }
    .kbc-a h1,.kbc-a h2,.kbc-a h3 { color: var(--c-bluehi, #9cdcfe); font-size: 0.9rem; margin: 0.5rem 0 0.25rem; }
    .kbc-a strong { color: var(--c-neutraly, #dcdcaa); } .kbc-a em { color: var(--c-orange, #ce9178); }
    .kbc-a ul,.kbc-a ol { padding-left: 1.4rem; margin: 0.3rem 0; } .kbc-a li { margin-bottom: 0.15rem; }
    .kbc-a p { margin: 0 0 0.4rem; } .kbc-a p:last-child { margin: 0; }
    .kbc-a a { color: var(--c-blue, #569cd6); } .kbc-a code { background: var(--c-ink, #111); padding: 0.1rem 0.3rem; border-radius: 3px; color: var(--c-orange, #ce9178); }
    .kbc-a pre { overflow-x: auto; max-width: 100%; }
    .kbc-srcs, .kbc-acts { display: flex; flex-wrap: wrap; gap: 0.3rem; max-width: 92%; }
    .kbc-pill { font-size: 0.64rem; color: var(--c-blue, #569cd6); border: 1px solid var(--c-blueline, #2a3a4a); border-radius: 9px; padding: 0.05rem 0.45rem; text-decoration: none; }
    .kbc-pill:hover { color: var(--c-text2, #ccc); border-color: var(--c-faint2, #444); }
    .kbc-act { display: inline-flex; align-items: center; gap: 0.3rem; font-size: 0.68rem; border-radius: 9px; padding: 0.1rem 0.5rem; border: 1px solid; }
    .kbc-act.ok { color: var(--c-accent, #4ec9b0); border-color: var(--c-accentline, #2d5a48); background: var(--c-postint, #0d2a1a); }
    .kbc-act.fail { color: var(--c-redhi, #f48771); border-color: #5a2d2d; background: var(--c-redtint, #2a1517); }
    .kbc-act b { font-weight: 700; }
    .kbc-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
    .kbc-err { max-width: 88%; border-radius: 10px; padding: 0.55rem 0.8rem; font-size: 0.82rem; line-height: 1.5; background: var(--c-redtint, #2a1517); border: 1px solid #5a2d2d; color: var(--c-text, #d4d4d4); }
    .kbc-err-btns { display: flex; gap: 0.4rem; margin-top: 0.45rem; flex-wrap: wrap; }
    .kbc-err-btns button { background: var(--c-ink, #111); border: 1px solid var(--c-line2, #333); color: var(--c-text, #d4d4d4); border-radius: 5px; padding: 0.2rem 0.6rem; font-size: 0.74rem; cursor: pointer; }
    .kbc-err-btns button:hover { border-color: var(--c-accent, #4ec9b0); }
    .kbc-chips { display: flex; flex-wrap: wrap; gap: 0.4rem; padding: 0.5rem 0.8rem 0; }
    .kbc-chip { background: var(--c-linefaint, #222); border: 1px solid var(--c-line2, #333); color: var(--c-bluehi, #9cdcfe); border-radius: 14px; padding: 0.2rem 0.65rem; font-size: 0.72rem; cursor: pointer; }
    .kbc-chip:hover { border-color: var(--c-accent, #4ec9b0); }
    .kbc-inputrow { display: flex; gap: 0.5rem; padding: 0.6rem 0.8rem 0.8rem; }
    .kbc-inputrow textarea { flex: 1; background: var(--c-ink, #111); border: 1px solid var(--c-line2, #333); border-radius: 6px; color: var(--c-text, #d4d4d4); font-family: inherit; font-size: 0.85rem; padding: 0.5rem 0.7rem; resize: none; max-height: 110px; }
    .kbc-inputrow textarea:focus { outline: none; border-color: var(--c-accent, #4ec9b0); }
    .kbc-send { background: var(--c-accent, #4ec9b0); color: var(--c-ink, #111); font-weight: 600; border: none; border-radius: 6px; padding: 0 1.1rem; font-size: 0.85rem; cursor: pointer; }
    .kbc-send:disabled { opacity: 0.5; cursor: default; }
    @media (max-width: 720px) { .kbc-side { display: none; } }

    /* ── dock layout ── */
    .kbc.kbc-dockv { border: none; border-radius: 0; height: 100%; }
    .kbc-dockv .kbc-bubble { max-width: 88%; }
    .kbc-dockv .kbc-scoperow { padding: 0.45rem 0.75rem; min-height: 2.4rem; }
    .kbc-dockv .kbc-thread { padding: 0.8rem 0.8rem; }
    .kbc-dockv .kbc-chips { flex-wrap: nowrap; overflow-x: auto; padding: 0.45rem 0.75rem 0.1rem; scrollbar-width: thin; }
    .kbc-dockv .kbc-chip { flex-shrink: 0; }
    .kbc-dockv .kbc-inputrow { padding: 0.5rem 0.75rem 0.75rem; }
    .kbc-ctx { display: inline-flex; align-items: center; gap: 0.3rem; max-width: 100%; min-width: 0; background: var(--c-bluetint, #1b2633); border: 1px solid var(--c-blueline, #2a3a4a); color: var(--c-bluehi, #9cdcfe); border-radius: 14px; padding: 0.12rem 0.25rem 0.12rem 0.6rem; font-size: 0.74rem; }
    .kbc-ctx[hidden] { display: none; }
    .kbc-ctx-l { color: var(--c-muted, #888); flex-shrink: 0; }
    .kbc-ctx-n { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 600; }
    .kbc-ctx-x { background: none; border: none; color: var(--c-muted, #888); cursor: pointer; font-size: 0.95rem; line-height: 1; padding: 0 0.3rem; border-radius: 50%; }
    .kbc-ctx-x:hover, .kbc-ctx-x:focus-visible { color: var(--c-text, #d4d4d4); background: var(--c-line2, #333); outline: none; }
    .kbc-scope[hidden] { display: none; }
    .kbc-drawer { position: absolute; inset: 0; z-index: 3; background: var(--c-bg3, #181818); display: flex; flex-direction: column; animation: kbcFade 0.15s ease; }
    .kbc-drawer[hidden] { display: none; }
    .kbc-drawerhead { display: flex; align-items: center; justify-content: space-between; padding: 0.5rem 0.75rem; border-bottom: 1px solid #242424; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--c-muted, #888); }
    .kbc-drawer .kbc-new { margin: 0; padding: 0.3rem 0.65rem; font-size: 0.74rem; text-transform: none; letter-spacing: 0; }
    .kbc-drawer .kbc-srow { padding: 0.6rem 0.8rem; font-size: 0.82rem; }
    `;
    const st = document.createElement('style'); st.id = 'kbc-styles'; st.textContent = css;
    document.head.appendChild(st);
  }

  const PLACEHOLDER = 'Ask anything about your clients, contacts, meetings &amp; research.';
  const placeholder = hint => `<div class="kbc-ph">${PLACEHOLDER}${hint ? `<span class="kbc-hint">${esc(hint)}</span>` : ''}</div>`;

  function embedMarkup(height) {
    return `
      <div class="kbc" style="height:${esc(height || '520px')}">
        <aside class="kbc-side" aria-label="Conversations">
          <button type="button" class="kbc-new">+ New chat</button>
          <div class="kbc-sessions"><div class="kbc-empty">Loading…</div></div>
        </aside>
        <div class="kbc-main">
          <div class="kbc-scoperow">
            <select class="kbc-filter" title="Filter which clients you can scope to" aria-label="Filter clients">
              <option value="all">All clients</option>
              <option value="mine">My clients</option>
              <option value="focus">★ My focus</option>
            </select>
            <select class="kbc-scope" aria-label="Chat scope"><option value="">All clients (whole knowledge base)</option></select>
          </div>
          <div class="kbc-thread" role="log" aria-live="polite"><div class="kbc-ph">${PLACEHOLDER}</div></div>
          <div class="kbc-chips"></div>
          <div class="kbc-inputrow">
            <textarea class="kbc-in" rows="1" aria-label="Message" placeholder="e.g. What did we last discuss with Bosch? Who should I follow up with?"></textarea>
            <button type="button" class="kbc-send">Send</button>
          </div>
        </div>
      </div>`;
  }

  function dockMarkup(hint) {
    return `
      <div class="kbc kbc-dockv">
        <div class="kbc-main">
          <div class="kbc-scoperow">
            <span class="kbc-ctx" hidden><span class="kbc-ctx-l">Context:</span><span class="kbc-ctx-n"></span><button type="button" class="kbc-ctx-x" aria-label="Remove client context" title="Ask about the whole knowledge base instead">×</button></span>
            <select class="kbc-scope" aria-label="Chat scope"><option value="">Whole knowledge base</option></select>
          </div>
          <div class="kbc-thread" role="log" aria-live="polite">${placeholder(hint)}</div>
          <div class="kbc-chips" aria-label="Quick prompts"></div>
          <div class="kbc-inputrow">
            <textarea class="kbc-in" rows="1" aria-label="Message" placeholder="Ask about clients, contacts, meetings…"></textarea>
            <button type="button" class="kbc-send">Send</button>
          </div>
        </div>
        <div class="kbc-drawer" hidden role="region" aria-label="Conversation history">
          <div class="kbc-drawerhead"><span>Conversations</span><button type="button" class="kbc-new">+ New chat</button></div>
          <div class="kbc-sessions"><div class="kbc-empty">Loading…</div></div>
        </div>
      </div>`;
  }

  window.initKbChat = function (opts) {
    opts = opts || {};
    injectStyles();
    const root = typeof opts.mount === 'string' ? document.getElementById(opts.mount) : opts.mount;
    if (!root) return null;
    const dock = opts.variant === 'dock';
    const me = opts.me || null;
    const stateKey = opts.persist && me && me.id != null ? STATE_PREFIX + me.id : null;
    let allClients = (opts.scopeClients || []).filter(c => c && c.name);
    const metaOf = c => { let m = c.metadata; if (typeof m === 'string') { try { m = JSON.parse(m || '{}'); } catch (_) { m = {}; } } return m || {}; };
    const isMine = c => { if (!me) return false; if (c.created_by === me.id) return true; const o = metaOf(c).owner_ids || []; return Array.isArray(o) && o.map(Number).includes(me.id); };
    const isFocus = c => { if (!me) return false; const f = metaOf(c).focus_user_ids || []; return Array.isArray(f) && f.map(Number).includes(me.id); };

    root.innerHTML = dock ? dockMarkup(opts.hint) : embedMarkup(opts.height);

    const q = sel => root.querySelector(sel);
    const sessionsEl = q('.kbc-sessions'), threadEl = q('.kbc-thread'), chipsEl = q('.kbc-chips');
    const inputEl = q('.kbc-in'), sendEl = q('.kbc-send'), scopeEl = q('.kbc-scope'), filterEl = q('.kbc-filter');
    const ctxEl = q('.kbc-ctx'), drawerEl = q('.kbc-drawer');
    // scope: what the next message is scoped to. userScope: the last scope the
    // user chose — the only one remembered across pages (a page's context
    // client applies to that page alone).
    let sessionId = null, scope = '', userScope = '', busy = false;
    const contextClient = (opts.contextClient || '').trim();

    const setBusy = b => { busy = b; sendEl.disabled = b; if (typeof opts.onBusy === 'function') { try { opts.onBusy(b); } catch (_) {} } };
    const remember = () => writeState(stateKey, { sessionId, scope: userScope });

    // ── scope ──────────────────────────────────────────────────────────
    // The scope select: apply the filter (embed: all | mine | focus) and list
    // the caller's focus clients first, then alphabetical.
    function renderScopeOptions() {
      const f = filterEl ? filterEl.value : 'all';
      let list = allClients.slice();
      if (f === 'mine') list = list.filter(isMine);
      else if (f === 'focus') list = list.filter(isFocus);
      list.sort((a, b) => { const fa = isFocus(a) ? 0 : 1, fb = isFocus(b) ? 0 : 1; return fa - fb || String(a.name).localeCompare(String(b.name)); });
      const cur = scope;
      scopeEl.innerHTML = `<option value="">${dock ? 'Whole knowledge base' : 'All clients (whole knowledge base)'}</option>` +
        list.map(c => `<option value="${esc(c.name)}">${isFocus(c) ? '★ ' : ''}${esc(c.name)}</option>`).join('');
      if (cur && ![...scopeEl.options].some(o => o.value === cur)) {
        // keep a scope that is not in the (filtered) list selectable, e.g. a
        // session's client or the page context
        if (dock || f === 'all') { const o = document.createElement('option'); o.value = cur; o.textContent = cur; scopeEl.appendChild(o); }
        else scope = '';
      }
      scopeEl.value = scope;
    }
    // Dock: a chosen client shows as a removable chip instead of the select.
    function renderScope() {
      if (!dock) { renderScopeOptions(); return; }
      if (scope) {
        ctxEl.hidden = false; scopeEl.hidden = true;
        ctxEl.querySelector('.kbc-ctx-n').textContent = scope;
        ctxEl.title = 'Answers focus on ' + scope;
      } else {
        ctxEl.hidden = true; scopeEl.hidden = false;
        renderScopeOptions();
      }
    }
    function setScope(name, { user = true } = {}) {
      scope = (name || '').trim();
      renderScope(); renderChips();
      if (user) { userScope = scope; remember(); }
    }

    const scrollBottom = () => { threadEl.scrollTop = threadEl.scrollHeight; };
    const clearThread = () => { threadEl.innerHTML = placeholder(opts.hint); };

    function chipSet() {
      const who = scope || 'this client';
      if (!scope && dock) {
        return [
          ['📅 Who to contact', 'Who should I contact today, and why?'],
          ['🧭 Open follow-ups', 'Which follow-ups and tasks are open across my clients?'],
          ['📰 What changed', 'What is new across my clients this week?'],
        ];
      }
      return [
        ['📋 Meeting prep', `Prepare a concise meeting briefing for ${who}: recent activity, open topics, and what I should raise.`],
        ['🏢 Business model', `Summarize ${who}'s core business model and main revenue drivers.`],
        ['🎯 Pain points', `What are the likely pain points and priorities at ${who}, and how could we help?`],
        ['✍ Talking points', `Give me 3 talking points for my next conversation with ${who}.`],
        ['❓ Quiz me', `Ask me 3 questions to check how well I know ${who}.`],
      ];
    }
    function renderChips() {
      const set = chipSet();
      chipsEl.innerHTML = set.map((c, i) => `<button type="button" class="kbc-chip" data-i="${i}">${esc(c[0])}</button>`).join('');
      chipsEl.querySelectorAll('.kbc-chip').forEach(b => b.addEventListener('click', () => { if (busy) return; inputEl.value = set[+b.dataset.i][1]; send(); }));
    }

    // ── history ────────────────────────────────────────────────────────
    function relDate(iso) {
      const diff = (Date.now() - new Date(iso)) / 1000;
      if (diff < 60) return 'now'; if (diff < 3600) return Math.floor(diff / 60) + 'm';
      if (diff < 86400) return Math.floor(diff / 3600) + 'h';
      return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    }
    async function loadSessions() {
      try {
        const r = await fetch('/api/chat/sessions', { headers: authHeaders() });
        if (!r.ok) { if (!sessionsEl.querySelector('.kbc-srow')) sessionsEl.innerHTML = '<div class="kbc-empty">Conversations unavailable</div>'; return; }
        renderSessions((await r.json()).sessions || []);
      } catch (_) {}
    }
    function renderSessions(sessions) {
      // a failed first turn leaves an empty session behind; list only the
      // ones with messages (and the current one)
      sessions = sessions.filter(s => s.id === sessionId || s.message_count == null || s.message_count > 0);
      if (!sessions.length) { sessionsEl.innerHTML = '<div class="kbc-empty">No conversations yet</div>'; return; }
      sessionsEl.innerHTML = sessions.map(s =>
        `<button type="button" class="kbc-srow${s.id === sessionId ? ' active' : ''}" data-id="${esc(s.id)}"${s.id === sessionId ? ' aria-current="true"' : ''}>
           <span class="kbc-stitle">${esc(s.title)}</span><span class="kbc-sdate">${esc(relDate(s.updated_at))}</span></button>`).join('');
      sessionsEl.querySelectorAll('.kbc-srow').forEach(row => row.addEventListener('click', () => {
        openSession(+row.dataset.id);
        if (dock) closeHistory(true);
      }));
    }
    // restore: reopen the remembered conversation without touching the scope
    // (the page context wins over the session's own client).
    async function openSession(id, { restore = false } = {}) {
      if (id === sessionId && !restore) return;
      try {
        const r = await fetch('/api/chat/sessions/' + id, { headers: authHeaders() });
        if (!r.ok) { if (restore) { sessionId = null; remember(); } return; }
        const s = await r.json();
        sessionId = id; clearThread();
        for (const m of (s.messages || [])) {
          if (m.role === 'user') appendUser(m.content, false);
          else if (m.role === 'ai') appendAI(m.content, m.sources || [], m.actions);
        }
        if (!restore) {
          scope = userScope = s.client_name || '';
          if (scope && filterEl) filterEl.value = 'all';
          renderScope(); renderChips();
        }
        remember();
        scrollBottom();
        loadSessions();
      } catch (_) {}
    }

    // ── messages ───────────────────────────────────────────────────────
    function appendUser(text, scroll = true) {
      threadEl.querySelector('.kbc-ph')?.remove();
      const w = document.createElement('div'); w.className = 'kbc-wrap user';
      w.innerHTML = `<div class="kbc-bubble kbc-u">${esc(text)}</div>`;
      threadEl.appendChild(w); if (scroll) scrollBottom(); return w;
    }
    function appendThinking() {
      threadEl.querySelector('.kbc-ph')?.remove();
      const w = document.createElement('div'); w.className = 'kbc-wrap ai';
      w.innerHTML = `<div class="kbc-think" role="status">Thinking…</div>`;
      threadEl.appendChild(w); scrollBottom(); return w;
    }
    function pills(sources) {
      if (!Array.isArray(sources) || !sources.length) return '';
      const seen = new Set();
      const safeUrl = u => /^(https?:\/\/|\/(?!\/))/i.test(String(u || '').trim());
      const items = sources.filter(s => { if (!s) return false; const k = (s.url || s.title || '').trim(); if (!k || seen.has(k)) return false; seen.add(k); return true; })
        .map(s => s.url && safeUrl(s.url)
          ? `<a class="kbc-pill" href="${esc(String(s.url).trim())}"${/^https?:/i.test(s.url) ? ' target="_blank" rel="noopener noreferrer"' : ''} title="${esc(s.snippet || s.url)}">↗ ${esc(s.title || s.type || 'source')}</a>`
          : `<span class="kbc-pill" title="${esc(s.snippet || '')}">${esc(s.title || s.type || 'source')}</span>`);
      return items.length ? `<div class="kbc-srcs" aria-label="Sources">${items.join('')}</div>` : '';
    }
    // Chat control tools report what they did; one ✓/✗ chip per action.
    function actionChips(actions) {
      if (!Array.isArray(actions)) return '';
      const items = actions.filter(a => a && typeof a === 'object' && (a.summary || a.tool)).map(a => {
        const ok = a.ok === true;
        return `<span class="kbc-act ${ok ? 'ok' : 'fail'}" title="${esc(a.tool || '')}"><b aria-hidden="true">${ok ? '✓' : '✗'}</b><span class="kbc-sr">${ok ? 'Done: ' : 'Failed: '}</span>${esc(a.summary || a.tool)}</span>`;
      });
      return items.length ? `<div class="kbc-acts" aria-label="Actions taken">${items.join('')}</div>` : '';
    }
    // External links in an answer open in a new tab. The bubble's HTML came
    // out of renderMarkdown() (sanitised); this only adjusts attributes.
    function tuneLinks(el) {
      el.querySelectorAll('a[href]').forEach(a => {
        let u; try { u = new URL(a.getAttribute('href'), location.href); } catch (_) { return; }
        if (u.origin !== location.origin) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
      });
    }
    function replaceAI(w, answer, sources, actions) {
      w.innerHTML = `<div class="kbc-bubble kbc-a">${md(answer)}</div>${actionChips(actions)}${pills(sources)}`;
      tuneLinks(w.firstElementChild);
      scrollBottom();
    }
    function appendAI(answer, sources, actions) {
      threadEl.querySelector('.kbc-ph')?.remove();
      const w = document.createElement('div'); w.className = 'kbc-wrap ai';
      replaceAI(w, answer, sources, actions); threadEl.appendChild(w);
    }
    function renderEvents(w, events) {
      const recent = (events || []).slice(-5);
      if (!recent.length) return;
      w.innerHTML = '<div class="kbc-think" role="status" style="text-align:left">' + recent.map((e, i) =>
        `<div style="color:${i === recent.length - 1 ? '#4ec9b0' : '#555'}">${i === recent.length - 1 ? '▸' : '✓'} ${esc(e)}</div>`).join('') + '</div>';
      scrollBottom();
    }

    // A failed turn: a plain-text notice (never markdown) with Retry, and a
    // "Connect a model" button when the workspace has no model yet.
    async function explainFailure(status) {
      if (status === 401) return { text: 'Your sign-in has expired. Reload the page and sign in again.' };
      if (status === 429) return { text: 'That was a lot of questions in a short time. Wait a minute, then try again.', retry: true };
      if (status === 0) return { text: 'Could not reach the server. Check your connection and try again.', retry: true };
      let st = null;
      try { const r = await fetch('/api/org/setup/status', { headers: authHeaders(), cache: 'no-store' }); if (r.ok) st = await r.json(); } catch (_) {}
      if (st && st.llm_ready === false) {
        return st.is_admin && typeof window.buzzowlOpenLlmSetup === 'function'
          ? { text: 'No AI model is connected to this workspace yet, so the assistant cannot answer.', connect: true, retry: true }
          : { text: 'No AI model is connected to this workspace yet, so the assistant cannot answer. Ask a workspace admin to connect one.', retry: true };
      }
      return { text: 'The assistant is not available right now: the agent service did not answer. Try again in a moment.', retry: true };
    }
    async function showFailure(w, status, text) {
      const f = await explainFailure(status);
      w.innerHTML = '';
      const box = document.createElement('div'); box.className = 'kbc-err'; box.setAttribute('role', 'alert');
      box.textContent = f.text;
      const btns = document.createElement('div'); btns.className = 'kbc-err-btns';
      if (f.retry && text) {
        const b = document.createElement('button'); b.type = 'button'; b.textContent = '↻ Retry';
        b.addEventListener('click', () => { if (busy) return; w.remove(); send(text, { retry: true }); });
        btns.appendChild(b);
      }
      if (f.connect) {
        const b = document.createElement('button'); b.type = 'button'; b.textContent = 'Connect a model';
        b.addEventListener('click', () => window.buzzowlOpenLlmSetup());
        btns.appendChild(b);
      }
      if (btns.children.length) box.appendChild(btns);
      w.appendChild(box); scrollBottom();
    }

    async function poll(chatId, w, text) {
      for (let i = 0; i < 150; i++) {
        await new Promise(r => setTimeout(r, 1000));
        let d;
        try {
          const r = await fetch('/api/chat/progress/' + encodeURIComponent(chatId), { headers: authHeaders() });
          if (!r.ok) { await showFailure(w, r.status === 401 ? 401 : 503, text); return; }
          d = await r.json();
        } catch (_) { continue; }
        if (d.status === 'done' || d.status === 'failed') { replaceAI(w, d.answer || '_(no answer)_', d.sources || [], d.actions); return; }
        renderEvents(w, d.events);
      }
      replaceAI(w, '_(chat timed out — retry)_', []);
    }

    async function send(preset, { retry = false } = {}) {
      const text = (typeof preset === 'string' ? preset : inputEl.value).trim(); if (!text || busy) return;
      if (typeof preset !== 'string') { inputEl.value = ''; inputEl.style.height = ''; }
      setBusy(true);
      if (!retry) appendUser(text);
      const w = appendThinking();
      try {
        if (!sessionId) {
          try {
            const r = await fetch('/api/chat/sessions', { method: 'POST', headers: { 'Content-Type': 'application/json', ...authHeaders() }, body: JSON.stringify({ client_name: scope || null }) });
            if (r.ok) { sessionId = (await r.json()).id; remember(); }
          } catch (_) {}
        }
        let r;
        try {
          r = await fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json', ...authHeaders() },
            body: JSON.stringify({ message: text, client_name: scope || null, session_id: sessionId || null, backend: 'pi', stream: true }) });
        } catch (_) { await showFailure(w, 0, text); return; }
        if (!r.ok) { await showFailure(w, r.status, text); return; }
        let d; try { d = await r.json(); } catch (_) { await showFailure(w, 502, text); return; }
        if (d.chat_id) await poll(d.chat_id, w, text);
        else replaceAI(w, d.answer || '_(no answer)_', d.sources || [], d.actions);
      } finally {
        setBusy(false);
        if (root.contains(document.activeElement) || document.activeElement === document.body) inputEl.focus();
        loadSessions();
      }
    }

    function newChat() {
      sessionId = null;
      // a new chat starts from the page context (dock) or the whole base
      scope = dock && contextClient && !ctxDismissed() ? contextClient : '';
      userScope = '';
      if (filterEl) filterEl.value = 'all';
      renderScope(); clearThread(); renderChips(); remember(); loadSessions();
      inputEl.focus();
    }

    // ── dock drawer + context chip ─────────────────────────────────────
    const ctxDismissed = () => { try { return sessionStorage.getItem(CTX_DISMISSED) === contextClient; } catch (_) { return false; } };
    function openHistory() {
      if (!drawerEl) return;
      drawerEl.hidden = false; loadSessions();
      (sessionsEl.querySelector('.kbc-srow.active') || sessionsEl.querySelector('.kbc-srow') || drawerEl.querySelector('.kbc-new')).focus();
      if (typeof opts.onHistory === 'function') opts.onHistory(true);
    }
    function closeHistory(focusInput) {
      if (!drawerEl || drawerEl.hidden) return false;
      drawerEl.hidden = true;
      if (typeof opts.onHistory === 'function') opts.onHistory(false);
      if (focusInput) inputEl.focus();
      return true;
    }

    sendEl.addEventListener('click', () => send());
    inputEl.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
    inputEl.addEventListener('input', () => { inputEl.style.height = ''; inputEl.style.height = Math.min(inputEl.scrollHeight, 110) + 'px'; });
    scopeEl.addEventListener('change', () => setScope(scopeEl.value));
    if (filterEl) filterEl.addEventListener('change', () => { renderScopeOptions(); scope = userScope = scopeEl.value; renderChips(); remember(); });
    root.querySelectorAll('.kbc-new').forEach(b => b.addEventListener('click', () => { closeHistory(); newChat(); }));
    if (ctxEl) ctxEl.querySelector('.kbc-ctx-x').addEventListener('click', () => {
      if (contextClient && scope === contextClient) { try { sessionStorage.setItem(CTX_DISMISSED, contextClient); } catch (_) {} }
      setScope(''); scopeEl.focus();
    });

    // ── start ──────────────────────────────────────────────────────────
    const saved = readState(stateKey);
    if (typeof saved.scope === 'string') scope = userScope = saved.scope;
    if (dock && contextClient && !ctxDismissed()) scope = contextClient;
    renderScope();
    renderChips();
    if (saved.sessionId) openSession(+saved.sessionId, { restore: true }); else loadSessions();
    if (opts.loadClients && !allClients.length) {
      fetch('/api/clients', { headers: authHeaders() }).then(r => r.ok ? r.json() : null).then(d => {
        if (!d) return;
        allClients = (d.clients || d || []).filter(c => c && c.name);
        renderScope();
      }).catch(() => {});
    }

    return {
      newChat, setScope, openSession,
      focus: () => inputEl.focus(),
      toggleHistory: () => { if (!closeHistory(true)) openHistory(); },
      openHistory, closeHistory,
      isHistoryOpen: () => !!drawerEl && !drawerEl.hidden,
      get busy() { return busy; },
      get scope() { return scope; },
      get sessionId() { return sessionId; },
    };
  };
})();
