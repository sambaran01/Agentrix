#![forbid(unsafe_code)]

use std::{fmt, str::FromStr};

use serde::{Deserialize, Deserializer, Serialize, de::Error as _};
use thiserror::Error;
use uuid::Uuid;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum CoreError {
    #[error("{identifier_type} must be a lowercase, hyphenated UUID")]
    InvalidIdentifier { identifier_type: &'static str },
}

pub mod retry;
pub mod workflow;
pub mod workflow_graph;

macro_rules! define_identifier {
    ($identifier:ident, $identifier_type:literal) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
        #[serde(transparent)]
        pub struct $identifier(Uuid);

        impl $identifier {
            pub fn new() -> Self {
                Self(Uuid::new_v4())
            }

            pub const fn from_uuid(value: Uuid) -> Self {
                Self(value)
            }

            pub const fn as_uuid(self) -> Uuid {
                self.0
            }
        }

        impl Default for $identifier {
            fn default() -> Self {
                Self::new()
            }
        }

        impl fmt::Display for $identifier {
            fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                write!(formatter, "{}", self.0.hyphenated())
            }
        }

        impl FromStr for $identifier {
            type Err = CoreError;

            fn from_str(value: &str) -> Result<Self, Self::Err> {
                let parsed = Uuid::parse_str(value).map_err(|_| CoreError::InvalidIdentifier {
                    identifier_type: $identifier_type,
                })?;

                if parsed.hyphenated().to_string() != value {
                    return Err(CoreError::InvalidIdentifier {
                        identifier_type: $identifier_type,
                    });
                }

                Ok(Self(parsed))
            }
        }

        impl<'de> Deserialize<'de> for $identifier {
            fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
            where
                D: Deserializer<'de>,
            {
                let value = String::deserialize(deserializer)?;
                value.parse().map_err(D::Error::custom)
            }
        }
    };
}

define_identifier!(WorkflowId, "workflow identifier");
define_identifier!(RunId, "run identifier");
define_identifier!(StepId, "step identifier");
define_identifier!(WorkerId, "worker identifier");
