-- Synthetic workspaces only. Reviewed definitions, checkpoints, reports and
-- audit records stay append-only. No guest or receiver has a write path here.
CREATE TABLE IF NOT EXISTS template_versions (
    tenant text REFERENCES cloud_workspaces, name text, version integer,
    checks jsonb NOT NULL, digest text NOT NULL,
    PRIMARY KEY (tenant,name,version)
);
CREATE TABLE IF NOT EXISTS template_activations (
    tenant text, name text, version integer,
    reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant,name,version),
    FOREIGN KEY (tenant,name,version) REFERENCES template_versions
);
CREATE TABLE IF NOT EXISTS template_requests (
    tenant text REFERENCES cloud_workspaces, key text, fingerprint text NOT NULL, reply jsonb NOT NULL,
    PRIMARY KEY (tenant,key)
);
CREATE TABLE IF NOT EXISTS template_runs (
    id text PRIMARY KEY, tenant text NOT NULL, name text NOT NULL, version integer NOT NULL,
    rows jsonb NOT NULL, input_hash text NOT NULL,
    pool_id text NOT NULL, pool_generation integer NOT NULL, placed_node text,
    generation integer NOT NULL DEFAULT 1 CHECK(generation BETWEEN 1 AND 16),
    authorized_role text NOT NULL CHECK (authorized_role IN ('owner','operator')),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN
        ('queued','paused','running','blocked','cancelled','completed','expired')),
    turn bigint NOT NULL DEFAULT nextval('fleet_turn'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    deadline_at timestamptz NOT NULL DEFAULT statement_timestamp()+interval '15 minutes',
    FOREIGN KEY (tenant,name,version) REFERENCES template_activations,
    FOREIGN KEY (tenant,pool_id) REFERENCES compute_pools
);
CREATE INDEX IF NOT EXISTS template_recent ON template_runs (tenant,created_at DESC);
CREATE INDEX IF NOT EXISTS template_pending ON template_runs (turn)
    WHERE status IN ('queued','paused','running','blocked');
CREATE TABLE IF NOT EXISTS template_checkpoints (
    id text PRIMARY KEY REFERENCES template_runs, saved jsonb NOT NULL, checkpoint_hash text NOT NULL
);
CREATE TABLE IF NOT EXISTS template_outputs (
    id text REFERENCES template_runs, generation integer,
    report jsonb NOT NULL, artifact_hash text NOT NULL, PRIMARY KEY(id,generation)
);
CREATE TABLE IF NOT EXISTS template_events (
    seq bigserial PRIMARY KEY, id text NOT NULL REFERENCES template_runs,
    generation integer NOT NULL, kind text NOT NULL, detail text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS template_history ON template_events (id,seq);

DO $$
DECLARE tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['template_versions','template_activations','template_requests',
       'template_checkpoints','template_outputs','template_events'] LOOP
    EXECUTE format('CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION relay_immutable()',tbl);
  END LOOP;
END $$;

-- Revocation is synchronous with the existing workspace transaction. A rapid
-- disable/enable between worker polls must not authorize a suspended run.
CREATE OR REPLACE FUNCTION template_fence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    WITH fenced AS (
      UPDATE template_runs SET status='blocked' WHERE tenant=NEW.tenant
        AND status IN ('queued','paused','running')
        AND (CASE WHEN TG_TABLE_NAME='cloud_workspaces' THEN authorized_role='operator'
                  ELSE pool_id=to_jsonb(NEW)->>'pool_id' END)
      RETURNING id,generation
    )
    INSERT INTO template_events(id,generation,kind,detail)
      SELECT id,generation,'Blocked',TG_ARGV[0] FROM fenced;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER template_role AFTER UPDATE OF operator_enabled ON cloud_workspaces
    FOR EACH ROW WHEN (OLD.operator_enabled AND NOT NEW.operator_enabled)
    EXECUTE FUNCTION template_fence('Operator access revoked. Restore explicitly or cancel.');
CREATE OR REPLACE TRIGGER template_grant AFTER UPDATE OF generation ON compute_pools
    FOR EACH ROW WHEN (OLD.generation<>NEW.generation)
    EXECUTE FUNCTION template_fence('Pool grant changed. Restore explicitly or cancel.');

-- Only the live grant, generation and progress can advance. A restore may
-- never extend the window or swap another inventory into an existing run.
CREATE OR REPLACE FUNCTION template_pin() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
   IF (OLD.id,OLD.name,OLD.tenant,OLD.version,OLD.rows,OLD.input_hash,OLD.pool_id,OLD.created_at)
      IS DISTINCT FROM
      (NEW.id,NEW.name,NEW.tenant,NEW.version,NEW.rows,NEW.input_hash,NEW.pool_id,NEW.created_at)
      OR NEW.deadline_at>OLD.deadline_at OR NEW.generation<OLD.generation
      OR NEW.pool_generation<OLD.pool_generation THEN
       RAISE EXCEPTION 'Template run binding cannot be changed';
   END IF;
   RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER pin_run BEFORE UPDATE ON template_runs
    FOR EACH ROW EXECUTE FUNCTION template_pin();
