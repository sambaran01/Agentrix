ALTER TABLE workflow_inference_attempts
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0);
