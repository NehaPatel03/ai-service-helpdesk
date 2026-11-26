-- ==============================================================================
-- DigiPlus AI Service Desk: Seed provenance, ticket events, agent run details
-- Migration: 003_seed_provenance_events.sql
--
-- Purely additive: no DROP, no data rewrite, no change to existing rows other
-- than filling the new kb_articles.source column with its default value.
-- ==============================================================================

-- 1. KB article provenance so the Phase 0 seed can be loaded alongside existing
--    articles without id collisions, and the evaluation can scope retrieval to it.
ALTER TABLE kb_articles ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'manual';
ALTER TABLE kb_articles ADD COLUMN IF NOT EXISTS external_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_kb_articles_external_id
    ON kb_articles(external_id) WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_kb_articles_source ON kb_articles(source);

CREATE INDEX IF NOT EXISTS idx_tickets_source ON tickets(source);

-- 2. Ticket history: status/priority/category/resolution changes and comments.
--    Read by the agent's get_ticket_history tool.
CREATE TABLE IF NOT EXISTS ticket_events (
    id SERIAL PRIMARY KEY,
    ticket_id INT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,          -- created | field_change | comment
    field TEXT,                        -- status | priority | category | resolution | title | description
    old_value TEXT,
    new_value TEXT,
    comment TEXT,
    actor TEXT NOT NULL DEFAULT 'system',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_ticket_events_ticket_created
    ON ticket_events(ticket_id, created_at DESC);

-- 3. Agent run details: whether the schema-validation retry was used, and the
--    error message for failed/fallback runs.
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS schema_retried BOOLEAN DEFAULT false;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS error TEXT;
