-- Earlier observations cannot attest the current writer or its pressure sample.
ALTER TABLE hub_monitor
    ADD COLUMN generation bigint,
    ADD COLUMN sampled_at bigint,
    ADD COLUMN planned integer CHECK (planned BETWEEN 0 AND 8640);
