-- 011: indexes for news feed items (newsfeeds.py).
--
-- Feed headlines are ordinary documents (type = 'news_item', attributes in
-- metadata) — no new table. These partial indexes serve the three queries that
-- run often on them: the newest items of an org (ticker, Feed tab), the
-- headline-key lookup that merges one story arriving from several feeds, and
-- the nightly retention prune by age. Additive and idempotent.

CREATE INDEX IF NOT EXISTS idx_documents_news_published
    ON documents (org_id, (metadata->>'published_at') DESC)
    WHERE type = 'news_item';

CREATE INDEX IF NOT EXISTS idx_documents_news_title_key
    ON documents (org_id, (metadata->>'title_key'))
    WHERE type = 'news_item';

CREATE INDEX IF NOT EXISTS idx_documents_news_created
    ON documents (created_at)
    WHERE type = 'news_item';
