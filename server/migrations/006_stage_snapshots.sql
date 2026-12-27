CREATE TABLE workflow_stages (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL CHECK (stage IN ('topics', 'draft', 'preview', 'publications')),
    state JSONB NOT NULL,
    records JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, stage)
);

-- 已安装旧版时，保留用量统计和每个阶段最近一次进入时的数据。
DO $$
BEGIN
    IF to_regclass('workflow_snapshots') IS NOT NULL THEN
        UPDATE workflow_runs w SET node_stats = w.node_stats || (
            SELECT jsonb_agg(stats ORDER BY created_at) FROM workflow_snapshots
            WHERE project_id = w.project_id AND stats IS NOT NULL
        ) WHERE EXISTS (SELECT 1 FROM workflow_snapshots WHERE project_id = w.project_id AND stats IS NOT NULL);

        INSERT INTO workflow_stages (project_id, stage, state, records, created_at)
        SELECT DISTINCT ON (project_id, stage) project_id, stage, state, records, created_at
        FROM (
            SELECT project_id, state, records, created_at,
                CASE state->'pending_action'->>'type'
                    WHEN 'topic_selection' THEN 'topics'
                    WHEN 'draft_review' THEN 'draft'
                    WHEN 'generation_retry' THEN 'preview'
                    WHEN 'release_preview' THEN 'preview'
                    ELSE CASE WHEN state->'publish_plan'->>'id' IS NOT NULL THEN 'publications' END
                END AS stage
            FROM workflow_snapshots
        ) s
        WHERE stage IS NOT NULL
        ORDER BY project_id, stage, created_at DESC;
        ALTER TABLE workflow_snapshots RENAME TO archived_workflow_snapshots;
    END IF;
END $$;
