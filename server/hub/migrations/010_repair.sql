CREATE TABLE hub_repair (
    incident_id text PRIMARY KEY REFERENCES hub_incident,
    task_id text UNIQUE NOT NULL REFERENCES hub_task,
    plan_digest text NOT NULL, case_digest text NOT NULL,
    actor_id text NOT NULL REFERENCES hub_actor, actor_version bigint NOT NULL, member_version bigint NOT NULL,
    service_version bigint NOT NULL, feature_epoch bigint NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
