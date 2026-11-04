CREATE TABLE agentrix_eval_datasets (
    owner_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    description TEXT NOT NULL DEFAULT '' CHECK (octet_length(description) <= 2048),
    current_version INTEGER NOT NULL DEFAULT 1 CHECK (current_version > 0),
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, dataset_id)
);
CREATE TABLE agentrix_eval_dataset_versions (
    owner_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    fingerprint TEXT NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    cases JSONB NOT NULL CHECK (jsonb_typeof(cases) = 'array' AND pg_column_size(cases) <= 1048576),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, dataset_id, version),
    FOREIGN KEY (owner_id, dataset_id) REFERENCES agentrix_eval_datasets(owner_id, dataset_id) ON DELETE CASCADE
);
ALTER TABLE agentrix_eval_datasets ADD CONSTRAINT agentrix_eval_dataset_current_version_fk
    FOREIGN KEY (owner_id, dataset_id, current_version) REFERENCES agentrix_eval_dataset_versions(owner_id, dataset_id, version) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE agentrix_eval_rubrics (
    owner_id UUID NOT NULL,
    rubric_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    definition JSONB NOT NULL CHECK (jsonb_typeof(definition) = 'object' AND pg_column_size(definition) <= 65536),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, rubric_id, version)
);
CREATE TABLE agentrix_eval_jobs (
    owner_id UUID NOT NULL,
    job_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    dataset_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','CANCELLED','OUTCOME_UNKNOWN')),
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 65536),
    summary JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(summary) = 'object' AND pg_column_size(summary) <= 65536),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, job_id),
    FOREIGN KEY (owner_id, dataset_id, dataset_version) REFERENCES agentrix_eval_dataset_versions(owner_id, dataset_id, version)
);
CREATE TABLE agentrix_eval_job_cases (
    owner_id UUID NOT NULL,
    job_id UUID NOT NULL,
    case_id TEXT NOT NULL CHECK (length(case_id) BETWEEN 1 AND 128),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','CANCELLED','OUTCOME_UNKNOWN')),
    result JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(result) = 'object' AND pg_column_size(result) <= 65536),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (owner_id, job_id, case_id),
    FOREIGN KEY (owner_id, job_id) REFERENCES agentrix_eval_jobs(owner_id, job_id) ON DELETE CASCADE
);
CREATE INDEX agentrix_eval_jobs_owner_created_idx ON agentrix_eval_jobs(owner_id, created_at DESC);
CREATE INDEX agentrix_eval_cases_status_idx ON agentrix_eval_job_cases(owner_id, job_id, status);
CREATE TABLE agentrix_eval_case_attempts (
    owner_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    job_id UUID NOT NULL,
    case_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','OUTCOME_UNKNOWN')),
    result JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(result) = 'object' AND pg_column_size(result) <= 65536),
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (owner_id, attempt_id),
    FOREIGN KEY (owner_id, job_id, case_id) REFERENCES agentrix_eval_job_cases(owner_id, job_id, case_id) ON DELETE CASCADE
);
CREATE INDEX agentrix_eval_case_attempts_lookup_idx ON agentrix_eval_case_attempts(owner_id, job_id, case_id, started_at DESC);
CREATE TABLE agentrix_eval_judges (
    owner_id UUID NOT NULL,
    judge_id UUID NOT NULL,
    job_id UUID NOT NULL,
    rubric_id UUID NOT NULL,
    rubric_version INTEGER NOT NULL,
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 65536),
    results JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(results) = 'array' AND pg_column_size(results) <= 1048576),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','OUTCOME_UNKNOWN')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, judge_id),
    FOREIGN KEY (owner_id, job_id) REFERENCES agentrix_eval_jobs(owner_id, job_id),
    FOREIGN KEY (owner_id, rubric_id, rubric_version) REFERENCES agentrix_eval_rubrics(owner_id, rubric_id, version)
);
CREATE TABLE agentrix_eval_pairwise (
    owner_id UUID NOT NULL,
    pairwise_id UUID NOT NULL,
    job_a_id UUID NOT NULL,
    job_b_id UUID NOT NULL,
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) <= 65536),
    results JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(results) = 'array' AND pg_column_size(results) <= 1048576),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','OUTCOME_UNKNOWN')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, pairwise_id),
    FOREIGN KEY (owner_id, job_a_id) REFERENCES agentrix_eval_jobs(owner_id, job_id),
    FOREIGN KEY (owner_id, job_b_id) REFERENCES agentrix_eval_jobs(owner_id, job_id)
);
CREATE TABLE agentrix_eval_comparisons (
    owner_id UUID NOT NULL,
    comparison_id UUID NOT NULL,
    artifact JSONB NOT NULL CHECK (jsonb_typeof(artifact) = 'object' AND pg_column_size(artifact) <= 1048576),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, comparison_id)
);
CREATE INDEX agentrix_eval_comparisons_owner_created_idx ON agentrix_eval_comparisons(owner_id, created_at DESC);
