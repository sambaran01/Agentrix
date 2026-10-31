ALTER TABLE workflow_runs
    ADD COLUMN dataflow_version SMALLINT NOT NULL DEFAULT 0
        CHECK (dataflow_version IN (0, 1));

ALTER TABLE workflow_step_attempts
    ADD COLUMN resolved_input JSONB;
