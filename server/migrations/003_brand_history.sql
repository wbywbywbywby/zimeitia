CREATE INDEX IF NOT EXISTS projects_by_brand ON projects(brand_id);
CREATE INDEX IF NOT EXISTS topic_batches_by_project ON topic_batches(project_id);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS brand_snapshot JSONB;
UPDATE projects p SET brand_snapshot = b.config || jsonb_build_object('version', p.brief->>'brand_config_version', 'tone', COALESCE(p.brief->>'tone', b.config->>'tone'))
FROM brands b WHERE p.brand_id = b.id AND p.brand_snapshot IS NULL;
ALTER TABLE projects ALTER COLUMN brand_snapshot SET NOT NULL;
