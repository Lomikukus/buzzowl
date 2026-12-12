/**
 * sources.ts — every agent-written document carries a "## Sources" section.
 *
 * The prompts ask for one, and models mostly comply, but not always: a finding
 * with its links inline and no heading, or a report that calls it "## 7. Sources"
 * or leaves it out. The rule is enforced here, where the document is written,
 * not by the prompt: a document without a sources heading gets one built from
 * the URLs it already cites (and its source_url); with nothing to cite it is
 * marked (unconfirmed).
 */

const HEADING = /^#{1,6}[ \t]*(?:\d+(?:\.\d+)*[.)]?[ \t]*)?(?:sources?|quellen|references)\b[^\n]*$/im;
const URL = /https?:\/\/[^\s<>()\[\]"'`]+/g;

/** URLs in the order they first appear, trailing punctuation removed. */
export function citedUrls(text: string): string[] {
  const out: string[] = [];
  for (const m of text.match(URL) ?? []) {
    const url = m.replace(/[.,;:!?*_]+$/, '');
    if (!out.includes(url)) out.push(url);
  }
  return out;
}

export const hasSourcesSection = (content: string): boolean => HEADING.test(content);

/** `url` when it is an absolute http(s) URL, else ''. Source URLs end up in
 *  href attributes; a model can be talked into writing "javascript:…". */
export function webUrl(url: string | undefined | null): string {
  const s = String(url ?? '').trim();
  if (!/^https?:\/\//i.test(s)) return '';
  try {
    const u = new globalThis.URL(s);     // URL below is this module's regex
    return u.protocol === 'http:' || u.protocol === 'https:' ? s : '';
  } catch {
    return '';
  }
}

export function ensureSourcesSection(content: string, sourceUrl = ''): string {
  if (hasSourcesSection(content)) return content;
  const urls = citedUrls(content);
  if (sourceUrl && !urls.includes(sourceUrl)) urls.unshift(sourceUrl);
  const body = urls.length
    ? urls.slice(0, 40).map(u => `- ${u}`).join('\n')
    : '(unconfirmed) No source was recorded for this document.';
  return `${content.trimEnd()}\n\n## Sources\n${body}\n`;
}

/** Shortest text that can still be a final report; below it the model wrote a heading only. */
export const MIN_REPORT_CHARS = 1200;

/** True when a final report has no body to speak of (links and headings do not count). */
export function isStubReport(content: string): boolean {
  const prose = (content ?? '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')      // keep link text, drop URLs
    .replace(/https?:\/\/\S+/g, '')
    .split('\n').filter(line => !/^\s*#{1,6}\s/.test(line)).join('\n')
    .trim();
  return prose.length < MIN_REPORT_CHARS;
}
