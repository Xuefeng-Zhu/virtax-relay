-- An unregistered service may have an operator-managed reader. A registered
-- service can only be scheduled through its current, approved binding.
CREATE VIEW hub_trackable_source AS
SELECT s.project_id, s.id, s.version, s.source, a.generation AS source_generation
FROM hub_service s
LEFT JOIN hub_source_access a ON a.project_id=s.project_id AND a.service_id=s.id
WHERE s.source->>'type'='github'
  AND (a.service_id IS NULL OR
       (a.source=s.source AND a.state='active' AND a.expires_at>clock_timestamp()));
