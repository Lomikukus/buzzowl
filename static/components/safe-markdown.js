/* Safe markdown rendering — the only way a page may turn markdown into HTML.
 *
 * Agent-written documents are built from web pages, shared documents arrive
 * from other installs, and chat answers quote both — so markdown here is
 * untrusted input. marked passes raw HTML through, which means
 * `el.innerHTML = marked.parse(x)` runs whatever a fetched page smuggled in
 * (and the session token lives in localStorage). renderMarkdown() sanitises
 * the result with DOMPurify first.
 *
 * Fails closed: if marked or DOMPurify did not load, the text is shown
 * escaped — never as unsanitised HTML.
 *
 * Load order: marked, DOMPurify, then this file.
 */
(function () {
  'use strict';

  var SANITIZE = {
    USE_PROFILES: { html: true },          // HTML only — no SVG, no MathML
    FORBID_TAGS: ['style', 'form', 'input', 'button', 'textarea', 'select', 'option'],
    FORBID_ATTR: ['style'],
  };

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function plain(text) {
    return escapeHtml(text).replace(/\n/g, '<br>');
  }

  function ready() {
    return typeof marked !== 'undefined' && typeof marked.parse === 'function' &&
           typeof DOMPurify !== 'undefined' && typeof DOMPurify.sanitize === 'function' &&
           DOMPurify.isSupported !== false;
  }

  /** Markdown source → sanitised HTML string, safe to assign to innerHTML. */
  window.renderMarkdown = function (src) {
    var text = src == null ? '' : String(src);
    if (!ready()) return plain(text);
    try {
      return DOMPurify.sanitize(marked.parse(text), SANITIZE);
    } catch (_) {
      return plain(text);
    }
  };
})();
