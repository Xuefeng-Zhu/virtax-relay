-- Dedicated local fleet ledger. Deadlines are visible at receiver commit,
-- independent of the scheduler and of whether its process is even alive.
ALTER TABLE runs DROP CONSTRAINT IF EXISTS runs_task_check;
ALTER TABLE runs DROP CONSTRAINT IF EXISTS runs_provider_check;
ALTER TABLE runs ADD CONSTRAINT runs_provider_check CHECK (provider IN ('emulator','virtax','local-fork'));
ALTER TABLE runs ADD CONSTRAINT runs_task_check CHECK (
    (task IN ('duration','fee','invoice') AND provider <> 'local-fork')
    OR (task='workstream' AND provider='local-fork')
);
-- A local process fork is a lineage observation, not a resumable VM snapshot.
-- Existing rows and provider insertions retain the original resource constraints.
ALTER TABLE branches ADD COLUMN IF NOT EXISTS binding text NOT NULL DEFAULT 'machine';
ALTER TABLE branches ALTER COLUMN machine_id DROP NOT NULL;
ALTER TABLE branches DROP CONSTRAINT IF EXISTS branches_phase_check;
ALTER TABLE branches ADD CONSTRAINT branches_phase_check CHECK (
    (binding='machine' AND machine_id IS NOT NULL AND phase IN ('running','hibernated','uncertain'))
    OR (binding='posix' AND machine_id IS NULL AND worker_id IS NULL AND phase='finished')
);
ALTER TABLE checkpoints ADD COLUMN IF NOT EXISTS binding text NOT NULL DEFAULT 'point';
ALTER TABLE checkpoints ALTER COLUMN point_id DROP NOT NULL;
ALTER TABLE checkpoints DROP CONSTRAINT IF EXISTS checkpoints_binding_check;
ALTER TABLE checkpoints ADD CONSTRAINT checkpoints_binding_check CHECK (
    (binding='point' AND point_id IS NOT NULL)
    OR (binding='posix' AND point_id IS NULL AND shared_ready IS FALSE AND simulated IS FALSE)
);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS deadline_at timestamptz;
CREATE TABLE IF NOT EXISTS fleet_mode (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), scoped boolean NOT NULL
);
CREATE SEQUENCE IF NOT EXISTS fleet_turn;
CREATE TABLE IF NOT EXISTS fleet_jobs (
    run_id text PRIMARY KEY REFERENCES runs,
    tenant text NOT NULL, manifest jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('queued','running','pausing','paused','review','publishing',
               'published','cleaning','cancelled','expired','completed','blocked')),
    stage text NOT NULL, reason text NOT NULL,
    target text CHECK(target IN ('completed','cancelled','expired')),
    operation_id text REFERENCES operations, slot int UNIQUE, turn bigint NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS fleet_order ON fleet_jobs(tenant,turn DESC);
ALTER TABLE fleet_jobs DROP CONSTRAINT IF EXISTS fleet_jobs_status_check;
ALTER TABLE fleet_jobs ADD CONSTRAINT fleet_jobs_status_check CHECK (
    status IN ('queued','running','pausing','paused','review','publishing','published','cleaning',
               'cancelled','expired','completed','blocked')
    OR (status='held' AND manifest->>'task' IS NOT DISTINCT FROM 'workstream')
);
CREATE TABLE IF NOT EXISTS fleet_events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL REFERENCES fleet_jobs, kind text NOT NULL, detail text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS fleet_history ON fleet_events(run_id,seq);
CREATE TABLE IF NOT EXISTS fleet_requests (
    tenant text NOT NULL, key text NOT NULL, intent jsonb NOT NULL,
    run_id text NOT NULL REFERENCES fleet_jobs, PRIMARY KEY(tenant,key)
);
CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON fleet_events
    FOR EACH ROW EXECUTE FUNCTION relay_immutable();
CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON fleet_requests
    FOR EACH ROW EXECUTE FUNCTION relay_immutable();

-- A reservation lasts across dispatch turns and controller restarts. Each
-- opted-in duration sweep occupies one whole per-tenant modelled allocation.
CREATE UNIQUE INDEX IF NOT EXISTS fleet_identity ON fleet_jobs(tenant,run_id);
CREATE TABLE IF NOT EXISTS intermission (
    run_id text PRIMARY KEY, tenant text NOT NULL,
    FOREIGN KEY (tenant,run_id) REFERENCES fleet_jobs(tenant,run_id),
    priority text NOT NULL CHECK(priority IN ('batch','urgent')),
    phase text NOT NULL DEFAULT 'waiting' CHECK(phase IN
       ('waiting','allocated','suspending','suspended','resuming','released','blocked')),
    reason text NOT NULL DEFAULT 'Queued for the simulated allocation',
    peer_id text, FOREIGN KEY(tenant,peer_id) REFERENCES fleet_jobs(tenant,run_id),
    owner_op text REFERENCES operations, branch_id text REFERENCES branches,
    machine_id text REFERENCES resources, generation int,
    completed int NOT NULL DEFAULT 0 CHECK(completed BETWEEN 0 AND total),
    total int NOT NULL CHECK(total IN (2,16)), digest text NOT NULL DEFAULT '',
    interruptions int NOT NULL DEFAULT 0 CHECK(interruptions BETWEEN 0 AND 1),
    waiting_since timestamptz NOT NULL DEFAULT clock_timestamp(),
    due timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX IF NOT EXISTS intermission_promise ON intermission(peer_id)
  WHERE phase='suspending';

-- The optional localhost BYOC simulator shares the Fleet reconciler. Legacy
-- ledgers keep null placement columns and a single default Intermission lane.
ALTER TABLE fleet_mode ADD COLUMN IF NOT EXISTS cloud boolean NOT NULL DEFAULT false;
ALTER TABLE fleet_mode ADD COLUMN IF NOT EXISTS native boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS cloud_workspaces (
    tenant text PRIMARY KEY CHECK (tenant IN ('atlas','cedar')),
    operator_enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS compute_pools (
    tenant text NOT NULL REFERENCES cloud_workspaces,
    pool_id text NOT NULL CHECK(pool_id IN ('cluster','linux')),
    generation int NOT NULL CHECK(generation>0),
    status text NOT NULL CHECK(status IN ('ready','stale','disconnected','unlinked')),
    nodes text[] NOT NULL CHECK(cardinality(nodes) BETWEEN 1 AND 2),
    last_seen timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant,pool_id)
);
CREATE TABLE IF NOT EXISTS cloud_requests (
    tenant text NOT NULL REFERENCES cloud_workspaces,
    key text NOT NULL, intent jsonb NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant,key)
);
CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON cloud_requests
    FOR EACH ROW EXECUTE FUNCTION relay_immutable();
ALTER TABLE fleet_jobs ADD COLUMN IF NOT EXISTS pool_id text;
ALTER TABLE fleet_jobs ADD COLUMN IF NOT EXISTS pool_generation int;
ALTER TABLE fleet_jobs ADD COLUMN IF NOT EXISTS placed_node text;
ALTER TABLE fleet_jobs ADD COLUMN IF NOT EXISTS compute_turn boolean NOT NULL DEFAULT false;
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='bound_pool' AND conrelid='fleet_jobs'::regclass) THEN
   ALTER TABLE fleet_jobs ADD CONSTRAINT bound_pool FOREIGN KEY (tenant,pool_id)
       REFERENCES compute_pools(tenant,pool_id);
   ALTER TABLE fleet_jobs ADD CONSTRAINT bound_lease CHECK (
       (pool_id IS NULL AND pool_generation IS NULL AND NOT compute_turn AND placed_node IS NULL)
       OR (pool_id IS NOT NULL AND pool_generation IS NOT NULL
           AND pool_id IS NOT DISTINCT FROM manifest->>'pool_id'
           AND (NOT compute_turn OR placed_node IS NOT NULL)));
 END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS live_node_dispatch ON fleet_jobs(tenant,pool_id,placed_node)
    WHERE slot IS NOT NULL AND compute_turn;

ALTER TABLE intermission ADD COLUMN IF NOT EXISTS pool_scope text NOT NULL DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS intermission_pool_owner ON intermission(tenant,pool_scope)
    WHERE phase IN ('allocated','suspending','resuming','blocked');
DROP INDEX IF EXISTS intermission_owner;
