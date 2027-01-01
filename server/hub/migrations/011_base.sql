ALTER TABLE hub_base_refresh ADD COLUMN operation_id text UNIQUE REFERENCES hub_operation;
CREATE UNIQUE INDEX hub_refresh_dispatch ON hub_base_refresh(project_id) WHERE status='dispatched';
