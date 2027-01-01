ALTER TABLE hub_outbox ADD COLUMN operation_id text UNIQUE REFERENCES hub_operation;
CREATE TABLE hub_capture (
    operation_id text PRIMARY KEY REFERENCES hub_operation, environment_id text NOT NULL REFERENCES hub_environment,
    kind text NOT NULL CHECK(kind IN ('scheduled','incident','manual')), slot bigint NOT NULL,
    incident_id text REFERENCES hub_incident, point_id text UNIQUE REFERENCES hub_point,
    UNIQUE(environment_id,incident_id)
);
CREATE UNIQUE INDEX hub_one_capture_slot ON hub_capture(environment_id,slot) WHERE kind='scheduled';
CREATE INDEX hub_capture_clock ON hub_capture(environment_id,slot);
CREATE TABLE hub_monitor (
    environment_id text PRIMARY KEY REFERENCES hub_environment, since_at bigint NOT NULL,
    observed_at bigint NOT NULL, interval_seconds int NOT NULL, gaps jsonb NOT NULL
);
CREATE TABLE hub_investigation (
    incident_id text PRIMARY KEY REFERENCES hub_incident,
    environment_id text UNIQUE NOT NULL REFERENCES hub_environment,
    point_id text NOT NULL REFERENCES hub_point, node_id text NOT NULL,
    diagnostics jsonb, created_at timestamptz NOT NULL DEFAULT now()
);
