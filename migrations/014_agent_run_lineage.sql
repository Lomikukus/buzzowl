-- 014: agent run lineage, for the Agents timeline.
--
-- parent_run_id   the run that started this one (a heartbeat job and the runs it
--                 fired, a monitor and the research it queued, an agent's
--                 trigger_run call, an enrichment and its contact extraction).
-- merge_run_ids   runs whose results this one was built from (research + news
--                 runs that feed the brief and the product match).
-- subject         the client or topic the run is about, so lists need not parse
--                 it out of the task text.
--
-- Plain ids, no foreign key: a parent may be removed by retention before its
-- child, and readers drop links to runs they cannot see. Writers only ever set
-- ids of runs in the same org (db.create_agent_run). Additive and idempotent;
-- older rows stay NULL and the timeline infers their links where it can.

ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS parent_run_id BIGINT;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS merge_run_ids BIGINT[] NOT NULL DEFAULT '{}';
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS subject TEXT;

CREATE INDEX IF NOT EXISTS idx_agent_runs_org_created ON agent_runs (org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_runs_parent ON agent_runs (parent_run_id)
    WHERE parent_run_id IS NOT NULL;
