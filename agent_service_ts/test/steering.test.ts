// Long runs are steered, not cut off — run with `npm test`.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ranOn } from '../src/agent.ts';
import { employerFromSearchTitle, sameCompany } from '../src/reach.ts';
import { citedUrls, ensureSourcesSection, hasSourcesSection } from '../src/sources.ts';
import { focusText, newSteeringState, nextSteering } from '../src/steering.ts';

const cfg = { afterToolCalls: 200, repeatEvery: 100, maxRunTimeMs: 60 * 60_000, wrapUpAtFraction: 0.85 };
const at = (toolCalls: number, minutes = 5, agentType = 'research') =>
  ({ toolCalls, elapsedMs: minutes * 60_000, agentType, subject: 'Bmw' });

test('no steering below the threshold — a thorough run is left alone', () => {
  const st = newSteeringState();
  for (const n of [0, 50, 199]) assert.equal(nextSteering(cfg, st, at(n)), null);
});

test('at 200 tool calls the agent is told to narrow down to the newest news, once', () => {
  const st = newSteeringState();
  const text = nextSteering(cfg, st, at(200));
  assert.ok(text);
  assert.match(text, /200 tool calls/);
  assert.match(text, /breadcrumb/);
  assert.match(text, /NEWEST news about Bmw/);
  assert.match(text, /general summary of Bmw/);
  assert.equal(nextSteering(cfg, st, at(201)), null);
  assert.equal(nextSteering(cfg, st, at(299)), null);
});

test('the nudge repeats every 100 further calls, more firmly', () => {
  const st = newSteeringState();
  nextSteering(cfg, st, at(200));
  const again = nextSteering(cfg, st, at(300));
  assert.ok(again);
  assert.match(again, /already asked/);
  assert.match(again, /Write the final document now/);
  assert.equal(nextSteering(cfg, st, at(350)), null);
  assert.ok(nextSteering(cfg, st, at(400)));
});

test('agents that do not research a client get a neutral wording', () => {
  const text = focusText('product_research', 'IBM', 200, false);
  assert.doesNotMatch(text, /NEWEST news/);
  assert.match(text, /write the final document/);
});

test('near the time limit the agent is told to write up, once, and nudges stop', () => {
  const st = newSteeringState();
  assert.equal(nextSteering(cfg, st, at(10, 50)), null);          // 50 of 60 min: below 85 %
  const text = nextSteering(cfg, st, at(10, 52));
  assert.ok(text);
  assert.match(text, /stopped in about 8 minutes/);
  assert.equal(nextSteering(cfg, st, at(10, 55)), null);
  assert.equal(nextSteering(cfg, st, at(500, 56)), null);         // no "narrow down" after "write up"
});

test('a threshold of 0 switches the nudge off', () => {
  assert.equal(nextSteering({ ...cfg, afterToolCalls: 0 }, newSteeringState(), at(900)), null);
});

// -- usage is metered under the provider that ran ----------------------------

test('usage is labelled with the provider that actually ran', () => {
  assert.equal(ranOn({ provider: 'opencode-go' }, 'openrouter'), 'opencode-go');
  assert.equal(ranOn({}, 'openrouter'), 'openrouter');
  assert.equal(ranOn(null, 'openrouter'), 'openrouter');
});

// -- every document has a Sources section ------------------------------------

test('a document that already has a sources heading is left alone', () => {
  for (const h of ['## Sources', '## 7. Sources', '### Source links', '## Quellen', '## References']) {
    const doc = `Text\n\n${h}\n- https://a.example/x\n`;
    assert.equal(ensureSourcesSection(doc, 'https://b.example'), doc);
  }
  assert.equal(hasSourcesSection('The sources say otherwise.'), false);   // prose is not a heading
});

test('links cited inline become the Sources section', () => {
  const out = ensureSourcesSection('BMW uses SAP (https://a.example/x). See also https://b.example/y.', 'https://c.example/z');
  assert.match(out, /\n## Sources\n- https:\/\/c\.example\/z\n- https:\/\/a\.example\/x\n- https:\/\/b\.example\/y\n$/);
  assert.deepEqual(citedUrls('a https://a.example/x, b https://a.example/x.'), ['https://a.example/x']);
});

test('a document with nothing to cite is marked unconfirmed', () => {
  assert.match(ensureSourcesSection('BMW plans layoffs.'), /## Sources\n\(unconfirmed\)/);
});

// -- the search fallback keeps only the company's own postings ---------------

test('employer is read from the search title', () => {
  assert.deepEqual(employerFromSearchTitle('BMW Group hiring Data Engineer in Munich, Bavaria, Germany | LinkedIn'),
    { employer: 'BMW Group', role: 'Data Engineer' });
  assert.deepEqual(employerFromSearchTitle('Principal/Lead SAP AI Architect (f/m/d) - SAP | LinkedIn'),
    { employer: 'SAP', role: 'Principal/Lead SAP AI Architect (f/m/d)' });
  assert.equal(employerFromSearchTitle('Senior Engineer at BMW Group').employer, 'BMW Group');
  assert.equal(employerFromSearchTitle('FG-AM ERP Software Engineer Specialist (SAP FI/CO Techno ...').employer, null);
});

test("another company's posting that mentions the client is not the client's", () => {
  const sap = employerFromSearchTitle('SAP hiring Principal SAP AI Architect for BMW account in Garching | LinkedIn');
  assert.equal(sameCompany('Bmw', sap.employer ?? ''), false);
  const own = employerFromSearchTitle('BMW Group hiring Manager, IT SAP Logistics in Rayong | LinkedIn');
  assert.equal(sameCompany('Bmw', own.employer ?? ''), true);
});

// -- a site that returns nothing is not asked again in the same run ----------

import { isEmptyFetch, SiteMemory } from '../src/sitememory.ts';

test('after two empty results a site is skipped for the rest of the run', () => {
  const m = new SiteMemory();
  assert.equal(m.skipReason('https://www.bmwgroup.com/en/news.html'), null);
  m.record('https://www.bmwgroup.com/en/news.html', '(no readable content)');
  assert.equal(m.skipReason('https://bmwgroup.com/en/report.html'), null);
  m.record('https://bmwgroup.com/en/report.html', 'Error: HTTP 403');
  assert.match(m.skipReason('https://www.bmwgroup.com/en/agm.html') ?? '', /bmwgroup\.com returned no readable content 2 times/);
  assert.equal(m.skipReason('https://press.bmwgroup.com/x'), null);          // a different host
  assert.equal(m.skipReason('https://www.reuters.com/x'), null);
});

test('a site that works again is not held against', () => {
  const m = new SiteMemory();
  m.record('https://a.example/1', '(no readable content)');
  m.record('https://a.example/2', 'x'.repeat(500));
  m.record('https://a.example/3', '(no readable content)');
  assert.equal(m.skipReason('https://a.example/4'), null);
  assert.equal(isEmptyFetch('x'.repeat(500)), false);
  assert.equal(isEmptyFetch('(skipped binary content: application/pdf)'), true);
});

// -- a cancelled run does not execute queued tool calls ----------------------

import { stopWhenAborted } from '../src/agent.ts';

test('tools stop running once the run is aborted', async () => {
  let ran = 0;
  const tool = { name: 'web_search', label: 'x', description: 'x', parameters: {},
    execute: async () => { ran++; return { content: [{ type: 'text', text: 'result' }], details: {} }; } };
  const ac = new AbortController();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [guarded] = stopWhenAborted([tool as any], ac.signal) as any[];
  assert.equal((await guarded.execute('1', {})).content[0].text, 'result');
  ac.abort();
  const after = await guarded.execute('2', {});
  assert.match(after.content[0].text, /stopped/);
  assert.equal(ran, 1);
  assert.equal(guarded.name, 'web_search');
});
