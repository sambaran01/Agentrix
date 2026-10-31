ALTER TABLE provider_credentials
    ADD COLUMN revoked_at TIMESTAMPTZ;

ALTER TABLE workflow_inference_attempts
    ADD COLUMN reasoning_tokens BIGINT CHECK (reasoning_tokens IS NULL OR reasoning_tokens >= 0),
    ADD COLUMN finish_reason TEXT CHECK (finish_reason IS NULL OR length(finish_reason) <= 64);

CREATE TABLE provider_credential_access_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    credential_id UUID NOT NULL,
    owner_credential_id UUID NOT NULL,
    workflow_run_id UUID NOT NULL REFERENCES workflow_runs(id) ON DELETE RESTRICT,
    step_id UUID NOT NULL,
    step_attempt_id UUID NOT NULL REFERENCES workflow_step_attempts(id) ON DELETE RESTRICT,
    worker_id UUID NOT NULL,
    worker_registration_generation BIGINT NOT NULL CHECK (worker_registration_generation > 0),
    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
    provider_id TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT provider_credential_access_attempt_unique UNIQUE (step_attempt_id)
);
