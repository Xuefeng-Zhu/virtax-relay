-- Independent of the Relay schema. One immutable definition per invocation.
CREATE TABLE IF NOT EXISTS dw_runs (
    id text PRIMARY KEY,
    queue text NOT NULL,
    tenant text NOT NULL,
    request_key text NOT NULL,
    definition jsonb NOT NULL,
    inputs jsonb NOT NULL,
    status text NOT NULL DEFAULT 'running' CHECK(status IN ('running','held','succeeded','failed')),
    output jsonb,
    error text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(queue,tenant,request_key)
);
CREATE INDEX IF NOT EXISTS dw_running ON dw_runs(queue,created_at) WHERE status='running';

CREATE TABLE IF NOT EXISTS dw_steps (
    run_id text NOT NULL REFERENCES dw_runs(id),
    path text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('activity','signal','approval','sleep','result','checkpoint')),
    name text,
    input jsonb NOT NULL,
    output jsonb,
    status text NOT NULL CHECK(status IN ('ready','running','waiting','succeeded','held','failed')),
    attempt integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 1,
    backoff double precision NOT NULL DEFAULT 0,
    worker text,
    token uuid,
    reconcilable boolean NOT NULL DEFAULT false,
    due_at timestamptz,
    error text,
    PRIMARY KEY(run_id,path),
    CHECK ((status='running') = (token IS NOT NULL)),
    CHECK (status NOT IN ('ready','running') OR due_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS dw_wake ON dw_steps(due_at,run_id) WHERE due_at IS NOT NULL;
ALTER TABLE dw_steps ADD COLUMN IF NOT EXISTS checkpoint_mode text
    CHECK (checkpoint_mode IS NULL OR (kind='activity' AND checkpoint_mode='virtax-point'));

-- Inbox rows persist even after consumption, so resending a key cannot feed a later wait.
CREATE TABLE IF NOT EXISTS dw_inbox (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL REFERENCES dw_runs(id),
    request_key text NOT NULL,
    kind text NOT NULL,
    name text NOT NULL,
    payload jsonb NOT NULL,
    consumed_by text,
    UNIQUE(run_id,request_key)
);
CREATE INDEX IF NOT EXISTS dw_mail ON dw_inbox(run_id,name,seq) WHERE consumed_by IS NULL;

CREATE TABLE IF NOT EXISTS dw_events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL REFERENCES dw_runs(id),
    path text,
    kind text NOT NULL,
    detail jsonb NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS dw_history ON dw_events(run_id,seq);
