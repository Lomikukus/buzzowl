/**
 * sitememory.ts — per-run memory of sites that return nothing readable.
 *
 * Some sites never yield text through the fetch chain (cookie walls, pages
 * built entirely in script, bot blocks). A model does not learn that from one
 * failure: in one run it asked the same corporate site for page after page —
 * about 40 % of all its fetches came back empty. After two empty results from
 * a host, further fetches of that host are answered without a request, with a
 * line telling the model to use another source.
 */
const MAX_EMPTY_PER_HOST = 2;

/** Did a fetch come back without usable page text? */
export function isEmptyFetch(text: string): boolean {
  const t = (text ?? '').trim();
  return t.length < 80 || t.startsWith('(no readable content)') || t.startsWith('Error') || t.startsWith('(skipped');
}

function hostOf(url: string): string | null {
  try {
    return new URL(url).hostname.toLowerCase().replace(/^www\./, '');
  } catch {
    return null;
  }
}

export class SiteMemory {
  private readonly empty = new Map<string, number>();

  /** A message to return instead of fetching, or null to go ahead. */
  skipReason(url: string): string | null {
    const host = hostOf(url);
    if (!host || (this.empty.get(host) ?? 0) < MAX_EMPTY_PER_HOST) return null;
    return `Skipped: ${host} returned no readable content ${MAX_EMPTY_PER_HOST} times in this run. ` +
      'Do not try other pages of this site — use a different source for the same information.';
  }

  record(url: string, text: string): void {
    const host = hostOf(url);
    if (!host) return;
    if (isEmptyFetch(text)) this.empty.set(host, (this.empty.get(host) ?? 0) + 1);
    else this.empty.delete(host);          // the site works after all
  }
}
