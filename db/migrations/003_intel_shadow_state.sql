-- Intel observation storage. Apply as a migration owner, not as a runtime role.
-- Provision separate roles: writer gets USAGE plus SELECT/INSERT on these tables
-- and USAGE on the quarantine identity sequence; readers get USAGE/SELECT only.
-- Neither runtime role should own objects or have account/ledger write privileges.
-- scripts/migrate_postgres.py owns the transaction (including migration history).
CREATE SCHEMA IF NOT EXISTS intel_shadow;

CREATE TABLE IF NOT EXISTS intel_shadow.decisions (
    signal_id UUID NOT NULL,
    revision BIGINT NOT NULL CHECK (revision >= 1),
    ts_event_ns BIGINT CHECK (ts_event_ns >= 0),
    ts_ingest_ns BIGINT NOT NULL CHECK (ts_ingest_ns >= 0),
    ts_triaged_ns BIGINT NOT NULL,
    ts_published_ns BIGINT NOT NULL,
    ts_received_ns BIGINT NOT NULL CHECK (ts_received_ns >= 0),
    decision_time_ns BIGINT NOT NULL CHECK (decision_time_ns >= ts_received_ns),
    expires_at_ns BIGINT NOT NULL CHECK (expires_at_ns > ts_published_ns),
    action TEXT NOT NULL,
    confluence_status TEXT NOT NULL,
    confidence DOUBLE PRECISION NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
    advisory_multiplier DOUBLE PRECISION NOT NULL CHECK (advisory_multiplier = 1.0),
    -- NULL means provenance is unknown, not that the quote is real.
    quote_synthetic BOOLEAN,
    reasons_json JSONB NOT NULL CHECK (jsonb_typeof(reasons_json) = 'array'),
    assets_json JSONB NOT NULL CHECK (jsonb_typeof(assets_json) = 'array'),
    raw_sha256 TEXT NOT NULL CHECK (raw_sha256 ~ '^[0-9a-f]{64}$'),
    -- PostgreSQL JSON preserves canonical text, unlike JSONB, for exact decode.
    signal_json JSON NOT NULL CHECK (json_typeof(signal_json) = 'object'),
    PRIMARY KEY (signal_id, revision),
    CHECK (ts_ingest_ns <= ts_triaged_ns AND ts_triaged_ns <= ts_published_ns)
);

CREATE INDEX IF NOT EXISTS intel_shadow_decisions_received_idx
    ON intel_shadow.decisions (ts_received_ns DESC, signal_id, revision DESC);

CREATE TABLE IF NOT EXISTS intel_shadow.quarantine (
    quarantine_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject TEXT NOT NULL,
    ts_received_ns BIGINT NOT NULL CHECK (ts_received_ns >= 0),
    reason TEXT NOT NULL,
    payload_head BYTEA NOT NULL CHECK (octet_length(payload_head) <= 512),
    payload_sha256 TEXT NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    UNIQUE (subject, payload_sha256)
);

CREATE INDEX IF NOT EXISTS intel_shadow_quarantine_received_idx
    ON intel_shadow.quarantine (ts_received_ns DESC, quarantine_id DESC);

REVOKE ALL ON SCHEMA intel_shadow FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA intel_shadow FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA intel_shadow FROM PUBLIC;
