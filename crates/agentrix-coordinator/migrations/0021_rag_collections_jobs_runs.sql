CREATE TABLE agentrix_rag_collections (
    owner_id UUID NOT NULL,
    collection_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    description TEXT NOT NULL DEFAULT '' CHECK (octet_length(description) <= 2048),
    embedding_provider TEXT NOT NULL CHECK (length(embedding_provider) BETWEEN 1 AND 256),
    embedding_model_id TEXT NOT NULL CHECK (length(embedding_model_id) BETWEEN 1 AND 256),
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions BETWEEN 1 AND 16000),
    status TEXT NOT NULL CHECK (status IN ('READY', 'DELETING')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, collection_id),
    UNIQUE (owner_id, name, collection_id)
);

CREATE INDEX agentrix_rag_collections_owner_updated_idx
    ON agentrix_rag_collections (owner_id, updated_at DESC, collection_id);

CREATE TABLE agentrix_rag_collection_corpora (
    owner_id UUID NOT NULL,
    collection_id UUID NOT NULL,
    corpus_id TEXT NOT NULL CHECK (corpus_id ~ '^sha256:[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, collection_id, corpus_id),
    FOREIGN KEY (owner_id, collection_id)
        REFERENCES agentrix_rag_collections (owner_id, collection_id) ON DELETE CASCADE
);

CREATE INDEX agentrix_rag_collection_corpora_lookup_idx
    ON agentrix_rag_collection_corpora (owner_id, corpus_id);

CREATE TABLE agentrix_rag_documents (
    owner_id UUID NOT NULL,
    collection_id UUID NOT NULL,
    document_id UUID NOT NULL,
    filename TEXT NOT NULL CHECK (length(filename) BETWEEN 1 AND 255),
    mime_type TEXT NOT NULL CHECK (mime_type IN ('text/plain', 'text/markdown', 'application/pdf')),
    file_size BIGINT NOT NULL CHECK (file_size BETWEEN 1 AND 1048576),
    content_sha256 TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    parser_version TEXT NOT NULL,
    source_text TEXT NOT NULL CHECK (octet_length(source_text) BETWEEN 1 AND 1048576),
    corpus_id TEXT CHECK (corpus_id IS NULL OR corpus_id ~ '^sha256:[0-9a-f]{64}$'),
    chunk_size INTEGER NOT NULL DEFAULT 16384 CHECK (chunk_size BETWEEN 256 AND 16384),
    chunk_overlap INTEGER NOT NULL DEFAULT 512 CHECK (chunk_overlap >= 0 AND chunk_overlap < chunk_size),
    status TEXT NOT NULL CHECK (status IN ('QUEUED','PARSING','CHUNKING','EMBEDDING','INDEXING','COMPLETED','FAILED')),
    error_code TEXT,
    chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (chunk_count BETWEEN 0 AND 128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, collection_id, document_id),
    UNIQUE (owner_id, document_id),
    UNIQUE (owner_id, collection_id, content_sha256),
    FOREIGN KEY (owner_id, collection_id)
        REFERENCES agentrix_rag_collections (owner_id, collection_id) ON DELETE CASCADE
);

ALTER TABLE agentrix_rag_chunks
    ADD COLUMN collection_id UUID,
    ADD COLUMN document_id UUID,
    ADD CONSTRAINT agentrix_rag_chunk_collection_document_pair_check
        CHECK ((collection_id IS NULL) = (document_id IS NULL));

ALTER TABLE agentrix_rag_chunks
    ADD CONSTRAINT agentrix_rag_chunk_document_owner_fk
        FOREIGN KEY (owner_id, collection_id, document_id)
        REFERENCES agentrix_rag_documents (owner_id, collection_id, document_id) ON DELETE CASCADE;

CREATE INDEX agentrix_rag_chunks_owner_document_idx
    ON agentrix_rag_chunks (owner_id, collection_id, document_id, chunk_id)
    WHERE document_id IS NOT NULL;

CREATE INDEX agentrix_rag_documents_owner_collection_idx
    ON agentrix_rag_documents (owner_id, collection_id, created_at DESC);

CREATE TABLE agentrix_rag_ingestion_jobs (
    owner_id UUID NOT NULL,
    collection_id UUID NOT NULL,
    job_id UUID NOT NULL,
    document_id UUID NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('QUEUED','PARSING','CHUNKING','EMBEDDING','INDEXING','COMPLETED','FAILED')),
    progress SMALLINT NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    error_code TEXT,
    retry_count SMALLINT NOT NULL DEFAULT 0 CHECK (retry_count BETWEEN 0 AND 10),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (owner_id, job_id),
    FOREIGN KEY (owner_id, collection_id, document_id)
        REFERENCES agentrix_rag_documents (owner_id, collection_id, document_id) ON DELETE CASCADE
);

CREATE INDEX agentrix_rag_ingestion_jobs_owner_collection_idx
    ON agentrix_rag_ingestion_jobs (owner_id, collection_id, created_at DESC);

CREATE TABLE agentrix_rag_runs (
    owner_id UUID NOT NULL,
    collection_id UUID NOT NULL,
    run_id UUID NOT NULL,
    question TEXT NOT NULL CHECK (octet_length(question) BETWEEN 1 AND 16384),
    retrieval_config JSONB NOT NULL CHECK (jsonb_typeof(retrieval_config) = 'object'),
    evidence JSONB NOT NULL CHECK (jsonb_typeof(evidence) = 'array' AND pg_column_size(evidence) <= 262144),
    answer TEXT,
    citations JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(citations) = 'array'),
    evaluation JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evaluation) = 'object'),
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    retrieval_latency_ms DOUBLE PRECISION CHECK (retrieval_latency_ms >= 0),
    generation_latency_ms DOUBLE PRECISION CHECK (generation_latency_ms >= 0),
    usage JSONB CHECK (usage IS NULL OR jsonb_typeof(usage) = 'object'),
    status TEXT NOT NULL CHECK (status IN ('COMPLETED','FAILED')),
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, run_id),
    FOREIGN KEY (owner_id, collection_id)
        REFERENCES agentrix_rag_collections (owner_id, collection_id) ON DELETE CASCADE
);

CREATE INDEX agentrix_rag_runs_owner_collection_idx
    ON agentrix_rag_runs (owner_id, collection_id, created_at DESC);
