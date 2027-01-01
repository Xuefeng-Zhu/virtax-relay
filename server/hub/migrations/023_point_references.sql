-- Expiry planning, collection and the storage adapter must agree on live borrowers.
CREATE VIEW hub_point_reference AS
SELECT point_id FROM hub_point_pin
UNION ALL SELECT source_point FROM hub_environment
    WHERE source_point IS NOT NULL AND status NOT IN ('expired','retired')
UNION ALL SELECT point_id FROM hub_base
UNION ALL SELECT point_id FROM hub_archive WHERE status='retained'
UNION ALL SELECT before_point FROM hub_task
    WHERE before_point IS NOT NULL AND status NOT IN ('merged','abandoned')
UNION ALL SELECT o.intent->>'point_id' FROM hub_operation o JOIN hub_resource r
    ON (o.project_id,o.environment_id,o.generation,o.external_id)=
       (r.project_id,r.environment_id,r.generation,r.external_id)
    WHERE o.kind='preview_resume' AND o.status='completed'
      AND r.kind='vm' AND r.released_at IS NULL
UNION ALL SELECT c.source_point FROM hub_candidate c JOIN hub_task t ON t.id=c.task_id
    WHERE t.status NOT IN ('merged','abandoned');

-- An ambiguous removal still blocks this pass. Other due Points go first on retry.
ALTER TABLE hub_point_removal ADD COLUMN last_attempt_at timestamptz;
