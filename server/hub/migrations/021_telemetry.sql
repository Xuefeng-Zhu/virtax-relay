-- The short operational history is independent of the VM Point lifecycle.
-- Raw WAL, backup media, requests and application output stay at the provider.
CREATE TABLE hub_telemetry (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id text NOT NULL, event_id text NOT NULL,
    environment_id text NOT NULL, generation bigint NOT NULL CHECK(generation > 0),
    revision_id text NOT NULL, service_id text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('log','span','recovery')),
    observed_at bigint NOT NULL, detail jsonb NOT NULL,
    fingerprint text NOT NULL,
    UNIQUE(project_id,event_id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id),
    FOREIGN KEY(project_id,revision_id) REFERENCES hub_revision(project_id,id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id)
);
CREATE INDEX hub_telemetry_window ON hub_telemetry
    (environment_id,generation,revision_id,observed_at DESC,seq DESC);
CREATE INDEX hub_telemetry_retention ON hub_telemetry
    (environment_id,service_id,kind,observed_at DESC,seq DESC);
CREATE UNIQUE INDEX hub_telemetry_span ON hub_telemetry
    (environment_id,generation,(detail->>'trace_id'),(detail->>'span_id')) WHERE kind='span';

-- Expiring a structured log only removes its own service projection.
ALTER TABLE hub_log ADD COLUMN telemetry_seq bigint UNIQUE REFERENCES hub_telemetry(seq) ON DELETE CASCADE;
