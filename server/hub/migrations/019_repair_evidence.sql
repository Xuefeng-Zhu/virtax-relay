-- Existing grants have no trustworthy record of the evidence used at approval.
-- Keep them available for history and manual review without inferring a new grant.
ALTER TABLE hub_repair
    ADD COLUMN incident_version text REFERENCES hub_revision,
    ADD COLUMN evidence_digest text CHECK (evidence_digest ~ '^[0-9a-f]{64}$'),
    ADD CHECK ((incident_version IS NULL) = (evidence_digest IS NULL));
