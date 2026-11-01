CREATE TABLE workflow_replay_records (
    replay_workflow_id UUID PRIMARY KEY REFERENCES workflow_runs(id) ON DELETE RESTRICT,
    original_workflow_id UUID NOT NULL REFERENCES workflow_runs(id) ON DELETE RESTRICT,
    owner_credential_id UUID NOT NULL,
    recording_manifest JSONB NOT NULL CHECK (jsonb_typeof(recording_manifest) = 'object' AND pg_column_size(recording_manifest) <= 1048576),
    recording_sha256 BYTEA NOT NULL CHECK (octet_length(recording_sha256) = 32),
    created_by UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT workflow_replay_not_self CHECK (replay_workflow_id <> original_workflow_id)
);

CREATE INDEX workflow_replay_original_idx
    ON workflow_replay_records (original_workflow_id, created_at DESC);

CREATE FUNCTION agentrix_reject_workflow_replay_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'workflow replay records are immutable';
END;
$$;

CREATE TRIGGER workflow_replay_records_immutable
BEFORE UPDATE OR DELETE ON workflow_replay_records
FOR EACH ROW EXECUTE FUNCTION agentrix_reject_workflow_replay_mutation();
