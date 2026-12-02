/* First-run setup — connect an AI model by pasting an API key.
 *
 * Loaded by navbar.js on every page. If the workspace has no usable LLM yet,
 * an admin gets this dialog right after signing in; everyone else gets a
 * one-line notice. The key is tested with one tiny request and then stored
 * encrypted in the database — nobody has to edit .env or config.yaml.
 *
 * window.buzzowlOpenLlmSetup() opens the same dialog from Settings.
 */
(function () {
  'use strict';
  if (window.buzzowlOpenLlmSetup) return;

  const token = () => localStorage.getItem('wk_token');
  const headers = (json) => {
    const h = { 'Authorization': 'Bearer ' + token() };
    if (json) h['Content-Type'] = 'application/json';
    return h;
  };
  const LATER_KEY = 'wk_setup_later';

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === 'text') node.textContent = v;
      else if (k === 'style') node.style.cssText = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    }
    for (const c of children || []) node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    return node;
  }

  function injectStyles() {
    if (document.getElementById('wk-setup-style')) return;
    const s = document.createElement('style');
    s.id = 'wk-setup-style';
    s.textContent = `
      #wk-setup-overlay { position:fixed;inset:0;background:rgba(0,0,0,0.78);display:flex;align-items:center;justify-content:center;z-index:600;padding:1rem; }
      #wk-setup-box { background:var(--c-surface, #252526);border:1px solid var(--c-line2, #333);border-radius:10px;padding:1.5rem;width:460px;max-width:100%;max-height:92vh;overflow:auto;display:flex;flex-direction:column;gap:0.85rem;font-family:var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif);color:var(--c-text, #d4d4d4); }
      #wk-setup-box h3 { font-size:1.02rem;font-weight:600;margin:0; }
      #wk-setup-box p { font-size:0.82rem;line-height:1.45;margin:0;color:var(--c-text2, #ccc); }
      #wk-setup-box label { font-size:0.74rem;color:var(--c-muted, #888);display:block;margin-bottom:0.25rem; }
      #wk-setup-box input, #wk-setup-box select { width:100%;box-sizing:border-box;background:var(--c-bg, #1e1e1e);border:1px solid var(--c-line2, #333);color:var(--c-text, #d4d4d4);border-radius:5px;padding:0.5rem 0.6rem;font-size:0.85rem;font-family:inherit; }
      #wk-setup-box input:focus, #wk-setup-box select:focus { outline:none;border-color:var(--c-accent, #4ec9b0); }
      #wk-setup-box .wk-setup-hint { font-size:0.74rem;color:var(--c-muted, #888);margin-top:0.25rem; }
      #wk-setup-box .wk-setup-hint a { color:var(--c-accent, #4ec9b0); }
      #wk-setup-box .wk-setup-row { display:flex;gap:0.5rem;justify-content:flex-end;align-items:center;flex-wrap:wrap; }
      #wk-setup-box button { padding:0.42rem 0.95rem;border-radius:5px;font-size:0.82rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-line2, #333);background:transparent;color:var(--c-text2, #ccc); }
      #wk-setup-box button.primary { border-color:var(--c-accent, #4ec9b0);background:var(--c-accent, #4ec9b0);color:#10201c;font-weight:600; }
      #wk-setup-box button:disabled { opacity:0.5;cursor:default; }
      #wk-setup-status { font-size:0.8rem;min-height:1.1rem;line-height:1.4; }
      #wk-setup-status.err { color:var(--c-danger, #f14c4c); }
      #wk-setup-status.ok { color:var(--c-accent, #4ec9b0); }
      #wk-setup-notice { display:flex;gap:0.75rem;align-items:center;justify-content:center;flex-wrap:wrap;padding:0.4rem 1rem;font-size:0.8rem;background:rgba(206,145,120,0.14);border-bottom:1px solid var(--c-orange, #ce9178);color:var(--c-text, #d4d4d4);font-family:var(--c-font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif); }
      #wk-setup-notice button { padding:0.2rem 0.7rem;border-radius:4px;font-size:0.78rem;cursor:pointer;font-family:inherit;border:1px solid var(--c-orange, #ce9178);background:transparent;color:var(--c-text, #d4d4d4); }
    `;
    document.head.appendChild(s);
  }

  // -- the one-line notice under the navbar ---------------------------------

  function showNotice(status) {
    hideNotice();
    injectStyles();
    const bar = el('div', { id: 'wk-setup-notice', role: 'status' });
    if (status.is_admin) {
      bar.appendChild(el('span', { text: 'No AI model is connected yet, so research and summaries cannot run.' }));
      bar.appendChild(el('button', { text: 'Connect one', onclick: () => openDialog(status) }));
    } else {
      bar.appendChild(el('span', { text: 'No AI model is connected yet. Ask your workspace admin to add an API key in Settings.' }));
    }
    const nav = document.getElementById('main-nav');
    if (nav && nav.parentNode) nav.parentNode.insertBefore(bar, nav.nextSibling);
    else document.body.insertBefore(bar, document.body.firstChild);
  }

  function hideNotice() {
    const bar = document.getElementById('wk-setup-notice');
    if (bar) bar.remove();
  }

  // -- the dialog -----------------------------------------------------------

  function closeDialog() {
    const o = document.getElementById('wk-setup-overlay');
    if (o) o.remove();
  }

  function openDialog(status) {
    closeDialog();
    injectStyles();
    const presets = status.presets || [];
    const firstRun = !status.llm_ready;

    const provider = el('select', { id: 'wk-setup-provider' },
      presets.map(p => el('option', { value: p.id, text: p.label })));
    const providerHint = el('div', { class: 'wk-setup-hint' });
    const baseWrap = el('div', { style: 'display:none' }, [
      el('label', { for: 'wk-setup-base', text: 'Address' }),
      el('input', { id: 'wk-setup-base', type: 'url', placeholder: 'https://…/v1', autocomplete: 'off', spellcheck: 'false' }),
    ]);
    const key = el('input', { id: 'wk-setup-key', type: 'password', placeholder: 'Paste your API key', autocomplete: 'off', spellcheck: 'false' });
    const keyHint = el('div', { class: 'wk-setup-hint' });
    const modelList = el('datalist', { id: 'wk-setup-models' });
    const model = el('input', { id: 'wk-setup-model', list: 'wk-setup-models', placeholder: 'Press “Check key” to load the models', autocomplete: 'off', spellcheck: 'false' });
    const modelHint = el('div', { class: 'wk-setup-hint' });
    const statusEl = el('div', { id: 'wk-setup-status', role: 'status' });
    const checkBtn = el('button', { type: 'button', text: 'Check key' });
    const saveBtn = el('button', { type: 'button', class: 'primary', text: 'Test and save' });
    const laterBtn = el('button', { type: 'button', text: firstRun ? 'Later' : 'Cancel' });

    const preset = () => presets.find(p => p.id === provider.value) || {};
    const say = (text, cls) => { statusEl.textContent = text || ''; statusEl.className = cls || ''; };
    const body = () => ({ provider: provider.value, api_key: key.value.trim(), base_url: document.getElementById('wk-setup-base').value.trim(), model: model.value.trim() });
    const busy = (on) => { checkBtn.disabled = saveBtn.disabled = on; };

    function onProviderChange() {
      const p = preset();
      baseWrap.style.display = p.id === 'custom' ? '' : 'none';
      providerHint.textContent = p.hint || '';
      keyHint.textContent = '';
      if (p.key_url) {
        keyHint.appendChild(document.createTextNode('No key yet? '));
        keyHint.appendChild(el('a', { href: p.key_url, target: '_blank', rel: 'noopener noreferrer', text: 'Create one at ' + p.label }));
      } else if (p.id === 'custom') {
        keyHint.textContent = 'Leave empty for a local server that needs no key.';
      }
      modelList.replaceChildren();
      model.value = '';
      modelHint.textContent = '';
      say('');
    }

    async function post(path) {
      const r = await fetch('/api/org/setup/' + path, { method: 'POST', headers: headers(true), body: JSON.stringify(body()) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) return { ok: false, error: d.detail || ('The server answered ' + r.status) };
      return d;
    }

    async function checkKey() {
      busy(true); say('Asking the provider which models this key can use…');
      try {
        const d = await post('models');
        if (!d.ok) { say(d.error, 'err'); return false; }
        modelList.replaceChildren(...d.models.map(id => el('option', { value: id })));
        if (!model.value && d.suggested) model.value = d.suggested;
        modelHint.textContent = d.models.length
          ? d.models.length + ' models available. A sensible one is filled in; type to pick another.'
          : 'The provider listed no models. Type the model name by hand.';
        say('The key works for listing models.', 'ok');
        return true;
      } catch (e) {
        say('Could not reach this server. Is it still running?', 'err');
        return false;
      } finally { busy(false); }
    }

    async function save() {
      if (!model.value.trim()) {
        const ok = await checkKey();
        if (!ok || !model.value.trim()) { if (ok) say('Choose a model first.', 'err'); return; }
      }
      busy(true); say('Sending one short test request…');
      try {
        const d = await post('llm');
        if (!d.ok) { say(d.error, 'err'); return; }
        say('Connected. Using ' + d.model + '.', 'ok');
        sessionStorage.removeItem(LATER_KEY);
        hideNotice();
        setTimeout(() => { closeDialog(); document.dispatchEvent(new CustomEvent('buzzowl:llm-connected', { detail: d })); }, 1100);
      } catch (e) {
        say('Could not reach this server. Is it still running?', 'err');
      } finally { busy(false); }
    }

    provider.addEventListener('change', onProviderChange);
    checkBtn.addEventListener('click', checkKey);
    saveBtn.addEventListener('click', save);
    key.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); checkKey(); } });
    laterBtn.addEventListener('click', () => {
      if (firstRun) { sessionStorage.setItem(LATER_KEY, '1'); showNotice(status); }
      closeDialog();
    });

    const box = el('div', { id: 'wk-setup-box', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'wk-setup-title' }, [
      el('h3', { id: 'wk-setup-title', text: firstRun ? 'Connect an AI model' : 'Change the AI model' }),
      el('p', { text: firstRun
        ? 'Buzzowl needs an AI model to research your clients. Paste an API key from any provider below. It is tested once and stored encrypted on this server.'
        : 'Paste a key from the provider you want to use. It replaces the current one once the test succeeds.' }),
    ]);
    if (!status.can_store_keys) {
      box.appendChild(el('p', { style: 'color:var(--c-danger, #f14c4c)', text: 'This server has no encryption key yet, so it cannot store an API key safely. Re-run the installer, or set BUZZOWL_SECRET_KEY and restart.' }));
      saveBtn.disabled = checkBtn.disabled = true;
    }
    box.append(
      el('div', {}, [el('label', { for: 'wk-setup-provider', text: 'Provider' }), provider, providerHint]),
      baseWrap,
      el('div', {}, [el('label', { for: 'wk-setup-key', text: 'API key' }), key, keyHint]),
      el('div', {}, [el('label', { for: 'wk-setup-model', text: 'Model' }), model, modelList, modelHint]),
      statusEl,
      el('div', { class: 'wk-setup-row' }, [laterBtn, checkBtn, saveBtn]),
    );

    const overlay = el('div', { id: 'wk-setup-overlay' }, [box]);
    document.body.appendChild(overlay);
    if (status.llm_ready && status.source === 'workspace' && presets.some(p => p.id === status.provider)) {
      provider.value = status.provider;
    }
    onProviderChange();
    key.focus();
  }

  // -- wiring ---------------------------------------------------------------

  async function fetchStatus() {
    if (!token()) return null;
    try {
      const r = await fetch('/api/org/setup/status', { headers: headers(), cache: 'no-store' });
      return r.ok ? await r.json() : null;
    } catch (_) { return null; }
  }

  window.buzzowlOpenLlmSetup = async function () {
    const status = await fetchStatus();
    if (status && status.is_admin) openDialog(status);
  };

  async function init() {
    if (location.pathname === '/login') return;
    const status = await fetchStatus();
    if (!status || status.llm_ready) return;
    if (status.is_admin && !sessionStorage.getItem(LATER_KEY)) openDialog(status);
    else showNotice(status);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
