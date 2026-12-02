/**
 * reach.ts — platform connectors for agents, starting with LinkedIn job listings.
 *
 * This is the LinkedIn channel of Agent-Reach (https://github.com/Panniantong/Agent-Reach,
 * MIT) rebuilt for a headless server: the same two actions (`jobs` search, `read`
 * one posting), the same result envelope, the same ordered-backends-with-fallback
 * design. Agent-Reach itself cannot run here — its LinkedIn channel drives a
 * desktop Chromium that a person has logged in to (`li_at` cookie), and its
 * fallback sends the query to two third-party services. This version needs no
 * account and talks to nobody but LinkedIn and the self-hosted search:
 *
 *   backend "linkedin-guest"  LinkedIn's public, logged-out job pages, fetched
 *                             through the browser stack (LinkedIn answers plain
 *                             HTTP clients with 429).
 *   backend "search"          the self-hosted SearXNG, restricted to
 *                             linkedin.com/jobs/view — used when LinkedIn
 *                             refuses or returns nothing.
 *
 * Open positions are a hiring signal: what a company staffs up for is what it
 * is investing in. Only public job postings are read — never profiles.
 */
import { config } from './config.js';
import { fetchHtmlBrowser, webSearch } from './search.js';

// -- result envelope (Agent-Reach schema_version 1) ---------------------------

export type ReachErrorCode =
  | 'RATE_LIMITED' | 'PLATFORM_BLOCKED' | 'UPSTREAM_BROKEN' | 'NOT_FOUND' | 'BAD_INPUT' | 'TIMEOUT';

export interface ReachItem {
  title: string | null;
  url: string | null;
  author: string | null;        // for a job: the hiring company
  published_at: string | null;  // ISO date when known
  text: string | null;
  raw: Record<string, unknown> | null;
}

export interface ReachResult {
  schema_version: 1;
  ok: boolean;
  channel: string;
  action: string;
  backend: string | null;
  items: ReachItem[];
  meta: { elapsed_ms: number; attempts: Array<{ backend: string; ok: boolean; error?: string }> };
  error: { code: ReachErrorCode; message: string } | null;
}

export class ReachError extends Error {
  constructor(public code: ReachErrorCode, message: string) {
    super(message);
    this.name = 'ReachError';
  }
}

type Backend = { name: string; run: () => Promise<ReachItem[]> };

/** Try each backend in order; the first one that returns items wins. */
async function dispatch(channel: string, action: string, backends: Backend[]): Promise<ReachResult> {
  const started = Date.now();
  const attempts: ReachResult['meta']['attempts'] = [];
  let lastError: ReachError | null = null;
  for (const b of backends) {
    try {
      const items = await b.run();
      attempts.push({ backend: b.name, ok: true });
      if (items.length) {
        return { schema_version: 1, ok: true, channel, action, backend: b.name, items,
                 meta: { elapsed_ms: Date.now() - started, attempts }, error: null };
      }
    } catch (err) {
      lastError = err instanceof ReachError ? err : new ReachError('UPSTREAM_BROKEN', String(err).slice(0, 200));
      attempts.push({ backend: b.name, ok: false, error: `${lastError.code}: ${lastError.message}` });
    }
  }
  const meta = { elapsed_ms: Date.now() - started, attempts };
  // every backend answered, none had anything: an honest empty result, not a failure
  if (attempts.some(a => a.ok)) {
    return { schema_version: 1, ok: true, channel, action, backend: attempts.find(a => a.ok)!.backend, items: [], meta, error: null };
  }
  const error = lastError ?? new ReachError('UPSTREAM_BROKEN', 'no backend available');
  return { schema_version: 1, ok: false, channel, action, backend: null, items: [], meta,
           error: { code: error.code, message: error.message } };
}

// -- small HTML helpers -------------------------------------------------------

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };

export function decodeEntities(s: string): string {
  return s
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(parseInt(d, 10)))
    .replace(/&([a-z]+);/gi, (m, name) => ENTITIES[name.toLowerCase()] ?? m);
}

/** HTML fragment → plain text (block tags become line breaks). */
export function htmlToText(html: string): string {
  return decodeEntities(
    html
      .replace(/<(script|style)[^>]*>[\s\S]*?<\/\1>/gi, '')
      .replace(/<\s*(br|\/p|\/div|\/li|\/h[1-6]|\/ul|\/ol)\s*\/?>/gi, '\n')
      .replace(/<li[^>]*>/gi, '- ')
      .replace(/<[^>]+>/g, ''),
  ).replace(/[ \t ]+/g, ' ').replace(/ *\n */g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}

function firstMatch(html: string, re: RegExp): string {
  const m = re.exec(html);
  return m ? htmlToText(m[1]) : '';
}

// -- LinkedIn: job ids, URLs, company matching --------------------------------

const LINKEDIN_HOST_RE = /^([a-z0-9-]+\.)?linkedin\.com$/i;

/** The numeric id in a linkedin.com/jobs/view/… URL, or null. Regional hosts and title slugs are fine. */
export function linkedinJobId(url: string): string | null {
  let u: URL;
  try { u = new URL(url); } catch { return null; }
  if (!LINKEDIN_HOST_RE.test(u.hostname)) return null;
  const m = /^\/jobs\/view\/(?:[^/]+-)?(\d+)\/?$/.exec(u.pathname);
  return m ? m[1] : null;
}

export const linkedinJobUrl = (id: string): string => `https://www.linkedin.com/jobs/view/${id}`;

const LEGAL_SUFFIXES = /\b(gmbh|ag|se|kg|kgaa|ohg|ug|mbh|co|inc|llc|ltd|limited|plc|corp|corporation|company|group|holding|holdings|sa|sas|srl|bv|nv|ab|oy|as|spa|sarl|pty)\b/g;

function companyKey(name: string): string {
  return name.toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '')
    .replace(/&/g, ' and ').replace(/[^a-z0-9 ]+/g, ' ').replace(LEGAL_SUFFIXES, ' ')
    .replace(/\s+/g, ' ').trim();
}

/** Is `hiring` the company we asked about? "Siemens AG" ~ "Siemens", "Siemens Energy" ~ "Siemens". */
export function sameCompany(wanted: string, hiring: string): boolean {
  const a = companyKey(wanted);
  const b = companyKey(hiring);
  if (!a || !b) return false;
  if (a === b) return true;
  const [short, long] = a.length <= b.length ? [a, b] : [b, a];
  return short.length >= 3 && (` ${long} `).includes(` ${short} `);
}

// -- LinkedIn: parsing the public (logged-out) pages --------------------------

/** Job cards from the public job-search HTML (the /jobs-guest/…/search fragment or the /jobs/search page). */
export function parseJobSearch(html: string): ReachItem[] {
  const items: ReachItem[] = [];
  const seen = new Set<string>();
  // one card per `data-entity-urn="urn:li:jobPosting:<id>"`; cut the page at those markers
  const parts = html.split(/(?=<[^>]+data-entity-urn="urn:li:jobPosting:\d+")/);
  for (const part of parts) {
    const id = /data-entity-urn="urn:li:jobPosting:(\d+)"/.exec(part)?.[1];
    if (!id || seen.has(id)) continue;
    const title = firstMatch(part, /class="[^"]*base-search-card__title[^"]*"[^>]*>([\s\S]*?)<\/h3>/);
    if (!title) continue;
    seen.add(id);
    const company = firstMatch(part, /class="[^"]*base-search-card__subtitle[^"]*"[^>]*>([\s\S]*?)<\/h4>/);
    const location = firstMatch(part, /class="[^"]*job-search-card__location[^"]*"[^>]*>([\s\S]*?)<\/span>/);
    const posted = /<time[^>]*datetime="([^"]+)"/.exec(part)?.[1] ?? null;
    items.push({
      title,
      url: linkedinJobUrl(id),
      author: company || null,
      published_at: posted,
      text: location || null,
      raw: { job_id: id, location: location || null },
    });
  }
  return items;
}

/** One posting from the public job page (the /jobs-guest/…/jobPosting/<id> fragment or /jobs/view/<id>). */
export function parseJobPosting(html: string, id: string): ReachItem | null {
  const title = firstMatch(html, /class="[^"]*top-card-layout__title[^"]*"[^>]*>([\s\S]*?)<\/h[12]>/)
    || firstMatch(html, /class="[^"]*topcard__title[^"]*"[^>]*>([\s\S]*?)<\/h[12]>/);
  const description = firstMatch(html, /class="[^"]*show-more-less-html__markup[^"]*"[^>]*>([\s\S]*?)<\/div>/)
    || firstMatch(html, /class="[^"]*description__text[^"]*"[^>]*>([\s\S]*?)<\/section>/);
  if (!title && !description) return null;
  const company = firstMatch(html, /class="[^"]*topcard__org-name-link[^"]*"[^>]*>([\s\S]*?)<\/a>/)
    || firstMatch(html, /class="[^"]*topcard__flavor[^"]*"[^>]*>([\s\S]*?)<\/span>/);
  const location = firstMatch(html, /class="[^"]*topcard__flavor topcard__flavor--bullet[^"]*"[^>]*>([\s\S]*?)<\/span>/);
  const posted = firstMatch(html, /class="[^"]*posted-time-ago__text[^"]*"[^>]*>([\s\S]*?)<\/span>/);
  const criteria: Record<string, string> = {};
  const critRe = /class="[^"]*description__job-criteria-subheader[^"]*"[^>]*>([\s\S]*?)<\/h3>\s*<span[^>]*class="[^"]*description__job-criteria-text[^"]*"[^>]*>([\s\S]*?)<\/span>/g;
  for (let m = critRe.exec(html); m; m = critRe.exec(html)) criteria[htmlToText(m[1])] = htmlToText(m[2]);
  return {
    title: title || null,
    url: linkedinJobUrl(id),
    author: company || null,
    published_at: null,
    text: description || null,
    raw: { job_id: id, location: location || null, posted: posted || null, criteria },
  };
}

function classifyBlock(status: number, html: string): ReachError | null {
  if (status === 429 || status === 999) return new ReachError('RATE_LIMITED', `LinkedIn answered HTTP ${status}`);
  if (status === 404) return new ReachError('NOT_FOUND', 'LinkedIn has no such page (the posting may be closed)');
  if (status >= 400) return new ReachError('PLATFORM_BLOCKED', `LinkedIn answered HTTP ${status}`);
  if (/authwall|uas\/login|checkpoint\/challenge/i.test(html.slice(0, 20_000)) && !/base-search-card__title|show-more-less-html__markup/.test(html)) {
    return new ReachError('PLATFORM_BLOCKED', 'LinkedIn showed its sign-in wall');
  }
  return null;
}

// After LinkedIn refuses once, leave it alone for a while and use the search
// backend directly — hammering a rate limit only extends it.
const COOLDOWN_MS = 15 * 60_000;
let guestCooldownUntil = 0;

export type HtmlFetcher = (url: string) => Promise<{ status: number; html: string }>;

async function guestFetch(url: string, fetchHtml: HtmlFetcher): Promise<string> {
  if (Date.now() < guestCooldownUntil) throw new ReachError('RATE_LIMITED', 'LinkedIn refused recently — cooling down');
  const { status, html } = await fetchHtml(url);
  const blocked = classifyBlock(status, html);
  if (blocked) {
    if (blocked.code !== 'NOT_FOUND') guestCooldownUntil = Date.now() + COOLDOWN_MS;
    throw blocked;
  }
  return html;
}

export function resetReachCooldown(): void { guestCooldownUntil = 0; }

// -- LinkedIn: the two actions ------------------------------------------------

export interface JobSearchParams { company: string; keywords?: string; location?: string; limit?: number }

/** Open positions at a company, from LinkedIn's public job listings. */
export async function linkedinJobs(
  p: JobSearchParams,
  deps: { fetchHtml?: HtmlFetcher; search?: typeof webSearch } = {},
): Promise<ReachResult> {
  const company = (p.company ?? '').trim();
  const limit = Math.min(Math.max(p.limit ?? 10, 1), 25);
  if (!company) {
    return { schema_version: 1, ok: false, channel: 'linkedin', action: 'jobs', backend: null, items: [],
             meta: { elapsed_ms: 0, attempts: [] }, error: { code: 'BAD_INPUT', message: 'company is required' } };
  }
  const fetchHtml = deps.fetchHtml ?? fetchHtmlBrowser;
  const search = deps.search ?? webSearch;
  const keywords = [company, (p.keywords ?? '').trim()].filter(Boolean).join(' ');

  return dispatch('linkedin', 'jobs', [
    {
      name: 'linkedin-guest',
      run: async () => {
        const q = new URLSearchParams({ keywords, start: '0' });
        if (p.location?.trim()) q.set('location', p.location.trim());
        const html = await guestFetch(`https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?${q}`, fetchHtml);
        // a keyword search also returns other employers that merely mention the name — keep only this company's own postings
        return parseJobSearch(html).filter(i => sameCompany(company, i.author ?? '')).slice(0, limit);
      },
    },
    {
      name: 'search',
      run: async () => {
        const query = `site:linkedin.com/jobs/view "${company}"${p.keywords ? ` ${p.keywords.trim()}` : ''}`;
        const results = await search(query, Math.min(limit * 2, 20));
        const items: ReachItem[] = [];
        const seen = new Set<string>();
        for (const r of results) {
          const id = linkedinJobId(r.url);
          if (!id || seen.has(id)) continue;
          // A search index matches the company name anywhere on the page, so a
          // supplier's posting that merely mentions the company comes back too.
          // Keep a hit only when its title names the employer and it is ours.
          const hit = employerFromSearchTitle(r.title);
          if (!hit.employer || !sameCompany(company, hit.employer)) continue;
          seen.add(id);
          items.push({ title: hit.role, url: linkedinJobUrl(id), author: hit.employer, published_at: null,
                       text: r.snippet || null, raw: { job_id: id, via: 'search-index' } });
          if (items.length >= limit) break;
        }
        return items;
      },
    },
  ]);
}

/**
 * Employer and role from a search-engine title of a LinkedIn posting:
 * "BMW Group hiring Data Engineer in Munich | LinkedIn" or
 * "Data Engineer - BMW Group | LinkedIn" / "Data Engineer at BMW Group".
 * employer is null when the title does not name one (truncated titles) —
 * such a hit cannot be attributed and is dropped by the caller.
 */
export function employerFromSearchTitle(rawTitle: string): { employer: string | null; role: string } {
  const title = decodeEntities(String(rawTitle ?? '')).replace(/\s*[|·-]\s*LinkedIn\s*$/i, '').trim();
  const hiring = /^(.{2,80}?)\s+(?:is\s+)?hiring\s+(.+)$/i.exec(title);
  if (hiring) {
    return { employer: hiring[1].trim(), role: hiring[2].replace(/\s+in\s+[^,]+(?:,\s*[^,]+){0,2}$/i, '').trim() || hiring[2].trim() };
  }
  const at = /^(.+?)\s+(?:at|bei|@)\s+(.{2,80})$/i.exec(title);
  if (at && !/[….]{1,3}$/.test(at[2])) return { employer: at[2].trim(), role: at[1].trim() };
  const dash = /^(.+)\s+[-–—]\s+(.{2,80})$/.exec(title);
  if (dash && !/[….]{1,3}$/.test(dash[2])) return { employer: dash[2].trim(), role: dash[1].trim() };
  return { employer: null, role: title };
}

/** Read one LinkedIn job posting (title, company, description, seniority, …). */
export async function linkedinJobRead(
  url: string,
  deps: { fetchHtml?: HtmlFetcher } = {},
): Promise<ReachResult> {
  const id = linkedinJobId(String(url ?? '').trim());
  if (!id) {
    return { schema_version: 1, ok: false, channel: 'linkedin', action: 'read', backend: null, items: [],
             meta: { elapsed_ms: 0, attempts: [] },
             error: { code: 'BAD_INPUT', message: 'expected a linkedin.com/jobs/view/<job-id> URL' } };
  }
  const fetchHtml = deps.fetchHtml ?? fetchHtmlBrowser;
  const fromPage = (pageUrl: string) => async () => {
    const item = parseJobPosting(await guestFetch(pageUrl, fetchHtml), id);
    return item ? [item] : [];
  };
  return dispatch('linkedin', 'read', [
    { name: 'linkedin-guest', run: fromPage(`https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/${id}`) },
    { name: 'linkedin-public-page', run: fromPage(linkedinJobUrl(id)) },
  ]);
}

// -- rendering for the model --------------------------------------------------

/** A compact, citation-ready text form of a result — what the agent actually reads. */
export function renderReachResult(r: ReachResult, maxTextChars = 6000): string {
  if (!r.ok) return `LinkedIn ${r.action} failed (${r.error?.code}): ${r.error?.message}`;
  if (!r.items.length) return `No LinkedIn job postings found (${r.backend}).`;
  if (r.action === 'read') {
    const i = r.items[0];
    const raw = (i.raw ?? {}) as { location?: string; posted?: string; criteria?: Record<string, string> };
    const facts = [i.author, raw.location, raw.posted].filter(Boolean).join(' · ');
    const criteria = Object.entries(raw.criteria ?? {}).map(([k, v]) => `${k}: ${v}`).join(' · ');
    return [`# ${i.title ?? 'Job posting'}`, facts, criteria, `Source: ${i.url}`, '', (i.text ?? '').slice(0, maxTextChars)]
      .filter(s => s !== '').join('\n');
  }
  const lines = r.items.map((i, n) => {
    const bits = [i.author, i.text, i.published_at ? `posted ${i.published_at}` : null].filter(Boolean).join(' · ');
    return `${n + 1}. ${i.title}${bits ? ` — ${bits}` : ''}\n   ${i.url}`;
  });
  const via = r.backend === 'search' ? ' (from the search index — may include closed postings)' : '';
  return `${r.items.length} LinkedIn job posting(s)${via}:\n${lines.join('\n')}`;
}

export const reachEnabled = (): boolean => config.reachLinkedin;
