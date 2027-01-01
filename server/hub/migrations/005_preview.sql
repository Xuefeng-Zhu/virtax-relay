-- One shared environment per reviewed candidate. Never share a browser origin across candidates.
CREATE UNIQUE INDEX hub_preview_environment ON hub_candidate(preview_id) WHERE preview_id IS NOT NULL;

CREATE TABLE hub_preview_access (
    token_digest text PRIMARY KEY CHECK(token_digest ~ '^[a-f0-9]{64}$'),
    phase text NOT NULL CHECK(phase IN ('ticket','session')),
    project_id text NOT NULL,
    actor_id text NOT NULL,
    actor_version bigint NOT NULL,
    member_version bigint NOT NULL,
    mode text NOT NULL CHECK(mode IN ('fixed','live')),
    target_id text NOT NULL,
    binding text NOT NULL CHECK(binding ~ '^[a-f0-9]{64}$'),
    expires_at timestamptz NOT NULL,
    FOREIGN KEY(project_id,actor_id) REFERENCES hub_member(project_id,actor_id)
);
CREATE INDEX hub_preview_expiry ON hub_preview_access(expires_at);

CREATE TABLE hub_preview_comment (
    id text PRIMARY KEY,
    project_id text NOT NULL,
    actor_id text NOT NULL,
    candidate_id text NOT NULL REFERENCES hub_candidate,
    version bigint NOT NULL,
    digest text NOT NULL,
    message text NOT NULL CHECK(length(message) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(project_id,actor_id) REFERENCES hub_member(project_id,actor_id)
);
CREATE INDEX hub_preview_feedback ON hub_preview_comment(project_id,candidate_id,version,digest,created_at);
