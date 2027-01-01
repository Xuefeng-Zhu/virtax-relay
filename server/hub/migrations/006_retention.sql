ALTER TABLE hub_steer ADD COLUMN member_version bigint, ADD COLUMN actor_version bigint;
CREATE TABLE hub_archive_request (
    task_id text PRIMARY KEY REFERENCES hub_task,
    disposition text NOT NULL CHECK (disposition IN ('merged','abandoned')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE hub_base_refresh (
    project_id text NOT NULL REFERENCES hub_project, service_id text NOT NULL,
    commit_sha text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL DEFAULT 'queued',
    PRIMARY KEY(project_id,service_id,commit_sha),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id)
);
CREATE TABLE hub_point_pin (
    point_id text NOT NULL REFERENCES hub_point, owner_id text NOT NULL,
    kind text NOT NULL, PRIMARY KEY(point_id,owner_id,kind)
);
CREATE TABLE hub_point_removal (
    point_id text PRIMARY KEY REFERENCES hub_point, request_key text NOT NULL UNIQUE,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(), receipt jsonb
);
CREATE TABLE hub_baseline_sync (
    operation_id text PRIMARY KEY REFERENCES hub_operation, task_id text NOT NULL REFERENCES hub_task,
    prior_point text NOT NULL REFERENCES hub_point, target_point text NOT NULL REFERENCES hub_point,
    version bigint NOT NULL, status text NOT NULL
);
