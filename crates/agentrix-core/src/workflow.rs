use std::{fmt, str::FromStr};

use serde::{Deserialize, Serialize};
use thiserror::Error;

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum WorkflowStatus {
    Pending,
    Running,
    NeedsAttention,
    Completed,
    Failed,
    Cancelled,
}

impl WorkflowStatus {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "PENDING",
            Self::Running => "RUNNING",
            Self::NeedsAttention => "NEEDS_ATTENTION",
            Self::Completed => "COMPLETED",
            Self::Failed => "FAILED",
            Self::Cancelled => "CANCELLED",
        }
    }

    pub const fn is_terminal(self) -> bool {
        matches!(self, Self::Completed | Self::Failed | Self::Cancelled)
    }

    pub fn transition_to(self, requested: Self) -> Result<TransitionOutcome, TransitionError> {
        validate_transition("workflow", self.as_str(), requested.as_str())
    }
}

impl fmt::Display for WorkflowStatus {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

impl FromStr for WorkflowStatus {
    type Err = InvalidWorkflowStatus;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "PENDING" => Ok(Self::Pending),
            "RUNNING" => Ok(Self::Running),
            "NEEDS_ATTENTION" => Ok(Self::NeedsAttention),
            "COMPLETED" => Ok(Self::Completed),
            "FAILED" => Ok(Self::Failed),
            "CANCELLED" => Ok(Self::Cancelled),
            _ => Err(InvalidWorkflowStatus),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum StepStatus {
    Pending,
    WaitingApproval,
    Running,
    RetryWait,
    NeedsAttention,
    Completed,
    Failed,
    Cancelled,
}

impl StepStatus {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "PENDING",
            Self::WaitingApproval => "WAITING_APPROVAL",
            Self::Running => "RUNNING",
            Self::RetryWait => "RETRY_WAIT",
            Self::NeedsAttention => "NEEDS_ATTENTION",
            Self::Completed => "COMPLETED",
            Self::Failed => "FAILED",
            Self::Cancelled => "CANCELLED",
        }
    }

    pub const fn is_terminal(self) -> bool {
        matches!(self, Self::Completed | Self::Failed | Self::Cancelled)
    }

    pub fn transition_to(self, requested: Self) -> Result<TransitionOutcome, TransitionError> {
        validate_transition("step", self.as_str(), requested.as_str())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum AttemptStatus {
    Running,
    Succeeded,
    Failed,
    Abandoned,
    Cancelled,
    TimedOut,
    Ambiguous,
}

impl AttemptStatus {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Running => "RUNNING",
            Self::Succeeded => "SUCCEEDED",
            Self::Failed => "FAILED",
            Self::Abandoned => "ABANDONED",
            Self::Cancelled => "CANCELLED",
            Self::TimedOut => "TIMED_OUT",
            Self::Ambiguous => "AMBIGUOUS",
        }
    }

    pub const fn is_terminal(self) -> bool {
        !matches!(self, Self::Running)
    }

    pub fn transition_to(self, requested: Self) -> Result<TransitionOutcome, TransitionError> {
        if self == requested {
            return Ok(TransitionOutcome::Unchanged);
        }
        if self == Self::Running && requested.is_terminal() {
            return Ok(TransitionOutcome::Changed);
        }
        Err(TransitionError {
            entity: "attempt",
            current: self.as_str(),
            requested: requested.as_str(),
        })
    }
}

impl fmt::Display for AttemptStatus {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

impl FromStr for AttemptStatus {
    type Err = InvalidAttemptStatus;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "RUNNING" => Ok(Self::Running),
            "SUCCEEDED" => Ok(Self::Succeeded),
            "FAILED" => Ok(Self::Failed),
            "ABANDONED" => Ok(Self::Abandoned),
            "CANCELLED" => Ok(Self::Cancelled),
            "TIMED_OUT" => Ok(Self::TimedOut),
            "AMBIGUOUS" => Ok(Self::Ambiguous),
            _ => Err(InvalidAttemptStatus),
        }
    }
}

impl fmt::Display for StepStatus {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

impl FromStr for StepStatus {
    type Err = InvalidStepStatus;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value {
            "PENDING" => Ok(Self::Pending),
            "WAITING_APPROVAL" => Ok(Self::WaitingApproval),
            "RUNNING" => Ok(Self::Running),
            "RETRY_WAIT" => Ok(Self::RetryWait),
            "NEEDS_ATTENTION" => Ok(Self::NeedsAttention),
            "COMPLETED" => Ok(Self::Completed),
            "FAILED" => Ok(Self::Failed),
            "CANCELLED" => Ok(Self::Cancelled),
            _ => Err(InvalidStepStatus),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TransitionOutcome {
    Changed,
    Unchanged,
}

#[derive(Debug, Error, PartialEq, Eq)]
#[error("invalid {entity} transition from {current} to {requested}")]
pub struct TransitionError {
    entity: &'static str,
    current: &'static str,
    requested: &'static str,
}

#[derive(Debug, Error, PartialEq, Eq)]
#[error("invalid workflow status")]
pub struct InvalidWorkflowStatus;

#[derive(Debug, Error, PartialEq, Eq)]
#[error("invalid step status")]
pub struct InvalidStepStatus;

#[derive(Debug, Error, PartialEq, Eq)]
#[error("invalid attempt status")]
pub struct InvalidAttemptStatus;

fn validate_transition(
    entity: &'static str,
    current: &'static str,
    requested: &'static str,
) -> Result<TransitionOutcome, TransitionError> {
    if current == requested {
        return Ok(TransitionOutcome::Unchanged);
    }

    let allowed = if entity == "workflow" {
        matches!(
            (current, requested),
            ("PENDING", "RUNNING" | "CANCELLED")
                | (
                    "RUNNING",
                    "COMPLETED" | "FAILED" | "CANCELLED" | "NEEDS_ATTENTION"
                )
                | (
                    "NEEDS_ATTENTION",
                    "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED"
                )
        )
    } else {
        matches!(
            (current, requested),
            ("PENDING", "RUNNING" | "WAITING_APPROVAL" | "CANCELLED")
                | (
                    "WAITING_APPROVAL",
                    "PENDING" | "NEEDS_ATTENTION" | "CANCELLED"
                )
                | (
                    "RUNNING",
                    "COMPLETED" | "FAILED" | "CANCELLED" | "RETRY_WAIT" | "NEEDS_ATTENTION"
                )
                | (
                    "RETRY_WAIT",
                    "RUNNING" | "FAILED" | "CANCELLED" | "NEEDS_ATTENTION"
                )
                | (
                    "NEEDS_ATTENTION",
                    "COMPLETED" | "RETRY_WAIT" | "RUNNING" | "FAILED" | "CANCELLED"
                )
        )
    };

    if allowed {
        Ok(TransitionOutcome::Changed)
    } else {
        Err(TransitionError {
            entity,
            current,
            requested,
        })
    }
}
