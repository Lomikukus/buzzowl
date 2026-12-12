/* chat-dock.js — the knowledge-base chat as a floating bubble on every page.
 *
 * Loaded by navbar.js, so every signed-in page gets it. A round launcher sits
 * bottom-right; it opens a panel (≈400×600, full screen below 640px wide) that
 * runs the same chat core as the Home card (kbchat.js, variant 'dock').
 *
 *   - Ctrl/Cmd+K toggles it; "/" opens it when you are not typing somewhere.
 *   - Esc or × closes it; Tab stays inside the open panel.
 *   - Open/closed and the current conversation survive page navigation
 *     (localStorage; the conversation is shared with the Home chat).
 *   - On a client or contact page the chat is scoped to that client and shows
 *     a removable "Context: <client>" chip. Other pages can set
 *     window.wkChatContext = { client: 'Name' } before DOMContentLoaded.
 *
 * Not shown on pages that already embed the full chat (Home, /knowledge) or
 * that opt out with <body data-no-chat-dock>, nor when nobody is signed in.
 * Its dependencies (marked, DOMPurify, safe-markdown.js, kbchat.js) are
 * loaded on first open if the page does not have them.
 */
(function () {
  'use strict';
  if (window.__wkChatDock) return;
  window.__wkChatDock = true;

  const OPEN_KEY = 'wk_chat_dock_open';
  const NARROW = '(max-width: 639.98px)';
  const DEPS = [
    { ok: () => typeof window.marked !== 'undefined', src: '/static/vendor/marked.min.js', integrity: 'sha256-Pn59f+s+XVjLbIBPaKtcJMx+XrYnD9bly7kSRzkhfQw=' },
    { ok: () => typeof window.DOMPurify !== 'undefined', src: '/static/vendor/purify.min.js', integrity: 'sha256-9ppGAiqx9T6WnI67ypgXLImVeFqbO+cupKEtJbGhv2c=' },
    { ok: () => typeof window.renderMarkdown === 'function', src: '/static/components/safe-markdown.js?v=20261201a' },
    { ok: () => typeof window.initKbChat === 'function', src: '/static/components/kbchat.js?v=20261212a' },
  ];
  const token = () => { try { return localStorage.getItem('wk_token'); } catch (_) { return null; } };
  const authHeaders = () => { const t = token(); return t ? { 'Authorization': 'Bearer ' + t } : {}; };
  const isNarrow = () => window.matchMedia(NARROW).matches;

  function injectStyles() {
    if (document.getElementById('wk-dock-style')) return;
    const s = document.createElement('style');
    s.id = 'wk-dock-style';
    // z-index: the launcher (90) stays under page drawers, modals and toasts
    // (100+); the open panel (450) sits above page content and the nav menus
    // but under the feedback overlay (500) and the setup dialog (600).
    s.textContent = `
      #wk-dock-launcher {
        position: fixed; right: 20px; bottom: calc(20px + var(--wk-dock-offset, 0px)); z-index: 90;
        width: 54px; height: 54px; border-radius: 50%; border: 1px solid var(--c-accentline, #2d5a48);
        background: var(--c-accent, #4ec9b0); color: var(--c-ink, #111); cursor: pointer;
        display: flex; align-items: center; justify-content: center; padding: 0;
        box-shadow: 0 6px 20px rgba(0,0,0,0.45), 0 1px 3px rgba(0,0,0,0.4);
        transition: transform 0.15s ease, box-shadow 0.15s ease, bottom 0.2s ease;
      }
      #wk-dock-launcher:hover { transform: translateY(-2px); box-shadow: 0 9px 24px rgba(0,0,0,0.5); }
      #wk-dock-launcher:focus-visible { outline: 3px solid var(--c-bluehi, #9cdcfe); outline-offset: 3px; }
      #wk-dock-launcher svg { width: 26px; height: 26px; display: block; }
      #wk-dock-launcher .wk-dock-ic-close { display: none; }
      #wk-dock-launcher[aria-expanded="true"] { z-index: 451; }
      #wk-dock-launcher[aria-expanded="true"] .wk-dock-ic-chat { display: none; }
      #wk-dock-launcher[aria-expanded="true"] .wk-dock-ic-close { display: block; }
      #wk-dock-launcher .wk-dock-dot {
        position: absolute; top: 3px; right: 3px; width: 11px; height: 11px; border-radius: 50%;
        background: var(--c-orange, #ce9178); border: 2px solid var(--c-bg, #1e1e1e); display: none;
        animation: wkDockPulse 1.2s ease-in-out infinite;
      }
      #wk-dock-launcher.busy .wk-dock-dot { display: block; }
      @keyframes wkDockPulse { 50% { opacity: 0.35; } }

      #wk-dock-panel {
        position: fixed; right: 20px; bottom: calc(86px + var(--wk-dock-offset, 0px)); z-index: 450;
        width: 400px; height: 600px; max-height: calc(100vh - 110px - var(--wk-dock-offset, 0px)); max-width: calc(100vw - 40px);
        display: flex; flex-direction: column; overflow: hidden;
        background: var(--c-bg2, #1a1a1a); color: var(--c-text, #d4d4d4);
        border: 1px solid var(--c-line2, #333); border-radius: 14px;
        box-shadow: 0 18px 50px rgba(0,0,0,0.55), 0 2px 8px rgba(0,0,0,0.4);
        font-family: var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif); font-size: 14px; line-height: 1.5;
        transform-origin: bottom right; animation: wkDockIn 0.16s ease-out;
      }
      #wk-dock-panel[hidden] { display: none; }
      @keyframes wkDockIn { from { opacity: 0; transform: translateY(8px) scale(0.98); } to { opacity: 1; transform: none; } }
      #wk-dock-panel *, #wk-dock-panel *::before, #wk-dock-panel *::after { box-sizing: border-box; }
      .wk-dock-head {
        display: flex; align-items: center; gap: 0.25rem; padding: 0.55rem 0.5rem 0.55rem 0.9rem;
        background: var(--c-bg3, #181818); border-bottom: 1px solid var(--c-line, #262626); flex-shrink: 0;
      }
      .wk-dock-title { flex: 1; min-width: 0; margin: 0; font-size: 0.86rem; font-weight: 700; color: var(--c-text, #d4d4d4);
        white-space: nowrap; overflow: hidden; text-overflow: ellipsis; display: flex; align-items: center; gap: 0.45rem; }
      .wk-dock-title::before { content: ''; width: 8px; height: 8px; border-radius: 50%; background: var(--c-accent, #4ec9b0); flex-shrink: 0; }
      .wk-dock-btn {
        background: none; border: 1px solid transparent; color: var(--c-muted, #888); cursor: pointer;
        width: 32px; height: 32px; border-radius: 7px; display: inline-flex; align-items: center; justify-content: center;
        font-size: 1rem; line-height: 1; padding: 0; text-decoration: none; flex-shrink: 0;
      }
      .wk-dock-btn svg { width: 17px; height: 17px; }
      .wk-dock-btn:hover { color: var(--c-text, #d4d4d4); background: var(--c-bg, #1e1e1e); border-color: var(--c-line2, #333); }
      .wk-dock-btn:focus-visible { outline: 2px solid var(--c-bluehi, #9cdcfe); outline-offset: 1px; color: var(--c-text, #d4d4d4); }
      .wk-dock-btn[aria-expanded="true"] { color: var(--c-accent, #4ec9b0); background: var(--c-bg, #1e1e1e); }
      .wk-dock-body { flex: 1; min-height: 0; display: flex; }
      .wk-dock-body > div { flex: 1; min-width: 0; }
      .wk-dock-loading { margin: auto; color: var(--c-faint, #555); font-size: 0.85rem; font-style: italic; }

      @media (max-width: 639.98px) {
        #wk-dock-launcher { right: 14px; bottom: calc(14px + var(--wk-dock-offset, 0px)); }
        #wk-dock-panel { inset: 0; width: auto; height: auto; max-height: none; max-width: none; border-radius: 0; border: none; animation: none; }
        #wk-dock-launcher[aria-expanded="true"] { display: none; }
        html.wk-dock-lock, html.wk-dock-lock body { overflow: hidden !important; }
      }
      @media (prefers-reduced-motion: reduce) {
        #wk-dock-panel, #wk-dock-launcher, #wk-dock-launcher .wk-dock-dot { animation: none; transition: none; }
      }
      @media print { #wk-dock-launcher, #wk-dock-panel { display: none !important; } }
    `;
    document.head.appendChild(s);
  }

  const ICON_CHAT = '<svg class="wk-dock-ic-chat" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 21 12z"/><path d="M8.5 11h.01M12 11h.01M15.5 11h.01" stroke-width="2.6"/></svg>';
  const ICON_CLOSE = '<svg class="wk-dock-ic-close" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  const ICON_HISTORY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/></svg>';
  const ICON_NEW = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
  const ICON_FULL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 4h6v6M20 4l-8 8M10 5H5v14h14v-5"/></svg>';

  // ── page context ───────────────────────────────────────────────────────
  // client: /client/<name> (or client.html?name=), contact: the contact's
  // client, anything else: ?client=<name> (match, products, knowledge links).
  async function pageContextClient() {
    const ov = window.wkChatContext;
    if (ov && typeof ov.client === 'string') return ov.client.trim();
    const p = location.pathname, qs = new URLSearchParams(location.search);
    const seg = prefix => { try { return decodeURIComponent(p.slice(prefix.length).split('/')[0]); } catch (_) { return ''; } };
    if (p.startsWith('/client/')) return seg('/client/').trim();
    if (p === '/static/client.html') return (qs.get('name') || qs.get('client') || '').trim();
    let contact = '';
    if (p.startsWith('/contact/')) contact = seg('/contact/');
    else if (p === '/static/contact.html') contact = qs.get('name') || '';
    if (contact) {
      try {
        const r = await fetch('/api/contacts/' + encodeURIComponent(contact), { headers: authHeaders() });
        if (r.ok) { const d = await r.json(); return String(d.client_name || '').trim(); }
      } catch (_) {}
      return '';
    }
    return (qs.get('client') || '').trim();
  }

  function loadScript(dep) {
    return new Promise((resolve, reject) => {
      const el = document.createElement('script');
      el.src = dep.src;
      if (dep.integrity) { el.integrity = dep.integrity; el.crossOrigin = 'anonymous'; }
      el.onload = resolve; el.onerror = () => reject(new Error('failed to load ' + dep.src));
      document.head.appendChild(el);
    });
  }
  let depsPromise = null;
  function ensureDeps() {
    if (!depsPromise) depsPromise = (async () => { for (const d of DEPS) if (!d.ok()) await loadScript(d); })();
    return depsPromise;
  }

  // Raise the launcher above a fixed/sticky bar that sits where it would go.
  function measureOffset(launcher) {
    const x = window.innerWidth - 46, y = window.innerHeight - 30;
    let offset = 0;
    const els = document.elementsFromPoint ? document.elementsFromPoint(x, y) : [];
    for (const el of els) {
      if (el === document.body || el === document.documentElement || el.closest('#wk-dock-launcher, #wk-dock-panel')) continue;
      const pos = getComputedStyle(el).position;
      if (pos !== 'fixed' && pos !== 'sticky') continue;
      const r = el.getBoundingClientRect();
      // a bar, not a full-height side panel or overlay
      if (r.height > 0 && r.height < window.innerHeight * 0.3) offset = Math.max(offset, Math.ceil(window.innerHeight - r.top + 4));
    }
    document.documentElement.style.setProperty('--wk-dock-offset', offset + 'px');
    return launcher;
  }

  async function init() {
    if (location.pathname === '/login' || location.pathname.startsWith('/static/login')) return;
    if (document.body.hasAttribute('data-no-chat-dock')) return;
    // Pages with the full chat built in: the dock would be a second copy.
    // Home's chat shares the dock's current conversation (kbchat persist).
    if (document.getElementById('homeChat') || document.getElementById('chatMessages')) return;
    if (!token()) return;
    let me = null;
    try {
      const r = await fetch('/api/auth/me', { headers: authHeaders() });
      if (!r.ok) return;
      me = (await r.json()).user;
    } catch (_) { return; }
    if (!me) return;

    injectStyles();
    const mac = /Mac|iP(hone|ad|od)/.test(navigator.platform || navigator.userAgent || '');
    const shortcut = mac ? '⌘K' : 'Ctrl+K';

    const launcher = document.createElement('button');
    launcher.type = 'button';
    launcher.id = 'wk-dock-launcher';
    launcher.setAttribute('aria-label', `Ask your knowledge base (${shortcut})`);
    launcher.title = `Ask your knowledge base (${shortcut} or /)`;
    launcher.setAttribute('aria-expanded', 'false');
    launcher.setAttribute('aria-controls', 'wk-dock-panel');
    launcher.setAttribute('aria-haspopup', 'dialog');
    launcher.innerHTML = ICON_CHAT + ICON_CLOSE + '<span class="wk-dock-dot" aria-hidden="true"></span>';

    const panel = document.createElement('div');
    panel.id = 'wk-dock-panel';
    panel.hidden = true;
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-labelledby', 'wk-dock-title');
    panel.innerHTML = `
      <div class="wk-dock-head">
        <h2 class="wk-dock-title" id="wk-dock-title">Ask your knowledge base</h2>
        <button type="button" class="wk-dock-btn" data-act="history" aria-label="Conversation history" title="Conversation history" aria-expanded="false">${ICON_HISTORY}</button>
        <button type="button" class="wk-dock-btn" data-act="new" aria-label="New chat" title="New chat">${ICON_NEW}</button>
        <a class="wk-dock-btn" href="/knowledge" aria-label="Open full chat" title="Open full chat">${ICON_FULL}</a>
        <button type="button" class="wk-dock-btn" data-act="close" aria-label="Close chat" title="Close (Esc)">${ICON_CLOSE.replace('class="wk-dock-ic-close" ', '')}</button>
      </div>
      <div class="wk-dock-body"><div class="wk-dock-loading">Loading chat…</div></div>`;
    document.body.appendChild(panel);
    document.body.appendChild(launcher);

    const body = panel.querySelector('.wk-dock-body');
    const histBtn = panel.querySelector('[data-act="history"]');
    let chat = null, chatPromise = null, returnFocus = null;

    function buildChat() {
      if (!chatPromise) chatPromise = (async () => {
        try { await ensureDeps(); }
        catch (_) { body.innerHTML = '<div class="wk-dock-loading">The chat could not load. Reload the page to try again.</div>'; chatPromise = null; return null; }
        const ctx = await pageContextClient();
        const mount = document.createElement('div');
        body.innerHTML = ''; body.appendChild(mount);
        chat = window.initKbChat({
          mount, variant: 'dock', me, persist: true, loadClients: true, contextClient: ctx,
          hint: isNarrow() ? '' : `Tip: ${shortcut} opens this chat on any page; Esc closes it.`,
          onBusy: b => launcher.classList.toggle('busy', b && panel.hidden),
          onHistory: open => histBtn.setAttribute('aria-expanded', open ? 'true' : 'false'),
        });
        return chat;
      })();
      return chatPromise;
    }

    function syncModal() {
      const narrow = isNarrow();
      panel.setAttribute('aria-modal', narrow ? 'true' : 'false');
      document.documentElement.classList.toggle('wk-dock-lock', narrow && !panel.hidden);
    }
    async function open({ focus = true } = {}) {
      if (!panel.hidden) { if (focus && chat) chat.focus(); return; }
      returnFocus = focus && document.activeElement !== document.body ? document.activeElement : null;
      panel.hidden = false;
      launcher.setAttribute('aria-expanded', 'true');
      launcher.setAttribute('aria-label', 'Close chat');
      launcher.classList.remove('busy');
      try { localStorage.setItem(OPEN_KEY, '1'); } catch (_) {}
      syncModal();
      const c = await buildChat();
      if (c && focus && !panel.hidden) c.focus();
    }
    function close({ restoreFocus = true } = {}) {
      if (panel.hidden) return;
      panel.hidden = true;
      launcher.setAttribute('aria-expanded', 'false');
      launcher.setAttribute('aria-label', `Ask your knowledge base (${shortcut})`);
      if (chat && chat.busy) launcher.classList.add('busy');
      try { localStorage.setItem(OPEN_KEY, '0'); } catch (_) {}
      syncModal();
      if (restoreFocus) {
        const t = returnFocus && document.contains(returnFocus) ? returnFocus : launcher;
        if (getComputedStyle(launcher).display === 'none' && t === launcher) return;
        t.focus();
      }
    }
    const toggle = () => (panel.hidden ? open() : close());

    launcher.addEventListener('click', toggle);
    panel.querySelector('[data-act="close"]').addEventListener('click', () => close());
    panel.querySelector('[data-act="new"]').addEventListener('click', async () => { const c = await buildChat(); if (c) { c.closeHistory(); c.newChat(); } });
    histBtn.addEventListener('click', async () => { const c = await buildChat(); if (c) c.toggleHistory(); });

    // On a phone the panel covers the page: following a link out of it closes
    // the dock, so the page you go to is visible.
    panel.addEventListener('click', e => {
      const a = e.target.closest && e.target.closest('a[href]');
      if (!a || a.target === '_blank' || !isNarrow()) return;
      try { localStorage.setItem(OPEN_KEY, '0'); } catch (_) {}
    });

    // Focus trap: Tab / Shift+Tab cycle inside the open panel.
    panel.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation();
        if (chat && chat.closeHistory(true)) return;
        close(); return;
      }
      if (e.key !== 'Tab') return;
      const items = [...panel.querySelectorAll('a[href], button:not([disabled]), textarea, select, input, [tabindex]:not([tabindex="-1"])')]
        .filter(el => el.offsetParent !== null && !el.closest('[hidden]'));
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });

    // Shortcuts: Ctrl/Cmd+K toggles; "/" opens when not typing; Esc closes
    // when nothing else has focus.
    const typing = el => el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName));
    const overlayOpen = () => { const o = document.getElementById('wk-setup-overlay'); return !!(o && o.offsetParent !== null); };
    document.addEventListener('keydown', e => {
      if (e.defaultPrevented || overlayOpen()) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        if (panel.hidden) open(); else if (panel.contains(document.activeElement)) close(); else if (chat) chat.focus();
        return;
      }
      if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && panel.hidden && !typing(document.activeElement)) {
        e.preventDefault(); open(); return;
      }
      if (e.key === 'Escape' && !panel.hidden && (document.activeElement === document.body || document.activeElement === launcher)) close();
    });

    let rt = null;
    const remeasure = () => { clearTimeout(rt); rt = setTimeout(() => { measureOffset(launcher); syncModal(); }, 150); };
    window.addEventListener('resize', remeasure);
    window.addEventListener('load', remeasure);
    measureOffset(launcher);

    let wasOpen = false;
    try { wasOpen = localStorage.getItem(OPEN_KEY) === '1'; } catch (_) {}
    if (wasOpen) open({ focus: false });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
