CREATE TABLE hub_workspace (
    id text PRIMARY KEY,
    name text NOT NULL
);
CREATE TABLE hub_actor (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES hub_workspace,
    name text NOT NULL,
    role text NOT NULL CHECK (role IN ('owner','developer','viewer')),
    token_digest text UNIQUE CHECK(token_digest ~ '^[a-f0-9]{64}$'),
    version bigint NOT NULL DEFAULT 1,
    UNIQUE(workspace_id, id)
);
CREATE TABLE hub_project (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES hub_workspace,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, id),
    UNIQUE (workspace_id, name)
);
CREATE TABLE hub_member (
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    actor_id text NOT NULL,
    role text NOT NULL CHECK(role IN ('owner','developer','viewer','revoked')),
    version bigint NOT NULL DEFAULT 1,
    PRIMARY KEY(project_id, actor_id),
    FOREIGN KEY(workspace_id, project_id) REFERENCES hub_project(workspace_id, id),
    FOREIGN KEY(workspace_id, actor_id) REFERENCES hub_actor(workspace_id, id)
);
CREATE TABLE hub_request (
    actor_id text NOT NULL REFERENCES hub_actor,
    request_key text NOT NULL,
    digest text NOT NULL,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(actor_id,request_key)
);
CREATE TABLE hub_audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id text NOT NULL REFERENCES hub_actor,
    project_id text REFERENCES hub_project,
    event text NOT NULL,
    object_id text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
