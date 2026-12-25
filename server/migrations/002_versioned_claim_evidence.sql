-- Legacy links cannot establish which revision was reviewed.
ALTER TABLE claim_evidence ADD COLUMN draft_version_id TEXT REFERENCES manuscript_versions(id);
CREATE INDEX claim_evidence_draft_idx ON claim_evidence(draft_version_id, source_set_id, claim_id);
