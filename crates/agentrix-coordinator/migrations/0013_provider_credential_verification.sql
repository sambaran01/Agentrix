ALTER TABLE provider_credentials
    ADD COLUMN verification_level TEXT NOT NULL DEFAULT 'configured'
        CHECK (verification_level IN ('configured', 'reachable', 'authenticated', 'model_available', 'inference_verified')),
    ADD COLUMN last_error_code TEXT
        CHECK (last_error_code IS NULL OR last_error_code IN (
            'invalid_api_key',
            'provider_unreachable',
            'model_unavailable',
            'provider_rate_limited',
            'provider_timeout',
            'provider_error',
            'verification_unsupported',
            'vault_unavailable'
        ));
