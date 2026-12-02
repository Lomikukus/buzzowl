import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isStubReport, MIN_REPORT_CHARS } from '../src/sources.js';
import { orTsquery } from '../src/kbquery.js';


test('a several-word query becomes an OR query, so one matching word is enough', () => {
  assert.equal(orTsquery('Kubernetes cost optimisation'), 'kubernetes | cost | optimisation');
});

test('query punctuation cannot break out of the tsquery', () => {
  assert.equal(orTsquery("cloud') | drop & !x:* (cost)"), 'cloud | drop | cost');
  assert.equal(orTsquery('a & b'), '');
});

test('a heading with a list of links is a stub, not a report', () => {
  const stub = '# IBM Product Intelligence\n\n**Target:** IBM\n\n## Source links\n'
    + Array.from({ length: 40 }, (_, i) => `- [ibm.com](https://www.ibm.com/products/p${i})`).join('\n');
  assert.ok(stub.length > MIN_REPORT_CHARS, 'long in characters');
  assert.ok(isStubReport(stub), 'but empty in prose');
});

test('a real report is not a stub', () => {
  const report = '## Summary\n' + 'Siemens reported higher orders in digital industries this quarter. '.repeat(30)
    + '\n## Sources\n- [siemens.com](https://www.siemens.com/press)';
  assert.equal(isStubReport(report), false);
});
