ALTER TABLE workflow_runs ADD COLUMN node_stats JSONB NOT NULL DEFAULT '[]';
