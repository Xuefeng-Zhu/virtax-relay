-- An earlier observation may move the start of an incident after a Point was pinned.
-- Retain the evidence but apply the current boundary at dispatch and diagnostic use.
CREATE VIEW hub_investigation_pin AS
SELECT pin.point_id, pin.owner_id, pin.kind
FROM hub_point_pin pin
JOIN hub_incident i ON i.id=pin.owner_id
JOIN hub_point p ON p.id=pin.point_id AND p.project_id=i.project_id AND p.environment_id=i.environment_id
WHERE i.status <> 'closed' AND p.status='ready' AND p.revision_id=i.incident_version
  AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
  AND (pin.kind='additional' OR (
    pin.kind='before'
    AND p.generation=coalesce((i.internal->>'production_generation')::bigint,1)
    AND floor(extract(epoch FROM p.captured_at)) <= (i.internal->>'first_at')::bigint
  ));
