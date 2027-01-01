ALTER TABLE hub_incident DROP CONSTRAINT hub_incident_severity_check;
ALTER TABLE hub_incident ADD CHECK(severity IN ('P0','P1','P2','P3')),
    ADD COLUMN episode text, ADD COLUMN recovery text, ADD COLUMN incident_version text,
    ADD COLUMN production_version text, ADD COLUMN linked_task text,
    ADD COLUMN internal jsonb NOT NULL DEFAULT '{}', ADD COLUMN evidence jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN compensation_count int, ADD COLUMN compensation_status text, ADD COLUMN resolved boolean DEFAULT false,
    ADD FOREIGN KEY(project_id,linked_task) REFERENCES hub_task(project_id,id);
CREATE UNIQUE INDEX hub_active_incident ON hub_incident(project_id,episode) WHERE status<>'closed';
CREATE TABLE hub_observation (
    project_id text REFERENCES hub_project NOT NULL, event_id text NOT NULL, digest text NOT NULL,
    incident_id text NOT NULL REFERENCES hub_incident, PRIMARY KEY(project_id,event_id)
);
CREATE TABLE hub_outbox (
    project_id text REFERENCES hub_project NOT NULL, incident_id text NOT NULL REFERENCES hub_incident,
    request_key text PRIMARY KEY, action text NOT NULL, intent jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued', created_at timestamptz NOT NULL DEFAULT now(), receipt jsonb
);
CREATE TABLE hub_compensation (
    incident_id text NOT NULL REFERENCES hub_incident, version bigint NOT NULL, item_id text NOT NULL,
    action text NOT NULL, fingerprint text NOT NULL, status text NOT NULL DEFAULT 'pending',
    receipt jsonb, PRIMARY KEY(incident_id,version,item_id)
);
CREATE TABLE hub_production_write (
    environment_id text PRIMARY KEY REFERENCES hub_environment, generation bigint NOT NULL,
    operation_id text NOT NULL UNIQUE REFERENCES hub_operation
);
ALTER TABLE hub_operation ADD COLUMN error_code text;
ALTER TABLE hub_environment ADD COLUMN idle_since timestamptz;
CREATE TABLE hub_agent_write (
    operation_id text NOT NULL REFERENCES hub_operation, step_id text NOT NULL,
    before_digest text NOT NULL, after_digest text NOT NULL, status text NOT NULL, PRIMARY KEY(operation_id,step_id)
);
CREATE UNIQUE INDEX hub_one_pending_write ON hub_agent_write(operation_id) WHERE status='pending';
