use std::fmt;

use axum::http::{HeaderMap, header::AUTHORIZATION};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;

const MAX_TOKEN_BYTES: usize = 4_096;
const BEARER_PREFIX_BYTES: usize = "Bearer ".len();
const MAX_AUTHORIZATION_BYTES: usize = MAX_TOKEN_BYTES + BEARER_PREFIX_BYTES;

#[derive(Clone, PartialEq, Eq)]
pub struct WorkerCredential {
    digest: [u8; 32],
    envelope_key: [u8; 32],
}

impl WorkerCredential {
    pub fn from_token(token: &str) -> Self {
        let mut envelope_hasher = Sha256::new();
        envelope_hasher.update(b"agentrix:worker-envelope:v1\0");
        envelope_hasher.update(token.as_bytes());
        Self {
            digest: Sha256::digest(token.as_bytes()).into(),
            envelope_key: envelope_hasher.finalize().into(),
        }
    }

    pub(crate) const fn envelope_key(&self) -> &[u8; 32] {
        &self.envelope_key
    }

    pub fn verify_headers(&self, headers: &HeaderMap) -> bool {
        let mut values = headers.get_all(AUTHORIZATION).iter();
        let Some(value) = values.next() else {
            return false;
        };
        if values.next().is_some() {
            return false;
        }
        let Ok(value) = value.to_str() else {
            return false;
        };
        if value.len() > MAX_AUTHORIZATION_BYTES {
            return false;
        }
        let Some(token) = value.strip_prefix("Bearer ") else {
            return false;
        };
        if token.is_empty() || token.bytes().any(|byte| byte.is_ascii_whitespace()) {
            return false;
        }

        let supplied: [u8; 32] = Sha256::digest(token.as_bytes()).into();
        self.digest.ct_eq(&supplied).unwrap_u8() == 1
    }

    pub const fn fingerprint(&self) -> [u8; 32] {
        self.digest
    }
}

impl fmt::Debug for WorkerCredential {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("WorkerCredential([REDACTED])")
    }
}
