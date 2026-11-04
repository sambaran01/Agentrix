CREATE TABLE agentrix_eval_rag_judges (
    owner_id UUID NOT NULL,
    judge_id UUID NOT NULL,
    run_id UUID NOT NULL,
    rubric_id UUID NOT NULL,
    rubric_version INTEGER NOT NULL,
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 65536),
    result JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(result) = 'object' AND pg_column_size(result) <= 262144),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','OUTCOME_UNKNOWN')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, judge_id),
    FOREIGN KEY (owner_id, run_id) REFERENCES agentrix_rag_runs(owner_id, run_id),
    FOREIGN KEY (owner_id, rubric_id, rubric_version) REFERENCES agentrix_eval_rubrics(owner_id, rubric_id, version)
);
