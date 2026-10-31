CREATE TABLE provider_credentials (
    id UUID PRIMARY KEY,
    owner_credential_id UUID NOT NULL,
    provider_id TEXT NOT NULL CHECK (provider_id IN ('openai', 'groq', 'anthropic', 'gemini', 'openrouter')),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    model_id TEXT NOT NULL CHECK (length(model_id) BETWEEN 1 AND 200),
    ciphertext BYTEA NOT NULL CHECK (octet_length(ciphertext) BETWEEN 1 AND 8192),
    nonce BYTEA NOT NULL CHECK (octet_length(nonce) = 12),
    key_version SMALLINT NOT NULL CHECK (key_version > 0),
    status TEXT NOT NULL DEFAULT 'configured' CHECK (status IN ('configured', 'verified', 'unavailable')),
    last_verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX provider_credentials_owner_idx
    ON provider_credentials (owner_credential_id, created_at DESC, id);
