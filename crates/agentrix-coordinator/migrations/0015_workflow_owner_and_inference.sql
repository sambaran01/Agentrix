-- Existing executions remain ownerless. Never infer their owner from the
-- currently configured local operator.
ALTER TABLE workflow_runs
    ADD COLUMN owner_credential_id UUID;

CREATE INDEX workflow_runs_owner_created_idx
    ON workflow_runs (owner_credential_id, created_at DESC, id)
    WHERE owner_credential_id IS NOT NULL;

CREATE FUNCTION agentrix_reject_workflow_owner_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.owner_credential_id IS DISTINCT FROM NEW.owner_credential_id THEN
        RAISE EXCEPTION 'workflow owner is immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_owner_immutable
BEFORE UPDATE ON workflow_runs
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_owner_mutation();

CREATE TABLE workflow_inference_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    step_attempt_id UUID NOT NULL REFERENCES workflow_step_attempts(id) ON DELETE RESTRICT,
    owner_credential_id UUID NOT NULL,
    credential_id UUID NOT NULL,
    provider_id TEXT NOT NULL CHECK (provider_id IN ('openai', 'groq', 'anthropic', 'gemini', 'openrouter')),
    model_id TEXT NOT NULL CHECK (length(model_id) BETWEEN 1 AND 200),
    status TEXT NOT NULL CHECK (status IN ('PREPARED', 'DISPATCH_RESERVED', 'DISPATCHED', 'SUCCEEDED', 'FAILED_CONFIRMED', 'OUTCOME_UNKNOWN', 'CANCELLED_BEFORE_DISPATCH')),
    worker_id UUID NOT NULL,
    worker_registration_generation BIGINT NOT NULL CHECK (worker_registration_generation > 0),
    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
    request_id TEXT,
    input_tokens BIGINT CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens BIGINT CHECK (output_tokens IS NULL OR output_tokens >= 0),
    latency_ms BIGINT CHECK (latency_ms IS NULL OR latency_ms >= 0),
    sanitized_result JSONB,
    error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),
    recovery_decision JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    dispatched_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    CONSTRAINT workflow_inference_attempt_step_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_inference_attempt_step_attempt_unique UNIQUE (step_attempt_id),
    CONSTRAINT workflow_inference_attempt_result_size
        CHECK (sanitized_result IS NULL OR pg_column_size(sanitized_result) <= 1048576),
    CONSTRAINT workflow_inference_attempt_recovery_object
        CHECK (recovery_decision IS NULL OR jsonb_typeof(recovery_decision) = 'object')
);

CREATE INDEX workflow_inference_attempt_status_idx
    ON workflow_inference_attempts (status, updated_at);

CREATE TABLE workflow_inference_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inference_attempt_id UUID NOT NULL REFERENCES workflow_inference_attempts(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL CHECK (event_type IN ('prepared', 'dispatch_reserved', 'dispatched', 'succeeded', 'failed_confirmed', 'outcome_unknown', 'cancelled_before_dispatch', 'recovery_authorized')),
    actor TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata) = 'object' AND pg_column_size(metadata) <= 65536),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX workflow_inference_events_attempt_idx
    ON workflow_inference_events (inference_attempt_id, id);

CREATE FUNCTION agentrix_reject_workflow_inference_event_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'workflow inference event history is append-only';
END;
$$;

CREATE TRIGGER workflow_inference_events_append_only
BEFORE UPDATE OR DELETE ON workflow_inference_events
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_inference_event_mutation();
