/**
 * Query building for the knowledge-base search (db.ts). Kept free of the
 * Postgres pool so it can be tested on its own.
 */

/** Words of a query as an OR tsquery ('cloud | cost | kubernetes'): any may match.
 *  Only letters and digits survive, so no tsquery operator can be injected. */
export function orTsquery(query: string): string {
  const words = (query ?? '').toLowerCase().match(/[a-z0-9]{3,}/g) ?? [];
  return [...new Set(words)].slice(0, 24).join(' | ');
}
