ALTER TABLE workflow_runs
    ADD COLUMN policy JSONB,
    ADD CONSTRAINT workflow_runs_policy_object CHECK (
        policy IS NULL OR (jsonb_typeof(policy) = 'object' AND pg_column_size(policy) <= 65536)
    );

CREATE FUNCTION agentrix_reject_workflow_policy_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.policy IS DISTINCT FROM NEW.policy THEN
        RAISE EXCEPTION 'workflow policy snapshot is immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_policy_immutable
BEFORE UPDATE ON workflow_runs
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_policy_mutation();

ALTER TABLE workflow_steps
    DROP CONSTRAINT workflow_steps_status_check,
    ADD CONSTRAINT workflow_steps_status_check CHECK (
        status IN ('PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'WAITING_APPROVAL', 'COMPLETED', 'FAILED', 'CANCELLED')
    );

ALTER TABLE workflow_steps
    ADD CONSTRAINT workflow_steps_waiting_approval_consistent CHECK (
        status <> 'WAITING_APPROVAL' OR (current_attempt_id IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL)
    );

ALTER TABLE workflow_events
    DROP CONSTRAINT workflow_events_previous_status_check,
    ADD CONSTRAINT workflow_events_previous_status_check CHECK (
        previous_status IS NULL OR previous_status IN (
            'PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'WAITING_APPROVAL', 'COMPLETED',
            'FAILED', 'CANCELLED', 'DECLARED', 'CONFIRMED_APPLIED', 'CONFIRMED_NOT_APPLIED', 'UNKNOWN'
        )
    ),
    DROP CONSTRAINT workflow_events_new_status_check,
    ADD CONSTRAINT workflow_events_new_status_check CHECK (
        new_status IS NULL OR new_status IN (
            'PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'WAITING_APPROVAL', 'COMPLETED',
            'FAILED', 'CANCELLED', 'DECLARED', 'CONFIRMED_APPLIED', 'CONFIRMED_NOT_APPLIED', 'UNKNOWN'
        )
    );

CREATE TABLE local_operator_authority (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    credential_id UUID NOT NULL,
    verifier BYTEA NOT NULL CHECK (octet_length(verifier) = 32),
    generation BIGINT NOT NULL CHECK (generation > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE workflow_approvals (
    id UUID PRIMARY KEY,
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    operation_key UUID NOT NULL,
    policy_id TEXT NOT NULL CHECK (length(policy_id) BETWEEN 1 AND 128),
    policy_version INTEGER NOT NULL CHECK (policy_version > 0),
    policy_fingerprint BYTEA NOT NULL CHECK (octet_length(policy_fingerprint) = 32),
    request_fingerprint BYTEA NOT NULL CHECK (octet_length(request_fingerprint) = 32),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'SUPERSEDED')),
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    decision_id UUID,
    decision_fingerprint BYTEA CHECK (decision_fingerprint IS NULL OR octet_length(decision_fingerprint) = 32),
    decision_action TEXT CHECK (decision_action IS NULL OR decision_action IN ('APPROVE', 'REJECT')),
    actor_credential_id UUID,
    decided_at TIMESTAMPTZ,
    CONSTRAINT workflow_approvals_step_run_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_approvals_decision_consistent CHECK (
        ((status IN ('APPROVED', 'REJECTED') OR (status IN ('EXPIRED', 'SUPERSEDED') AND decision_id IS NOT NULL))
            AND decision_id IS NOT NULL AND decision_fingerprint IS NOT NULL
            AND decision_action IS NOT NULL AND actor_credential_id IS NOT NULL AND decided_at IS NOT NULL)
        OR ((status = 'PENDING' OR (status IN ('EXPIRED', 'SUPERSEDED') AND decision_id IS NULL))
            AND decision_action IS NULL AND actor_credential_id IS NULL AND decided_at IS NULL)
    )
);

CREATE UNIQUE INDEX workflow_approvals_decision_id_unique
    ON workflow_approvals (decision_id) WHERE decision_id IS NOT NULL;
CREATE UNIQUE INDEX workflow_approvals_active_binding_unique
    ON workflow_approvals (step_id, request_fingerprint)
    WHERE status IN ('PENDING', 'APPROVED');
CREATE INDEX workflow_approvals_pending_created_idx
    ON workflow_approvals (created_at, id) WHERE status = 'PENDING';
CREATE INDEX workflow_approvals_expiry_sweep_idx
    ON workflow_approvals (expires_at, workflow_run_id, step_id, id)
    WHERE status IN ('PENDING', 'APPROVED');
CREATE INDEX workflow_approvals_step_history_idx
    ON workflow_approvals (workflow_run_id, step_id, created_at DESC, id DESC);

CREATE TABLE workflow_approval_events (
    id BIGSERIAL PRIMARY KEY,
    approval_id UUID NOT NULL REFERENCES workflow_approvals(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL CHECK (event_type IN ('REQUESTED', 'APPROVED', 'REJECTED', 'EXPIRED', 'SUPERSEDED')),
    from_status TEXT CHECK (from_status IS NULL OR from_status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'SUPERSEDED')),
    to_status TEXT NOT NULL CHECK (to_status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'SUPERSEDED')),
    actor_credential_id UUID,
    decision_id UUID,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(metadata) = 'object' AND pg_column_size(metadata) <= 4096)
);

ALTER TABLE workflow_step_attempts
    ADD COLUMN authorization_policy_fingerprint BYTEA
        CHECK (authorization_policy_fingerprint IS NULL OR octet_length(authorization_policy_fingerprint) = 32),
    ADD COLUMN authorization_request_fingerprint BYTEA
        CHECK (authorization_request_fingerprint IS NULL OR octet_length(authorization_request_fingerprint) = 32),
    ADD COLUMN authorization_approval_id UUID REFERENCES workflow_approvals(id) ON DELETE RESTRICT,
    ADD CONSTRAINT workflow_step_attempts_authorization_receipt_consistent
        CHECK ((authorization_policy_fingerprint IS NULL AND authorization_request_fingerprint IS NULL AND authorization_approval_id IS NULL)
            OR (authorization_policy_fingerprint IS NOT NULL AND authorization_request_fingerprint IS NOT NULL));

CREATE FUNCTION agentrix_require_authorized_policy_start()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    protected BOOLEAN;
BEGIN
    IF OLD.authorization_policy_fingerprint IS NOT NULL
        AND (OLD.authorization_policy_fingerprint IS DISTINCT FROM NEW.authorization_policy_fingerprint
            OR OLD.authorization_request_fingerprint IS DISTINCT FROM NEW.authorization_request_fingerprint
            OR OLD.authorization_approval_id IS DISTINCT FROM NEW.authorization_approval_id) THEN
        RAISE EXCEPTION 'handler authorization receipt is immutable';
    END IF;
    IF OLD.handler_started_at IS NULL AND NEW.handler_started_at IS NOT NULL THEN
        SELECT w.policy IS NOT NULL INTO protected
          FROM workflow_runs w WHERE w.id = NEW.workflow_run_id;
        IF protected AND (NEW.authorization_policy_fingerprint IS NULL OR NEW.authorization_request_fingerprint IS NULL) THEN
            RAISE EXCEPTION 'protected handler start requires authorization receipt';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_attempt_authorized_start
BEFORE UPDATE ON workflow_step_attempts
FOR EACH ROW EXECUTE FUNCTION agentrix_require_authorized_policy_start();

CREATE FUNCTION agentrix_require_authorized_external_operation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    protected BOOLEAN;
    authorized BOOLEAN;
BEGIN
    SELECT w.policy IS NOT NULL INTO protected
      FROM workflow_runs w WHERE w.id = NEW.workflow_run_id;
    IF protected THEN
        SELECT EXISTS(
            SELECT 1 FROM workflow_step_attempts a
            WHERE a.id = NEW.last_attempt_id AND a.step_id = NEW.step_id
              AND a.handler_started_at IS NOT NULL
              AND a.authorization_policy_fingerprint IS NOT NULL
              AND a.authorization_request_fingerprint IS NOT NULL
        ) INTO authorized;
        IF NOT authorized THEN
            RAISE EXCEPTION 'protected external operation requires an authorized handler start';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_external_operation_authorized_start
BEFORE INSERT OR UPDATE ON workflow_external_operations
FOR EACH ROW EXECUTE FUNCTION agentrix_require_authorized_external_operation();

CREATE INDEX workflow_approval_events_history_idx
    ON workflow_approval_events (approval_id, id);

CREATE FUNCTION agentrix_protect_workflow_approval_binding()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.id IS DISTINCT FROM NEW.id
        OR OLD.workflow_run_id IS DISTINCT FROM NEW.workflow_run_id
        OR OLD.step_id IS DISTINCT FROM NEW.step_id
        OR OLD.operation_key IS DISTINCT FROM NEW.operation_key
        OR OLD.policy_id IS DISTINCT FROM NEW.policy_id
        OR OLD.policy_version IS DISTINCT FROM NEW.policy_version
        OR OLD.policy_fingerprint IS DISTINCT FROM NEW.policy_fingerprint
        OR OLD.request_fingerprint IS DISTINCT FROM NEW.request_fingerprint
        OR OLD.expires_at IS DISTINCT FROM NEW.expires_at
        OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'approval binding is immutable';
    END IF;
    IF OLD.status <> NEW.status AND NOT (
        (OLD.status = 'PENDING' AND NEW.status IN ('APPROVED', 'REJECTED', 'EXPIRED', 'SUPERSEDED'))
        OR (OLD.status = 'APPROVED' AND NEW.status IN ('EXPIRED', 'SUPERSEDED'))
    ) THEN
        RAISE EXCEPTION 'approval transition is invalid';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_approval_binding_immutable
BEFORE UPDATE ON workflow_approvals
FOR EACH ROW EXECUTE FUNCTION agentrix_protect_workflow_approval_binding();

CREATE FUNCTION agentrix_reject_workflow_approval_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'approval event history is append-only';
END;
$$;

CREATE TRIGGER workflow_approval_events_append_only
BEFORE UPDATE OR DELETE ON workflow_approval_events
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_approval_event_mutation();
