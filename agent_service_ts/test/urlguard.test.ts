// SSRF guard for fetch_page — run with `npm test` (tsx --test).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { BlockedUrlError, MAX_REDIRECTS, blockedReason, guardedFetch } from '../src/urlguard.ts';

const PUBLIC = ['93.184.216.34'];
const DNS: Record<string, string[]> = {
  'example.com': PUBLIC,
  'news.example.com': PUBLIC,
  'dual.example.com': ['93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946'],
  'rebind.example.com': ['93.184.216.34', '10.0.0.5'],
  'intranet.example.com': ['192.168.1.10'],
  'meta.example.com': ['169.254.169.254'],
  'v6local.example.com': ['fe80::1%eth0'],
};
const resolve = async (host: string) => {
  if (!(host in DNS)) throw new Error('ENOTFOUND');
  return DNS[host];
};

const ALLOWED = [
  'https://example.com/',
  'http://news.example.com:8443/a?b=1',
  'https://dual.example.com/',
  'https://93.184.216.34/',
  'https://[2606:2800:220:1:248:1893:25c8:1946]/',
  'HTTPS://EXAMPLE.COM./path',
];

const BLOCKED = [
  // this machine
  'http://localhost:8000/api/internal/clients',
  'http://127.0.0.1:8001/runs',
  'http://127.1/',
  'http://[::1]:5432/',
  'http://0.0.0.0/',
  'http://app.localhost/',
  'http://host.docker.internal:8000/',
  // the compose network
  'http://db:5432/',
  'http://server:8000/api/internal/clients',
  'http://camofox:9377/tabs',
  'http://searxng:8080/',
  // parser differentials netguard.py blocks too: WHATWG URL reads a backslash
  // as a path separator, so these land on the inner host and are refused there
  'http://127.0.0.1:8001\\@example.com/runs',
  'http://169.254.169.254\\@example.com/latest/meta-data/',
  // private ranges, link-local, metadata, CGNAT
  'http://10.0.0.5/',
  'http://172.16.4.4/',
  'http://192.168.1.1/admin',
  'http://169.254.169.254/latest/meta-data/',
  'http://100.64.0.1/',
  'http://metadata.google.internal/computeMetadata/v1/',
  'http://printer.local/',
  'http://nas.lan/',
  // IPv6 forms of the same
  'http://[fe80::1]/',
  'http://[fd00::1]/',
  'http://[::ffff:10.0.0.1]/',
  'http://[::ffff:127.0.0.1]/',
  'http://[64:ff9b::a00:1]/',
  'http://[2002:a00:1::]/',
  'http://[::]/',
  // integer / hex / octal spellings of 127.0.0.1
  'http://2130706433/',
  'http://0x7f000001/',
  'http://017700000001/',
  // names that resolve inward
  'https://intranet.example.com/',
  'https://meta.example.com/',
  'https://rebind.example.com/',
  'https://v6local.example.com/',
  'https://does-not-exist.example.com/',
  // not http(s)
  'file:///etc/passwd',
  'ftp://example.com/',
  'javascript:alert(1)',
  'example.com',
  '',
];

for (const url of ALLOWED) {
  test(`allows ${url}`, async () => {
    assert.equal(await blockedReason(url, resolve), null);
  });
}

for (const url of BLOCKED) {
  test(`blocks ${url || '(empty)'}`, async () => {
    assert.notEqual(await blockedReason(url, resolve), null);
  });
}

function fakeFetch(responses: Array<{ status: number; location?: string; body?: string }>) {
  const calls: string[] = [];
  const impl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push(String(input));
    assert.equal(init?.redirect, 'manual');
    const r = responses[Math.min(calls.length - 1, responses.length - 1)];
    return new Response(r.status >= 300 && r.status < 400 ? null : (r.body ?? 'ok'), {
      status: r.status,
      headers: r.location ? { location: r.location } : {},
    });
  }) as typeof fetch;
  return { impl, calls };
}

test('guardedFetch follows public redirects, relative and absolute', async () => {
  const { impl, calls } = fakeFetch([
    { status: 302, location: '/next' },
    { status: 301, location: 'https://news.example.com/x' },
    { status: 200, body: 'done' },
  ]);
  const resp = await guardedFetch('https://example.com/start', {}, resolve, impl);
  assert.equal(await resp.text(), 'done');
  assert.deepEqual(calls, ['https://example.com/start', 'https://example.com/next', 'https://news.example.com/x']);
});

for (const target of [
  'http://169.254.169.254/latest/meta-data/',
  'http://server:8000/api/internal/clients',
  'http://localhost:8001/runs',
  'https://intranet.example.com/',
  'file:///etc/passwd',
]) {
  test(`guardedFetch refuses a redirect to ${target}`, async () => {
    const { impl, calls } = fakeFetch([{ status: 302, location: target }, { status: 200, body: 'secret' }]);
    await assert.rejects(guardedFetch('https://example.com/start', {}, resolve, impl), BlockedUrlError);
    assert.equal(calls.length, 1);            // the internal target was never requested
  });
}

test('guardedFetch never requests a blocked URL', async () => {
  const { impl, calls } = fakeFetch([{ status: 200 }]);
  await assert.rejects(guardedFetch('http://127.0.0.1:8001/runs', {}, resolve, impl), BlockedUrlError);
  assert.equal(calls.length, 0);
});

test('guardedFetch stops redirect loops', async () => {
  const { impl, calls } = fakeFetch([{ status: 302, location: 'https://example.com/again' }]);
  await assert.rejects(guardedFetch('https://example.com/again', {}, resolve, impl), BlockedUrlError);
  assert.equal(calls.length, MAX_REDIRECTS + 1);
});
