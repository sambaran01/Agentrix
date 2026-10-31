use std::time::Duration;

use agentrix_core::WorkerId;
use agentrix_protocol::worker::{
    WORKER_PROTOCOL_V1, WorkerHeartbeatRequest, WorkerHeartbeatResponse, WorkerInstanceId,
    WorkerLifecycleEvent, WorkerLifecycleStatus, WorkerProtocolVersion, WorkerRecord,
    WorkerRegisterRequest, WorkerRegistrationResponse,
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{PgPool, Row, postgres::PgRow};
use thiserror::Error;
use tokio::{
    sync::watch,
    time::{Instant, interval_at},
};
use uuid::Uuid;

const MAX_PAGE_SIZE: i64 = 100;
const MAX_PAGE_OFFSET: i64 = 100_000;
const MAX_METADATA_DEPTH: usize = 16;
const EXPIRATION_BATCH_SIZE: i64 = 100;

#[derive(Clone)]
pub struct WorkerRegistry {
    pool: PgPool,
    heartbeat_interval: Duration,
    lease_duration: Duration,
    max_metadata_bytes: usize,
    authentication_fingerprint: [u8; 32],
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct WorkerRegistryCounts {
    pub total: i64,
    pub registered: i64,
    pub active: i64,
    pub draining: i64,
    pub expired: i64,
    pub stopped: i64,
}

impl WorkerRegistry {
    pub fn new(
        pool: PgPool,
        heartbeat_interval: Duration,
        lease_duration: Duration,
        max_metadata_bytes: usize,
        authentication_fingerprint: [u8; 32],
    ) -> Self {
        Self {
            pool,
            heartbeat_interval,
            lease_duration,
            max_metadata_bytes,
            authentication_fingerprint,
        }
    }

    pub const fn authentication_fingerprint(&self) -> [u8; 32] {
        self.authentication_fingerprint
    }

    pub async fn register(
        &self,
        request: WorkerRegisterRequest,
    ) -> Result<WorkerRegistrationResponse, WorkerRegistryError> {
        self.register_authenticated(request, self.authentication_fingerprint)
            .await
    }

    pub async fn register_authenticated(
        &self,
        mut request: WorkerRegisterRequest,
        authentication_fingerprint: [u8; 32],
    ) -> Result<WorkerRegistrationResponse, WorkerRegistryError> {
        request
            .validate()
            .map_err(|_| WorkerRegistryError::InvalidRequest)?;
        request.canonicalize();
        let request_value = serde_json::to_value(&request)
            .map(crate::persistence::redact_sensitive_json)
            .map_err(|_| WorkerRegistryError::InvalidRequest)?;
        let metadata = request_value
            .get("metadata")
            .cloned()
            .unwrap_or(Value::Null);
        validate_json_size(&metadata, self.max_metadata_bytes)?;
        validate_json_depth(&metadata, 0)?;

        let worker_id = request.worker_id.as_uuid();
        let instance_id = request.instance_id.as_uuid();
        let mut transaction = self.pool.begin().await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))")
            .bind(worker_id)
            .execute(&mut *transaction)
            .await?;
        let existing = sqlx::query(
            "SELECT instance_id, authentication_fingerprint, protocol_version, runtime_version, capabilities, registration_request, registration_generation, heartbeat_sequence, lifecycle_status, registered_at, last_heartbeat_at, lease_expires_at, metadata, event_sequence FROM worker_registrations WHERE worker_id = $1 FOR UPDATE",
        )
        .bind(worker_id)
        .fetch_optional(&mut *transaction)
        .await?;

        if let Some(row) = existing.as_ref() {
            let old_instance: Uuid = row.try_get("instance_id")?;
            let old_request: Value = row.try_get("registration_request")?;
            let status = parse_status(row.try_get::<String, _>("lifecycle_status")?.as_str())?;
            let lease_is_live: bool = sqlx::query_scalar(
                "SELECT lease_expires_at > clock_timestamp() FROM worker_registrations WHERE worker_id = $1",
            )
            .bind(worker_id)
            .fetch_one(&mut *transaction)
            .await?;

            if old_instance == instance_id {
                if old_request != request_value {
                    return Err(WorkerRegistryError::RegistrationPayloadConflict);
                }
                let old_fingerprint: Vec<u8> = row.try_get("authentication_fingerprint")?;
                if old_fingerprint.as_slice() != authentication_fingerprint.as_slice() {
                    return Err(WorkerRegistryError::RegistrationConflict);
                }
                if lease_is_live
                    && !matches!(
                        status,
                        WorkerLifecycleStatus::Expired | WorkerLifecycleStatus::Stopped
                    )
                {
                    let generation: i64 = row.try_get("registration_generation")?;
                    let (server_time, lease_expires_at): (DateTime<Utc>, DateTime<Utc>) =
                        sqlx::query_as("SELECT clock_timestamp(), lease_expires_at FROM worker_registrations WHERE worker_id = $1")
                            .bind(worker_id)
                            .fetch_one(&mut *transaction)
                            .await?;
                    transaction.commit().await?;
                    return Ok(self.registration_response(
                        request.worker_id,
                        request.instance_id,
                        generation,
                        status,
                        server_time,
                        lease_expires_at,
                    ));
                }
            }

            if lease_is_live
                && !matches!(
                    status,
                    WorkerLifecycleStatus::Expired | WorkerLifecycleStatus::Stopped
                )
            {
                return Err(WorkerRegistryError::RegistrationConflict);
            }
        }

        let (generation, event_sequence, previous_status) = if let Some(row) = existing.as_ref() {
            let previous_status =
                parse_status(row.try_get::<String, _>("lifecycle_status")?.as_str())?;
            let current_generation: i64 = row.try_get("registration_generation")?;
            let mut event_sequence: i64 = row.try_get("event_sequence")?;
            let mut previous_status = previous_status;
            let lease_is_live: bool = sqlx::query_scalar(
                "SELECT lease_expires_at > clock_timestamp() FROM worker_registrations WHERE worker_id = $1",
            )
            .bind(worker_id)
            .fetch_one(&mut *transaction)
            .await?;
            if !lease_is_live
                && !matches!(
                    previous_status,
                    WorkerLifecycleStatus::Expired | WorkerLifecycleStatus::Stopped
                )
            {
                event_sequence += 1;
                set_lifecycle(
                    &mut transaction,
                    LifecycleTransition {
                        worker_id,
                        generation: current_generation,
                        event_sequence,
                        event_type: "worker.expired",
                        previous: previous_status,
                        next: WorkerLifecycleStatus::Expired,
                        metadata: json!({"reason": "lease_expired_before_replacement"}),
                    },
                )
                .await?;
                previous_status = WorkerLifecycleStatus::Expired;
            }
            let next_generation = current_generation
                .checked_add(1)
                .ok_or(WorkerRegistryError::GenerationExhausted)?;
            (next_generation, event_sequence + 1, Some(previous_status))
        } else {
            (1, 1, None)
        };
        if generation <= 0 {
            return Err(WorkerRegistryError::GenerationExhausted);
        }

        let capabilities = serde_json::to_value(&request.capabilities)
            .map_err(|_| WorkerRegistryError::InvalidRequest)?;
        let metadata = if metadata.is_null() {
            None
        } else {
            Some(metadata)
        };
        let response_row = sqlx::query(
            "INSERT INTO worker_registrations (worker_id, instance_id, authentication_fingerprint, protocol_version, runtime_version, capabilities, registration_request, metadata, registration_generation, heartbeat_sequence, lifecycle_status, registered_at, last_heartbeat_at, lease_expires_at, event_sequence, last_heartbeat_request, last_heartbeat_response) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0, 'REGISTERED', clock_timestamp(), NULL, clock_timestamp() + ($10 * interval '1 second'), $11, NULL, NULL) ON CONFLICT (worker_id) DO UPDATE SET instance_id = EXCLUDED.instance_id, authentication_fingerprint = EXCLUDED.authentication_fingerprint, protocol_version = EXCLUDED.protocol_version, runtime_version = EXCLUDED.runtime_version, capabilities = EXCLUDED.capabilities, registration_request = EXCLUDED.registration_request, metadata = EXCLUDED.metadata, registration_generation = EXCLUDED.registration_generation, heartbeat_sequence = 0, lifecycle_status = 'REGISTERED', registered_at = clock_timestamp(), last_heartbeat_at = NULL, lease_expires_at = clock_timestamp() + ($10 * interval '1 second'), event_sequence = EXCLUDED.event_sequence, last_heartbeat_request = NULL, last_heartbeat_response = NULL RETURNING registered_at, lease_expires_at",
        )
        .bind(worker_id)
        .bind(instance_id)
        .bind(authentication_fingerprint.as_slice())
        .bind(WORKER_PROTOCOL_V1)
        .bind(&request.runtime_version)
        .bind(capabilities)
        .bind(request_value)
        .bind(metadata)
        .bind(generation)
        .bind(self.lease_duration.as_secs() as i64)
        .bind(event_sequence)
        .fetch_one(&mut *transaction)
        .await?;
        let server_time: DateTime<Utc> = response_row.try_get("registered_at")?;
        let lease_expires_at: DateTime<Utc> = response_row.try_get("lease_expires_at")?;

        insert_lifecycle_event(
            &mut transaction,
            worker_id,
            generation,
            event_sequence,
            if previous_status.is_some() {
                "worker.registration_replaced"
            } else {
                "worker.registered"
            },
            previous_status,
            WorkerLifecycleStatus::Registered,
        )
        .await?;
        transaction.commit().await?;

        tracing::info!(worker_id = %request.worker_id, generation, "worker registration accepted");
        Ok(self.registration_response(
            request.worker_id,
            request.instance_id,
            generation,
            WorkerLifecycleStatus::Registered,
            server_time,
            lease_expires_at,
        ))
    }

    pub async fn heartbeat(
        &self,
        worker_id: WorkerId,
        request: WorkerHeartbeatRequest,
    ) -> Result<WorkerHeartbeatResponse, WorkerRegistryError> {
        request
            .validate()
            .map_err(|_| WorkerRegistryError::InvalidRequest)?;
        let request_value = serde_json::to_value(&request)
            .map(crate::persistence::redact_sensitive_json)
            .map_err(|_| WorkerRegistryError::InvalidRequest)?;
        let health = request_value.get("health").cloned().unwrap_or(Value::Null);
        validate_json_size(&health, self.max_metadata_bytes)?;
        validate_json_depth(&health, 0)?;

        let mut transaction = self.pool.begin().await?;
        let row = sqlx::query(
            "SELECT instance_id, registration_generation, heartbeat_sequence, lifecycle_status, lease_expires_at, event_sequence, last_heartbeat_request, last_heartbeat_response FROM worker_registrations WHERE worker_id = $1 FOR UPDATE",
        )
        .bind(worker_id.as_uuid())
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(WorkerRegistryError::NotFound)?;

        let stored_instance: Uuid = row.try_get("instance_id")?;
        let generation: i64 = row.try_get("registration_generation")?;
        let sequence: i64 = row.try_get("heartbeat_sequence")?;
        let previous_status = parse_status(row.try_get::<String, _>("lifecycle_status")?.as_str())?;
        let lease_is_live: bool = sqlx::query_scalar(
            "SELECT lease_expires_at > clock_timestamp() FROM worker_registrations WHERE worker_id = $1",
        )
        .bind(worker_id.as_uuid())
        .fetch_one(&mut *transaction)
        .await?;

        if stored_instance != request.instance_id.as_uuid()
            || generation != request.registration_generation as i64
        {
            return Err(WorkerRegistryError::StaleGeneration);
        }
        if previous_status == WorkerLifecycleStatus::Expired
            || (!lease_is_live && previous_status != WorkerLifecycleStatus::Stopped)
        {
            return Err(WorkerRegistryError::StaleGeneration);
        }
        if request.sequence == sequence as u64 {
            let last_request: Option<Value> = row.try_get("last_heartbeat_request")?;
            let last_response: Option<Value> = row.try_get("last_heartbeat_response")?;
            if last_request.as_ref() == Some(&request_value) {
                let mut response: WorkerHeartbeatResponse =
                    serde_json::from_value(last_response.ok_or(WorkerRegistryError::CorruptState)?)
                        .map_err(|_| WorkerRegistryError::CorruptState)?;
                response.duplicate = true;
                transaction.commit().await?;
                return Ok(response);
            }
            return Err(WorkerRegistryError::StaleSequence);
        }
        if request.sequence != sequence as u64 + 1 {
            return Err(WorkerRegistryError::StaleSequence);
        }
        if previous_status == WorkerLifecycleStatus::Stopped {
            return Err(WorkerRegistryError::StaleGeneration);
        }

        let new_status = WorkerLifecycleStatus::from(request.status);
        if !valid_worker_transition(previous_status, new_status) {
            return Err(WorkerRegistryError::InvalidTransition);
        }
        let (last_heartbeat_at, lease_expires_at, server_time): (
            DateTime<Utc>,
            DateTime<Utc>,
            DateTime<Utc>,
        ) = sqlx::query_as(
            "UPDATE worker_registrations SET heartbeat_sequence = $2, lifecycle_status = $3, last_heartbeat_at = clock_timestamp(), lease_expires_at = clock_timestamp() + ($4 * interval '1 second'), event_sequence = event_sequence + CASE WHEN lifecycle_status <> $3 THEN 1 ELSE 0 END, last_heartbeat_request = $5, updated_at = clock_timestamp() WHERE worker_id = $1 RETURNING last_heartbeat_at, lease_expires_at, clock_timestamp()",
        )
        .bind(worker_id.as_uuid())
        .bind(request.sequence as i64)
        .bind(status_name(new_status))
        .bind(self.lease_duration.as_secs() as i64)
        .bind(&request_value)
        .fetch_one(&mut *transaction)
        .await?;
        let event_sequence: i64 = sqlx::query_scalar(
            "SELECT event_sequence FROM worker_registrations WHERE worker_id = $1",
        )
        .bind(worker_id.as_uuid())
        .fetch_one(&mut *transaction)
        .await?;
        let mut response = WorkerHeartbeatResponse {
            protocol_version: WorkerProtocolVersion::V1,
            worker_id,
            instance_id: request.instance_id,
            registration_generation: request.registration_generation,
            sequence: request.sequence,
            duplicate: false,
            status: new_status,
            last_heartbeat_at,
            lease_expires_at,
            server_time,
        };
        if previous_status != new_status {
            insert_lifecycle_event(
                &mut transaction,
                worker_id.as_uuid(),
                generation,
                event_sequence,
                match new_status {
                    WorkerLifecycleStatus::Active => "worker.heartbeat_activated",
                    WorkerLifecycleStatus::Draining => "worker.draining",
                    WorkerLifecycleStatus::Stopped => "worker.stopped",
                    _ => "worker.status_changed",
                },
                Some(previous_status),
                new_status,
            )
            .await?;
        }
        let response_value =
            serde_json::to_value(&response).map_err(|_| WorkerRegistryError::CorruptState)?;
        sqlx::query(
            "UPDATE worker_registrations SET last_heartbeat_response = $2 WHERE worker_id = $1",
        )
        .bind(worker_id.as_uuid())
        .bind(response_value)
        .execute(&mut *transaction)
        .await?;
        transaction.commit().await?;
        tracing::debug!(worker_id = %worker_id, generation, sequence = request.sequence, "worker heartbeat accepted");
        response.duplicate = false;
        Ok(response)
    }

    pub async fn get(&self, worker_id: WorkerId) -> Result<WorkerRecord, WorkerRegistryError> {
        let row = sqlx::query("SELECT workers.*, lifecycle_status = 'ACTIVE' AND lease_expires_at > clock_timestamp() AS available, (SELECT count(*) FROM workflow_steps AS steps WHERE steps.lease_owner = workers.worker_id AND steps.status = 'RUNNING' AND steps.lease_expires_at > clock_timestamp()) AS active_attempt_count FROM worker_registrations AS workers WHERE worker_id = $1")
            .bind(worker_id.as_uuid())
            .fetch_optional(&self.pool)
            .await?
            .ok_or(WorkerRegistryError::NotFound)?;
        map_worker_record(&row)
    }

    pub async fn list(
        &self,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<WorkerRecord>, WorkerRegistryError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit) || !(0..=MAX_PAGE_OFFSET).contains(&offset) {
            return Err(WorkerRegistryError::InvalidPagination);
        }
        let rows = sqlx::query(
            "SELECT workers.*, lifecycle_status = 'ACTIVE' AND lease_expires_at > clock_timestamp() AS available, (SELECT count(*) FROM workflow_steps AS steps WHERE steps.lease_owner = workers.worker_id AND steps.status = 'RUNNING' AND steps.lease_expires_at > clock_timestamp()) AS active_attempt_count FROM worker_registrations AS workers ORDER BY registered_at, worker_id LIMIT $1 OFFSET $2",
        )
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        rows.iter().map(map_worker_record).collect()
    }

    pub async fn counts(&self) -> Result<WorkerRegistryCounts, WorkerRegistryError> {
        let counts: (i64, i64, i64, i64, i64, i64) = sqlx::query_as(
            "WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS now) SELECT count(*)::BIGINT AS total, count(*) FILTER (WHERE lifecycle_status = 'REGISTERED' AND lease_expires_at > clock.now)::BIGINT AS registered, count(*) FILTER (WHERE lifecycle_status = 'ACTIVE' AND lease_expires_at > clock.now)::BIGINT AS active, count(*) FILTER (WHERE lifecycle_status = 'DRAINING' AND lease_expires_at > clock.now)::BIGINT AS draining, count(*) FILTER (WHERE lifecycle_status = 'EXPIRED' OR (lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING') AND lease_expires_at <= clock.now))::BIGINT AS expired, count(*) FILTER (WHERE lifecycle_status = 'STOPPED')::BIGINT AS stopped FROM worker_registrations CROSS JOIN clock",
        )
        .fetch_one(&self.pool)
        .await?;
        Ok(WorkerRegistryCounts {
            total: counts.0,
            registered: counts.1,
            active: counts.2,
            draining: counts.3,
            expired: counts.4,
            stopped: counts.5,
        })
    }

    pub async fn events(
        &self,
        worker_id: WorkerId,
        limit: i64,
        offset: i64,
    ) -> Result<Vec<WorkerLifecycleEvent>, WorkerRegistryError> {
        if !(1..=MAX_PAGE_SIZE).contains(&limit) || !(0..=MAX_PAGE_OFFSET).contains(&offset) {
            return Err(WorkerRegistryError::InvalidPagination);
        }
        let rows = sqlx::query(
            "SELECT worker_id, event_sequence, registration_generation, event_type, previous_status, new_status, occurred_at FROM worker_lifecycle_events WHERE worker_id = $1 ORDER BY event_sequence LIMIT $2 OFFSET $3",
        )
        .bind(worker_id.as_uuid())
        .bind(limit)
        .bind(offset)
        .fetch_all(&self.pool)
        .await?;
        rows.iter().map(map_worker_event).collect()
    }

    pub async fn expire_due(&self) -> Result<usize, WorkerRegistryError> {
        let mut transaction = self.pool.begin().await?;
        let rows = sqlx::query(
            "SELECT worker_id, registration_generation, lifecycle_status, event_sequence FROM worker_registrations WHERE lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING') AND lease_expires_at <= clock_timestamp() ORDER BY lease_expires_at, worker_id LIMIT $1 FOR UPDATE SKIP LOCKED",
        )
        .bind(EXPIRATION_BATCH_SIZE)
        .fetch_all(&mut *transaction)
        .await?;
        for row in &rows {
            let worker_id: Uuid = row.try_get("worker_id")?;
            let generation: i64 = row.try_get("registration_generation")?;
            let previous = parse_status(row.try_get::<String, _>("lifecycle_status")?.as_str())?;
            let event_sequence: i64 = row.try_get::<i64, _>("event_sequence")? + 1;
            let changed = sqlx::query(
                "UPDATE worker_registrations SET lifecycle_status = 'EXPIRED', event_sequence = $2, updated_at = clock_timestamp() WHERE worker_id = $1 AND lease_expires_at <= clock_timestamp() AND lifecycle_status IN ('REGISTERED', 'ACTIVE', 'DRAINING')",
            )
            .bind(worker_id)
            .bind(event_sequence)
            .execute(&mut *transaction)
            .await?
            .rows_affected();
            if changed == 1 {
                insert_lifecycle_event(
                    &mut transaction,
                    worker_id,
                    generation,
                    event_sequence,
                    "worker.lease_expired",
                    Some(previous),
                    WorkerLifecycleStatus::Expired,
                )
                .await?;
            }
        }
        transaction.commit().await?;
        let count = rows.len();
        if count > 0 {
            tracing::warn!(expired_workers = count, "worker registrations expired");
        }
        Ok(count)
    }

    fn registration_response(
        &self,
        worker_id: WorkerId,
        instance_id: WorkerInstanceId,
        generation: i64,
        status: WorkerLifecycleStatus,
        server_time: DateTime<Utc>,
        lease_expires_at: DateTime<Utc>,
    ) -> WorkerRegistrationResponse {
        WorkerRegistrationResponse {
            protocol_version: WorkerProtocolVersion::V1,
            worker_id,
            instance_id,
            registration_generation: generation as u64,
            heartbeat_interval_ms: self.heartbeat_interval.as_millis() as u64,
            lease_duration_ms: self.lease_duration.as_millis() as u64,
            server_time,
            lease_expires_at,
            status,
        }
    }
}

pub async fn run_expiration_scanner(
    registry: WorkerRegistry,
    scan_interval: Duration,
    mut shutdown: watch::Receiver<bool>,
) {
    let mut interval = interval_at(Instant::now() + scan_interval, scan_interval);
    interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            _ = interval.tick() => {
                match registry.expire_due().await {
                    Ok(_) => {}
                    Err(error) => tracing::error!(error = %error, "worker expiration scan failed; next scan remains scheduled"),
                }
            }
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    break;
                }
            }
        }
    }
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum WorkerRegistryError {
    #[error("worker was not found")]
    NotFound,
    #[error("worker registration conflicts with the current generation")]
    RegistrationConflict,
    #[error("worker re-registration payload changed within one process generation")]
    RegistrationPayloadConflict,
    #[error("worker generation is stale")]
    StaleGeneration,
    #[error("heartbeat sequence is stale or conflicting")]
    StaleSequence,
    #[error("worker request is invalid")]
    InvalidRequest,
    #[error("worker metadata exceeds supported limits")]
    MetadataTooLarge,
    #[error("worker pagination parameters are invalid")]
    InvalidPagination,
    #[error("worker lifecycle transition is invalid")]
    InvalidTransition,
    #[error("worker registration generation is exhausted")]
    GenerationExhausted,
    #[error("persisted worker data is invalid")]
    CorruptState,
    #[error("worker registry database operation failed")]
    Database,
}

impl From<sqlx::Error> for WorkerRegistryError {
    fn from(_: sqlx::Error) -> Self {
        Self::Database
    }
}

fn status_name(status: WorkerLifecycleStatus) -> &'static str {
    match status {
        WorkerLifecycleStatus::Registered => "REGISTERED",
        WorkerLifecycleStatus::Active => "ACTIVE",
        WorkerLifecycleStatus::Draining => "DRAINING",
        WorkerLifecycleStatus::Expired => "EXPIRED",
        WorkerLifecycleStatus::Stopped => "STOPPED",
    }
}

fn valid_worker_transition(previous: WorkerLifecycleStatus, next: WorkerLifecycleStatus) -> bool {
    match previous {
        WorkerLifecycleStatus::Registered => matches!(
            next,
            WorkerLifecycleStatus::Active
                | WorkerLifecycleStatus::Draining
                | WorkerLifecycleStatus::Stopped
        ),
        WorkerLifecycleStatus::Active => matches!(
            next,
            WorkerLifecycleStatus::Active
                | WorkerLifecycleStatus::Draining
                | WorkerLifecycleStatus::Stopped
        ),
        WorkerLifecycleStatus::Draining => matches!(
            next,
            WorkerLifecycleStatus::Draining | WorkerLifecycleStatus::Stopped
        ),
        WorkerLifecycleStatus::Expired | WorkerLifecycleStatus::Stopped => false,
    }
}

fn parse_status(value: &str) -> Result<WorkerLifecycleStatus, WorkerRegistryError> {
    match value {
        "REGISTERED" => Ok(WorkerLifecycleStatus::Registered),
        "ACTIVE" => Ok(WorkerLifecycleStatus::Active),
        "DRAINING" => Ok(WorkerLifecycleStatus::Draining),
        "EXPIRED" => Ok(WorkerLifecycleStatus::Expired),
        "STOPPED" => Ok(WorkerLifecycleStatus::Stopped),
        _ => Err(WorkerRegistryError::CorruptState),
    }
}

struct LifecycleTransition<'a> {
    worker_id: Uuid,
    generation: i64,
    event_sequence: i64,
    event_type: &'a str,
    previous: WorkerLifecycleStatus,
    next: WorkerLifecycleStatus,
    metadata: Value,
}

async fn set_lifecycle(
    transaction: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    transition: LifecycleTransition<'_>,
) -> Result<(), WorkerRegistryError> {
    sqlx::query(
        "UPDATE worker_registrations SET lifecycle_status = $2, event_sequence = $3, updated_at = clock_timestamp() WHERE worker_id = $1",
    )
    .bind(transition.worker_id)
    .bind(status_name(transition.next))
    .bind(transition.event_sequence)
    .execute(&mut **transaction)
    .await?;
    sqlx::query(
        "INSERT INTO worker_lifecycle_events (worker_id, event_sequence, registration_generation, event_type, previous_status, new_status, metadata) VALUES ($1, $2, $3, $4, $5, $6, $7)",
    )
    .bind(transition.worker_id)
    .bind(transition.event_sequence)
    .bind(transition.generation)
    .bind(transition.event_type)
    .bind(status_name(transition.previous))
    .bind(status_name(transition.next))
    .bind(transition.metadata)
    .execute(&mut **transaction)
    .await?;
    Ok(())
}

async fn insert_lifecycle_event(
    transaction: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    worker_id: Uuid,
    generation: i64,
    event_sequence: i64,
    event_type: &str,
    previous: Option<WorkerLifecycleStatus>,
    next: WorkerLifecycleStatus,
) -> Result<(), WorkerRegistryError> {
    sqlx::query(
        "INSERT INTO worker_lifecycle_events (worker_id, event_sequence, registration_generation, event_type, previous_status, new_status) VALUES ($1, $2, $3, $4, $5, $6)",
    )
    .bind(worker_id)
    .bind(event_sequence)
    .bind(generation)
    .bind(event_type)
    .bind(previous.map(status_name))
    .bind(status_name(next))
    .execute(&mut **transaction)
    .await?;
    Ok(())
}

fn map_worker_record(row: &PgRow) -> Result<WorkerRecord, WorkerRegistryError> {
    let capabilities: Value = row.try_get("capabilities")?;
    let capabilities =
        serde_json::from_value(capabilities).map_err(|_| WorkerRegistryError::CorruptState)?;
    let metadata: Option<Value> = row.try_get("metadata")?;
    let generation: i64 = row.try_get("registration_generation")?;
    let heartbeat_sequence: i64 = row.try_get("heartbeat_sequence")?;
    let protocol_version: String = row.try_get("protocol_version")?;
    Ok(WorkerRecord {
        worker_id: WorkerId::from_uuid(row.try_get("worker_id")?),
        instance_id: WorkerInstanceId::from_uuid(row.try_get("instance_id")?),
        protocol_version: protocol_version
            .parse()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        runtime_version: row.try_get("runtime_version")?,
        capabilities,
        registration_generation: generation
            .try_into()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        heartbeat_sequence: heartbeat_sequence
            .try_into()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        active_attempt_count: row
            .try_get::<i64, _>("active_attempt_count")?
            .try_into()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        status: parse_status(row.try_get::<String, _>("lifecycle_status")?.as_str())?,
        available: row.try_get("available")?,
        registered_at: row.try_get("registered_at")?,
        last_heartbeat_at: row.try_get("last_heartbeat_at")?,
        lease_expires_at: row.try_get("lease_expires_at")?,
        metadata,
    })
}

fn map_worker_event(row: &PgRow) -> Result<WorkerLifecycleEvent, WorkerRegistryError> {
    let generation: i64 = row.try_get("registration_generation")?;
    let event_sequence: i64 = row.try_get("event_sequence")?;
    let previous: Option<String> = row.try_get("previous_status")?;
    Ok(WorkerLifecycleEvent {
        worker_id: WorkerId::from_uuid(row.try_get("worker_id")?),
        event_sequence: event_sequence
            .try_into()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        registration_generation: generation
            .try_into()
            .map_err(|_| WorkerRegistryError::CorruptState)?,
        event_type: row.try_get("event_type")?,
        previous_status: previous.as_deref().map(parse_status).transpose()?,
        new_status: parse_status(row.try_get::<String, _>("new_status")?.as_str())?,
        occurred_at: row.try_get("occurred_at")?,
    })
}

fn validate_json_size(value: &Value, maximum: usize) -> Result<(), WorkerRegistryError> {
    let size = serde_json::to_vec(value)
        .map_err(|_| WorkerRegistryError::InvalidRequest)?
        .len();
    if size > maximum {
        return Err(WorkerRegistryError::MetadataTooLarge);
    }
    Ok(())
}

fn validate_json_depth(value: &Value, depth: usize) -> Result<(), WorkerRegistryError> {
    if depth > MAX_METADATA_DEPTH {
        return Err(WorkerRegistryError::InvalidRequest);
    }
    match value {
        Value::Object(object) => object
            .values()
            .try_for_each(|value| validate_json_depth(value, depth + 1)),
        Value::Array(values) => values
            .iter()
            .try_for_each(|value| validate_json_depth(value, depth + 1)),
        _ => Ok(()),
    }
}
