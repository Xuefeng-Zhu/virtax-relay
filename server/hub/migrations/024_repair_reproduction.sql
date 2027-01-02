-- The full receipt binds the observation and the job intent to this grant.
-- Legacy repairs remain reviewable but have no authority for unattended work.
ALTER TABLE hub_repair
    ADD COLUMN reproduction_id text UNIQUE REFERENCES hub_operation,
    ADD COLUMN reproduction_digest text CHECK (reproduction_digest ~ '^[0-9a-f]{64}$'),
    ADD CHECK ((reproduction_id IS NULL) = (reproduction_digest IS NULL));
