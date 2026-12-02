// LinkedIn job listings connector — run with `npm test`. No network: fetchers are injected.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';

import {
  htmlToText, linkedinJobId, linkedinJobRead, linkedinJobs, parseJobPosting, parseJobSearch,
  renderReachResult, resetReachCooldown, sameCompany,
} from '../src/reach.ts';

beforeEach(() => resetReachCooldown());

const card = (id: string, title: string, company: string, location: string, date: string) => `
<li>
  <div class="base-card relative w-full base-search-card base-search-card--link job-search-card" data-entity-urn="urn:li:jobPosting:${id}" data-search-id="x">
    <a class="base-card__full-link" href="https://de.linkedin.com/jobs/view/${title.toLowerCase().replace(/\W+/g, '-')}-at-x-${id}?position=1&amp;refId=abc"><span class="sr-only">${title}</span></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">
        ${title}
      </h3>
      <h4 class="base-search-card__subtitle">
        <a class="hidden-nested-link" href="https://de.linkedin.com/company/x?trk=y">
          ${company}
        </a>
      </h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">${location}</span>
        <time class="job-search-card__listdate" datetime="${date}">3 days ago</time>
      </div>
    </div>
  </div>
</li>`;

const SEARCH_HTML = [
  card('4000000001', 'Cloud Platform Engineer (m/w/d)', 'Acme Logistik GmbH', 'Hamburg, Germany', '2026-11-28'),
  card('4000000002', 'SAP S/4HANA Consultant &amp; Architect', 'Acme Logistik', 'Berlin, Germany', '2026-11-20'),
  card('4000000003', 'Account Manager — Acme Logistik account', 'Some Staffing Agency AG', 'Munich, Germany', '2026-11-25'),
  card('4000000001', 'Cloud Platform Engineer (m/w/d)', 'Acme Logistik GmbH', 'Hamburg, Germany', '2026-11-28'),   // duplicate
].join('\n');

const POSTING_HTML = `
<section class="top-card-layout">
  <h2 class="top-card-layout__title font-sans">Cloud Platform Engineer (m/w/d)</h2>
  <a class="topcard__org-name-link topcard__flavor--black-link" href="https://de.linkedin.com/company/x">Acme Logistik GmbH</a>
  <span class="topcard__flavor topcard__flavor--bullet">Hamburg, Germany</span>
  <span class="posted-time-ago__text topcard__flavor--metadata">3 days ago</span>
</section>
<div class="show-more-less-html__markup show-more-less-html__markup--clamp-after-5">
  <p>We are migrating our <strong>on-prem SAP landscape</strong> to Azure.</p><ul><li>Kubernetes &amp; Terraform</li><li>NIS2 compliance</li></ul><script>alert(1)</script>
</div>
<ul class="description__job-criteria-list">
  <li><h3 class="description__job-criteria-subheader">Seniority level</h3><span class="description__job-criteria-text description__job-criteria-text--criteria">Mid-Senior level</span></li>
  <li><h3 class="description__job-criteria-subheader">Job function</h3><span class="description__job-criteria-text">Information Technology</span></li>
</ul>`;

const ok = (html: string) => async () => ({ status: 200, html });

test('parseJobSearch reads cards, decodes entities, de-duplicates, builds canonical URLs', () => {
  const items = parseJobSearch(SEARCH_HTML);
  assert.equal(items.length, 3);
  assert.deepEqual(items[0], {
    title: 'Cloud Platform Engineer (m/w/d)', url: 'https://www.linkedin.com/jobs/view/4000000001',
    author: 'Acme Logistik GmbH', published_at: '2026-11-28', text: 'Hamburg, Germany',
    raw: { job_id: '4000000001', location: 'Hamburg, Germany' },
  });
  assert.equal(items[1].title, 'SAP S/4HANA Consultant & Architect');
});

test('parseJobSearch returns nothing for unrelated HTML', () => {
  assert.deepEqual(parseJobSearch('<html><body><h1>Sign in</h1></body></html>'), []);
});

test('parseJobPosting extracts description as text, criteria, and drops scripts', () => {
  const item = parseJobPosting(POSTING_HTML, '4000000001')!;
  assert.equal(item.title, 'Cloud Platform Engineer (m/w/d)');
  assert.equal(item.author, 'Acme Logistik GmbH');
  assert.equal(item.url, 'https://www.linkedin.com/jobs/view/4000000001');
  assert.match(item.text!, /migrating our on-prem SAP landscape to Azure/);
  assert.match(item.text!, /- Kubernetes & Terraform\n- NIS2 compliance/);
  assert.doesNotMatch(item.text!, /alert|<|>/);
  assert.deepEqual((item.raw as any).criteria, { 'Seniority level': 'Mid-Senior level', 'Job function': 'Information Technology' });
  assert.equal((item.raw as any).location, 'Hamburg, Germany');
});

test('linkedinJobId accepts regional hosts and slugs, rejects everything else', () => {
  assert.equal(linkedinJobId('https://de.linkedin.com/jobs/view/cloud-engineer-at-acme-4000000001?refId=x'), '4000000001');
  assert.equal(linkedinJobId('https://www.linkedin.com/jobs/view/4000000001/'), '4000000001');
  for (const bad of [
    'https://www.linkedin.com/in/some-person', 'https://www.linkedin.com/company/acme',
    'https://evil.example/jobs/view/4000000001', 'https://linkedin.com.evil.example/jobs/view/4000000001',
    'http://localhost:8000/jobs/view/1', 'not a url', '',
  ]) assert.equal(linkedinJobId(bad), null, bad);
});

test('sameCompany ignores legal forms and case, but not different companies', () => {
  assert.ok(sameCompany('Acme Logistik GmbH', 'Acme Logistik'));
  assert.ok(sameCompany('Siemens', 'Siemens AG'));
  assert.ok(sameCompany('Siemens AG', 'Siemens Energy'));
  assert.ok(sameCompany('Müller & Söhne KG', 'Muller and Sohne'));
  assert.ok(!sameCompany('Acme Logistik', 'Some Staffing Agency AG'));
  assert.ok(!sameCompany('SAP', 'Sapient Consulting'));
  assert.ok(!sameCompany('', 'Acme'));
});

test('jobs: only the company\'s own postings come back, capped by limit', async () => {
  const r = await linkedinJobs({ company: 'Acme Logistik GmbH', limit: 1 }, { fetchHtml: ok(SEARCH_HTML) });
  assert.equal(r.ok, true);
  assert.equal(r.backend, 'linkedin-guest');
  assert.deepEqual(r.items.map(i => i.raw!.job_id), ['4000000001']);
  const all = await linkedinJobs({ company: 'Acme Logistik GmbH' }, { fetchHtml: ok(SEARCH_HTML) });
  assert.deepEqual(all.items.map(i => i.author), ['Acme Logistik GmbH', 'Acme Logistik']);   // the staffing agency is dropped
});

test('jobs: query carries company, keywords and location to LinkedIn\'s public search only', async () => {
  let asked = '';
  await linkedinJobs({ company: 'Acme Logistik', keywords: 'cloud', location: 'Germany' },
    { fetchHtml: async (url) => { asked = url; return { status: 200, html: SEARCH_HTML }; } });
  const u = new URL(asked);
  assert.equal(u.hostname, 'www.linkedin.com');
  assert.equal(u.pathname, '/jobs-guest/jobs/api/seeMoreJobPostings/search');
  assert.equal(u.searchParams.get('keywords'), 'Acme Logistik cloud');
  assert.equal(u.searchParams.get('location'), 'Germany');
});

for (const [status, html, label] of [
  [429, '', 'HTTP 429'], [999, '', 'HTTP 999'],
  [200, '<html><body><form action="/uas/login-submit">authwall</form></body></html>', 'sign-in wall'],
] as Array<[number, string, string]>) {
  test(`jobs: LinkedIn refusing (${label}) falls back to the search index`, async () => {
    let searched = '';
    const r = await linkedinJobs({ company: 'Acme Logistik GmbH', keywords: 'cloud' }, {
      fetchHtml: async () => ({ status, html }),
      search: async (q) => {
        searched = q;
        return [
          { url: 'https://de.linkedin.com/jobs/view/cloud-engineer-at-acme-logistik-4000000009', title: 'Acme Logistik hiring Cloud Engineer in Hamburg | LinkedIn', snippet: 'Posted 2 days ago' },
          { url: 'https://www.linkedin.com/in/someone', title: 'Someone – Acme Logistik', snippet: '' },              // a profile: never returned
          { url: 'https://www.linkedin.com/jobs/view/4000000010', title: 'Other Corp hiring Driver | LinkedIn', snippet: 'unrelated' },
        ];
      },
    });
    assert.equal(searched, 'site:linkedin.com/jobs/view "Acme Logistik GmbH" cloud');
    assert.equal(r.ok, true);
    assert.equal(r.backend, 'search');
    assert.deepEqual(r.items.map(i => i.url), ['https://www.linkedin.com/jobs/view/4000000009']);
    assert.equal(r.meta.attempts[0].ok, false);
    assert.match(renderReachResult(r), /from the search index/);
  });
}

test('jobs: after a refusal LinkedIn is left alone (cooldown), the search backend still answers', async () => {
  let guestCalls = 0;
  const deps = {
    fetchHtml: async () => { guestCalls++; return { status: 429, html: '' }; },
    search: async () => [{ url: 'https://www.linkedin.com/jobs/view/4000000009', title: 'Acme hiring X | LinkedIn', snippet: '' }],
  };
  await linkedinJobs({ company: 'Acme' }, deps);
  await linkedinJobs({ company: 'Acme' }, deps);
  await linkedinJobs({ company: 'Acme' }, deps);
  assert.equal(guestCalls, 1);
});

test('jobs: both backends failing is reported as an error, not as "no jobs"', async () => {
  const r = await linkedinJobs({ company: 'Acme' }, {
    fetchHtml: async () => ({ status: 429, html: '' }),
    search: async () => { throw new Error('searxng down'); },
  });
  assert.equal(r.ok, false);
  assert.equal(r.items.length, 0);
  assert.match(renderReachResult(r), /^LinkedIn jobs failed/);
});

test('jobs: a company with no postings is an honest empty result', async () => {
  const r = await linkedinJobs({ company: 'Nobody Hiring GmbH' }, { fetchHtml: ok(SEARCH_HTML), search: async () => [] });
  assert.equal(r.ok, true);
  assert.equal(r.items.length, 0);
  assert.match(renderReachResult(r), /^No LinkedIn job postings found/);
});

test('jobs: empty company is rejected without any request', async () => {
  let called = false;
  const r = await linkedinJobs({ company: '  ' }, { fetchHtml: async () => { called = true; return { status: 200, html: '' }; } });
  assert.equal(r.error?.code, 'BAD_INPUT');
  assert.equal(called, false);
});

test('read: fetches the public posting by id and renders it with its source URL', async () => {
  let asked = '';
  const r = await linkedinJobRead('https://de.linkedin.com/jobs/view/cloud-platform-engineer-at-acme-4000000001?x=1',
    { fetchHtml: async (url) => { asked = url; return { status: 200, html: POSTING_HTML }; } });
  assert.equal(asked, 'https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4000000001');
  assert.equal(r.ok, true);
  const text = renderReachResult(r);
  assert.match(text, /^# Cloud Platform Engineer/);
  assert.match(text, /Source: https:\/\/www\.linkedin\.com\/jobs\/view\/4000000001/);
  assert.match(text, /Seniority level: Mid-Senior level/);
});

for (const bad of ['https://www.linkedin.com/in/some-person', 'https://evil.example/jobs/view/1', 'http://169.254.169.254/jobs/view/1', 'file:///etc/passwd']) {
  test(`read: refuses ${bad} without any request`, async () => {
    let called = false;
    const r = await linkedinJobRead(bad, { fetchHtml: async () => { called = true; return { status: 200, html: '' }; } });
    assert.equal(r.error?.code, 'BAD_INPUT');
    assert.equal(called, false);
  });
}

test('read: a closed posting is NOT_FOUND and does not start a cooldown', async () => {
  const r = await linkedinJobRead('https://www.linkedin.com/jobs/view/4000000001', { fetchHtml: async () => ({ status: 404, html: '' }) });
  assert.equal(r.ok, false);
  assert.equal(r.error?.code, 'NOT_FOUND');
  const again = await linkedinJobs({ company: 'Acme Logistik' }, { fetchHtml: ok(SEARCH_HTML) });
  assert.equal(again.backend, 'linkedin-guest');
});

test('htmlToText keeps structure and decodes entities', () => {
  assert.equal(htmlToText('<p>A &amp; B</p><ul><li>one</li><li>two&#39;s</li></ul>'), 'A & B\n- one\n- two\'s');
});
