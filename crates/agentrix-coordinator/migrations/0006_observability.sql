CREATE TABLE workflow_diagnostic_spans (
    event_id UUID PRIMARY KEY,
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    operation_fingerprint BYTEA NOT NULL CHECK (octet_length(operation_fingerprint) = 32),
    worker_id UUID NOT NULL REFERENCES worker_registrations(worker_id) ON DELETE RESTRICT,
    registration_generation BIGINT NOT NULL CHECK (registration_generation > 0),
    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
    trace_id TEXT NOT NULL CHECK (trace_id ~ '^[0-9a-f]{32}$'),
    span_id TEXT NOT NULL CHECK (span_id ~ '^[0-9a-f]{16}$' AND span_id <> '0000000000000000'),
    parent_span_id TEXT CHECK (
        parent_span_id IS NULL OR
        (parent_span_id ~ '^[0-9a-f]{16}$' AND parent_span_id <> '0000000000000000')
    ),
    span_sequence SMALLINT NOT NULL CHECK (span_sequence BETWEEN 1 AND 128),
    operation TEXT NOT NULL CHECK (
        operation IN ('attempt', 'tool', 'model', 'retrieval', 'graph', 'graph_node', 'chain', 'evaluation')
    ),
    target TEXT CHECK (target IS NULL OR (length(target) BETWEEN 1 AND 64 AND target ~ '^[a-z0-9][a-z0-9._-]*$')),
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'cancelled')),
    duration_ms BIGINT CHECK (duration_ms IS NULL OR duration_ms BETWEEN 0 AND 3600000),
    error_category TEXT CHECK (error_category IS NULL OR error_category ~ '^[a-z][a-z0-9_]{0,63}$'),
    fault_injected BOOLEAN NOT NULL DEFAULT FALSE,
    result_count INTEGER CHECK (result_count IS NULL OR result_count BETWEEN 0 AND 100000),
    top_k INTEGER CHECK (top_k IS NULL OR top_k BETWEEN 0 AND 100000),
    dropped_count SMALLINT NOT NULL DEFAULT 0 CHECK (dropped_count BETWEEN 0 AND 10000),
    payload_fingerprint BYTEA NOT NULL CHECK (octet_length(payload_fingerprint) = 32),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT workflow_diagnostic_span_step_run_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_diagnostic_span_attempt_identity_fk
        FOREIGN KEY (attempt_id, worker_id, fencing_token, registration_generation)
        REFERENCES workflow_step_attempts (id, worker_id, fencing_token, worker_registration_generation)
        ON DELETE RESTRICT,
    CONSTRAINT workflow_diagnostic_span_attempt_sequence_unique UNIQUE (attempt_id, span_sequence)
);

CREATE INDEX workflow_diagnostic_spans_timeline_idx
    ON workflow_diagnostic_spans (workflow_run_id, recorded_at, event_id);
CREATE INDEX workflow_diagnostic_spans_attempt_idx
    ON workflow_diagnostic_spans (attempt_id, span_sequence);
