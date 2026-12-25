CREATE TABLE IF NOT EXISTS brands (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL REFERENCES brands(id),
    brief JSONB NOT NULL,
    status TEXT NOT NULL,
    current_stage TEXT NOT NULL DEFAULT 'created',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    thread_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    current_node TEXT,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS topic_batches (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    batch_no INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(project_id, batch_no)
);

CREATE TABLE IF NOT EXISTS topics (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES topic_batches(id),
    title TEXT NOT NULL,
    angle TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS source_sets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    version_no INTEGER NOT NULL,
    parent_id TEXT REFERENCES source_sets(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(project_id, version_no)
);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    source_set_id TEXT NOT NULL REFERENCES source_sets(id),
    title TEXT NOT NULL,
    url TEXT,
    source_type TEXT NOT NULL,
    published_at TEXT,
    excerpt TEXT NOT NULL DEFAULT '',
    locator TEXT,
    applicable_species JSONB NOT NULL DEFAULT '[]'::jsonb,
    verified BOOLEAN NOT NULL DEFAULT false,
    verification_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_set_id TEXT NOT NULL REFERENCES source_sets(id),
    claim_id TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    locator TEXT NOT NULL,
    scope TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(source_set_id, claim_id, source_id)
);

CREATE TABLE IF NOT EXISTS manuscript_versions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    parent_id TEXT REFERENCES manuscript_versions(id),
    version_no INTEGER NOT NULL,
    source_set_id TEXT NOT NULL REFERENCES source_sets(id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    claims JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    check_result JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(project_id, version_no)
);

CREATE TABLE IF NOT EXISTS review_tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    allowed_actions JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS review_tasks_pending_idx ON review_tasks(project_id, status, created_at);

CREATE TABLE IF NOT EXISTS review_decisions (
    id TEXT PRIMARY KEY,
    review_task_id TEXT NOT NULL UNIQUE REFERENCES review_tasks(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    action TEXT NOT NULL,
    payload JSONB NOT NULL,
    operator_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS channel_products (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_version_id TEXT NOT NULL REFERENCES manuscript_versions(id),
    channel TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    status TEXT NOT NULL,
    content JSONB NOT NULL,
    error JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS channel_products_source_idx ON channel_products(project_id, source_version_id, channel, version_no DESC);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_version_id TEXT REFERENCES manuscript_versions(id),
    channel TEXT NOT NULL,
    product_id TEXT,
    page_no INTEGER,
    kind TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS releases (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_version_id TEXT NOT NULL REFERENCES manuscript_versions(id),
    xhs_product_id TEXT NOT NULL REFERENCES channel_products(id),
    wechat_product_id TEXT NOT NULL REFERENCES channel_products(id),
    status TEXT NOT NULL DEFAULT 'preview',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(source_version_id, xhs_product_id, wechat_product_id)
);

CREATE TABLE IF NOT EXISTS channel_accounts (
    id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL REFERENCES brands(id),
    channel TEXT NOT NULL,
    name TEXT NOT NULL,
    credential_ref TEXT,
    authorized BOOLEAN NOT NULL DEFAULT false,
    provider TEXT NOT NULL DEFAULT 'test',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS publish_plans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    release_id TEXT NOT NULL REFERENCES releases(id),
    mode TEXT NOT NULL,
    channels JSONB NOT NULL,
    account_ids JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'confirmed',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS publish_confirmations (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL UNIQUE REFERENCES publish_plans(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    release_id TEXT NOT NULL REFERENCES releases(id),
    operator_id TEXT NOT NULL,
    plan_snapshot JSONB NOT NULL,
    valid BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    invalidated_at TIMESTAMPTZ,
    invalidation_reason TEXT
);

CREATE TABLE IF NOT EXISTS publications (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    release_id TEXT NOT NULL REFERENCES releases(id),
    plan_id TEXT NOT NULL REFERENCES publish_plans(id),
    channel TEXT NOT NULL,
    mode TEXT NOT NULL,
    target_account_id TEXT REFERENCES channel_accounts(id),
    status TEXT NOT NULL,
    export_asset_id TEXT REFERENCES assets(id),
    exported_by TEXT,
    exported_at TIMESTAMPTZ,
    manual_url TEXT,
    backfilled_by TEXT,
    backfilled_at TIMESTAMPTZ,
    platform_task_id TEXT,
    receipt JSONB,
    error JSONB,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS publications_active_unique
    ON publications(release_id, channel, COALESCE(target_account_id, ''))
    WHERE status NOT IN ('cancelled', 'invalidated');

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id),
    thread_id TEXT,
    job_type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'queued',
    run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    dedupe_key TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_claim_idx ON jobs(status, run_at, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_dedupe ON jobs(dedupe_key)
    WHERE status IN ('queued', 'running') AND dedupe_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS projects_brand_idx ON projects(brand_id);
CREATE INDEX IF NOT EXISTS assets_product_idx ON assets(product_id, page_no);
CREATE INDEX IF NOT EXISTS publications_project_idx ON publications(project_id, created_at);

