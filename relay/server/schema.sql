CREATE TABLE IF NOT EXISTS runs (
    id text PRIMARY KEY, provider text NOT NULL CHECK (provider IN ('emulator','virtax')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    budget_limit int NOT NULL DEFAULT 2 CHECK (budget_limit >= 0)
);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS tenant text;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS task text NOT NULL DEFAULT 'duration' CHECK (task IN ('duration','fee'));
CREATE TABLE IF NOT EXISTS policies (
    run_id text REFERENCES runs, version int NOT NULL, allowed boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(run_id, version)
);
CREATE TABLE IF NOT EXISTS operations (
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE, id text PRIMARY KEY, run_id text NOT NULL REFERENCES runs,
    request_key text NOT NULL, kind text NOT NULL, params jsonb NOT NULL, provider_args jsonb,
    status text NOT NULL CHECK (status IN ('queued','running','pending','succeeded','denied','review','failed')),
    result jsonb, error text, attempts int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    next_attempt timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
    UNIQUE (run_id, request_key)
);
-- Native allocation identity survives even if the guest never becomes usable.
ALTER TABLE operations ADD COLUMN IF NOT EXISTS allocation jsonb;
CREATE UNIQUE INDEX IF NOT EXISTS one_start ON operations(request_key) WHERE kind='start';
CREATE INDEX IF NOT EXISTS work_queue ON operations(seq) WHERE status IN ('queued','pending','running');
CREATE TABLE IF NOT EXISTS resources (
    id text PRIMARY KEY, run_id text NOT NULL REFERENCES runs, operation_id text UNIQUE REFERENCES operations,
    kind text NOT NULL CHECK (kind IN ('machine','point')), disk_id text,
    destroyed boolean NOT NULL DEFAULT false
);
ALTER TABLE resources ADD COLUMN IF NOT EXISTS removing boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS branches (
    id text PRIMARY KEY, run_id text NOT NULL REFERENCES runs, name text NOT NULL,
    generation int NOT NULL DEFAULT 1, machine_id text NOT NULL REFERENCES resources,
    worker_id text NOT NULL, state jsonb NOT NULL, checkpoint_id text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE (run_id, name)
);
-- Existing installations predate sleeping branches. They all have a placement.
ALTER TABLE branches ADD COLUMN IF NOT EXISTS phase text NOT NULL DEFAULT 'running'
    CHECK (phase IN ('running','hibernated','uncertain'));
ALTER TABLE branches ALTER COLUMN worker_id DROP NOT NULL;
CREATE TABLE IF NOT EXISTS checkpoints (
    id text PRIMARY KEY, run_id text NOT NULL REFERENCES runs, branch_id text NOT NULL REFERENCES branches,
    generation int NOT NULL, state jsonb NOT NULL, point_id text NOT NULL REFERENCES resources,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS artifacts (
    run_id text PRIMARY KEY REFERENCES runs, branch_id text NOT NULL REFERENCES branches,
    generation int NOT NULL, sha256 text NOT NULL, source text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS reservations (
    operation_id text PRIMARY KEY REFERENCES operations, run_id text NOT NULL REFERENCES runs,
    effect_key text NOT NULL, version int NOT NULL, status text NOT NULL CHECK(status IN ('held','sent','spent','released')),
    FOREIGN KEY(run_id,version) REFERENCES policies
);
CREATE UNIQUE INDEX IF NOT EXISTS one_charge ON reservations(run_id,effect_key) WHERE status <> 'released';
CREATE TABLE IF NOT EXISTS deliveries (
    run_id text REFERENCES runs, effect_key text, operation_id text NOT NULL REFERENCES operations,
    version int NOT NULL, delivered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(run_id, effect_key)
);
CREATE TABLE IF NOT EXISTS receipts (
    id text PRIMARY KEY, run_id text REFERENCES runs, effect_key text NOT NULL,
    operation_id text NOT NULL REFERENCES operations, version int NOT NULL, created_at timestamptz NOT NULL,
    UNIQUE (run_id, effect_key), FOREIGN KEY(run_id, version) REFERENCES policies
);
CREATE OR REPLACE FUNCTION relay_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Append-only table %', TG_TABLE_NAME; END; $$;
DO $$
DECLARE tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['receipts','policies','deliveries','checkpoints','artifacts'] LOOP
    EXECUTE format('CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION relay_immutable()',tbl);
  END LOOP;
END; $$;
-- Only the standalone emulator touches these tables. Provider commits independently.
CREATE TABLE IF NOT EXISTS fake_objects (id text PRIMARY KEY, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS fake_calls (operation_id text PRIMARY KEY, result jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS native_binding (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    endpoint text NOT NULL
);
-- Unknown for legacy captures. Native Points never acquire emulator readiness.
ALTER TABLE checkpoints ADD COLUMN IF NOT EXISTS simulated boolean;
ALTER TABLE checkpoints ADD COLUMN IF NOT EXISTS shared_ready boolean;
CREATE INDEX IF NOT EXISTS branch_history ON operations(run_id, (params->>'branch_id'), seq)
    WHERE kind IN ('mutate','restore','worker_loss');
