CREATE TABLE hub_feature (
    project_id text NOT NULL REFERENCES hub_project, feature text NOT NULL,
    epoch bigint NOT NULL DEFAULT 1, enabled boolean NOT NULL, evidence text NOT NULL,
    PRIMARY KEY(project_id,feature)
);
ALTER TABLE hub_operation ADD COLUMN feature_epoch bigint;
ALTER TABLE hub_task ADD COLUMN base_version bigint, ADD COLUMN run_id text REFERENCES hub_operation,
    ADD COLUMN branch_id text, ADD COLUMN plan text, ADD COLUMN live_preview text,
    ADD COLUMN before_point text, ADD COLUMN pr_url text, ADD COLUMN pr_status text,
    ADD COLUMN expires_at timestamptz, ADD COLUMN budget int NOT NULL DEFAULT 3 CHECK(budget>=0),
    ADD FOREIGN KEY(project_id,before_point) REFERENCES hub_point(project_id,id);

CREATE TABLE hub_steer (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, task_id text NOT NULL REFERENCES hub_task,
    run_id text NOT NULL REFERENCES hub_operation, branch_id text NOT NULL, actor_id text NOT NULL REFERENCES hub_actor,
    message text NOT NULL, status text NOT NULL, applied_at timestamptz, step text
);
CREATE TABLE hub_candidate (
    id text PRIMARY KEY, task_id text NOT NULL REFERENCES hub_task,
    project_id text NOT NULL, version bigint NOT NULL, digest text NOT NULL,
    manifest jsonb NOT NULL, source_point text NOT NULL, qa_id text NOT NULL, preview_id text, preview text,
    status text NOT NULL, reason text, report jsonb, accepted jsonb,
    UNIQUE(task_id,version), UNIQUE(task_id,digest),
    FOREIGN KEY(project_id,task_id) REFERENCES hub_task(project_id,id),
    FOREIGN KEY(project_id,source_point) REFERENCES hub_point(project_id,id),
    FOREIGN KEY(project_id,qa_id) REFERENCES hub_environment(project_id,id),
    FOREIGN KEY(project_id,preview_id) REFERENCES hub_environment(project_id,id)
);
ALTER TABLE hub_task ADD FOREIGN KEY(candidate_id) REFERENCES hub_candidate;
CREATE TABLE hub_archive (
    task_id text NOT NULL REFERENCES hub_task, environment_id text NOT NULL REFERENCES hub_environment,
    point_id text NOT NULL REFERENCES hub_point, archived_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
    status text NOT NULL, PRIMARY KEY(task_id,environment_id)
);
CREATE TABLE hub_activity (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, project_id text NOT NULL REFERENCES hub_project,
    target_id text NOT NULL, message text NOT NULL, timestamp timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE hub_deployment ADD COLUMN binding jsonb, ADD COLUMN approval jsonb;
CREATE TABLE hub_external_state (
    project_id text NOT NULL REFERENCES hub_project, scope text NOT NULL, version bigint NOT NULL DEFAULT 1,
    state jsonb NOT NULL, PRIMARY KEY(project_id,scope)
);
