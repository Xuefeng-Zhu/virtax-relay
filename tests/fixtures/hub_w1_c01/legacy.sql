-- Minimal pre-placement Fleet tables. Load before the controller's first migration.
-- The old run is already closed. No pending work or synthetic machine is imported.
CREATE TABLE runs (
    id text PRIMARY KEY,
    provider text NOT NULL CHECK (provider IN ('emulator', 'virtax')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    budget_limit int NOT NULL DEFAULT 2 CHECK (budget_limit >= 0),
    tenant text,
    task text NOT NULL DEFAULT 'duration' CHECK (task IN ('duration', 'fee'))
);
CREATE TABLE fleet_mode (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    scoped boolean NOT NULL,
    cloud boolean NOT NULL DEFAULT false
);
CREATE TABLE operations (
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    run_id text NOT NULL REFERENCES runs,
    request_key text NOT NULL,
    kind text NOT NULL,
    params jsonb NOT NULL,
    provider_args jsonb,
    status text NOT NULL CHECK (status IN ('queued','running','pending','succeeded','denied','review','failed')),
    result jsonb,
    error text,
    attempts int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    next_attempt timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (run_id, request_key)
);
CREATE TABLE fleet_jobs (
    run_id text PRIMARY KEY REFERENCES runs,
    tenant text NOT NULL,
    manifest jsonb NOT NULL,
    status text NOT NULL,
    stage text NOT NULL,
    reason text NOT NULL,
    target text CHECK (target IN ('completed', 'cancelled', 'expired')),
    operation_id text REFERENCES operations,
    slot int UNIQUE,
    turn bigint NOT NULL DEFAULT 0
);
CREATE TABLE cloud_workspaces (
    tenant text PRIMARY KEY CHECK (tenant IN ('atlas', 'cedar')),
    operator_enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE ws_lines (
    tenant text NOT NULL,
    id text NOT NULL,
    data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant, id)
);
INSERT INTO fleet_mode (scoped, cloud) VALUES (false, true);
INSERT INTO cloud_workspaces VALUES ('atlas', true), ('cedar', false);
INSERT INTO runs (id, provider, tenant, task)
    VALUES ('run_11111111111111111111111111111111', 'emulator', 'atlas', 'fee');
INSERT INTO operations (id, run_id, request_key, kind, params, status, attempts)
    SELECT 'op_22222222222222222222222222222222', id, 'old-start', 'start', '{}', 'succeeded', 1
    FROM runs;
INSERT INTO fleet_jobs (run_id, tenant, manifest, status, stage, reason)
    SELECT id, tenant, '{"title":"Closed historical run","task":"fee","model":"recorded","budget":1,
                        "deadline_seconds":120}', 'completed', 'Completed', 'Archived'
    FROM runs;
