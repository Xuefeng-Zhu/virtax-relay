-- Keep the read-side observation separate from versioned approvals and delivery receipts.
CREATE TABLE hub_impact (
    incident_id text PRIMARY KEY REFERENCES hub_incident,
    version bigint NOT NULL,
    request_digest text NOT NULL,
    fingerprint text,
    verified boolean NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
