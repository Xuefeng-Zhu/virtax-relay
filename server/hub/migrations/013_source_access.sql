-- Installation credentials stay outside the Hub database. Only a trusted probe supplies this row.
CREATE TABLE hub_source_access (
    project_id text NOT NULL, service_id text NOT NULL,
    installation_id bigint NOT NULL CHECK(installation_id>0),
    repo_id bigint NOT NULL CHECK(repo_id>0),
    source jsonb NOT NULL,
    generation bigint NOT NULL CHECK(generation>0),
    version bigint NOT NULL CHECK(version>0),
    state text NOT NULL CHECK(state IN ('pending','active','revoked','unavailable')),
    tip text NOT NULL CHECK(tip ~ '^[0-9a-f]{40}$'),
    checked_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    approved_by text REFERENCES hub_actor,
    PRIMARY KEY(project_id,service_id),
    FOREIGN KEY(project_id,service_id) REFERENCES hub_service(project_id,id),
    CHECK((state='active') = (approved_by IS NOT NULL))
);
ALTER TABLE hub_operation ADD COLUMN source_generation bigint;
