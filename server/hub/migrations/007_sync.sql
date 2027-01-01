ALTER TABLE hub_task ADD COLUMN base_point text,
    ADD FOREIGN KEY(project_id,base_point) REFERENCES hub_point(project_id,id);
UPDATE hub_task t SET base_point=o.intent->>'point_id' FROM hub_operation o
    WHERE o.project_id=t.project_id AND o.kind='fork' AND o.environment_id=t.environment_id
    AND o.intent->>'task_id'=t.id AND o.intent->>'phase'='explore';
CREATE UNIQUE INDEX hub_one_sync ON hub_baseline_sync(task_id) WHERE status='queued';
CREATE INDEX hub_expiring_point ON hub_point(project_id,expires_at) WHERE status='ready';
CREATE INDEX hub_environment_borrower ON hub_environment(source_point) WHERE source_point IS NOT NULL;
