CREATE TABLE workflow_runs (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 128),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    input JSONB NOT NULL,
    output JSONB,
    error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT workflow_runs_completion_consistent
        CHECK ((status IN ('COMPLETED', 'FAILED', 'CANCELLED')) = (completed_at IS NOT NULL))
);

CREATE INDEX workflow_runs_status_created_at_idx ON workflow_runs (status, created_at, id);

CREATE TABLE workflow_steps (
    id UUID PRIMARY KEY,
    workflow_run_id UUID NOT NULL REFERENCES workflow_runs(id) ON DELETE RESTRICT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 128),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    input JSONB,
    output JSONB,
    error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT workflow_steps_unique_name UNIQUE (workflow_run_id, name),
    CONSTRAINT workflow_steps_id_run_unique UNIQUE (id, workflow_run_id),
    CONSTRAINT workflow_steps_completion_consistent
        CHECK ((status IN ('COMPLETED', 'FAILED', 'CANCELLED')) = (completed_at IS NOT NULL))
);

CREATE INDEX workflow_steps_run_created_idx ON workflow_steps (workflow_run_id, created_at, id);

CREATE TABLE workflow_events (
    id UUID PRIMARY KEY,
    workflow_run_id UUID NOT NULL REFERENCES workflow_runs(id) ON DELETE RESTRICT,
    workflow_step_id UUID,
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    event_type TEXT NOT NULL CHECK (length(event_type) BETWEEN 1 AND 64),
    previous_status TEXT CHECK (previous_status IS NULL OR previous_status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    new_status TEXT CHECK (new_status IS NULL OR new_status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata) = 'object'),
    CONSTRAINT workflow_events_unique_sequence UNIQUE (workflow_run_id, sequence),
    CONSTRAINT workflow_events_step_run_fk
        FOREIGN KEY (workflow_step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT
);

CREATE INDEX workflow_events_run_sequence_idx ON workflow_events (workflow_run_id, sequence);

CREATE FUNCTION agentrix_reject_workflow_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'workflow event history is append-only';
END;
$$;

CREATE TRIGGER workflow_events_append_only
BEFORE UPDATE OR DELETE ON workflow_events
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_event_mutation();
