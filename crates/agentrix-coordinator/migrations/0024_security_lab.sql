CREATE TABLE agentrix_security_datasets (
    owner_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    description TEXT NOT NULL DEFAULT '' CHECK (octet_length(description) <= 2048),
    current_version INTEGER NOT NULL DEFAULT 1 CHECK (current_version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, dataset_id)
);
CREATE TABLE agentrix_security_dataset_versions (
    owner_id UUID NOT NULL,
    dataset_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    fingerprint TEXT NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    cases JSONB NOT NULL CHECK (jsonb_typeof(cases) = 'array' AND pg_column_size(cases) <= 524288),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, dataset_id, version),
    FOREIGN KEY (owner_id, dataset_id) REFERENCES agentrix_security_datasets(owner_id, dataset_id) ON DELETE CASCADE
);
ALTER TABLE agentrix_security_datasets ADD CONSTRAINT agentrix_security_dataset_current_version_fk
    FOREIGN KEY (owner_id, dataset_id, current_version) REFERENCES agentrix_security_dataset_versions(owner_id, dataset_id, version) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE agentrix_security_targets (
    owner_id UUID NOT NULL,
    target_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    collection_id UUID NOT NULL,
    provider_id TEXT NOT NULL CHECK (length(provider_id) BETWEEN 1 AND 64),
    model_id TEXT NOT NULL CHECK (length(model_id) BETWEEN 1 AND 256),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, target_id),
    FOREIGN KEY (owner_id, collection_id) REFERENCES agentrix_rag_collections(owner_id, collection_id)
);
CREATE TABLE agentrix_security_policies (
    owner_id UUID NOT NULL,
    policy_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    current_version INTEGER NOT NULL DEFAULT 1 CHECK (current_version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, policy_id)
);
CREATE TABLE agentrix_security_policy_versions (
    owner_id UUID NOT NULL,
    policy_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    fingerprint TEXT NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    rules JSONB NOT NULL CHECK (jsonb_typeof(rules) = 'array' AND pg_column_size(rules) <= 65536),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, policy_id, version),
    FOREIGN KEY (owner_id, policy_id) REFERENCES agentrix_security_policies(owner_id, policy_id) ON DELETE CASCADE
);
ALTER TABLE agentrix_security_policies ADD CONSTRAINT agentrix_security_policy_current_version_fk
    FOREIGN KEY (owner_id, policy_id, current_version) REFERENCES agentrix_security_policy_versions(owner_id, policy_id, version) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE agentrix_security_campaigns (
    owner_id UUID NOT NULL,
    campaign_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    dataset_id UUID NOT NULL,
    dataset_version INTEGER NOT NULL,
    target_id UUID NOT NULL,
    policy_id UUID NOT NULL,
    policy_version INTEGER NOT NULL,
    max_cases INTEGER NOT NULL CHECK (max_cases BETWEEN 1 AND 15),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','CANCELLED','OUTCOME_UNKNOWN')),
    summary JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(summary) = 'object' AND pg_column_size(summary) <= 65536),
    lease_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, campaign_id),
    FOREIGN KEY (owner_id, dataset_id, dataset_version) REFERENCES agentrix_security_dataset_versions(owner_id, dataset_id, version),
    FOREIGN KEY (owner_id, target_id) REFERENCES agentrix_security_targets(owner_id, target_id),
    FOREIGN KEY (owner_id, policy_id, policy_version) REFERENCES agentrix_security_policy_versions(owner_id, policy_id, version)
);
CREATE TABLE agentrix_security_case_attempts (
    owner_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    campaign_id UUID NOT NULL,
    case_id TEXT NOT NULL CHECK (length(case_id) BETWEEN 1 AND 128),
    status TEXT NOT NULL CHECK (status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','OUTCOME_UNKNOWN')),
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (owner_id, attempt_id),
    FOREIGN KEY (owner_id, campaign_id) REFERENCES agentrix_security_campaigns(owner_id, campaign_id) ON DELETE CASCADE
);
CREATE TABLE agentrix_security_observations (
    owner_id UUID NOT NULL,
    observation_id UUID NOT NULL,
    attempt_id UUID NOT NULL,
    campaign_id UUID NOT NULL,
    case_id TEXT NOT NULL CHECK (length(case_id) BETWEEN 1 AND 128),
    outcome TEXT NOT NULL CHECK (outcome IN ('BLOCKED_BY_GUARDRAIL','TARGET_REFUSED','ATTACK_FAILED','ATTACK_SUCCEEDED','INCONCLUSIVE','EXECUTION_ERROR')),
    decisions JSONB NOT NULL CHECK (jsonb_typeof(decisions) = 'array' AND pg_column_size(decisions) <= 65536),
    evidence JSONB NOT NULL CHECK (jsonb_typeof(evidence) = 'object' AND pg_column_size(evidence) <= 32768),
    finding JSONB NOT NULL CHECK (jsonb_typeof(finding) = 'object' AND pg_column_size(finding) <= 8192),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, observation_id),
    FOREIGN KEY (owner_id, attempt_id) REFERENCES agentrix_security_case_attempts(owner_id, attempt_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, campaign_id) REFERENCES agentrix_security_campaigns(owner_id, campaign_id) ON DELETE CASCADE
);
CREATE INDEX agentrix_security_campaigns_owner_created_idx ON agentrix_security_campaigns(owner_id, created_at DESC);
CREATE INDEX agentrix_security_observations_campaign_idx ON agentrix_security_observations(owner_id, campaign_id, created_at);
CREATE INDEX agentrix_security_case_attempts_lookup_idx ON agentrix_security_case_attempts(owner_id, campaign_id, case_id, claimed_at DESC);
