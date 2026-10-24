ALTER TABLE workflow_diagnostic_spans
    ADD COLUMN capture_complete BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX workflow_diagnostic_spans_retention_idx
    ON workflow_diagnostic_spans (recorded_at, event_id);
