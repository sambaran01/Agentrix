CREATE TABLE worker_registrations (
    worker_id UUID PRIMARY KEY,
    instance_id UUID NOT NULL,
    authentication_fingerprint BYTEA NOT NULL CHECK (octet_length(authentication_fingerprint) = 32),
    protocol_version TEXT NOT NULL CHECK (protocol_version = 'worker-protocol/v1'),
    runtime_version TEXT NOT NULL CHECK (length(runtime_version) BETWEEN 1 AND 64),
    capabilities JSONB NOT NULL,
    registration_request JSONB NOT NULL,
    metadata JSONB,
    registration_generation BIGINT NOT NULL CHECK (registration_generation > 0),
    heartbeat_sequence BIGINT NOT NULL DEFAULT 0 CHECK (heartbeat_sequence >= 0),
    lifecycle_status TEXT NOT NULL CHECK (lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING', 'EXPIRED', 'STOPPED')),
    registered_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_heartbeat_at TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    event_sequence BIGINT NOT NULL CHECK (event_sequence > 0),
    last_heartbeat_request JSONB,
    last_heartbeat_response JSONB,
    CHECK (heartbeat_sequence <> 0 OR last_heartbeat_request IS NULL),
    CHECK (heartbeat_sequence <> 0 OR last_heartbeat_response IS NULL)
);

CREATE INDEX worker_registrations_expiration_idx
    ON worker_registrations (lease_expires_at, worker_id)
    WHERE lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING');

CREATE TABLE worker_lifecycle_events (
    worker_id UUID NOT NULL REFERENCES worker_registrations(worker_id),
    event_sequence BIGINT NOT NULL CHECK (event_sequence > 0),
    registration_generation BIGINT NOT NULL CHECK (registration_generation > 0),
    event_type TEXT NOT NULL CHECK (length(event_type) BETWEEN 1 AND 64),
    previous_status TEXT CHECK (previous_status IN ('REGISTERED', 'ACTIVE', 'DRAINING', 'EXPIRED', 'STOPPED')),
    new_status TEXT NOT NULL CHECK (new_status IN ('REGISTERED', 'ACTIVE', 'DRAINING', 'EXPIRED', 'STOPPED')),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (worker_id, event_sequence)
);

CREATE INDEX worker_lifecycle_events_generation_idx
    ON worker_lifecycle_events (worker_id, registration_generation, event_sequence);
