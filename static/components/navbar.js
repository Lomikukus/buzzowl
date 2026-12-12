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
      /* Links live in their own box so the overflow menu has something to
         measure, and so the tools cluster on the right is never pushed out.
         It must not shrink: a shrinkable box would slide silently under the
         action buttons and hide the overflow from scrollWidth, leaving the
         row looking broken instead of reflowing. */
      #main-nav .nav-links {
        display: flex;
        align-items: center;
        gap: 1rem;
        flex-shrink: 0;
      }
      #main-nav .nav-tools {
        display: flex;
        align-items: center;
        gap: 1rem;
        flex-shrink: 0;
      }
      #main-nav .nav-more-wrap { position: relative; flex-shrink: 0; }
      #main-nav .nav-more-btn {
        background: none;
        border: none;
        color: var(--c-muted, #888);
        font-size: 1rem;
        line-height: 1;
        cursor: pointer;
        font-family: inherit;
        padding: 0.1rem 0.3rem;
        border-radius: 4px;
      }
      #main-nav .nav-more-btn:hover { color: var(--c-text2, #ccc); background: var(--c-surface, #252526); }
      #main-nav .nav-more-btn.nav-more-active { color: var(--c-text, #d4d4d4); font-weight: 600; }
      #main-nav .nav-more-menu {
        display: none;
        position: absolute;
        top: calc(100% + 6px);
        right: 0;
        min-width: 168px;
        flex-direction: column;
        background: var(--c-surface, #252526);
        border: 1px solid var(--c-line2, #333);
        border-radius: 6px;
        padding: 0.3rem;
        box-shadow: 0 6px 20px rgba(0,0,0,0.45);
        z-index: 400;
      }
      #main-nav .nav-more-menu.nav-more-open { display: flex; }
      #main-nav .nav-more-menu a.nav-link {
        display: block;
        padding: 0.36rem 0.6rem;
        border-bottom: none;
        border-radius: 4px;
      }
      #main-nav .nav-more-menu a.nav-link:hover { background: var(--c-surface2, #2d2d2d); }
      #main-nav .nav-more-menu a.nav-link.nav-active {
        border-bottom: none;
        color: var(--c-accent, #4ec9b0);
        background: var(--c-surface2, #2d2d2d);
      }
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
      #main-nav .nav-user {
        font-size: 0.75rem;
        color: var(--c-faint, #555);
        white-space: nowrap;
      }
      #main-nav .nav-logout {
        background: none;
        border: none;
        color: var(--c-faint2, #444);
        font-size: 0.75rem;
        cursor: pointer;
        font-family: inherit;
        padding: 0;
        white-space: nowrap;
      }
      #main-nav .nav-logout:hover { color: var(--c-text2, #ccc); }
      #wk-fb-btn { background:none;border:none;color:var(--c-faint2, #444);font-size:0.88rem;cursor:pointer;padding:0.1rem 0.4rem;font-family:inherit;transition:color 0.15s;line-height:1;white-space:nowrap; }
      #wk-fb-btn:hover { color:var(--c-orange, #ce9178); }
      #wk-theme-btn { background:var(--c-surface, #252526);border:1px solid var(--c-line, #3a3a3a);color:var(--c-text2, #ccc);border-radius:4px;padding:0.22rem 0.6rem;font-size:0.72rem;cursor:pointer;font-family:inherit;transition:all 0.15s;white-space:nowrap;line-height:1.1; }
      #wk-theme-btn:hover { border-color:var(--c-accent, #4ec9b0);color:var(--c-accent, #4ec9b0); }
      #wk-fb-overlay { position:fixed;inset:0;background:rgba(0,0,0,0.75);display:flex;align-items:center;justify-content:center;z-index:500; }
      #wk-fb-box { background:var(--c-surface, #252526);border:1px solid var(--c-line2, #333);border-radius:8px;padding:1.5rem;width:380px;display:flex;flex-direction:column;gap:0.75rem; }
      #wk-fb-box h3 { font-size:0.92rem;font-weight:600;color:var(--c-text, #d4d4d4);margin:0; }
      #wk-fb-box input,#wk-fb-box textarea { background:var(--c-bg, #1e1e1e);border:1px solid var(--c-line2, #333);color:var(--c-text, #d4d4d4);border-radius:4px;padding:0.45rem 0.65rem;font-size:0.84rem;width:100%;box-sizing:border-box;font-family:inherit; }
      #wk-fb-box textarea { resize:vertical;min-height:100px; }
      #wk-fb-box select { background:var(--c-bg, #1e1e1e);border:1px solid var(--c-line2, #333);color:var(--c-text, #d4d4d4);border-radius:4px;padding:0.4rem 0.5rem;font-size:0.84rem;width:100%;box-sizing:border-box;font-family:inherit; }
      #wk-fb-box .wk-fb-hint { font-size:0.72rem;color:var(--c-muted, #888);line-height:1.4; }
      #wk-fb-box .wk-fb-hint a { color:var(--c-accent, #4ec9b0); }
      .wk-fb-btn-gh { padding:0.3rem 0.8rem;border-radius:4px;font-size:0.8rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-line2, #333);background:transparent;color:var(--c-text2, #ccc);margin-right:auto; }
      .wk-fb-btn-gh:hover { border-color:var(--c-accent, #4ec9b0);color:var(--c-accent, #4ec9b0); }
      #wk-gh-link { color:var(--c-faint2, #444);font-size:0.75rem;text-decoration:none;white-space:nowrap;padding:0.1rem 0.3rem;transition:color 0.15s; }
      #wk-gh-link:hover { color:var(--c-text2, #ccc); }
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

  const LINKS = [
    { href: '/',          label: 'Home',      key: 'home' },
    { href: '/today',     label: 'Today',     key: 'today' },
    { href: '/ranking',   label: 'Ranking',   key: 'ranking' },
    { href: '/record',    label: 'Record',    key: 'record' },
    { href: '/knowledge', label: 'Knowledge', key: 'knowledge' },
    { href: '/clients',   label: 'Clients',   key: 'clients' },
    { href: '/products',  label: 'Products',  key: 'products' },
    { href: '/match',     label: 'Match',     key: 'match' },
    { href: '/opportunities', label: 'Opportunities', key: 'opportunities' },
    { href: '/outreach',  label: 'Outreach',  key: 'outreach' },
    { href: '/pipeline',  label: 'Pipeline',  key: 'pipeline' },
    { href: '/news',      label: 'News',      key: 'news' },
    { href: '/research',  label: 'Research',  key: 'research', adminOnly: true },
    { href: '/agents',    label: 'Agents',    key: 'agents',   adminOnly: true },
    { href: '/insights',  label: 'Insights',  key: 'insights', adminOnly: true },
  ];

  window.initNavbar = function ({ active = '', actions = [], subtitle = false } = {}) {
    const nav = document.getElementById('main-nav');
    if (!nav) return;

    // Admin-only links (Agents, Research) start hidden and are revealed in
    // loadNavbarUser() once /api/auth/me confirms the user is an admin.
    const linksHtml = LINKS.map(l => {
      const cls = active === l.key ? ' nav-active' : '';
      const adminAttrs = l.adminOnly ? ' data-admin-only="1" style="display:none"' : '';
      return `<a href="${l.href}" class="nav-link${cls}"${adminAttrs}>${l.label}</a>`;
    }).join('');

    const subtitleHtml = subtitle
      ? `<span class="nav-subtitle" id="navSubtitle"></span>`
      : '';

    const actionsHtml = actions.map(a => {
      const extraCls = a.teal ? ' nav-btn-teal' : a.ghost ? ' nav-btn-ghost' : '';
      return `<button id="${a.id}" class="nav-action-btn${extraCls}">${a.label}</button>`;
    }).join('');

    nav.innerHTML = `
      <span class="nav-brand">Buzzowl</span>
      ${subtitleHtml}
      <div class="nav-links" id="navLinks">${linksHtml}</div>
      <div class="nav-more-wrap" id="navMoreWrap" style="display:none">
        <button class="nav-more-btn" id="navMoreBtn" title="More pages"
                aria-haspopup="true" aria-expanded="false">⋯</button>
        <div class="nav-more-menu" id="navMoreMenu"></div>
      </div>
      <div class="nav-spacer"></div>
      <div class="nav-tools" id="navTools">
        ${actionsHtml}
        <a id="wk-gh-link" href="${GITHUB_URL}" target="_blank" rel="noopener noreferrer" title="Buzzowl on GitHub: source code, issues, discussions">GitHub</a>
        <button id="wk-fb-btn" title="Send feedback">✉</button>
        <button id="wk-theme-btn" title="Switch between the classic and new look" style="display:none"></button>
        <span class="nav-user" id="navUserDisplay"></span>
        <button class="nav-logout" id="navLogoutBtn" style="display:none">logout</button>
      </div>
    `;

    initNavOverflow();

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
      location.reload();
    });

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

  // ── Nav overflow ──────────────────────────────────────────────────────
  // The bar is a single nowrap flex row and every item has white-space:nowrap,
  // so once brand + links + page actions + the user/logout cluster are wider
  // than the viewport there is nothing left to give and the trailing controls
  // (theme toggle, org chip, logout) are simply pushed off the right edge.
  // Rather than let that happen, park the links that do not fit behind a "⋯"
  // menu: the auth controls on the right stay reachable at any width, and
  // every link is still one click away.

  // The nav links in their canonical order, captured once at render time.
  let _navLinkOrder = [];

  function closeNavMore() {
    const menu = document.getElementById('navMoreMenu');
    const btn  = document.getElementById('navMoreBtn');
    if (menu) menu.classList.remove('nav-more-open');
    if (btn)  btn.setAttribute('aria-expanded', 'false');
  }

  function reflowNav() {
    const nav   = document.getElementById('main-nav');
    const links = document.getElementById('navLinks');
    const wrap  = document.getElementById('navMoreWrap');
    const menu  = document.getElementById('navMoreMenu');
    const btn   = document.getElementById('navMoreBtn');
    if (!nav || !links || !wrap || !menu) return;

    // Reset: every link back into the bar, in the canonical order. Restoring
    // from a remembered list rather than from the menu's own order matters —
    // the admin-only links are revealed after the first reflow has already
    // run, so the menu does not always hold a contiguous tail of the bar.
    // appendChild moves existing nodes, so this re-sorts in place.
    _navLinkOrder.forEach(el => links.appendChild(el));
    closeNavMore();
    wrap.style.display = 'none';
    if (btn) btn.classList.remove('nav-more-active');

    // Carbon renders #main-nav as a fixed vertical rail that scrolls on its
    // own (and its <900px fallback scrolls horizontally), so nothing is ever
    // pushed out of reach there — leave the links alone.
    if (document.documentElement.getAttribute('data-theme') === 'carbon') return;

    const fits = () => nav.scrollWidth <= nav.clientWidth;
    if (fits()) return;

    wrap.style.display = '';
    // Hidden admin-only links measure zero and must not be parked in the menu,
    // where they would stay invisible.
    const items = Array.prototype.filter.call(
      links.children, el => el.style.display !== 'none'
    );
    for (let i = items.length - 1; i >= 0 && !fits(); i--) {
      menu.insertBefore(items[i], menu.firstChild);
    }
    if (!menu.children.length) { wrap.style.display = 'none'; return; }
    // Keep the "you are here" cue when the active page got parked.
    if (btn && menu.querySelector('.nav-active')) btn.classList.add('nav-more-active');
  }

  window.navbarReflow = reflowNav;

  let _reflowTimer = null;
  function scheduleReflow() {
    clearTimeout(_reflowTimer);
    _reflowTimer = setTimeout(reflowNav, 120);
  }

  function initNavOverflow() {
    const links = document.getElementById('navLinks');
    _navLinkOrder = links ? Array.prototype.slice.call(links.children) : [];
    const btn = document.getElementById('navMoreBtn');
    if (btn) {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const menu = document.getElementById('navMoreMenu');
        const open = menu.classList.toggle('nav-more-open');
        btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
    }
    document.addEventListener('click', (e) => {
      const wrap = document.getElementById('navMoreWrap');
      if (wrap && !wrap.contains(e.target)) closeNavMore();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeNavMore();
    });
    window.addEventListener('resize', scheduleReflow);

    // The bar keeps growing after this first measurement: pages fill the
    // subtitle with the record's name once it loads, and action buttons
    // relabel themselves ("Scan jobs" → "Scanning…"). Watch the two boxes that
    // can change width and re-measure — observing them rather than the links
    // box means reflowNav's own DOM moves cannot retrigger this.
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(scheduleReflow);
      ['navSubtitle', 'navTools'].forEach(id => {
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
    const userEl   = document.getElementById('navUserDisplay');
    const logoutEl = document.getElementById('navLogoutBtn');
    if (!userEl) return;
    if (!token) {
      userEl.textContent = '';
      if (logoutEl) logoutEl.style.display = 'none';
      return;
    }
    try {
      const res = await fetch('/api/auth/me', {
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        const d = await res.json();
        userEl.textContent = `${d.org.slug}/${d.user.username}`;
        if (logoutEl) logoutEl.style.display = '';
        window.userRole = d.user.role;
        const thanksBar = document.getElementById('wk-thanks-bar');
        if (d.user.thanks_banner) showThanksBar(document.getElementById('main-nav'));
        else if (thanksBar) thanksBar.remove();
        // UI A/B: apply the user's opted-in theme + cache it so the pre-paint
        // snippet in <head> can set it instantly (no flash) on the next load.
        try { window.wkApplyTheme(d.user.ui_variant || 'classic'); } catch (_) {}
        // Show the design toggle for EVERY logged-in user (not just admins, who
        // are the only ones who can reach Settings).
        try { window.wkRefreshThemeBtn(); } catch (_) {}
        // Reveal admin-only nav links (Agents, Research) for admins
        if (d.user.role === 'admin') {
          document.querySelectorAll('#main-nav [data-admin-only]').forEach(el => { el.style.display = ''; });
        }
        // Gear icon → /settings for admins
        const existingGear = document.getElementById('navSettingsGear');
        if (existingGear) existingGear.remove();
        if (d.user.role === 'admin') {
          const gear = document.createElement('a');
          gear.id = 'navSettingsGear';
          gear.href = '/settings';
          gear.textContent = '⚙';
          gear.title = 'Settings';
          gear.style.cssText = 'color:var(--c-faint2, #444);text-decoration:none;font-size:0.85rem;margin-left:0.5rem;transition:color 0.15s';
          gear.onmouseenter = () => { gear.style.color = '#9cdcfe'; };
          gear.onmouseleave = () => { gear.style.color = '#444'; };
          userEl.parentNode.insertBefore(gear, userEl.nextSibling);
        }
        // The org chip, logout, gear and admin links all only appear once
        // /api/auth/me answers — that is when the bar reaches its real width.
        reflowNav();
      } else {
        userEl.textContent = '';
        if (logoutEl) logoutEl.style.display = 'none';
      }
    } catch (_) {
      userEl.textContent = '';
    }
  }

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
    const carbon = (window.wkThemeVariant || 'classic') === 'carbon';
    btn.textContent = carbon ? '◑ Classic look' : '◑ New look';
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
