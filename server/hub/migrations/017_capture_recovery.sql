ALTER TABLE hub_monitor
    ADD COLUMN latency_veto_at bigint,
    ADD COLUMN healthy_since bigint,
    ADD CHECK (healthy_since IS NULL OR
        (latency_veto_at IS NOT NULL AND healthy_since > latency_veto_at));

UPDATE hub_monitor SET latency_veto_at = sampled_at
WHERE capture_mode = 'pause' AND pause_reason IN ('latency_regression', 'timeout_regression');
