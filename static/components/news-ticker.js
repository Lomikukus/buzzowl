/*
 * news-ticker.js — a slim strip of the newest news-feed headlines (newsfeeds.py).
 *
 * One line per page mounts it, right below the nav:
 *   <script src="/static/components/news-ticker.js?v=20261212a" defer></script>
 *
 * - scrolls horizontally; pauses on hover / keyboard focus / the pause button
 *   (the choice is remembered); with prefers-reduced-motion it is a static,
 *   horizontally scrollable list instead
 * - client-matched headlines first (filled up with org-wide ones), client badge
 * - a headline opens the article in a new tab (rel="noopener noreferrer") and is
 *   marked read; "All news" opens the Feed tab on /news
 * - feed text is untrusted: everything is built with createElement/textContent,
 *   and only http(s) links are used
 * - hides itself when there is nothing to show or the API is unavailable
 */
(function () {
  'use strict';
  if (window.__bzNewsTicker) return;
  window.__bzNewsTicker = true;

  var REFRESH_MS = 5 * 60 * 1000;
  var MAX_ITEMS = 24;
  var MIN_CLIENT_ITEMS = 8;      // fewer client headlines than this → fill with org-wide news
  var SPEED_PX_S = 50;
  var PAUSE_KEY = 'wk_ticker_paused';
  var motionQuery = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;

  var CSS = [
    '.bz-ticker{display:flex;align-items:center;gap:.5rem;height:32px;flex-shrink:0;padding:0 .6rem;',
    ' background:var(--c-bg2,#1a1a1a);border-bottom:1px solid var(--c-linefaint,#222);font-size:.76rem;',
    ' color:var(--c-text,#d4d4d4);overflow:hidden;position:relative;z-index:1}',
    '.bz-ticker[hidden]{display:none}',
    '.bz-ticker-label{display:inline-flex;align-items:center;gap:.35rem;flex-shrink:0;font-weight:700;',
    ' font-size:.64rem;letter-spacing:.08em;text-transform:uppercase;color:var(--c-accent,#4ec9b0);text-decoration:none}',
    '.bz-ticker-label:hover{text-decoration:underline}',
    '.bz-ticker-dot{width:6px;height:6px;border-radius:50%;background:var(--c-accent,#4ec9b0);',
    ' box-shadow:0 0 0 0 var(--c-accent,#4ec9b0);animation:bz-ticker-pulse 2.4s ease-out infinite}',
    '@keyframes bz-ticker-pulse{0%{box-shadow:0 0 0 0 rgba(78,201,176,.5)}70%,100%{box-shadow:0 0 0 6px rgba(78,201,176,0)}}',
    '.bz-ticker-viewport{flex:1;min-width:0;overflow:hidden;height:100%;display:flex;align-items:center;',
    ' -webkit-mask-image:linear-gradient(90deg,transparent 0,#000 18px,#000 calc(100% - 28px),transparent 100%);',
    ' mask-image:linear-gradient(90deg,transparent 0,#000 18px,#000 calc(100% - 28px),transparent 100%)}',
    '.bz-ticker-track{display:flex;width:max-content;animation:bz-ticker-scroll var(--bz-ticker-dur,60s) linear infinite;will-change:transform}',
    '.bz-ticker.paused .bz-ticker-track,.bz-ticker-viewport:hover .bz-ticker-track,',
    '.bz-ticker-viewport:focus-within .bz-ticker-track{animation-play-state:paused}',
    '@keyframes bz-ticker-scroll{from{transform:translateX(0)}to{transform:translateX(-50%)}}',
    '.bz-ticker-list{display:flex;align-items:center;list-style:none;margin:0;padding:0}',
    '.bz-ticker-item{display:inline-flex;align-items:center;gap:.4rem;white-space:nowrap;padding:0 1.1rem 0 0;margin-right:1.1rem;',
    ' border-right:1px solid var(--c-line,#2a2a2a)}',
    '.bz-ticker-client{font-size:.62rem;font-weight:700;padding:.06rem .42rem;border-radius:8px;',
    ' background:var(--c-accenttint,#1a3a2e);color:var(--c-accent,#4ec9b0);text-decoration:none}',
    '.bz-ticker-client:hover{text-decoration:underline}',
    '.bz-ticker-item a.bz-ticker-title{color:var(--c-texthi,#e6e6e6);text-decoration:none}',
    '.bz-ticker-item a.bz-ticker-title:hover,.bz-ticker-item a.bz-ticker-title:focus{text-decoration:underline;outline:none}',
    '.bz-ticker-item.read a.bz-ticker-title{color:var(--c-muted,#888)}',
    '.bz-ticker-meta{color:var(--c-muted,#888);font-size:.68rem}',
    '.bz-ticker-btn{flex-shrink:0;background:none;border:1px solid var(--c-line2,#333);color:var(--c-muted,#888);',
    ' border-radius:4px;width:24px;height:22px;padding:0;cursor:pointer;font-size:.7rem;line-height:1}',
    '.bz-ticker-btn:hover,.bz-ticker-btn:focus-visible{color:var(--c-text,#d4d4d4);border-color:var(--c-faint,#555)}',
    '.bz-ticker-all{flex-shrink:0;color:var(--c-blue,#569cd6);text-decoration:none;font-size:.7rem}',
    '.bz-ticker-all:hover{text-decoration:underline}',
    /* reduced motion: a static list the user scrolls by hand */
    '.bz-ticker.static .bz-ticker-viewport{overflow-x:auto;-webkit-mask-image:none;mask-image:none;scrollbar-width:thin}',
    '.bz-ticker.static .bz-ticker-track{animation:none}',
    '.bz-ticker.static .bz-ticker-btn{display:none}',
    '@media (prefers-reduced-motion: reduce){.bz-ticker-track{animation:none!important}.bz-ticker-dot{animation:none}}',
    '@media (max-width:640px){.bz-ticker-meta{display:none}.bz-ticker-all{display:none}}'
  ].join('\n');

  function token() { try { return localStorage.getItem('wk_token'); } catch (_) { return null; } }
  function headers() { var t = token(); return t ? { 'Authorization': 'Bearer ' + t } : {}; }

  function safeUrl(u) {
    try {
      var x = new URL(String(u || ''), location.href);
      return (x.protocol === 'https:' || x.protocol === 'http:') ? x.href : '';
    } catch (_) { return ''; }
  }

  function age(iso) {
    var t = Date.parse(iso || '');
    if (!t) return '';
    var m = Math.max(0, Math.floor((Date.now() - t) / 60000));
    if (m < 2) return 'just now';
    if (m < 60) return m + 'm';
    var h = Math.floor(m / 60);
    if (h < 24) return h + 'h';
    return Math.floor(h / 24) + 'd';
  }

  function node(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function isStatic() { return !!(motionQuery && motionQuery.matches); }
  function isPaused() { try { return localStorage.getItem(PAUSE_KEY) === '1'; } catch (_) { return false; } }

  var root, viewport, track, pauseBtn, lastKey = '';

  function build() {
    if (!document.getElementById('bz-ticker-css')) {
      var style = node('style');
      style.id = 'bz-ticker-css';
      style.textContent = CSS;
      document.head.appendChild(style);
    }
    root = node('div', 'bz-ticker');
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'News ticker');
    root.hidden = true;

    var label = node('a', 'bz-ticker-label');
    label.href = '/news#feed';
    label.title = 'Open the news feed';
    label.appendChild(node('span', 'bz-ticker-dot'));
    label.appendChild(document.createTextNode('News'));

    viewport = node('div', 'bz-ticker-viewport');
    track = node('div', 'bz-ticker-track');
    viewport.appendChild(track);

    pauseBtn = node('button', 'bz-ticker-btn');
    pauseBtn.type = 'button';
    pauseBtn.addEventListener('click', function () {
      var paused = !root.classList.contains('paused');
      try { localStorage.setItem(PAUSE_KEY, paused ? '1' : '0'); } catch (_) {}
      applyPause(paused);
    });

    var all = node('a', 'bz-ticker-all', 'All news →');
    all.href = '/news#feed';

    root.appendChild(label);
    root.appendChild(viewport);
    root.appendChild(pauseBtn);
    root.appendChild(all);

    track.addEventListener('click', function (e) {
      var a = e.target.closest ? e.target.closest('a.bz-ticker-title') : null;
      if (!a || !a.dataset.doc) return;
      var li = a.closest('.bz-ticker-item');
      if (li) li.classList.add('read');
      try {
        fetch('/api/news/items/read', {
          method: 'POST', keepalive: true,
          headers: Object.assign({ 'Content-Type': 'application/json' }, headers()),
          body: JSON.stringify({ doc_ids: [a.dataset.doc] })
        }).catch(function () {});
      } catch (_) {}
    });

    if (motionQuery && motionQuery.addEventListener) {
      motionQuery.addEventListener('change', function () { lastKey = ''; refresh(); });
    }
    applyPause(isPaused());
  }

  function applyPause(paused) {
    root.classList.toggle('paused', paused);
    pauseBtn.textContent = paused ? '▶' : '❚❚';
    pauseBtn.title = paused ? 'Resume the ticker' : 'Pause the ticker';
    pauseBtn.setAttribute('aria-label', pauseBtn.title);
    pauseBtn.setAttribute('aria-pressed', paused ? 'true' : 'false');
  }

  function itemNode(it, decorative) {
    var li = node('li', 'bz-ticker-item' + (it.read ? ' read' : ''));
    var client = (it.clients || [])[0];
    if (client && client.name) {
      var badge = node('a', 'bz-ticker-client', client.name);
      badge.href = '/client/' + encodeURIComponent(client.name);
      badge.title = 'Open ' + client.name;
      if (decorative) badge.tabIndex = -1;
      li.appendChild(badge);
    }
    var url = safeUrl(it.url);
    var title = node(url ? 'a' : 'span', 'bz-ticker-title', it.title || '');
    if (url) {
      title.href = url;
      title.target = '_blank';
      title.rel = 'noopener noreferrer';
      title.dataset.doc = it.doc_id || '';
      title.title = (it.summary || it.title || '').slice(0, 300);
      if (decorative) title.tabIndex = -1;
    }
    li.appendChild(title);
    var meta = [it.source || it.feed_label || '', age(it.published_at)].filter(Boolean).join(' · ');
    if (meta) li.appendChild(node('span', 'bz-ticker-meta', meta));
    return li;
  }

  function render(items) {
    var key = items.map(function (i) { return i.doc_id + (i.read ? 'r' : ''); }).join('|') + (isStatic() ? 's' : 'm');
    if (key === lastKey) return;
    lastKey = key;
    while (track.firstChild) track.removeChild(track.firstChild);
    if (!items.length) { root.hidden = true; return; }

    var stat = isStatic();
    root.classList.toggle('static', stat);
    var list = node('ul', 'bz-ticker-list');
    items.forEach(function (it) { list.appendChild(itemNode(it, false)); });
    track.appendChild(list);
    if (!stat) {
      // second copy for a seamless loop; hidden from assistive tech and the tab order
      var copy = node('ul', 'bz-ticker-list');
      copy.setAttribute('aria-hidden', 'true');
      items.forEach(function (it) { copy.appendChild(itemNode(it, true)); });
      track.appendChild(copy);
    }
    root.hidden = false;
    if (!stat) {
      var width = list.getBoundingClientRect().width || 1200;
      track.style.setProperty('--bz-ticker-dur', Math.max(20, Math.round(width / SPEED_PX_S)) + 's');
    }
  }

  function pick(items) {
    var mine = items.filter(function (i) { return (i.clients || []).length; });
    var chosen = mine.slice(0, MAX_ITEMS);
    if (chosen.length < MIN_CLIENT_ITEMS) {
      items.forEach(function (i) {
        if (chosen.length < MAX_ITEMS && chosen.indexOf(i) === -1) chosen.push(i);
      });
    }
    chosen.sort(function (a, b) { return String(b.published_at || '').localeCompare(String(a.published_at || '')); });
    return chosen;
  }

  function refresh() {
    if (!token()) return;
    var since = new Date(Date.now() - 7 * 864e5).toISOString().slice(0, 19) + 'Z';
    fetch('/api/news/items?limit=60&since=' + encodeURIComponent(since), { headers: headers() })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { render(d && d.items ? pick(d.items) : []); })
      .catch(function () { /* keep what is shown */ });
  }

  function mount() {
    if (root) return;
    build();
    var nav = document.getElementById('main-nav');
    if (nav && nav.parentNode) nav.insertAdjacentElement('afterend', root);
    else document.body.insertBefore(root, document.body.firstChild);
    refresh();
    setInterval(function () { if (!document.hidden) refresh(); }, REFRESH_MS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
})();
