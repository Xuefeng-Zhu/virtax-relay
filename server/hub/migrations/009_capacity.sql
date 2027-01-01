CREATE TABLE hub_capacity (
    environment_id text PRIMARY KEY REFERENCES hub_environment,
    node_id text NOT NULL,
    host_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('pending', 'active', 'released')),
    valid_until bigint NOT NULL
);
CREATE INDEX hub_capacity_pending ON hub_capacity(host_id) WHERE state='pending';
