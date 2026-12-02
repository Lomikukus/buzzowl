-- 009: sign in with an email address.
--
-- Login looks a user up by lower(email) inside one workspace
-- (db.get_users_by_email). Not unique: rows created before this were never
-- checked for duplicates; new duplicates are refused in routers/auth.py.
-- Additive and idempotent; no data is touched here.

CREATE INDEX IF NOT EXISTS idx_users_org_email ON users (org_id, lower(email));
