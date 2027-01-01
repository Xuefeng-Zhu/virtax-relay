ALTER TABLE hub_project ADD COLUMN monitoring boolean NOT NULL DEFAULT false,
    ADD COLUMN dispatch_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE hub_service (
    id text PRIMARY KEY, project_id text REFERENCES hub_project NOT NULL,
    name text NOT NULL, kind text NOT NULL CHECK(kind IN ('app','postgres','redis')),
    source jsonb NOT NULL, config jsonb NOT NULL, version bigint NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(project_id,id), UNIQUE(project_id,name)
);
CREATE TABLE hub_revision (
    id text PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project,
    digest text NOT NULL, manifest jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(project_id,id), UNIQUE(project_id,digest)
);
CREATE FUNCTION hub_read_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable record';
END $$;
CREATE TRIGGER revision_immutable BEFORE UPDATE OR DELETE ON hub_revision
    FOR EACH ROW EXECUTE FUNCTION hub_read_only();

CREATE TABLE hub_environment (
    id text PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project,
    name text NOT NULL, kind text NOT NULL CHECK(kind IN
        ('production','development_base','task','qa','preview','investigation','integration')),
    status text NOT NULL, reason text, generation bigint NOT NULL DEFAULT 1 CHECK(generation > 0),
    revision_id text, source_point text, observed jsonb NOT NULL DEFAULT '{}',
    expires_at timestamptz, updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(project_id,id),
    FOREIGN KEY(project_id,revision_id) REFERENCES hub_revision(project_id,id)
);
CREATE UNIQUE INDEX hub_production ON hub_environment(project_id) WHERE kind='production';
CREATE TABLE hub_point (
    id text PRIMARY KEY, project_id text NOT NULL, environment_id text NOT NULL,
    generation bigint NOT NULL, revision_id text NOT NULL, manifest jsonb NOT NULL,
    captured_at timestamptz NOT NULL, expires_at timestamptz, status text NOT NULL,
    UNIQUE(project_id,id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id),
    FOREIGN KEY(project_id,revision_id) REFERENCES hub_revision(project_id,id)
);
ALTER TABLE hub_environment ADD FOREIGN KEY(project_id,source_point) REFERENCES hub_point(project_id,id);
CREATE TABLE hub_resource (
    kind text NOT NULL CHECK(kind IN ('vm','disk','route','network','image')),
    external_id text NOT NULL, project_id text NOT NULL, environment_id text NOT NULL,
    generation bigint NOT NULL, released_at timestamptz,
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id),
    PRIMARY KEY(project_id,environment_id,generation,kind,external_id)
);
CREATE UNIQUE INDEX hub_live_vm ON hub_resource(environment_id) WHERE kind='vm' AND released_at IS NULL;
CREATE UNIQUE INDEX hub_exclusive ON hub_resource(kind,external_id) WHERE kind <> 'image' AND released_at IS NULL;
CREATE TABLE hub_base (
    project_id text PRIMARY KEY REFERENCES hub_project, version bigint NOT NULL,
    point_id text NOT NULL, FOREIGN KEY(project_id,point_id) REFERENCES hub_point(project_id,id)
);
CREATE TABLE hub_task (
    id text PRIMARY KEY, project_id text NOT NULL, name text NOT NULL,
    description text NOT NULL, service_id text NOT NULL, version bigint NOT NULL DEFAULT 1,
    environment_id text, status text NOT NULL DEFAULT 'backlog', reason text, candidate_id text,
    updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(project_id,id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id)
);
CREATE TABLE hub_incident (
    id text PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project, name text NOT NULL,
    service_id text, environment_id text, version bigint NOT NULL DEFAULT 1,
    status text NOT NULL, severity text NOT NULL CHECK(severity IN ('P0','P1','P2')),
    reason text, updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(project_id,id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id)
);
CREATE TABLE hub_deployment (
    id text PRIMARY KEY, project_id text NOT NULL, name text NOT NULL,
    service_id text, environment_id text NOT NULL, version bigint NOT NULL DEFAULT 1,
    status text NOT NULL, reason text, from_version text, revision_id text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(project_id,id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id),
    FOREIGN KEY(project_id,revision_id) REFERENCES hub_revision(project_id,id)
);
CREATE TABLE hub_log (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, project_id text NOT NULL,
    service_id text NOT NULL, environment_id text NOT NULL, generation bigint NOT NULL,
    version text NOT NULL, timestamp timestamptz NOT NULL DEFAULT now(), message text NOT NULL,
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id)
);
CREATE INDEX hub_logs ON hub_log(environment_id,service_id,generation,seq DESC);
CREATE TABLE hub_review (
    id text PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project,
    kind text NOT NULL CHECK(kind IN ('task','deployment','compensation')),
    target_id text NOT NULL, version bigint NOT NULL, title text NOT NULL,
    status text NOT NULL DEFAULT 'pending', created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(project_id,kind,target_id,version)
);
CREATE TABLE hub_history (
    project_id text NOT NULL REFERENCES hub_project, tenant text NOT NULL, old_id text NOT NULL,
    version bigint NOT NULL, digest text NOT NULL, evidence jsonb NOT NULL,
    status text NOT NULL, href text NOT NULL,
    PRIMARY KEY(tenant,old_id,version)
);
CREATE TABLE hub_operation (
    id text PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project, kind text NOT NULL,
    actor_id text NOT NULL, actor_version bigint NOT NULL, member_version bigint NOT NULL,
    environment_id text NOT NULL, generation bigint NOT NULL, service_id text, service_version bigint,
    request_key text NOT NULL, digest text NOT NULL, intent jsonb NOT NULL, status text NOT NULL,
    external_id text, receipt jsonb, created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY(project_id,actor_id) REFERENCES hub_member(project_id,actor_id),
    FOREIGN KEY(project_id,environment_id) REFERENCES hub_environment(project_id,id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    UNIQUE(project_id,actor_id,request_key)
);
