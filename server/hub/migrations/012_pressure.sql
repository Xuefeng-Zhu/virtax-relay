ALTER TABLE hub_monitor ADD COLUMN capture_mode text NOT NULL DEFAULT 'unknown',
    ADD COLUMN pause_reason text;
