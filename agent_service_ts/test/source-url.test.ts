// source_url is stored as written and rendered as a link (href) on many pages.
// A model talked into "javascript:…" by a hostile page must not get it stored.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { webUrl } from '../src/sources.ts';

test('http(s) source URLs are kept', () => {
  assert.equal(webUrl('https://example.com/a?b=1'), 'https://example.com/a?b=1');
  assert.equal(webUrl('  HTTP://Example.com/x '), 'HTTP://Example.com/x');
});

for (const bad of ['javascript:alert(document.cookie)', ' JavaScript:alert(1)', 'java\tscript:alert(1)',
  'data:text/html,<script>alert(1)</script>', 'vbscript:msgbox', '//evil.example/x', 'ftp://example.com/', 'not a url', '']) {
  test(`non-web source URL is dropped: ${JSON.stringify(bad)}`, () => {
    assert.equal(webUrl(bad), '');
  });
}
