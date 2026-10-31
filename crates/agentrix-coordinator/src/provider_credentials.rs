//! Authenticated encryption for provider credentials at rest.
//!
//! The master key is supplied outside PostgreSQL as exactly 64 hexadecimal
//! characters in AGENTRIX_CREDENTIAL_MASTER_KEY. This module intentionally
//! has no plaintext fallback and never formats key material for diagnostics.

use std::{collections::BTreeMap, fmt, time::Duration};

use chrono::{DateTime, Utc};
use reqwest::{StatusCode, header::HeaderValue, redirect::Policy};
use ring::{
    aead::{AES_256_GCM, Aad, LessSafeKey, Nonce, UnboundKey},
    rand::{SecureRandom, SystemRandom},
};
use sqlx::PgPool;
use uuid::Uuid;
use zeroize::{Zeroize, Zeroizing};

const MASTER_KEY_ENV: &str = "AGENTRIX_CREDENTIAL_MASTER_KEY";
const NONCE_LENGTH: usize = 12;
const MAX_SECRET_LENGTH: usize = 4096;
const GROQ_MODELS_URL: &str = "https://api.groq.com/openai/v1/models";
const PROVIDER_CHECK_TIMEOUT: Duration = Duration::from_secs(10);
const MAX_MODEL_RESPONSE_BYTES: usize = 1_048_576;

pub struct EncryptedSecret {
    pub ciphertext: Vec<u8>,
    pub nonce: [u8; NONCE_LENGTH],
    pub key_version: i16,
}

pub struct CredentialCipher {
    keys: BTreeMap<i16, [u8; 32]>,
    active_key_version: i16,
}

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, sqlx::FromRow)]
pub struct CredentialMetadata {
    pub id: Uuid,
    pub provider_id: String,
    pub display_name: String,
    pub model_id: String,
    pub status: String,
    pub verification_level: String,
    pub last_error_code: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub last_verified_at: Option<DateTime<Utc>>,
    pub has_credential: bool,
}

#[derive(sqlx::FromRow)]
struct StoredCiphertext {
    id: Uuid,
    provider_id: String,
    ciphertext: Vec<u8>,
    nonce: Vec<u8>,
    key_version: i16,
}

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct CredentialVerification {
    pub status: String,
    pub verification_level: String,
    pub model_available: bool,
    pub last_verified_at: Option<DateTime<Utc>>,
    pub error_code: Option<String>,
}

#[derive(Clone)]
pub struct AttemptCredential {
    pub credential_id: Uuid,
    pub workflow_id: Uuid,
    pub step_id: Uuid,
    pub attempt_id: Uuid,
    pub worker_id: Uuid,
    pub registration_generation: i64,
    pub fencing_token: i64,
    pub provider_id: String,
    pub model_id: String,
}

pub struct ResolvedAttemptCredential {
    pub secret: Zeroizing<Vec<u8>>,
    pub inference_attempt_id: Uuid,
}

pub struct InferenceTransitionBinding {
    pub inference_attempt_id: Uuid,
    pub workflow_id: Uuid,
    pub step_id: Uuid,
    pub attempt_id: Uuid,
    pub worker_id: Uuid,
    pub registration_generation: i64,
    pub fencing_token: i64,
}

pub struct InferenceCompletion {
    pub request_id: Option<String>,
    pub input_tokens: Option<i64>,
    pub output_tokens: Option<i64>,
    pub reasoning_tokens: Option<i64>,
    pub latency_ms: i64,
    pub finish_reason: Option<String>,
    pub result: serde_json::Value,
}

/// Atomically reserve or mark the provider-dispatch boundary for the active
/// attempt. `DISPATCHED` means the request may have crossed the network.
pub async fn transition_inference_attempt(
    pool: &PgPool,
    binding: &InferenceTransitionBinding,
    expected: &'static str,
    next: &'static str,
) -> Result<bool, sqlx::Error> {
    let event_type = match next {
        "DISPATCH_RESERVED" => "dispatch_reserved",
        "DISPATCHED" => "dispatched",
        _ => return Ok(false),
    };
    let mut transaction = pool.begin().await?;
    let updated = sqlx::query(
        "UPDATE workflow_inference_attempts i SET status = $2, dispatched_at = CASE WHEN $2 = 'DISPATCHED' THEN clock_timestamp() ELSE dispatched_at END, updated_at = clock_timestamp() FROM workflow_step_attempts a JOIN workflow_steps s ON s.id = a.step_id AND s.workflow_run_id = a.workflow_run_id JOIN workflow_runs w ON w.id = s.workflow_run_id JOIN worker_registrations wr ON wr.worker_id = a.worker_id CROSS JOIN provider_credentials pc WHERE i.id = $1 AND pc.id = i.credential_id AND i.status = $3 AND i.step_attempt_id = a.id AND i.workflow_run_id = $4 AND i.step_id = $5 AND i.worker_id = $6 AND i.worker_registration_generation = $7 AND i.fencing_token = $8 AND a.id = $9 AND a.status = 'RUNNING' AND a.worker_id = $6 AND a.worker_registration_generation = $7 AND a.fencing_token = $8 AND s.status = 'RUNNING' AND s.current_attempt_id = a.id AND s.lease_owner = a.worker_id AND s.fencing_token = a.fencing_token AND s.lease_expires_at > clock_timestamp() AND w.status = 'RUNNING' AND w.owner_credential_id = i.owner_credential_id AND pc.owner_credential_id = i.owner_credential_id AND pc.provider_id = i.provider_id AND pc.model_id = i.model_id AND pc.revoked_at IS NULL AND wr.registration_generation = $7 AND wr.lifecycle_status = 'ACTIVE' AND wr.lease_expires_at > clock_timestamp()",
    )
    .bind(binding.inference_attempt_id)
    .bind(next)
    .bind(expected)
    .bind(binding.workflow_id)
    .bind(binding.step_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .bind(binding.attempt_id)
    .execute(&mut *transaction)
    .await?;
    if updated.rows_affected() != 1 {
        transaction.rollback().await?;
        return Ok(false);
    }
    sqlx::query(
        "INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, $2, 'worker', jsonb_build_object('worker_id', $3::TEXT, 'registration_generation', $4::BIGINT, 'fencing_token', $5::BIGINT))",
    )
    .bind(binding.inference_attempt_id)
    .bind(event_type)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .execute(&mut *transaction)
    .await?;
    transaction.commit().await?;
    Ok(true)
}

pub async fn complete_inference_attempt(
    pool: &PgPool,
    binding: &InferenceTransitionBinding,
    completion: &InferenceCompletion,
) -> Result<bool, sqlx::Error> {
    if completion.latency_ms < 0
        || completion.input_tokens.is_some_and(|value| value < 0)
        || completion.output_tokens.is_some_and(|value| value < 0)
        || completion.reasoning_tokens.is_some_and(|value| value < 0)
        || completion
            .request_id
            .as_ref()
            .is_some_and(|value| value.len() > 256)
        || completion
            .finish_reason
            .as_ref()
            .is_some_and(|value| value.len() > 64)
        || !completion.result.is_object()
        || serde_json::to_vec(&completion.result)
            .map(|value| value.len() > 1_048_576)
            .unwrap_or(true)
    {
        return Ok(false);
    }
    let mut transaction = pool.begin().await?;
    let updated = sqlx::query(
        "UPDATE workflow_inference_attempts i SET status = 'SUCCEEDED', request_id = $2, input_tokens = $3, output_tokens = $4, reasoning_tokens = $5, latency_ms = $6, finish_reason = $7, sanitized_result = $8, completed_at = clock_timestamp(), updated_at = clock_timestamp() FROM workflow_step_attempts a JOIN workflow_steps s ON s.id = a.step_id AND s.workflow_run_id = a.workflow_run_id JOIN workflow_runs w ON w.id = s.workflow_run_id JOIN worker_registrations wr ON wr.worker_id = a.worker_id WHERE i.id = $1 AND i.status = 'DISPATCHED' AND i.step_attempt_id = a.id AND i.workflow_run_id = $9 AND i.step_id = $10 AND i.worker_id = $11 AND i.worker_registration_generation = $12 AND i.fencing_token = $13 AND a.id = $14 AND a.status = 'RUNNING' AND a.worker_id = $11 AND a.worker_registration_generation = $12 AND a.fencing_token = $13 AND s.status = 'RUNNING' AND s.current_attempt_id = a.id AND s.lease_owner = a.worker_id AND s.fencing_token = a.fencing_token AND s.lease_expires_at > clock_timestamp() AND w.status = 'RUNNING' AND wr.registration_generation = $12 AND wr.lifecycle_status = 'ACTIVE' AND wr.lease_expires_at > clock_timestamp()",
    )
    .bind(binding.inference_attempt_id)
    .bind(&completion.request_id)
    .bind(completion.input_tokens)
    .bind(completion.output_tokens)
    .bind(completion.reasoning_tokens)
    .bind(completion.latency_ms)
    .bind(&completion.finish_reason)
    .bind(&completion.result)
    .bind(binding.workflow_id)
    .bind(binding.step_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .bind(binding.attempt_id)
    .execute(&mut *transaction)
    .await?;
    if updated.rows_affected() != 1 {
        transaction.rollback().await?;
        return Ok(false);
    }
    sqlx::query(
        "INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'succeeded', 'worker', jsonb_build_object('request_id', $2::TEXT, 'input_tokens', $3::BIGINT, 'output_tokens', $4::BIGINT, 'reasoning_tokens', $5::BIGINT, 'latency_ms', $6::BIGINT, 'finish_reason', $7::TEXT))",
    )
    .bind(binding.inference_attempt_id)
    .bind(&completion.request_id)
    .bind(completion.input_tokens)
    .bind(completion.output_tokens)
    .bind(completion.reasoning_tokens)
    .bind(completion.latency_ms)
    .bind(&completion.finish_reason)
    .execute(&mut *transaction)
    .await?;
    transaction.commit().await?;
    Ok(true)
}

#[derive(sqlx::FromRow)]
struct AttemptCredentialCiphertext {
    owner_credential_id: Uuid,
    provider_id: String,
    model_id: String,
    ciphertext: Vec<u8>,
    nonce: Vec<u8>,
    key_version: i16,
}

/// Resolve a credential only for the currently leased, owner-bound LLM
/// attempt. A successful lookup is audited without storing secret material.
pub async fn resolve_attempt_credential(
    pool: &PgPool,
    cipher: &CredentialCipher,
    binding: &AttemptCredential,
) -> Result<Option<ResolvedAttemptCredential>, CredentialResolveError> {
    let mut transaction = pool.begin().await?;
    let stored = sqlx::query_as::<_, AttemptCredentialCiphertext>(
        "SELECT pc.owner_credential_id, pc.provider_id, pc.model_id, pc.ciphertext, pc.nonce, pc.key_version FROM provider_credentials pc JOIN workflow_runs w ON w.id = $2 JOIN workflow_steps s ON s.workflow_run_id = w.id AND s.id = $3 JOIN workflow_step_attempts a ON a.workflow_run_id = w.id AND a.step_id = s.id AND a.id = $4 JOIN worker_registrations wr ON wr.worker_id = a.worker_id WHERE pc.id = $1 AND pc.revoked_at IS NULL AND pc.owner_credential_id = w.owner_credential_id AND pc.provider_id = $8 AND pc.model_id = $9 AND a.worker_id = $5 AND a.worker_registration_generation = $6 AND a.fencing_token = $7 AND a.status = 'RUNNING' AND s.status = 'RUNNING' AND s.current_attempt_id = a.id AND s.lease_owner = a.worker_id AND s.fencing_token = a.fencing_token AND s.lease_expires_at > clock_timestamp() AND w.status = 'RUNNING' AND s.handler_id = 'python.agentrix.llm_model_call' AND wr.registration_generation = $6 AND wr.lifecycle_status = 'ACTIVE' AND wr.lease_expires_at > clock_timestamp() AND wr.capabilities->'handler_ids' ? 'python.agentrix.llm_model_call' AND COALESCE(a.resolved_input, s.input) @> jsonb_build_object('credential_id', $1::TEXT, 'provider_id', $8::TEXT, 'model_id', $9::TEXT) FOR UPDATE OF pc",
    )
    .bind(binding.credential_id)
    .bind(binding.workflow_id)
    .bind(binding.step_id)
    .bind(binding.attempt_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .bind(&binding.provider_id)
    .bind(&binding.model_id)
    .fetch_optional(&mut *transaction)
    .await?;
    let Some(stored) = stored else {
        transaction.rollback().await?;
        return Ok(None);
    };
    let nonce: [u8; NONCE_LENGTH] = stored
        .nonce
        .try_into()
        .map_err(|_| CredentialResolveError::Vault)?;
    let secret = Zeroizing::new(
        cipher
            .decrypt(
                binding.credential_id,
                stored.owner_credential_id,
                &stored.provider_id,
                stored.key_version,
                nonce,
                &stored.ciphertext,
            )
            .map_err(|_| CredentialResolveError::Vault)?,
    );
    let inference_attempt_id = Uuid::new_v4();
    sqlx::query(
        "INSERT INTO workflow_inference_attempts (id, workflow_run_id, step_id, step_attempt_id, owner_credential_id, credential_id, provider_id, model_id, status, worker_id, worker_registration_generation, fencing_token) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'PREPARED', $9, $10, $11)",
    )
    .bind(inference_attempt_id)
    .bind(binding.workflow_id)
    .bind(binding.step_id)
    .bind(binding.attempt_id)
    .bind(stored.owner_credential_id)
    .bind(binding.credential_id)
    .bind(&stored.provider_id)
    .bind(&stored.model_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .execute(&mut *transaction)
    .await?;
    sqlx::query(
        "INSERT INTO workflow_inference_events (inference_attempt_id, event_type, actor, metadata) VALUES ($1, 'prepared', 'worker', jsonb_build_object('worker_id', $2::TEXT, 'registration_generation', $3::BIGINT, 'fencing_token', $4::BIGINT))",
    )
    .bind(inference_attempt_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .execute(&mut *transaction)
    .await?;
    sqlx::query(
        "INSERT INTO provider_credential_access_events (credential_id, owner_credential_id, workflow_run_id, step_id, step_attempt_id, worker_id, worker_registration_generation, fencing_token, provider_id) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
    )
    .bind(binding.credential_id)
    .bind(stored.owner_credential_id)
    .bind(binding.workflow_id)
    .bind(binding.step_id)
    .bind(binding.attempt_id)
    .bind(binding.worker_id)
    .bind(binding.registration_generation)
    .bind(binding.fencing_token)
    .bind(&stored.provider_id)
    .execute(&mut *transaction)
    .await?;
    transaction.commit().await?;
    Ok(Some(ResolvedAttemptCredential {
        secret,
        inference_attempt_id,
    }))
}

#[derive(Debug, thiserror::Error)]
pub enum CredentialResolveError {
    #[error("credential persistence operation failed")]
    Persistence(#[from] sqlx::Error),
    #[error("encrypted credential could not be opened")]
    Vault,
}

#[derive(sqlx::FromRow)]
struct CredentialToVerify {
    id: Uuid,
    provider_id: String,
    model_id: String,
    ciphertext: Vec<u8>,
    nonce: Vec<u8>,
    key_version: i16,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ProviderCheckFailure {
    InvalidApiKey,
    Unreachable,
    RateLimited,
    Timeout,
    ProviderError,
}

impl ProviderCheckFailure {
    const fn code(self) -> &'static str {
        match self {
            Self::InvalidApiKey => "invalid_api_key",
            Self::Unreachable => "provider_unreachable",
            Self::RateLimited => "provider_rate_limited",
            Self::Timeout => "provider_timeout",
            Self::ProviderError => "provider_error",
        }
    }
}

pub async fn list_metadata(
    pool: &PgPool,
    owner_id: Uuid,
) -> Result<Vec<CredentialMetadata>, sqlx::Error> {
    sqlx::query_as::<_, CredentialMetadata>(
        "SELECT id, provider_id, display_name, model_id, status, verification_level, last_error_code, created_at, updated_at, last_verified_at, TRUE AS has_credential FROM provider_credentials WHERE owner_credential_id = $1 AND revoked_at IS NULL ORDER BY created_at DESC, id",
    )
    .bind(owner_id)
    .fetch_all(pool)
    .await
}

pub async fn create_credential(
    pool: &PgPool,
    owner_id: Uuid,
    metadata: &CredentialMetadata,
    encrypted: &EncryptedSecret,
) -> Result<CredentialMetadata, sqlx::Error> {
    sqlx::query_as::<_, CredentialMetadata>(
        "INSERT INTO provider_credentials (id, owner_credential_id, provider_id, display_name, model_id, ciphertext, nonce, key_version) VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id, provider_id, display_name, model_id, status, verification_level, last_error_code, created_at, updated_at, last_verified_at, TRUE AS has_credential",
    )
    .bind(metadata.id)
    .bind(owner_id)
    .bind(&metadata.provider_id)
    .bind(&metadata.display_name)
    .bind(&metadata.model_id)
    .bind(&encrypted.ciphertext)
    .bind(encrypted.nonce.as_slice())
    .bind(encrypted.key_version)
    .fetch_one(pool)
    .await
}

pub async fn update_credential(
    pool: &PgPool,
    owner_id: Uuid,
    id: Uuid,
    display_name: &str,
    model_id: &str,
    encrypted: Option<&EncryptedSecret>,
) -> Result<Option<CredentialMetadata>, sqlx::Error> {
    sqlx::query_as::<_, CredentialMetadata>(
        "UPDATE provider_credentials SET display_name = $3, model_id = $4, ciphertext = COALESCE($5, ciphertext), nonce = COALESCE($6, nonce), key_version = COALESCE($7, key_version), status = CASE WHEN $5 IS NULL AND model_id = $4 THEN status ELSE 'configured' END, verification_level = CASE WHEN $5 IS NULL AND model_id = $4 THEN verification_level ELSE 'configured' END, last_verified_at = CASE WHEN $5 IS NULL AND model_id = $4 THEN last_verified_at ELSE NULL END, last_error_code = CASE WHEN $5 IS NULL AND model_id = $4 THEN last_error_code ELSE NULL END, updated_at = clock_timestamp() WHERE id = $1 AND owner_credential_id = $2 AND revoked_at IS NULL RETURNING id, provider_id, display_name, model_id, status, verification_level, last_error_code, created_at, updated_at, last_verified_at, TRUE AS has_credential",
    )
    .bind(id)
    .bind(owner_id)
    .bind(display_name)
    .bind(model_id)
    .bind(encrypted.map(|value| value.ciphertext.as_slice()))
    .bind(encrypted.map(|value| value.nonce.as_slice()))
    .bind(encrypted.map(|value| value.key_version))
    .fetch_optional(pool)
    .await
}

/// Verify a saved Groq credential through the authenticated model-list endpoint.
/// The key is decrypted only in this coordinator request and is never persisted
/// or returned to Studio. This does not invoke a model or use the inference gate.
pub async fn verify_credential(
    pool: &PgPool,
    owner_id: Uuid,
    id: Uuid,
    cipher: &CredentialCipher,
) -> Result<Option<CredentialVerification>, sqlx::Error> {
    let stored: Option<CredentialToVerify> = sqlx::query_as(
        "SELECT id, provider_id, model_id, ciphertext, nonce, key_version FROM provider_credentials WHERE id = $1 AND owner_credential_id = $2",
    )
    .bind(id)
    .bind(owner_id)
    .fetch_optional(pool)
    .await?;
    let Some(stored) = stored else {
        return Ok(None);
    };

    if stored.provider_id != "groq" {
        return Ok(Some(
            record_verification(
                pool,
                owner_id,
                id,
                VerificationUpdate {
                    status: "configured",
                    verification_level: "configured",
                    model_available: false,
                    succeeded: false,
                    error_code: Some("verification_unsupported"),
                },
            )
            .await?,
        ));
    }

    let nonce: [u8; NONCE_LENGTH] = match stored.nonce.try_into() {
        Ok(nonce) => nonce,
        Err(_) => {
            return Ok(Some(
                record_verification(
                    pool,
                    owner_id,
                    id,
                    VerificationUpdate {
                        status: "unavailable",
                        verification_level: "configured",
                        model_available: false,
                        succeeded: false,
                        error_code: Some("vault_unavailable"),
                    },
                )
                .await?,
            ));
        }
    };
    let mut secret = match cipher.decrypt(
        stored.id,
        owner_id,
        &stored.provider_id,
        stored.key_version,
        nonce,
        &stored.ciphertext,
    ) {
        Ok(secret) => Zeroizing::new(secret),
        Err(_) => {
            return Ok(Some(
                record_verification(
                    pool,
                    owner_id,
                    id,
                    VerificationUpdate {
                        status: "unavailable",
                        verification_level: "configured",
                        model_available: false,
                        succeeded: false,
                        error_code: Some("vault_unavailable"),
                    },
                )
                .await?,
            ));
        }
    };

    let check = groq_model_available(&secret, &stored.model_id).await;
    secret.zeroize();
    match check {
        Ok(true) => record_verification(
            pool,
            owner_id,
            id,
            VerificationUpdate {
                status: "verified",
                verification_level: "model_available",
                model_available: true,
                succeeded: true,
                error_code: None,
            },
        )
        .await
        .map(Some),
        Ok(false) => record_verification(
            pool,
            owner_id,
            id,
            VerificationUpdate {
                status: "unavailable",
                verification_level: "authenticated",
                model_available: false,
                succeeded: true,
                error_code: Some("model_unavailable"),
            },
        )
        .await
        .map(Some),
        Err(failure) => {
            let level = match failure {
                ProviderCheckFailure::InvalidApiKey => "reachable",
                ProviderCheckFailure::Unreachable | ProviderCheckFailure::Timeout => "configured",
                ProviderCheckFailure::RateLimited | ProviderCheckFailure::ProviderError => {
                    "reachable"
                }
            };
            record_verification(
                pool,
                owner_id,
                id,
                VerificationUpdate {
                    status: "unavailable",
                    verification_level: level,
                    model_available: false,
                    succeeded: false,
                    error_code: Some(failure.code()),
                },
            )
            .await
            .map(Some)
        }
    }
}

struct VerificationUpdate<'a> {
    status: &'a str,
    verification_level: &'a str,
    model_available: bool,
    succeeded: bool,
    error_code: Option<&'a str>,
}

async fn record_verification(
    pool: &PgPool,
    owner_id: Uuid,
    id: Uuid,
    update: VerificationUpdate<'_>,
) -> Result<CredentialVerification, sqlx::Error> {
    let row: (Option<DateTime<Utc>>, String, String, Option<String>) = sqlx::query_as(
        "UPDATE provider_credentials SET status = $3, verification_level = $4, last_verified_at = CASE WHEN $5 THEN clock_timestamp() ELSE last_verified_at END, last_error_code = $6, updated_at = clock_timestamp() WHERE id = $1 AND owner_credential_id = $2 RETURNING last_verified_at, status, verification_level, last_error_code",
    )
    .bind(id)
    .bind(owner_id)
    .bind(update.status)
    .bind(update.verification_level)
    .bind(update.succeeded)
    .bind(update.error_code)
    .fetch_one(pool)
    .await?;
    Ok(CredentialVerification {
        status: row.1,
        verification_level: row.2,
        model_available: update.model_available,
        last_verified_at: row.0,
        error_code: row.3,
    })
}

async fn groq_model_available(
    api_key: &[u8],
    model_id: &str,
) -> Result<bool, ProviderCheckFailure> {
    let client = reqwest::Client::builder()
        .redirect(Policy::none())
        .timeout(PROVIDER_CHECK_TIMEOUT)
        .build()
        .map_err(|_| ProviderCheckFailure::ProviderError)?;
    let mut authorization = b"Bearer ".to_vec();
    authorization.extend_from_slice(api_key);
    let mut authorization = Zeroizing::new(authorization);
    let mut value =
        HeaderValue::from_bytes(&authorization).map_err(|_| ProviderCheckFailure::ProviderError)?;
    value.set_sensitive(true);
    authorization.zeroize();

    let response = client
        .get(GROQ_MODELS_URL)
        .header(reqwest::header::AUTHORIZATION, value)
        .send()
        .await
        .map_err(|error| {
            if error.is_timeout() {
                ProviderCheckFailure::Timeout
            } else {
                ProviderCheckFailure::Unreachable
            }
        })?;
    let status = response.status();
    if status == StatusCode::UNAUTHORIZED || status == StatusCode::FORBIDDEN {
        return Err(ProviderCheckFailure::InvalidApiKey);
    }
    if status == StatusCode::TOO_MANY_REQUESTS {
        return Err(ProviderCheckFailure::RateLimited);
    }
    if !status.is_success() {
        return Err(ProviderCheckFailure::ProviderError);
    }
    if response
        .content_length()
        .is_some_and(|length| length > MAX_MODEL_RESPONSE_BYTES as u64)
    {
        return Err(ProviderCheckFailure::ProviderError);
    }
    let mut bytes = Vec::new();
    let mut response = response;
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| ProviderCheckFailure::ProviderError)?
    {
        if bytes.len().saturating_add(chunk.len()) > MAX_MODEL_RESPONSE_BYTES {
            return Err(ProviderCheckFailure::ProviderError);
        }
        bytes.extend_from_slice(&chunk);
    }
    let models = parse_groq_model_ids(&bytes).ok_or(ProviderCheckFailure::ProviderError)?;
    Ok(models.iter().any(|model| model == model_id))
}

fn parse_groq_model_ids(body: &[u8]) -> Option<Vec<String>> {
    let value: serde_json::Value = serde_json::from_slice(body).ok()?;
    let data = value.get("data")?.as_array()?;
    if data.len() > 10_000 {
        return None;
    }
    let mut models = Vec::with_capacity(data.len().min(256));
    for item in data.iter().take(10_000) {
        let Some(id) = item.get("id").and_then(serde_json::Value::as_str) else {
            continue;
        };
        if !id.is_empty() && id.len() <= 256 && !id.chars().any(char::is_control) {
            models.push(id.to_owned());
        }
    }
    Some(models)
}

pub async fn delete_credential(
    pool: &PgPool,
    owner_id: Uuid,
    id: Uuid,
) -> Result<bool, sqlx::Error> {
    let result =
        sqlx::query("DELETE FROM provider_credentials WHERE id = $1 AND owner_credential_id = $2")
            .bind(id)
            .bind(owner_id)
            .execute(pool)
            .await?;
    Ok(result.rows_affected() == 1)
}

/// Re-encrypt every credential for one authenticated local owner in one
/// PostgreSQL transaction. Plaintext stays in process memory and is wiped.
pub async fn rotate_owner_credentials(
    pool: &PgPool,
    owner_id: Uuid,
    cipher: &CredentialCipher,
) -> Result<usize, CredentialRotationError> {
    let mut transaction = pool.begin().await?;
    let rows: Vec<StoredCiphertext> = sqlx::query_as(
        "SELECT id, provider_id, ciphertext, nonce, key_version FROM provider_credentials WHERE owner_credential_id = $1 ORDER BY id FOR UPDATE",
    )
    .bind(owner_id)
    .fetch_all(&mut *transaction)
    .await?;
    let mut rotated = 0;
    for StoredCiphertext {
        id,
        provider_id,
        ciphertext,
        nonce,
        key_version: version,
    } in rows
    {
        if version == cipher.active_key_version() {
            continue;
        }
        let nonce: [u8; NONCE_LENGTH] = nonce
            .try_into()
            .map_err(|_| CredentialCryptoError::AuthenticationFailed)?;
        let mut plaintext =
            cipher.decrypt(id, owner_id, &provider_id, version, nonce, &ciphertext)?;
        let replacement = cipher.encrypt(id, owner_id, &provider_id, &plaintext);
        plaintext.zeroize();
        let replacement = replacement?;
        let result = sqlx::query(
            "UPDATE provider_credentials SET ciphertext = $3, nonce = $4, key_version = $5, updated_at = clock_timestamp() WHERE id = $1 AND owner_credential_id = $2 AND key_version = $6",
        )
        .bind(id)
        .bind(owner_id)
        .bind(&replacement.ciphertext)
        .bind(replacement.nonce.as_slice())
        .bind(replacement.key_version)
        .bind(version)
        .execute(&mut *transaction)
        .await?;
        if result.rows_affected() != 1 {
            return Err(CredentialRotationError::ConcurrentChange);
        }
        rotated += 1;
    }
    transaction.commit().await?;
    Ok(rotated)
}

#[derive(Debug)]
pub enum CredentialRotationError {
    Crypto(CredentialCryptoError),
    Database(sqlx::Error),
    ConcurrentChange,
}

impl From<CredentialCryptoError> for CredentialRotationError {
    fn from(value: CredentialCryptoError) -> Self {
        Self::Crypto(value)
    }
}

impl From<sqlx::Error> for CredentialRotationError {
    fn from(value: sqlx::Error) -> Self {
        Self::Database(value)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CredentialCryptoError {
    MissingKey,
    InvalidKey,
    InvalidSecret,
    AuthenticationFailed,
    RandomnessUnavailable,
}

impl fmt::Display for CredentialCryptoError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(match self {
            Self::MissingKey => "credential encryption key is not configured",
            Self::InvalidKey => "credential encryption key configuration is invalid",
            Self::InvalidSecret => "credential value is outside the accepted bounds",
            Self::AuthenticationFailed => "credential authentication failed",
            Self::RandomnessUnavailable => "secure randomness is unavailable",
        })
    }
}

impl std::error::Error for CredentialCryptoError {}

impl fmt::Debug for CredentialCipher {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("CredentialCipher")
            .field("key", &"[REDACTED]")
            .finish()
    }
}

impl Drop for CredentialCipher {
    fn drop(&mut self) {
        for key in self.keys.values_mut() {
            key.zeroize();
        }
    }
}

impl CredentialCipher {
    pub fn from_environment() -> Result<Self, CredentialCryptoError> {
        let mut keys = BTreeMap::new();
        for (name, value) in std::env::vars() {
            let Some(suffix) = name.strip_prefix("AGENTRIX_CREDENTIAL_MASTER_KEY_V") else {
                continue;
            };
            let version = suffix
                .parse::<i16>()
                .ok()
                .filter(|version| *version > 0)
                .ok_or(CredentialCryptoError::InvalidKey)?;
            if keys
                .insert(version, Self::from_raw_hex_key(&value)?)
                .is_some()
            {
                return Err(CredentialCryptoError::InvalidKey);
            }
        }
        if let Ok(legacy_key) = std::env::var(MASTER_KEY_ENV) {
            if keys.contains_key(&1) {
                return Err(CredentialCryptoError::InvalidKey);
            }
            keys.insert(1, Self::from_raw_hex_key(&legacy_key)?);
        }
        if keys.is_empty() {
            return Err(CredentialCryptoError::MissingKey);
        }
        let active_key_version = match std::env::var("AGENTRIX_CREDENTIAL_ACTIVE_KEY_VERSION") {
            Ok(value) => value
                .parse::<i16>()
                .ok()
                .filter(|version| *version > 0)
                .ok_or(CredentialCryptoError::InvalidKey)?,
            Err(_) if keys.len() == 1 => *keys.keys().next().expect("one configured key"),
            Err(_) => return Err(CredentialCryptoError::InvalidKey),
        };
        Self::from_keyring(active_key_version, keys)
    }

    pub fn from_hex_key(value: &str) -> Result<Self, CredentialCryptoError> {
        Self::from_keyring(1, BTreeMap::from([(1, Self::from_raw_hex_key(value)?)]))
    }

    pub fn from_keyring(
        active_key_version: i16,
        keys: BTreeMap<i16, [u8; 32]>,
    ) -> Result<Self, CredentialCryptoError> {
        if active_key_version <= 0
            || keys.is_empty()
            || !keys.contains_key(&active_key_version)
            || keys.keys().any(|version| *version <= 0)
        {
            return Err(CredentialCryptoError::InvalidKey);
        }
        Ok(Self {
            keys,
            active_key_version,
        })
    }

    pub const fn active_key_version(&self) -> i16 {
        self.active_key_version
    }

    fn key_for_version(&self, version: i16) -> Result<&[u8; 32], CredentialCryptoError> {
        self.keys
            .get(&version)
            .ok_or(CredentialCryptoError::AuthenticationFailed)
    }

    fn active_key(&self) -> &[u8; 32] {
        self.keys
            .get(&self.active_key_version)
            .expect("active key validated during construction")
    }

    fn from_raw_hex_key(value: &str) -> Result<[u8; 32], CredentialCryptoError> {
        if value.len() != 64 {
            return Err(CredentialCryptoError::InvalidKey);
        }
        let mut key = [0_u8; 32];
        for (index, chunk) in value.as_bytes().chunks_exact(2).enumerate() {
            let high = decode_hex(chunk[0]).ok_or(CredentialCryptoError::InvalidKey)?;
            let low = decode_hex(chunk[1]).ok_or(CredentialCryptoError::InvalidKey)?;
            key[index] = (high << 4) | low;
        }
        Ok(key)
    }

    pub fn encrypt(
        &self,
        credential_id: Uuid,
        owner_id: Uuid,
        provider_id: &str,
        plaintext: &[u8],
    ) -> Result<EncryptedSecret, CredentialCryptoError> {
        if plaintext.is_empty()
            || plaintext.len() > MAX_SECRET_LENGTH
            || plaintext.iter().any(|byte| byte.is_ascii_control())
        {
            return Err(CredentialCryptoError::InvalidSecret);
        }
        let key = LessSafeKey::new(
            UnboundKey::new(&AES_256_GCM, self.active_key())
                .map_err(|_| CredentialCryptoError::InvalidKey)?,
        );
        let mut nonce_bytes = [0_u8; NONCE_LENGTH];
        SystemRandom::new()
            .fill(&mut nonce_bytes)
            .map_err(|_| CredentialCryptoError::RandomnessUnavailable)?;
        let nonce = Nonce::assume_unique_for_key(nonce_bytes);
        let aad = associated_data(credential_id, owner_id, provider_id);
        let mut ciphertext = plaintext.to_vec();
        key.seal_in_place_append_tag(nonce, Aad::from(aad.as_slice()), &mut ciphertext)
            .map_err(|_| CredentialCryptoError::InvalidSecret)?;
        Ok(EncryptedSecret {
            ciphertext,
            nonce: nonce_bytes,
            key_version: self.active_key_version,
        })
    }

    pub fn decrypt(
        &self,
        credential_id: Uuid,
        owner_id: Uuid,
        provider_id: &str,
        key_version: i16,
        nonce_bytes: [u8; NONCE_LENGTH],
        ciphertext: &[u8],
    ) -> Result<Vec<u8>, CredentialCryptoError> {
        if ciphertext.len() < 16 {
            return Err(CredentialCryptoError::AuthenticationFailed);
        }
        let key = LessSafeKey::new(
            UnboundKey::new(&AES_256_GCM, self.key_for_version(key_version)?)
                .map_err(|_| CredentialCryptoError::InvalidKey)?,
        );
        let nonce = Nonce::assume_unique_for_key(nonce_bytes);
        let aad = associated_data(credential_id, owner_id, provider_id);
        let mut plaintext = ciphertext.to_vec();
        let plaintext_length = {
            let clear = key
                .open_in_place(nonce, Aad::from(aad.as_slice()), &mut plaintext)
                .map_err(|_| CredentialCryptoError::AuthenticationFailed)?;
            clear.len()
        };
        plaintext.truncate(plaintext_length);
        Ok(plaintext)
    }
}

fn associated_data(credential_id: Uuid, owner_id: Uuid, provider_id: &str) -> Vec<u8> {
    format!("agentrix:provider-credential:v1:{owner_id}:{credential_id}:{provider_id}").into_bytes()
}

fn decode_hex(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::{CredentialCipher, CredentialCryptoError, Zeroize, parse_groq_model_ids};
    use std::collections::BTreeMap;
    use uuid::Uuid;

    fn cipher(byte: char) -> CredentialCipher {
        CredentialCipher::from_hex_key(&byte.to_string().repeat(64)).expect("valid test key")
    }

    #[test]
    fn groq_metadata_parser_accepts_model_ids_and_rejects_malformed_payloads() {
        assert_eq!(
            parse_groq_model_ids(br#"{"data":[{"id":"openai/gpt-oss-120b"},{"id":"llama-3"}]}"#),
            Some(vec!["openai/gpt-oss-120b".to_owned(), "llama-3".to_owned()])
        );
        assert!(parse_groq_model_ids(br#"{"data":{}}"#).is_none());
        assert!(parse_groq_model_ids(b"not-json").is_none());
    }

    #[test]
    fn encrypts_and_decrypts_with_fresh_nonce() {
        let primary_cipher = cipher('a');
        let credential = Uuid::new_v4();
        let owner = Uuid::new_v4();
        let first = primary_cipher
            .encrypt(credential, owner, "openai", b"synthetic-secret-value")
            .expect("encrypts");
        let second = primary_cipher
            .encrypt(credential, owner, "openai", b"synthetic-secret-value")
            .expect("encrypts again");
        assert_ne!(first.nonce, second.nonce);
        assert_ne!(first.ciphertext, second.ciphertext);
        assert_eq!(
            primary_cipher
                .decrypt(
                    credential,
                    owner,
                    "openai",
                    first.key_version,
                    first.nonce,
                    &first.ciphertext,
                )
                .expect("decrypts"),
            b"synthetic-secret-value"
        );
    }

    #[test]
    fn wrong_key_owner_provider_and_tampering_fail_authentication() {
        let primary_cipher = cipher('a');
        let credential = Uuid::new_v4();
        let owner = Uuid::new_v4();
        let mut encrypted = primary_cipher
            .encrypt(credential, owner, "openai", b"synthetic-secret-value")
            .expect("encrypts");
        assert_eq!(
            cipher('b').decrypt(
                credential,
                owner,
                "openai",
                encrypted.key_version,
                encrypted.nonce,
                &encrypted.ciphertext,
            ),
            Err(CredentialCryptoError::AuthenticationFailed)
        );
        assert!(
            primary_cipher
                .decrypt(
                    credential,
                    Uuid::new_v4(),
                    "openai",
                    encrypted.key_version,
                    encrypted.nonce,
                    &encrypted.ciphertext,
                )
                .is_err()
        );
        assert!(
            primary_cipher
                .decrypt(
                    credential,
                    owner,
                    "groq",
                    encrypted.key_version,
                    encrypted.nonce,
                    &encrypted.ciphertext,
                )
                .is_err()
        );
        encrypted.ciphertext[0] ^= 1;
        assert!(
            primary_cipher
                .decrypt(
                    credential,
                    owner,
                    "openai",
                    encrypted.key_version,
                    encrypted.nonce,
                    &encrypted.ciphertext,
                )
                .is_err()
        );
    }

    #[test]
    fn rejects_malformed_keys_and_unsupported_versions() {
        assert!(CredentialCipher::from_hex_key("short").is_err());
        assert!(CredentialCipher::from_hex_key(&"z".repeat(64)).is_err());
        assert!(CredentialCipher::from_keyring(1, BTreeMap::new()).is_err());
        assert!(CredentialCipher::from_keyring(2, BTreeMap::from([(1, [0; 32])])).is_err());
        let cipher = cipher('a');
        assert!(
            cipher
                .decrypt(
                    Uuid::new_v4(),
                    Uuid::new_v4(),
                    "openai",
                    2,
                    [0; 12],
                    &[0; 16],
                )
                .is_err()
        );
    }

    #[test]
    fn keyring_decrypts_previous_version_and_encrypts_with_active_version() {
        let previous = cipher('a');
        let owner = Uuid::new_v4();
        let id = Uuid::new_v4();
        let original = previous
            .encrypt(id, owner, "openai", b"synthetic-rotation-secret")
            .unwrap();
        let rotating =
            CredentialCipher::from_keyring(2, BTreeMap::from([(1, [0xaa; 32]), (2, [0xbb; 32])]))
                .unwrap();
        assert_eq!(
            rotating
                .decrypt(
                    id,
                    owner,
                    "openai",
                    original.key_version,
                    original.nonce,
                    &original.ciphertext,
                )
                .unwrap(),
            b"synthetic-rotation-secret"
        );
        let wrong_keyring =
            CredentialCipher::from_keyring(2, BTreeMap::from([(2, [0xbb; 32])])).unwrap();
        assert!(
            wrong_keyring
                .decrypt(
                    id,
                    owner,
                    "openai",
                    original.key_version,
                    original.nonce,
                    &original.ciphertext,
                )
                .is_err()
        );
        let mut plaintext = rotating
            .decrypt(
                id,
                owner,
                "openai",
                original.key_version,
                original.nonce,
                &original.ciphertext,
            )
            .unwrap();
        let replacement = rotating.encrypt(id, owner, "openai", &plaintext).unwrap();
        plaintext.zeroize();
        assert_eq!(replacement.key_version, 2);
        assert_eq!(
            rotating
                .decrypt(
                    id,
                    owner,
                    "openai",
                    replacement.key_version,
                    replacement.nonce,
                    &replacement.ciphertext,
                )
                .unwrap(),
            b"synthetic-rotation-secret"
        );
    }
}
