/**
 * Shared navbar component for Buzzowl.
 * Usage: include this script, then call initNavbar({ active, actions, subtitle }).
 * Exposes window.navbarRefreshUser() so pages can refresh the user chip after login.
 */

// Links built from stored data never run script. Source URLs, careers pages and
// LinkedIn profiles come from agents that read untrusted web pages, and from
// partner orgs; esc() keeps them inside the href but "javascript:…" stays a
// working URL. Every page loads the navbar, so one capture-phase check covers
// every <a> the pages render — including ones a future page forgets to vet.
(function () {
  if (window.__wkLinkGuard) return;
  window.__wkLinkGuard = true;
  const SCRIPT_SCHEMES = ['javascript:', 'vbscript:', 'data:'];
  function refuse(e) {
    const a = e.target && e.target.closest ? e.target.closest('a[href], area[href]') : null;
    if (!a) return;
    // a.protocol is the browser's own parse — whitespace, case and entity tricks are already resolved
    if (SCRIPT_SCHEMES.includes(String(a.protocol || '').toLowerCase())) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }
  document.addEventListener('click', refuse, true);
  document.addEventListener('auxclick', refuse, true);
})();

(function () {
  // First-run setup (connect an AI model) rides along with the navbar so every
  // page gets it without its own script tag.
  if (!document.getElementById('wk-setup-script')) {
    const setup = document.createElement('script');
    setup.id = 'wk-setup-script';
    setup.src = '/static/components/setup.js?v=20261201a';
    document.head.appendChild(setup);
  }
  // Floating knowledge-base chat (bottom-right) on every signed-in page.
  if (!document.getElementById('wk-chatdock-script')) {
    const dock = document.createElement('script');
    dock.id = 'wk-chatdock-script';
    dock.src = '/static/components/chat-dock.js?v=20261212a';
    document.head.appendChild(dock);
  }

  if (!document.getElementById('wk-navbar-style')) {
    const s = document.createElement('style');
    s.id = 'wk-navbar-style';
    s.textContent = `
      #main-nav {
        display: flex;
        align-items: center;
        gap: 1rem;
        padding: 0.5rem 1.2rem;
        border-bottom: 1px solid var(--c-linefaint, #222);
        background: var(--c-bg3, #181818);
        flex-shrink: 0;
        font-family:var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif);
        font-size: 0.82rem;
        min-height: 38px;
      }
      #main-nav .nav-brand {
        color: var(--c-text, #d4d4d4);
        font-weight: 700;
        font-size: 0.92rem;
        white-space: nowrap;
        text-decoration: none;
      }
      #main-nav .nav-subtitle {
        color: var(--c-faint, #555);
        font-size: 0.8rem;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        max-width: 200px;
        /* Without this it is the one item the row can squeeze, so a crowded
           bar shrank the record's name to "N..". Let the overflow menu take
           the pressure instead; max-width still caps very long names. */
        flex-shrink: 0;
      }
      #main-nav { position: relative; }
      #main-nav a.nav-brand:hover { color: var(--c-accent, #4ec9b0); }
      #main-nav a.nav-link {
        color: var(--c-muted, #888);
        text-decoration: none;
        font-size: 0.82rem;
        white-space: nowrap;
        padding-bottom: 2px;
        border-bottom: 2px solid transparent;
        transition: color 0.15s;
      }
      #main-nav a.nav-link:hover { color: var(--c-text2, #ccc); }
      #main-nav a.nav-link.nav-active {
        color: var(--c-text, #d4d4d4);
        font-weight: 600;
        border-bottom-color: var(--c-accent, #4ec9b0);
      }
      #main-nav .nav-spacer { flex: 1; }
      /* Screens turned off in Settings › Screens, and admin links before
         /api/auth/me has confirmed the role. */
      #main-nav .nav-screen-off { display: none !important; }
      #main-nav .nav-drawer { display: contents; }
      #main-nav .nav-links { display: flex; align-items: center; gap: 1rem; flex-shrink: 0; }
      #main-nav .nav-tools { display: flex; align-items: center; gap: 0.8rem; flex-shrink: 0; }
      #main-nav .nav-actions { display: flex; align-items: center; gap: 0.5rem; flex-shrink: 0; }
      #main-nav .nav-more-wrap, #main-nav .nav-user-wrap { position: relative; flex-shrink: 0; }
      #main-nav .nav-more-btn, #main-nav .nav-user-btn, #main-nav .nav-burger {
        background: none;
        border: 1px solid transparent;
        color: var(--c-muted, #888);
        font-size: 0.82rem;
        line-height: 1.2;
        cursor: pointer;
        font-family: inherit;
        padding: 0.18rem 0.45rem;
        border-radius: 4px;
        white-space: nowrap;
      }
      #main-nav .nav-more-btn:hover, #main-nav .nav-user-btn:hover, #main-nav .nav-burger:hover,
      #main-nav .nav-more-btn[aria-expanded="true"], #main-nav .nav-user-btn[aria-expanded="true"] {
        color: var(--c-text2, #ccc); background: var(--c-surface, #252526);
      }
      #main-nav .nav-more-btn.nav-more-active, #main-nav .nav-user-btn.nav-more-active {
        color: var(--c-text, #d4d4d4); font-weight: 600;
        box-shadow: inset 0 -2px 0 var(--c-accent, #4ec9b0); border-radius: 4px 4px 0 0;
      }
      #main-nav .nav-user-btn { max-width: 220px; overflow: hidden; text-overflow: ellipsis; }
      #main-nav .nav-burger { display: none; font-size: 1.05rem; padding: 0.1rem 0.5rem; }
      #main-nav .nav-more-menu, #main-nav .nav-user-menu {
        display: none;
        position: absolute;
        top: calc(100% + 6px);
        left: 0;
        min-width: 200px;
        flex-direction: column;
        background: var(--c-surface, #252526);
        border: 1px solid var(--c-line2, #333);
        border-radius: 6px;
        padding: 0.3rem;
        box-shadow: 0 6px 20px rgba(0,0,0,0.45);
        z-index: 400;
      }
      #main-nav .nav-user-menu { left: auto; right: 0; min-width: 190px; }
      #main-nav .nav-menu-open { display: flex; }
      #main-nav .nav-group-title {
        font-size: 0.66rem; text-transform: uppercase; letter-spacing: 0.08em;
        color: var(--c-faint, #666); padding: 0.45rem 0.6rem 0.15rem;
      }
      #main-nav .nav-group { display: flex; flex-direction: column; }
      #main-nav .nav-group + .nav-group { border-top: 1px solid var(--c-line2, #333); margin-top: 0.25rem; padding-top: 0.15rem; }
      #main-nav .nav-more-menu a.nav-link,
      #main-nav .nav-user-menu .nav-menu-item {
        display: block;
        padding: 0.36rem 0.6rem;
        border-bottom: none;
        border-radius: 4px;
        text-align: left;
        background: none;
        border: none;
        color: var(--c-muted, #999);
        font: inherit;
        font-size: 0.82rem;
        cursor: pointer;
        text-decoration: none;
        white-space: nowrap;
      }
      #main-nav .nav-more-menu a.nav-link:hover,
      #main-nav .nav-user-menu .nav-menu-item:hover { background: var(--c-surface2, #2d2d2d); color: var(--c-text, #d4d4d4); }
      #main-nav .nav-more-menu a.nav-link.nav-active,
      #main-nav .nav-user-menu .nav-menu-item.nav-active {
        border-bottom: none;
        color: var(--c-accent, #4ec9b0);
        background: var(--c-surface2, #2d2d2d);
      }
      #main-nav .nav-user-menu .nav-menu-sep { border-top: 1px solid var(--c-line2, #333); margin: 0.25rem 0; }
      #main-nav .nav-user-menu .nav-menu-who { padding: 0.35rem 0.6rem; font-size: 0.72rem; color: var(--c-faint, #666); }
      #wk-nav-backdrop { display: none; }

      /* Compact: below 900px, or whenever the bar does not fit, the links move
         into a drawer behind a menu button and page actions get their own row. */
      #main-nav.nav-compact { flex-wrap: wrap; gap: 0.5rem 0.75rem; }
      #main-nav.nav-compact .nav-burger { display: inline-block; order: -1; }
      #main-nav.nav-compact .nav-subtitle { max-width: 42vw; flex-shrink: 1; min-width: 0; }
      #main-nav.nav-compact .nav-drawer {
        display: none;
        position: fixed; top: 0; left: 0; bottom: 0;
        width: min(300px, 86vw);
        flex-direction: column; gap: 0;
        overflow-y: auto;
        background: var(--c-bg3, #181818);
        border-right: 1px solid var(--c-line2, #333);
        box-shadow: 6px 0 24px rgba(0,0,0,0.5);
        padding: 0.8rem 0.5rem 1.2rem;
        z-index: 450;
      }
      #main-nav.nav-compact .nav-drawer.nav-drawer-open { display: flex; }
      #main-nav.nav-compact .nav-drawer-head {
        display: flex; align-items: center; justify-content: space-between;
        padding: 0 0.6rem 0.6rem; font-weight: 700; color: var(--c-text, #d4d4d4);
      }
      #main-nav.nav-compact .nav-links { flex-direction: column; align-items: stretch; gap: 0; }
      #main-nav.nav-compact .nav-links a.nav-link,
      #main-nav.nav-compact .nav-more-menu a.nav-link {
        display: block; padding: 0.55rem 0.7rem; font-size: 0.9rem;
        border-bottom: none; border-left: 2px solid transparent; border-radius: 0 4px 4px 0;
      }
      #main-nav.nav-compact .nav-links a.nav-link.nav-active,
      #main-nav.nav-compact .nav-more-menu a.nav-link.nav-active {
        border-left-color: var(--c-accent, #4ec9b0); background: var(--c-surface, #252526); color: var(--c-text, #d4d4d4);
      }
      #main-nav.nav-compact .nav-more-btn { display: none; }
      #main-nav.nav-compact .nav-more-menu {
        display: flex; position: static; box-shadow: none; border: none; background: none; padding: 0; min-width: 0;
      }
      #main-nav.nav-compact .nav-group { border-top: 1px solid var(--c-line2, #333); margin-top: 0.4rem; padding-top: 0.2rem; }
      #main-nav.nav-compact .nav-spacer { flex: 1 1 0; min-width: 0; }
      #main-nav .nav-user-initials { display: none; }
      #main-nav.nav-compact { padding: 0.45rem 0.8rem; }
      #main-nav.nav-compact .nav-user-name { display: none; }
      #main-nav.nav-compact .nav-user-btn { padding: 0.1rem; }
      #main-nav.nav-compact .nav-user-initials {
        display: inline-flex; align-items: center; justify-content: center;
        width: 1.8rem; height: 1.8rem; border-radius: 50%;
        background: var(--c-surface2, #2d2d2d); color: var(--c-text2, #ccc);
        font-size: 0.72rem; font-weight: 600;
      }
      #main-nav.nav-compact .nav-actions {
        order: 10; flex-basis: 100%; overflow-x: auto; padding-bottom: 0.1rem;
      }
      #main-nav.nav-compact .nav-actions:empty { display: none; }
      #main-nav.nav-compact .nav-tools { display: contents; }
      #main-nav.nav-compact .nav-user-wrap { order: 5; }
      #wk-nav-backdrop.nav-backdrop-open {
        display: block; position: fixed; inset: 0; background: rgba(0,0,0,0.5); z-index: 440;
      }

      /* A screen turned off in Settings › Screens, visited directly. */
      #wk-screen-off {
        max-width: 520px; margin: 12vh auto 0; padding: 1.6rem 1.8rem;
        background: var(--c-surface, #252526); border: 1px solid var(--c-line2, #333); border-radius: 8px;
        font-family: var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif);
        color: var(--c-text2, #ccc); font-size: 0.88rem; line-height: 1.55;
      }
      #wk-screen-off h2 { margin: 0 0 0.5rem; font-size: 1.05rem; color: var(--c-text, #d4d4d4); }
      #wk-screen-off p { margin: 0 0 1rem; color: var(--c-muted, #999); }
      #wk-screen-off .wk-off-row { display: flex; gap: 0.6rem; flex-wrap: wrap; }
      #wk-screen-off a {
        display: inline-block; padding: 0.38rem 0.85rem; border-radius: 4px; text-decoration: none; font-size: 0.82rem;
        border: 1px solid var(--c-line3, #3a3a3a); color: var(--c-text2, #ccc);
      }
      #wk-screen-off a.wk-off-primary { border-color: var(--c-accent, #4ec9b0); color: var(--c-accent, #4ec9b0); background: var(--c-accenttint, #1a3a2e); }
      #main-nav .nav-action-btn {
        background: var(--c-surface, #252526);
        border: 1px solid var(--c-line3, #3a3a3a);
        color: var(--c-text2, #ccc);
        border-radius: 4px;
        padding: 0.28rem 0.75rem;
        font-size: 0.78rem;
        cursor: pointer;
        transition: background 0.15s;
        font-family: inherit;
        white-space: nowrap;
      }
      #main-nav .nav-action-btn:hover { background: var(--c-surface2, #2d2d2d); }
      #main-nav .nav-action-btn.nav-btn-teal {
        background: var(--c-accenttint, #1a3a2e);
        border-color: var(--c-accent, #4ec9b0);
        color: var(--c-accent, #4ec9b0);
      }
      #main-nav .nav-action-btn.nav-btn-teal:hover { background: var(--c-accenttint2, #1f4a38); }
      #main-nav .nav-action-btn.nav-btn-ghost {
        background: transparent;
        border: none;
        color: var(--c-faint, #555);
        font-size: 1rem;
        padding: 0.1rem 0.35rem;
      }
      #main-nav .nav-action-btn.nav-btn-ghost:hover { color: var(--c-text3, #aaa); }
      #wk-fb-overlay { position:fixed;inset:0;background:rgba(0,0,0,0.75);display:flex;align-items:center;justify-content:center;z-index:500; }
      #wk-fb-box { background:var(--c-surface, #252526);border:1px solid var(--c-line2, #333);border-radius:8px;padding:1.5rem;width:min(380px, 92vw);box-sizing:border-box;display:flex;flex-direction:column;gap:0.75rem; }
      #wk-fb-box h3 { font-size:0.92rem;font-weight:600;color:var(--c-text, #d4d4d4);margin:0; }
      #wk-fb-box input,#wk-fb-box textarea { background:var(--c-bg, #1e1e1e);border:1px solid var(--c-line2, #333);color:var(--c-text, #d4d4d4);border-radius:4px;padding:0.45rem 0.65rem;font-size:0.84rem;width:100%;box-sizing:border-box;font-family:inherit; }
      #wk-fb-box textarea { resize:vertical;min-height:100px; }
      #wk-fb-box select { background:var(--c-bg, #1e1e1e);border:1px solid var(--c-line2, #333);color:var(--c-text, #d4d4d4);border-radius:4px;padding:0.4rem 0.5rem;font-size:0.84rem;width:100%;box-sizing:border-box;font-family:inherit; }
      #wk-fb-box .wk-fb-hint { font-size:0.72rem;color:var(--c-muted, #888);line-height:1.4; }
      #wk-fb-box .wk-fb-hint a { color:var(--c-accent, #4ec9b0); }
      .wk-fb-btn-gh { padding:0.3rem 0.8rem;border-radius:4px;font-size:0.8rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-line2, #333);background:transparent;color:var(--c-text2, #ccc);margin-right:auto; }
      .wk-fb-btn-gh:hover { border-color:var(--c-accent, #4ec9b0);color:var(--c-accent, #4ec9b0); }
      #wk-thanks-bar { display:flex;gap:0.6rem;align-items:center;justify-content:center;flex-shrink:0;padding:0.25rem 2.2rem 0.25rem 1rem;position:relative;font-size:0.76rem;background:var(--c-accenttint, #1a3a2e);border-bottom:1px solid var(--c-linefaint, #222);color:var(--c-text2, #ccc);font-family:var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif); }
      #wk-thanks-bar a { color:var(--c-accent, #4ec9b0);text-decoration:none;font-weight:600; }
      #wk-thanks-bar a:hover { text-decoration:underline; }
      #wk-thanks-bar button { position:absolute;right:0.6rem;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--c-muted, #888);font-size:1rem;line-height:1;cursor:pointer;padding:0 0.3rem;font-family:inherit; }
      #wk-thanks-bar button:hover { color:var(--c-text, #d4d4d4); }
      #wk-fb-box input:focus,#wk-fb-box textarea:focus { outline:none;border-color:var(--c-orange, #ce9178); }
      .wk-fb-row { display:flex;gap:0.5rem;justify-content:flex-end; }
      .wk-fb-btn-cancel { padding:0.3rem 0.8rem;border-radius:4px;font-size:0.8rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-line2, #333);background:var(--c-surface, #252526);color:var(--c-text, #d4d4d4); }
      .wk-fb-btn-send { padding:0.3rem 0.8rem;border-radius:4px;font-size:0.8rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-orange, #ce9178);background:var(--c-accenttint, #1a3a2e);color:var(--c-orange, #ce9178); }
      #wk-fb-status { font-size:0.76rem;min-height:1rem;color:var(--c-muted, #888); }
    `;
    document.head.appendChild(s);
  }

  // Where the project lives, and where a user can say thanks. Plain links: nothing
  // is sent anywhere until the user clicks.
  const GITHUB_URL = 'https://github.com/Lomikukus/buzzowl';
  const THANKS_URL = 'https://thanksibm.recognition-now.io';
  const THANKS_CLOSED_KEY = 'wk_thanks_closed';

  // A slim bar above the navigation with the thank-you link. Only IBM colleagues
  // see it: the server says so (`thanks_banner` in /api/auth/me) from the email
  // the user signs in with. Closing it is remembered in this browser, so it
  // does not come back on the next page.
  const THANKS_NAME = 'Konrad Firley';
  function showThanksBar(nav) {
    let closed = false;
    try { closed = localStorage.getItem(THANKS_CLOSED_KEY) === '1'; } catch (_) {}
    if (!nav || closed || document.getElementById('wk-thanks-bar')) return;
    const bar = document.createElement('div');
    bar.id = 'wk-thanks-bar';
    bar.setAttribute('role', 'note');
    const text = document.createElement('span');
    text.textContent = `Does Buzzowl help you? It was built by ${THANKS_NAME}.`;
    const link = document.createElement('a');
    link.href = THANKS_URL;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = `Say thanks to ${THANKS_NAME} \u2192`;
    const close = document.createElement('button');
    close.type = 'button';
    close.title = 'Close';
    close.setAttribute('aria-label', 'Close this bar');
    close.textContent = '\u00d7';
    close.addEventListener('click', () => {
      try { localStorage.setItem(THANKS_CLOSED_KEY, '1'); } catch (_) {}
      bar.remove();
    });
    bar.append(text, link, close);
    nav.parentNode.insertBefore(bar, nav);
  }

  // Pre-filled "new issue" page on GitHub. The user sees and edits the text
  // there before anything is posted; issues are public.
  function githubIssueUrl(category, subject, message) {
    const label = { bug: 'Bug', idea: 'Idea', praise: 'Praise', other: 'Feedback' }[category] || 'Feedback';
    const title = `[${label}] ${subject}`.slice(0, 200);
    const body = `${message}\n\n---\nSent from the Buzzowl feedback form (page: ${location.pathname}).`.slice(0, 5000);
    return `${GITHUB_URL}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
  }
  window.buzzowlGithubIssueUrl = githubIssueUrl;

  // The screens. Keys, groups and labels mirror SCREENS in screens.py — keep the
  // two in step. `primary` links sit in the bar; the rest are grouped behind
  // "More". Settings lives in the user menu and can never be hidden.
  const LINKS = [
    { href: '/',          label: 'Home',      key: 'home',      group: 'primary' },
    { href: '/today',     label: 'Today',     key: 'today',     group: 'primary' },
    { href: '/clients',   label: 'Clients',   key: 'clients',   group: 'primary', locked: true },
    { href: '/knowledge', label: 'Knowledge', key: 'knowledge', group: 'primary' },
    { href: '/pipeline',  label: 'Pipeline',  key: 'pipeline',  group: 'primary' },
    { href: '/agents',    label: 'Agents',    key: 'agents',    group: 'primary', adminOnly: true },
    { href: '/record',    label: 'Record',    key: 'record',    group: 'work' },
    { href: '/outreach',  label: 'Outreach',  key: 'outreach',  group: 'work' },
    { href: '/news',      label: 'News',      key: 'news',      group: 'work' },
    { href: '/ranking',   label: 'Ranking',   key: 'ranking',   group: 'work' },
    { href: '/products',  label: 'Products',  key: 'products',  group: 'sell' },
    { href: '/match',     label: 'Match',     key: 'match',     group: 'sell' },
    { href: '/opportunities', label: 'Opportunities', key: 'opportunities', group: 'sell' },
    { href: '/research',  label: 'Research',  key: 'research',  group: 'insight', adminOnly: true },
    { href: '/insights',  label: 'Insights',  key: 'insights',  group: 'insight', adminOnly: true },
  ];
  const GROUPS = [
    ['work', 'Daily work'],
    ['sell', 'Products & matching'],
    ['insight', 'Research & admin'],
  ];
  window.buzzowlScreens = LINKS;

  // ── Hidden screens (Settings › Screens) ──────────────────────────────
  // /api/auth/me returns the screens hidden for this person. The last answer is
  // kept in localStorage so the next page hides them before first paint; the
  // fresh answer then corrects it.
  const HIDDEN_KEY = 'wk_hidden_screens';
  const ROLE_KEY = 'wk_role';
  function readCache(key, fallback) {
    try { const v = localStorage.getItem(key); return v == null ? fallback : JSON.parse(v); } catch (_) { return fallback; }
  }
  function writeCache(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) {}
  }
  let _screens = readCache(HIDDEN_KEY, null);   // {hidden:[], mine:[]} or null (never loaded)
  let _isAdmin = readCache(ROLE_KEY, null) === 'admin';

  // Which screen the current URL is, or null for pages that are not screens of
  // their own (client, contact, product detail, settings, login).
  function screenForPath(pathname) {
    let p = (pathname || '/').replace(/\/+$/, '') || '/';
    if (p === '/') return 'home';
    let seg = p.split('/')[1];
    if (seg === 'static') {
      seg = (p.split('/')[2] || '').replace(/\.html$/, '');
      if (seg === 'index') seg = 'record';
    }
    if (p.split('/').length > 2 && seg !== 'static') return null;   // /products/12, /client/x
    return LINKS.some(l => l.key === seg) ? seg : null;
  }

  function hiddenSet() {
    const s = new Set((_screens && _screens.hidden) || []);
    LINKS.forEach(l => { if (l.locked) s.delete(l.key); });
    return s;
  }

  function applyScreenVisibility() {
    const nav = document.getElementById('main-nav');
    if (!nav) return;
    const hidden = hiddenSet();
    nav.querySelectorAll('a.nav-link[data-screen]').forEach(a => {
      const l = LINKS.find(x => x.key === a.dataset.screen);
      const off = hidden.has(a.dataset.screen) || (l && l.adminOnly && !_isAdmin);
      a.classList.toggle('nav-screen-off', !!off);
    });
    nav.querySelectorAll('.nav-group').forEach(g => {
      const any = g.querySelector('a.nav-link:not(.nav-screen-off)');
      g.classList.toggle('nav-screen-off', !any);
    });
    const wrap = document.getElementById('navMoreWrap');
    if (wrap) wrap.classList.toggle('nav-screen-off', !nav.querySelector('#navMoreMenu a.nav-link:not(.nav-screen-off)'));
    guardCurrentScreen();
  }

  // A hidden screen visited directly: keep the bar, swap the page for a note.
  let _guarded = [];
  let _guardObserver = null;
  function hideBesideNav(nav) {
    for (let el = nav; el && el !== document.body && el.parentNode; el = el.parentNode) {
      Array.prototype.forEach.call(el.parentNode.children, sib => {
        if (sib === el || /^(SCRIPT|STYLE|LINK)$/.test(sib.tagName)) return;
        if (['wk-thanks-bar', 'wk-fb-overlay', 'wk-nav-backdrop', 'wk-screen-off'].includes(sib.id)) return;
        if (sib.dataset.wkScreenOffDisplay !== undefined) return;
        sib.dataset.wkScreenOffDisplay = sib.style.display || '';
        sib.style.display = 'none';
        _guarded.push(sib);
      });
    }
  }
  function unguard() {
    if (_guardObserver) { _guardObserver.disconnect(); _guardObserver = null; }
    _guarded.forEach(el => { el.style.display = el.dataset.wkScreenOffDisplay || ''; delete el.dataset.wkScreenOffDisplay; });
    _guarded = [];
    const note = document.getElementById('wk-screen-off');
    if (note) note.remove();
  }
  function guardCurrentScreen() {
    const key = screenForPath(location.pathname);
    const hidden = hiddenSet();
    if (!key || !hidden.has(key)) { unguard(); return; }
    const visible = LINKS.filter(l => !hidden.has(l.key) && (!l.adminOnly || _isAdmin));
    // The address bar's home: go to the first screen that is still on.
    if (key === 'home' && visible.length) { location.replace(visible[0].href); return; }
    if (document.getElementById('wk-screen-off')) return;
    const nav = document.getElementById('main-nav');
    if (!nav || !nav.parentNode) return;
    // Hide everything beside the nav, at every level up to <body> — also what
    // the page adds later (banners, panels), while the note is up.
    hideBesideNav(nav);
    if (window.MutationObserver && !_guardObserver) {
      _guardObserver = new MutationObserver(() => hideBesideNav(nav));
      for (let el = nav; el && el !== document.body && el.parentNode; el = el.parentNode) {
        _guardObserver.observe(el.parentNode, { childList: true });
      }
    }
    const link = LINKS.find(l => l.key === key);
    const mine = new Set((_screens && _screens.mine) || []);
    const byMe = mine.has(key);
    const note = document.createElement('div');
    note.id = 'wk-screen-off';
    note.setAttribute('role', 'status');
    const h = document.createElement('h2');
    h.textContent = 'This screen is turned off';
    const p = document.createElement('p');
    p.textContent = byMe
      ? `You hid ${link.label} for yourself. Turn it back on in Settings › Screens.`
      : (_isAdmin
          ? `${link.label} is turned off for this workspace. You can turn it back on in Settings › Screens.`
          : `${link.label} is turned off for this workspace. An admin can turn it back on in Settings › Screens.`);
    const row = document.createElement('div');
    row.className = 'wk-off-row';
    const a1 = document.createElement('a');
    a1.href = '/settings#screens'; a1.className = 'wk-off-primary';
    a1.textContent = 'Open Settings › Screens';
    row.appendChild(a1);
    const next = visible.find(l => l.key !== key);
    if (next) {
      const a2 = document.createElement('a');
      a2.href = next.href; a2.textContent = `Go to ${next.label}`;
      row.appendChild(a2);
    }
    note.append(h, p, row);
    nav.parentNode.insertBefore(note, nav.nextSibling);
  }

  function linkHtml(l, active) {
    const cls = active === l.key ? ' nav-active' : '';
    const cur = active === l.key ? ' aria-current="page"' : '';
    return `<a href="${l.href}" class="nav-link${cls}" data-screen="${l.key}"${cur}>${l.label}</a>`;
  }

  window.initNavbar = function ({ active = '', actions = [], subtitle = false } = {}) {
    const nav = document.getElementById('main-nav');
    if (!nav) return;

    const primaryHtml = LINKS.filter(l => l.group === 'primary').map(l => linkHtml(l, active)).join('');
    const groupsHtml = GROUPS.map(([g, title]) => {
      const items = LINKS.filter(l => l.group === g);
      return `<div class="nav-group"><div class="nav-group-title">${title}</div>${items.map(l => linkHtml(l, active)).join('')}</div>`;
    }).join('');
    const moreActive = LINKS.some(l => l.group !== 'primary' && l.key === active);

    const subtitleHtml = subtitle
      ? `<span class="nav-subtitle" id="navSubtitle"></span>`
      : '';

    const actionsHtml = actions.map(a => {
      const extraCls = a.teal ? ' nav-btn-teal' : a.ghost ? ' nav-btn-ghost' : '';
      return `<button id="${a.id}" class="nav-action-btn${extraCls}">${a.label}</button>`;
    }).join('');

    nav.innerHTML = `
      <a class="nav-brand" href="/" title="Home">Buzzowl</a>
      ${subtitleHtml}
      <button class="nav-burger" id="navBurger" aria-label="Menu" aria-expanded="false" aria-controls="navDrawer">☰</button>
      <div class="nav-drawer" id="navDrawer">
        <div class="nav-links" id="navLinks">${primaryHtml}</div>
        <div class="nav-more-wrap" id="navMoreWrap">
          <button class="nav-more-btn${moreActive ? ' nav-more-active' : ''}" id="navMoreBtn" title="More screens"
                  aria-haspopup="true" aria-expanded="false" aria-controls="navMoreMenu">More ▾</button>
          <div class="nav-more-menu" id="navMoreMenu">${groupsHtml}</div>
        </div>
      </div>
      <div class="nav-spacer"></div>
      <div class="nav-tools" id="navTools">
        <div class="nav-actions" id="navActions">${actionsHtml}</div>
        <div class="nav-user-wrap" id="navUserWrap" style="display:none">
          <button class="nav-user-btn${active === 'settings' ? ' nav-more-active' : ''}" id="navUserDisplay"
                  aria-haspopup="true" aria-expanded="false" aria-controls="navUserMenu" title="Account and settings"></button>
          <div class="nav-user-menu" id="navUserMenu">
            <div class="nav-menu-who" id="navUserWho"></div>
            <a class="nav-menu-item${active === 'settings' ? ' nav-active' : ''}" id="navSettingsGear" href="/settings">⚙ Settings</a>
            <button class="nav-menu-item" id="wk-theme-btn" title="Switch between the classic and new look"></button>
            <button class="nav-menu-item" id="wk-fb-btn" title="Send feedback">✉ Send feedback</button>
            <a class="nav-menu-item" id="wk-gh-link" href="${GITHUB_URL}" target="_blank" rel="noopener noreferrer" title="Buzzowl on GitHub: source code, issues, discussions">GitHub ↗</a>
            <div class="nav-menu-sep"></div>
            <button class="nav-menu-item nav-logout" id="navLogoutBtn">Log out</button>
          </div>
        </div>
      </div>
    `;
    if (!document.getElementById('wk-nav-backdrop')) {
      const bd = document.createElement('div');
      bd.id = 'wk-nav-backdrop';
      bd.addEventListener('click', closeNavMenus);
      document.body.appendChild(bd);
    }

    applyScreenVisibility();
    initNavMenus();

    // Feedback modal — inject once into document.body
    if (!document.getElementById('wk-fb-overlay')) {
      const overlay = document.createElement('div');
      overlay.id = 'wk-fb-overlay';
      overlay.style.display = 'none';
      overlay.innerHTML = `<div id="wk-fb-box">
        <h3>Send Feedback</h3>
        <select id="wk-fb-category" aria-label="Kind of feedback">
          <option value="bug">Something is broken</option>
          <option value="idea" selected>Idea or missing feature</option>
          <option value="praise">Something works well</option>
          <option value="other">Other</option>
        </select>
        <input id="wk-fb-subject" type="text" placeholder="Subject" maxlength="200">
        <textarea id="wk-fb-message" placeholder="What happened, or what would help you?" maxlength="4000"></textarea>
        <div class="wk-fb-hint">Send keeps it in this workspace for your admin. Report on GitHub opens a public issue
          with your text for the Buzzowl developers \u2014 you review it there first; leave out client names.</div>
        <div id="wk-fb-status"></div>
        <div class="wk-fb-row">
          <button class="wk-fb-btn-gh" id="wk-fb-github" title="Open a pre-filled public issue on GitHub">Report on GitHub</button>
          <button class="wk-fb-btn-cancel" id="wk-fb-cancel">Cancel</button>
          <button class="wk-fb-btn-send" id="wk-fb-submit">Send</button>
        </div>
      </div>`;
      document.body.appendChild(overlay);

      document.getElementById('wk-fb-cancel').addEventListener('click', () => {
        document.getElementById('wk-fb-overlay').style.display = 'none';
      });
      document.getElementById('wk-fb-github').addEventListener('click', () => {
        const subject = document.getElementById('wk-fb-subject').value.trim();
        const message = document.getElementById('wk-fb-message').value.trim();
        const status  = document.getElementById('wk-fb-status');
        if (!subject || !message) {
          status.textContent = 'Subject and message are required.';
          status.style.color = '#f14c4c';
          return;
        }
        const category = document.getElementById('wk-fb-category').value;
        window.open(githubIssueUrl(category, subject, message), '_blank', 'noopener,noreferrer');
        status.textContent = 'Opened on GitHub \u2014 submit it there.'; status.style.color = '#888';
      });
      document.getElementById('wk-fb-submit').addEventListener('click', async () => {
        const subject = document.getElementById('wk-fb-subject').value.trim();
        const message = document.getElementById('wk-fb-message').value.trim();
        const category = document.getElementById('wk-fb-category').value;
        const status  = document.getElementById('wk-fb-status');
        if (!subject || !message) {
          status.textContent = 'Subject and message are required.';
          status.style.color = '#f14c4c';
          return;
        }
        document.getElementById('wk-fb-submit').disabled = true;
        status.textContent = 'Sending…'; status.style.color = '#888';
        const token = localStorage.getItem('wk_token');
        const hdrs = { 'Content-Type': 'application/json' };
        if (token) hdrs['Authorization'] = `Bearer ${token}`;
        try {
          const r = await fetch('/api/feedback', {
            method: 'POST', headers: hdrs,
            body: JSON.stringify({ subject, message, category }),
          });
          if (r.status === 401) { status.textContent = 'Sign in to send feedback.'; status.style.color = '#f14c4c'; return; }
          if (!r.ok) throw new Error(`${r.status}`);
          status.textContent = 'Thank you!'; status.style.color = '#4ec9b0';
          setTimeout(() => {
            document.getElementById('wk-fb-overlay').style.display = 'none';
          }, 1400);
        } catch(e) {
          status.textContent = 'Failed to send. Try again.'; status.style.color = '#f14c4c';
        } finally {
          document.getElementById('wk-fb-submit').disabled = false;
        }
      });
    }


    document.getElementById('wk-fb-btn').addEventListener('click', () => {
      closeNavMenus();
      document.getElementById('wk-fb-subject').value = '';
      document.getElementById('wk-fb-message').value = '';
      document.getElementById('wk-fb-status').textContent = '';
      document.getElementById('wk-fb-overlay').style.display = 'flex';
    });

    document.getElementById('navLogoutBtn').addEventListener('click', async () => {
      const token = localStorage.getItem('wk_token');
      if (token) {
        try {
          await fetch('/api/auth/logout', {
            method: 'POST',
            headers: { 'Authorization': `Bearer ${token}` },
          });
        } catch (_) {}
      }
      localStorage.removeItem('wk_token');
      try { localStorage.removeItem(HIDDEN_KEY); localStorage.removeItem(ROLE_KEY); } catch (_) {}
      location.reload();
    });

    try { window.wkRefreshThemeBtn(); } catch (_) {}
    loadNavbarUser();

    // Page-view beacon for the evaluation — one prompt_log row per page load.
    try {
      const t = localStorage.getItem('wk_token');
      if (t) fetch('/api/eval/pageview', {
        method: 'POST', keepalive: true,
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${t}` },
        body: JSON.stringify({ path: location.pathname }),
      }).catch(() => {});
    } catch (_) {}
  };

  // ── Menus, drawer, compact mode ───────────────────────────────────────
  // Wide screens: primary links in the bar, the rest under "More", account
  // things under the user button. Below 900px — or whenever the bar would not
  // fit, e.g. a long record name plus page actions — the bar goes compact: a ☰
  // button opens a drawer with every screen, and page actions get a row of
  // their own, so nothing is ever pushed off the right edge.

  function setMenu(btnId, menuId, open) {
    const btn = document.getElementById(btnId);
    const menu = document.getElementById(menuId);
    if (menu) menu.classList.toggle('nav-menu-open', open);
    if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  function setDrawer(open) {
    const drawer = document.getElementById('navDrawer');
    const btn = document.getElementById('navBurger');
    const bd = document.getElementById('wk-nav-backdrop');
    if (drawer) drawer.classList.toggle('nav-drawer-open', open);
    if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (bd) bd.classList.toggle('nav-backdrop-open', open);
  }
  function closeNavMenus() {
    setMenu('navMoreBtn', 'navMoreMenu', false);
    setMenu('navUserDisplay', 'navUserMenu', false);
    setDrawer(false);
  }
  window.navbarCloseMenus = closeNavMenus;

  function isCarbonRail() {
    return document.documentElement.getAttribute('data-theme') === 'carbon' && window.innerWidth > 900;
  }

  function reflowNav() {
    const nav = document.getElementById('main-nav');
    if (!nav) return;
    const wasCompact = nav.classList.contains('nav-compact');
    // Measure the wide layout; removing and re-adding the class in the same
    // task never paints, so there is no flicker.
    nav.classList.remove('nav-compact');
    let compact = false;
    if (!isCarbonRail()) {
      compact = window.innerWidth <= 900 || nav.scrollWidth > nav.clientWidth + 1;
    }
    nav.classList.toggle('nav-compact', compact);
    if (wasCompact !== compact) closeNavMenus();
  }
  window.navbarReflow = reflowNav;

  let _reflowTimer = null;
  function scheduleReflow() {
    clearTimeout(_reflowTimer);
    _reflowTimer = setTimeout(reflowNav, 120);
  }

  let _globalNavHandlers = false;
  function initNavMenus() {
    const more = document.getElementById('navMoreBtn');
    const user = document.getElementById('navUserDisplay');
    const burger = document.getElementById('navBurger');
    if (more) more.addEventListener('click', (e) => {
      e.stopPropagation();
      const open = more.getAttribute('aria-expanded') !== 'true';
      setMenu('navUserDisplay', 'navUserMenu', false);
      setMenu('navMoreBtn', 'navMoreMenu', open);
    });
    if (user) user.addEventListener('click', (e) => {
      e.stopPropagation();
      const open = user.getAttribute('aria-expanded') !== 'true';
      setMenu('navMoreBtn', 'navMoreMenu', false);
      setDrawer(false);
      setMenu('navUserDisplay', 'navUserMenu', open);
    });
    if (burger) burger.addEventListener('click', (e) => {
      e.stopPropagation();
      setMenu('navUserDisplay', 'navUserMenu', false);
      setDrawer(burger.getAttribute('aria-expanded') !== 'true');
    });

    if (!_globalNavHandlers) {
      _globalNavHandlers = true;
      document.addEventListener('click', (e) => {
        const nav = document.getElementById('main-nav');
        const inMore = e.target.closest && e.target.closest('#navMoreWrap');
        const inUser = e.target.closest && e.target.closest('#navUserWrap');
        const inDrawer = e.target.closest && e.target.closest('#navDrawer');
        if (!inMore) setMenu('navMoreBtn', 'navMoreMenu', false);
        if (!inUser) setMenu('navUserDisplay', 'navUserMenu', false);
        if (!inDrawer && !(e.target.closest && e.target.closest('#navBurger'))) setDrawer(false);
        if (!nav) return;
      });
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') closeNavMenus();
      });
      window.addEventListener('resize', scheduleReflow);
    }

    // The bar keeps growing after this first measurement: pages fill the
    // subtitle with the record's name once it loads, and action buttons
    // relabel themselves ("Scan jobs" → "Scanning…"). Watch the boxes that can
    // change width and re-measure.
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(scheduleReflow);
      ['navSubtitle', 'navActions', 'navUserDisplay'].forEach(id => {
        const el = document.getElementById(id);
        if (el) ro.observe(el);
      });
    }
    reflowNav();
    // Web fonts can land after first paint and change every link's width.
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(reflowNav).catch(() => {});
    }
  }

  async function loadNavbarUser() {
    const token = localStorage.getItem('wk_token');
    const userEl = document.getElementById('navUserDisplay');
    const wrap = document.getElementById('navUserWrap');
    if (!userEl) return;
    if (!token) {
      userEl.textContent = '';
      if (wrap) wrap.style.display = 'none';
      return;
    }
    try {
      const res = await fetch('/api/auth/me', {
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        const d = await res.json();
        const who = d.user.display_name || d.user.username;
        userEl.textContent = '';
        const initials = document.createElement('span');
        initials.className = 'nav-user-initials';
        initials.textContent = who.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join('').toUpperCase() || '?';
        const name = document.createElement('span');
        name.className = 'nav-user-name';
        name.textContent = `${who} ▾`;
        userEl.append(initials, name);
        userEl.title = `${d.org.slug}/${d.user.username} — account and settings`;
        const whoEl = document.getElementById('navUserWho');
        if (whoEl) whoEl.textContent = `${d.org.name || d.org.slug} · ${d.user.username}${d.user.role === 'admin' ? ' (admin)' : ''}`;
        if (wrap) wrap.style.display = '';
        window.userRole = d.user.role;
        _isAdmin = d.user.role === 'admin';
        writeCache(ROLE_KEY, d.user.role);
        _screens = { hidden: (d.screens && d.screens.hidden) || [], mine: (d.screens && d.screens.mine) || [] };
        writeCache(HIDDEN_KEY, _screens);
        applyScreenVisibility();
        const thanksBar = document.getElementById('wk-thanks-bar');
        if (d.user.thanks_banner) showThanksBar(document.getElementById('main-nav'));
        else if (thanksBar) thanksBar.remove();
        // UI A/B: apply the user's opted-in theme + cache it so the pre-paint
        // snippet in <head> can set it instantly (no flash) on the next load.
        try { window.wkApplyTheme(d.user.ui_variant || 'classic'); } catch (_) {}
        try { window.wkRefreshThemeBtn(); } catch (_) {}
        // The user button, admin links and hidden screens only settle once
        // /api/auth/me answers — that is when the bar reaches its real width.
        reflowNav();
      } else {
        userEl.textContent = '';
        if (wrap) wrap.style.display = 'none';
      }
    } catch (_) {
      userEl.textContent = '';
    }
  }

  // Settings › Screens calls this after a save so the bar updates at once.
  window.navbarSetHiddenScreens = function (hidden, mine) {
    _screens = { hidden: hidden || [], mine: mine || [] };
    writeCache(HIDDEN_KEY, _screens);
    applyScreenVisibility();
    reflowNav();
  };

  // Call this after a successful login so the user chip updates without a reload.
  window.navbarRefreshUser = loadNavbarUser;

  // ── UI A/B theme (opt-in) ─────────────────────────────────────────────
  // Apply a variant to the page + cache it for the pre-paint <head> snippet.
  window.wkApplyTheme = function (variant) {
    const carbon = variant === 'carbon';
    if (carbon) document.documentElement.setAttribute('data-theme', 'carbon');
    else document.documentElement.removeAttribute('data-theme');
    try { localStorage.setItem('wk_theme', carbon ? 'carbon' : 'classic'); } catch (_) {}
    window.wkThemeVariant = carbon ? 'carbon' : 'classic';
    try { window.wkRefreshThemeBtn(); } catch (_) {}
    // Carbon swaps the bar for a vertical rail and back, so what fits changes.
    try { window.navbarReflow(); } catch (_) {}
  };

  // Update the navbar design-toggle button's label to reflect the CURRENT theme
  // (the label names the look you'll switch TO). Reveal it for logged-in users.
  window.wkRefreshThemeBtn = function () {
    const btn = document.getElementById('wk-theme-btn');
    if (!btn) return;
    let cached = 'classic';
    try { cached = localStorage.getItem('wk_theme') || 'classic'; } catch (_) {}
    const carbon = (window.wkThemeVariant || cached) === 'carbon';
    btn.textContent = carbon ? '◑ Back to the classic look' : '◑ Try the new look';
    btn.title = carbon ? 'Switch back to the classic look' : 'Try the new IBM-style look (just for you)';
    if (localStorage.getItem('wk_token')) btn.style.display = '';
  };

  // Click the navbar toggle → flip theme, persist, relabel.
  document.addEventListener('click', function (e) {
    const btn = e.target && e.target.closest ? e.target.closest('#wk-theme-btn') : null;
    if (!btn) return;
    const next = (window.wkThemeVariant || 'classic') === 'carbon' ? 'classic' : 'carbon';
    window.wkSetTheme(next);
  });

  // Persist a user's choice server-side (sticky across devices) + apply now.
  window.wkSetTheme = async function (variant) {
    window.wkApplyTheme(variant);           // instant, optimistic
    const token = localStorage.getItem('wk_token');
    if (!token) return { ok: true, ui_variant: variant };
    try {
      const r = await fetch('/api/auth/theme', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({ variant }),
      });
      return r.ok ? await r.json() : { ok: false };
    } catch (_) { return { ok: false }; }
  };
})();
