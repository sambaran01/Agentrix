use std::{collections::HashSet, str::FromStr};

use serde::{Deserialize, Deserializer, Serialize, de::Error as _};
use thiserror::Error;

use crate::StepId;

const MAX_ATTEMPTS: u16 = 10;
const MIN_DELAY_MS: u64 = 50;
const MAX_DELAY_MS: u64 = 300_000;
const MAX_MULTIPLIER_MILLI: u16 = 10_000;
const MAX_JITTER_PERCENT: u8 = 50;

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ExecutionErrorCategory {
    Transient,
    RateLimited,
    Timeout,
    Unavailable,
    Permanent,
    Validation,
}

impl ExecutionErrorCategory {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Transient => "TRANSIENT",
            Self::RateLimited => "RATE_LIMITED",
            Self::Timeout => "TIMEOUT",
            Self::Unavailable => "UNAVAILABLE",
            Self::Permanent => "PERMANENT",
            Self::Validation => "VALIDATION",
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum AttemptOutcomeCategory {
    NotInvoked,
    KnownNoEffect,
    Ambiguous,
    ConfirmedApplied,
    ConfirmedNotApplied,
    LeaseExpired,
    DatabaseUnavailable,
    Cancelled,
}

impl AttemptOutcomeCategory {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NotInvoked => "NOT_INVOKED",
            Self::KnownNoEffect => "KNOWN_NO_EFFECT",
            Self::Ambiguous => "AMBIGUOUS",
            Self::ConfirmedApplied => "CONFIRMED_APPLIED",
            Self::ConfirmedNotApplied => "CONFIRMED_NOT_APPLIED",
            Self::LeaseExpired => "LEASE_EXPIRED",
            Self::DatabaseUnavailable => "DATABASE_UNAVAILABLE",
            Self::Cancelled => "CANCELLED",
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum RetryDecision {
    NotRetryable,
    Scheduled,
    Exhausted,
    BlockedAmbiguous,
    CompletedFromEvidence,
}

impl RetryDecision {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NotRetryable => "NOT_RETRYABLE",
            Self::Scheduled => "SCHEDULED",
            Self::Exhausted => "EXHAUSTED",
            Self::BlockedAmbiguous => "BLOCKED_AMBIGUOUS",
            Self::CompletedFromEvidence => "COMPLETED_FROM_EVIDENCE",
        }
    }
}

#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum HandlerRetrySafety {
    #[default]
    NonRepeatable,
    Pure,
    ProviderIdempotent,
    Reconciliable,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ExternalOperationStatus {
    Declared,
    ConfirmedApplied,
    ConfirmedNotApplied,
    Unknown,
}

impl ExternalOperationStatus {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Declared => "DECLARED",
            Self::ConfirmedApplied => "CONFIRMED_APPLIED",
            Self::ConfirmedNotApplied => "CONFIRMED_NOT_APPLIED",
            Self::Unknown => "UNKNOWN",
        }
    }
}

macro_rules! impl_status_from_str {
    ($type:ty { $($name:literal => $variant:path),+ $(,)? }) => {
        impl FromStr for $type {
            type Err = InvalidRetryValue;

            fn from_str(value: &str) -> Result<Self, Self::Err> {
                match value {
                    $($name => Ok($variant),)+
                    _ => Err(InvalidRetryValue),
                }
            }
        }
    };
}

impl_status_from_str!(ExecutionErrorCategory {
    "TRANSIENT" => Self::Transient,
    "RATE_LIMITED" => Self::RateLimited,
    "TIMEOUT" => Self::Timeout,
    "UNAVAILABLE" => Self::Unavailable,
    "PERMANENT" => Self::Permanent,
    "VALIDATION" => Self::Validation,
});
impl_status_from_str!(AttemptOutcomeCategory {
    "NOT_INVOKED" => Self::NotInvoked,
    "KNOWN_NO_EFFECT" => Self::KnownNoEffect,
    "AMBIGUOUS" => Self::Ambiguous,
    "CONFIRMED_APPLIED" => Self::ConfirmedApplied,
    "CONFIRMED_NOT_APPLIED" => Self::ConfirmedNotApplied,
    "LEASE_EXPIRED" => Self::LeaseExpired,
    "DATABASE_UNAVAILABLE" => Self::DatabaseUnavailable,
    "CANCELLED" => Self::Cancelled,
});
impl_status_from_str!(RetryDecision {
    "NOT_RETRYABLE" => Self::NotRetryable,
    "SCHEDULED" => Self::Scheduled,
    "EXHAUSTED" => Self::Exhausted,
    "BLOCKED_AMBIGUOUS" => Self::BlockedAmbiguous,
    "COMPLETED_FROM_EVIDENCE" => Self::CompletedFromEvidence,
});
impl_status_from_str!(ExternalOperationStatus {
    "DECLARED" => Self::Declared,
    "CONFIRMED_APPLIED" => Self::ConfirmedApplied,
    "CONFIRMED_NOT_APPLIED" => Self::ConfirmedNotApplied,
    "UNKNOWN" => Self::Unknown,
});

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct RetryPolicy {
    pub max_attempts: u16,
    pub initial_delay_ms: u64,
    pub max_delay_ms: u64,
    pub backoff_multiplier_milli: u16,
    pub jitter_percent: u8,
    pub retryable_error_categories: Vec<ExecutionErrorCategory>,
    #[serde(default)]
    pub handler_safety: HandlerRetrySafety,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RetryPolicyWire {
    max_attempts: u16,
    initial_delay_ms: u64,
    max_delay_ms: u64,
    backoff_multiplier_milli: u16,
    jitter_percent: u8,
    retryable_error_categories: Vec<ExecutionErrorCategory>,
    #[serde(default)]
    handler_safety: HandlerRetrySafety,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            max_attempts: 3,
            initial_delay_ms: 1_000,
            max_delay_ms: 60_000,
            backoff_multiplier_milli: 2_000,
            jitter_percent: 0,
            retryable_error_categories: Vec::new(),
            handler_safety: HandlerRetrySafety::NonRepeatable,
        }
    }
}

impl RetryPolicy {
    pub fn validate(&self) -> Result<(), RetryPolicyError> {
        if !(1..=MAX_ATTEMPTS).contains(&self.max_attempts)
            || !(MIN_DELAY_MS..=MAX_DELAY_MS).contains(&self.initial_delay_ms)
            || !(self.initial_delay_ms..=MAX_DELAY_MS).contains(&self.max_delay_ms)
            || !(1_000..=MAX_MULTIPLIER_MILLI).contains(&self.backoff_multiplier_milli)
            || self.jitter_percent > MAX_JITTER_PERCENT
        {
            return Err(RetryPolicyError::Invalid);
        }
        let mut categories = HashSet::with_capacity(self.retryable_error_categories.len());
        if self
            .retryable_error_categories
            .iter()
            .any(|category| !categories.insert(*category))
        {
            return Err(RetryPolicyError::DuplicateCategory);
        }
        Ok(())
    }

    pub fn allows(&self, category: ExecutionErrorCategory) -> bool {
        self.retryable_error_categories.contains(&category)
    }

    pub fn delay_after_attempt(&self, attempt_number: u16, step_id: StepId) -> Option<u64> {
        if self.validate().is_err() || attempt_number == 0 || attempt_number >= self.max_attempts {
            return None;
        }

        let mut delay = u128::from(self.initial_delay_ms);
        for _ in 1..attempt_number {
            delay = delay
                .saturating_mul(u128::from(self.backoff_multiplier_milli))
                .saturating_add(999)
                / 1_000;
            if delay >= u128::from(self.max_delay_ms) {
                delay = u128::from(self.max_delay_ms);
                break;
            }
        }

        let base = u64::try_from(delay.min(u128::from(self.max_delay_ms))).ok()?;
        let jitter_limit = base.saturating_mul(u64::from(self.jitter_percent)) / 100;
        if jitter_limit == 0 {
            return Some(base);
        }

        let mut seed = 0xcbf29ce484222325_u64;
        for byte in step_id
            .as_uuid()
            .as_bytes()
            .iter()
            .copied()
            .chain(attempt_number.to_le_bytes())
        {
            seed ^= u64::from(byte);
            seed = seed.wrapping_mul(0x100000001b3);
        }
        let spread = jitter_limit.saturating_mul(2).saturating_add(1);
        let offset = (seed % spread) as i64 - jitter_limit as i64;
        let jittered = (i128::from(base) + i128::from(offset))
            .clamp(i128::from(MIN_DELAY_MS), i128::from(self.max_delay_ms));
        u64::try_from(jittered).ok()
    }
}

impl<'de> Deserialize<'de> for RetryPolicy {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let wire = RetryPolicyWire::deserialize(deserializer)?;
        let policy = Self {
            max_attempts: wire.max_attempts,
            initial_delay_ms: wire.initial_delay_ms,
            max_delay_ms: wire.max_delay_ms,
            backoff_multiplier_milli: wire.backoff_multiplier_milli,
            jitter_percent: wire.jitter_percent,
            retryable_error_categories: wire.retryable_error_categories,
            handler_safety: wire.handler_safety,
        };
        policy.validate().map_err(D::Error::custom)?;
        Ok(policy)
    }
}

#[derive(Clone, Copy, Debug, Error, PartialEq, Eq)]
pub enum RetryPolicyError {
    #[error("retry policy values are outside the supported bounds")]
    Invalid,
    #[error("retry policy contains a duplicate error category")]
    DuplicateCategory,
}

#[derive(Clone, Copy, Debug, Error, PartialEq, Eq)]
#[error("invalid persisted retry or operation value")]
pub struct InvalidRetryValue;
