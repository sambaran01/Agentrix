-- The extension is installed by the PostgreSQL deployment, not implicitly
-- installed by the coordinator's application role during migration.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        RAISE EXCEPTION 'pgvector must be installed before migration 0020';
    END IF;
END;
$$;

CREATE TABLE agentrix_rag_chunks (
    owner_id UUID NOT NULL,
    corpus_id TEXT NOT NULL CHECK (corpus_id ~ '^sha256:[0-9a-f]{64}$'),
    corpus_version TEXT NOT NULL CHECK (length(corpus_version) BETWEEN 1 AND 256),
    source_id TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 256),
    source_version TEXT NOT NULL CHECK (length(source_version) BETWEEN 1 AND 256),
    chunk_id TEXT NOT NULL CHECK (chunk_id ~ '^chunk_[0-9a-f]{64}$'),
    start_char BIGINT NOT NULL CHECK (start_char >= 0),
    end_char BIGINT NOT NULL CHECK (end_char > start_char),
    content TEXT NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 262144),
    content_sha256 TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    source_sha256 TEXT NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    metadata_sha256 TEXT NOT NULL CHECK (metadata_sha256 ~ '^[0-9a-f]{64}$'),
    metadata JSONB NOT NULL CHECK (
        jsonb_typeof(metadata) = 'object'
        AND pg_column_size(metadata) <= 262144
    ),
    embedding_provider TEXT NOT NULL CHECK (length(embedding_provider) BETWEEN 1 AND 256),
    embedding_model_id TEXT NOT NULL CHECK (length(embedding_model_id) BETWEEN 1 AND 256),
    embedding_normalization TEXT NOT NULL CHECK (
        embedding_normalization IN ('none', 'l2', 'provider')
    ),
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions BETWEEN 1 AND 16000),
    embedding_sha256 TEXT NOT NULL CHECK (embedding_sha256 ~ '^[0-9a-f]{64}$'),
    embedding VECTOR NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, corpus_id, chunk_id),
    CONSTRAINT agentrix_rag_embedding_dimension_matches
        CHECK (vector_dims(embedding) = embedding_dimensions)
);

CREATE INDEX agentrix_rag_owner_corpus_profile_idx
    ON agentrix_rag_chunks (
        owner_id,
        corpus_id,
        embedding_provider,
        embedding_model_id,
        embedding_normalization,
        embedding_dimensions
    );

CREATE INDEX agentrix_rag_owner_source_idx
    ON agentrix_rag_chunks (owner_id, source_id, source_version);
