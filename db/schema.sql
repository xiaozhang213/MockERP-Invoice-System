-- Threshold: Invoice Exception Handling Agent
-- Case store schema. This is the single source of truth for everything
-- that happens to an invoice as it moves through the pipeline.

PRAGMA foreign_keys = ON;

-- One row per invoice being processed.
CREATE TABLE IF NOT EXISTS cases (
    id              TEXT PRIMARY KEY,          -- case_<uuid>
    invoice_id      TEXT NOT NULL,             -- external invoice number
    vendor_name     TEXT,
    po_number       TEXT,
    invoice_amount  REAL,
    status          TEXT NOT NULL DEFAULT 'new'
                    CHECK (status IN (
                        'new', 'matching', 'classifying',
                        'in_review', 'resolved_auto',
                        'escalated', 'resolved_human', 'closed'
                    )),
    exception_type  TEXT
                    CHECK (exception_type IS NULL OR exception_type IN (
                        'none', 'price_mismatch', 'qty_mismatch',
                        'missing_po', 'duplicate', 'vendor_mismatch',
                        'unreceived_goods', 'malformed_data', 'other'
                    )),
    confidence      REAL,                      -- 0.0 - 1.0, agent's confidence
    resolution      TEXT,                      -- how it was ultimately resolved
    created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Append-only log of everything that happens to a case.
-- This is the observability backbone: any case can be fully
-- reconstructed by reading its events in order.
CREATE TABLE IF NOT EXISTS case_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    event_type  TEXT NOT NULL
                CHECK (event_type IN (
                    'tool_call', 'tool_result', 'agent_decision',
                    'escalation', 'human_action', 'error', 'status_change'
                )),
    payload     TEXT NOT NULL,                 -- JSON blob, full detail
    timestamp   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Prevents double-processing: any side-effecting action (resolving a case,
-- sending a vendor query) must go through this table first.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key         TEXT PRIMARY KEY,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    action      TEXT NOT NULL,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_case_events_case_id ON case_events(case_id);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
