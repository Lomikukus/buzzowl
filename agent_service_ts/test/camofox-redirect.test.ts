// Camofox follows redirects (and page scripts) inside the browser. Whatever it
// read after landing on a non-public address must not reach the model.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { config } from '../src/config.ts';
import { fetchHtmlBrowser, fetchPageCamofox } from '../src/search.ts';

const START = 'https://93.184.216.34/start';      // public IP literal: no DNS needed

function fakeCamofox(landedOn: string) {
  const real = globalThis.fetch;
  (config as { camofoxUrl: string }).camofoxUrl = 'http://camofox.test';
  (config as { browserServiceUrl: string }).browserServiceUrl = 'http://browser-service.test';
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith('http://camofox.test/tabs') && init?.method === 'POST' && u.endsWith('/tabs'))
      return Response.json({ tabId: 't1' });
    if (u.includes('/evaluate')) {
      const expr = JSON.parse(String(init?.body)).expression as string;
      if (expr.includes('location.href') && !expr.includes('outerHTML')) return Response.json({ result: landedOn });
      return Response.json({ result: '<html>SECRET-METADATA</html>' });
    }
    if (u.includes('/snapshot')) return Response.json({ snapshot: 'SECRET-METADATA' });
    if (u.startsWith('http://camofox.test')) return new Response('', { status: 200 });
    if (u.startsWith('http://browser-service.test')) throw new Error('down');
    return new Response('<p>public page</p>', { status: 200, headers: { 'content-type': 'text/html' } });
  }) as typeof fetch;
  return () => { globalThis.fetch = real; };
}

test('fetchPageCamofox drops what it read after a redirect to the metadata service', async () => {
  const restore = fakeCamofox('http://169.254.169.254/latest/meta-data/');
  try {
    const out = await fetchPageCamofox(START);
    assert.ok(!out.includes('SECRET'), out);
  } finally { restore(); }
});

test('fetchHtmlBrowser drops camofox HTML after a redirect inward', async () => {
  const restore = fakeCamofox('http://server:8000/api/internal/clients');
  try {
    const out = await fetchHtmlBrowser(START);
    assert.ok(!out.html.includes('SECRET'), out.html);
  } finally { restore(); }
});

test('a public landing page still comes back', async () => {
  const restore = fakeCamofox('https://93.184.216.34/landed');
  try {
    assert.match(await fetchPageCamofox(START), /SECRET-METADATA/);   // the fake's content, served from a public page
  } finally { restore(); }
});
