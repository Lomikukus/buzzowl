/**
 * urlguard.ts — refuse fetches to non-public addresses (SSRF guard).
 *
 * fetch_page takes its URL from the model, and the model reads untrusted web
 * pages. Without a check, a page can talk an agent into fetching
 * http://server:8000/api/internal/…, http://db:5432, localhost, or a cloud
 * metadata endpoint (169.254.169.254) — from inside the compose network.
 *
 * Only http(s) URLs whose host resolves exclusively to globally routable
 * addresses pass. guardedFetch() re-checks every redirect hop.
 *
 * Mirrors netguard.py on the Python side — keep the two in step.
 *
 * Known limit: the name is resolved here and again by the HTTP client or the
 * browser, so a hostile DNS server can answer differently the second time (DNS
 * rebinding), and a browser follows redirects on its own. Closing that needs an
 * egress policy on the network; this removes the direct routes.
 */
import { lookup } from 'node:dns/promises';
import { isIP } from 'node:net';

export const MAX_REDIRECTS = 5;
const REDIRECT_CODES = new Set([301, 302, 303, 307, 308]);

const BLOCKED_HOSTS = new Set(['localhost', 'host.docker.internal', 'metadata.google.internal']);
const BLOCKED_SUFFIXES = ['.localhost', '.local', '.internal', '.lan', '.home.arpa'];

export class BlockedUrlError extends Error {
  constructor(reason: string) {
    super(`blocked URL: ${reason}`);
    this.name = 'BlockedUrlError';
  }
}

export type Resolver = (host: string) => Promise<string[]>;

const dnsResolve: Resolver = async (host) =>
  (await lookup(host, { all: true, verbatim: true })).map(a => a.address);

function ipv4IsPublic(ip: string): boolean {
  const [a, b, c] = ip.split('.').map(Number);
  if (a === 0 || a === 10 || a === 127) return false;          // this network, private, loopback
  if (a === 100 && b >= 64 && b <= 127) return false;          // carrier-grade NAT
  if (a === 169 && b === 254) return false;                    // link-local, cloud metadata
  if (a === 172 && b >= 16 && b <= 31) return false;           // private
  if (a === 192 && b === 168) return false;                    // private
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false; // IETF protocol, TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return false;       // benchmarking
  if (a === 198 && b === 51 && c === 100) return false;        // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return false;         // TEST-NET-3
  if (a >= 224) return false;                                  // multicast, reserved, broadcast
  return true;
}

/** Expand an IPv6 literal to its 8 16-bit groups, or null if it is not one. */
function ipv6Groups(ip: string): number[] | null {
  let s = ip.split('%', 1)[0];                                 // drop a zone id
  const lastColon = s.lastIndexOf(':');
  const tail = s.slice(lastColon + 1);
  if (tail.includes('.')) {                                    // embedded dotted IPv4
    if (isIP(tail) !== 4) return null;
    const [a, b, c, d] = tail.split('.').map(Number);
    s = `${s.slice(0, lastColon + 1)}${((a << 8) | b).toString(16)}:${((c << 8) | d).toString(16)}`;
  }
  const halves = s.split('::');
  if (halves.length > 2) return null;
  const head = halves[0] ? halves[0].split(':') : [];
  const rest = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
  const missing = 8 - head.length - rest.length;
  if (halves.length === 1 ? missing !== 0 : missing < 0) return null;
  const groups = [...head, ...Array(halves.length === 2 ? missing : 0).fill('0'), ...rest]
    .map(g => parseInt(g, 16));
  return groups.length === 8 && groups.every(g => Number.isInteger(g) && g >= 0 && g <= 0xffff)
    ? groups : null;
}

function v4FromGroups(hi: number, lo: number): string {
  return `${hi >> 8}.${hi & 0xff}.${lo >> 8}.${lo & 0xff}`;
}

function ipv6IsPublic(ip: string): boolean {
  const g = ipv6Groups(ip);
  if (!g) return false;
  // ::ffff:a.b.c.d (IPv4-mapped) and 64:ff9b::/96 (NAT64) carry an IPv4 address
  if (g.slice(0, 5).every(x => x === 0) && g[5] === 0xffff) return ipv4IsPublic(v4FromGroups(g[6], g[7]));
  if (g[0] === 0x64 && g[1] === 0xff9b && g.slice(2, 6).every(x => x === 0)) {
    return ipv4IsPublic(v4FromGroups(g[6], g[7]));
  }
  if (g[0] === 0x2002) return ipv4IsPublic(v4FromGroups(g[1], g[2]));   // 6to4
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;                 // documentation
  if (g[0] === 0x2001 && g[1] === 0) return false;                      // Teredo
  // everything public lives in 2000::/3; that excludes ::, ::1, fc00::/7 (ULA),
  // fe80::/10 (link-local), fec0::/10 and ff00::/8 (multicast)
  return (g[0] & 0xe000) === 0x2000;
}

function ipIsPublic(ip: string): boolean {
  const bare = ip.split('%', 1)[0];
  const kind = isIP(bare);
  if (kind === 4) return ipv4IsPublic(bare);
  if (kind === 6) return ipv6IsPublic(bare);
  return false;
}

/** Why `url` may not be fetched, or null when it is fine. */
export async function blockedReason(url: string, resolve: Resolver = dnsResolve): Promise<string | null> {
  let parsed: URL;
  try {
    parsed = new URL(String(url ?? '').trim());
  } catch {
    return 'not a valid URL';
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return 'only http and https URLs are allowed';
  }
  // WHATWG URL already normalises 2130706433 / 0x7f000001 / 127.1 to dotted form.
  const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (!host) return 'URL has no host';

  if (isIP(host)) return ipIsPublic(host) ? null : 'address is not public';

  if (BLOCKED_HOSTS.has(host) || BLOCKED_SUFFIXES.some(s => host.endsWith(s))) {
    return 'host is a local or internal name';
  }
  // a bare name is a container or LAN host (`db`, `server`, `camofox`), never a public site
  if (!host.includes('.')) return 'host is a local or internal name';

  let addresses: string[];
  try {
    addresses = await resolve(host);
  } catch {
    return 'host does not resolve';
  }
  if (!addresses.length) return 'host does not resolve';
  return addresses.every(ipIsPublic) ? null : 'host resolves to a non-public address';
}

export async function assertPublicUrl(url: string, resolve: Resolver = dnsResolve): Promise<void> {
  const reason = await blockedReason(url, resolve);
  if (reason) throw new BlockedUrlError(reason);
}

/** fetch() that validates the URL and every redirect target before requesting it. */
export async function guardedFetch(
  url: string,
  init: RequestInit = {},
  resolve: Resolver = dnsResolve,
  fetchImpl: typeof fetch = fetch,
): Promise<Response> {
  let current = url;
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    await assertPublicUrl(current, resolve);
    const resp = await fetchImpl(current, { ...init, redirect: 'manual' });
    const location = REDIRECT_CODES.has(resp.status) ? resp.headers.get('location') : null;
    if (!location) return resp;
    await resp.body?.cancel().catch(() => {});
    current = new URL(location, current).toString();
  }
  throw new BlockedUrlError('too many redirects');
}
