-- A missing rolling gate is incident-only. Preserve historical capture records.
ALTER TABLE hub_monitor ADD COLUMN rolling_epoch bigint CHECK (rolling_epoch > 0);
