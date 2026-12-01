-- The immutable request digest distinguishes retries from key reuse.
ALTER TABLE orders ADD COLUMN paper_request_hash TEXT
    CHECK (paper_request_hash IS NULL OR paper_request_hash ~ '^[0-9a-f]{64}$');

-- Cash journal for the canonical paper path. This is deliberately separate
-- from legacy ledger_entries, whose order/fill keys reference a different OMS.
CREATE TABLE paper_cash_entries (
    fill_id     UUID NOT NULL REFERENCES fills(fill_id),
    account_id  UUID NOT NULL REFERENCES accounts(account_id),
    component   TEXT NOT NULL CHECK (component IN ('notional', 'commission')),
    amount      NUMERIC(20, 8) NOT NULL,
    PRIMARY KEY (fill_id, component)
);

CREATE INDEX idx_paper_cash_account ON paper_cash_entries(account_id);
CREATE UNIQUE INDEX idx_paper_outbox_order ON outbox(aggregate_id)
    WHERE event_type = 'paper.execution.committed';
