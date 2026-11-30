-- Focus plan ledger: confirmations, late reports and scan receipts for an
-- approved run's announcement-order handoff. Events are stored in posting
-- order; `seq` is a monotonic per-run sequence assigned at ingestion.
CREATE TABLE focus_events (
    run_id uuid NOT NULL REFERENCES runs(id),
    seq bigint NOT NULL,
    kind text NOT NULL CHECK (kind IN ('confirmation','late_report','scan_receipt')),
    star_id text NOT NULL,
    payload jsonb NOT NULL,
    receipt_id text,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, seq),
    CHECK (char_length(star_id) BETWEEN 1 AND 48),
    CHECK ((kind = 'scan_receipt') = (receipt_id IS NOT NULL))
);
CREATE UNIQUE INDEX focus_receipt ON focus_events (run_id, receipt_id)
    WHERE receipt_id IS NOT NULL;
CREATE INDEX focus_events_star ON focus_events (run_id, star_id, seq);
