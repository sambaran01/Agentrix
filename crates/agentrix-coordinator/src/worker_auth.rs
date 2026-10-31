use std::{collections::HashMap, fmt};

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

/// Authenticated identity selected by a dedicated worker token, or `None` for
/// the backward-compatible shared worker-group credential.
#[derive(Clone)]
pub struct AuthenticatedWorker {
    worker_id: Option<uuid::Uuid>,
    credential: WorkerCredential,
}

impl AuthenticatedWorker {
    pub const fn worker_id(&self) -> Option<uuid::Uuid> {
        self.worker_id
    }

    pub const fn fingerprint(&self) -> [u8; 32] {
        self.credential.fingerprint()
    }

    pub(crate) const fn envelope_key(&self) -> &[u8; 32] {
        self.credential.envelope_key()
    }

    pub fn authorizes(&self, worker_id: uuid::Uuid) -> bool {
        self.worker_id.is_none_or(|bound| bound == worker_id)
    }

    pub fn has_dedicated_identity(&self, worker_id: uuid::Uuid) -> bool {
        self.worker_id == Some(worker_id)
    }
}

/// Supports legacy shared auth while allowing deployments to bind a unique
/// bearer token and AEAD envelope key to every worker ID.
#[derive(Clone, Default)]
pub struct WorkerAuthentication {
    shared: Option<WorkerCredential>,
    per_worker: HashMap<uuid::Uuid, WorkerCredential>,
}

impl WorkerAuthentication {
    pub fn new(
        shared: Option<WorkerCredential>,
        per_worker: HashMap<uuid::Uuid, WorkerCredential>,
    ) -> Self {
        Self { shared, per_worker }
    }

    pub fn is_configured(&self) -> bool {
        self.shared.is_some() || !self.per_worker.is_empty()
    }

    pub fn primary_fingerprint(&self) -> Option<[u8; 32]> {
        self.shared
            .as_ref()
            .map(WorkerCredential::fingerprint)
            .or_else(|| {
                self.per_worker
                    .values()
                    .next()
                    .map(WorkerCredential::fingerprint)
            })
    }

    pub fn authenticate(&self, headers: &HeaderMap) -> Option<AuthenticatedWorker> {
        if !self.per_worker.is_empty() {
            let mut matched = None;
            for (worker_id, credential) in &self.per_worker {
                if credential.verify_headers(headers) {
                    matched = Some((*worker_id, credential.clone()));
                }
            }
            return matched.map(|(worker_id, credential)| AuthenticatedWorker {
                worker_id: Some(worker_id),
                credential,
            });
        }
        self.shared
            .as_ref()
            .filter(|credential| credential.verify_headers(headers))
            .cloned()
            .map(|credential| AuthenticatedWorker {
                worker_id: None,
                credential,
            })
    }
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

#[cfg(test)]
mod tests {
    use super::{WorkerAuthentication, WorkerCredential};
    use axum::http::{HeaderMap, HeaderValue, header::AUTHORIZATION};
    use std::collections::HashMap;
    use uuid::Uuid;

    fn headers(token: &str) -> HeaderMap {
        let mut headers = HeaderMap::new();
        headers.insert(
            AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );
        headers
    }

    #[test]
    fn dedicated_tokens_bind_worker_id_and_envelope_key() {
        let worker_a = Uuid::new_v4();
        let worker_b = Uuid::new_v4();
        let token_a = "worker-a-token-with-sufficient-entropy-0123456789";
        let token_b = "worker-b-token-with-sufficient-entropy-0123456789";
        let authentication = WorkerAuthentication::new(
            None,
            HashMap::from([
                (worker_a, WorkerCredential::from_token(token_a)),
                (worker_b, WorkerCredential::from_token(token_b)),
            ]),
        );

        let identity_a = authentication.authenticate(&headers(token_a)).unwrap();
        let identity_b = authentication.authenticate(&headers(token_b)).unwrap();
        assert_eq!(identity_a.worker_id(), Some(worker_a));
        assert_eq!(identity_b.worker_id(), Some(worker_b));
        assert!(identity_a.authorizes(worker_a));
        assert!(!identity_a.authorizes(worker_b));
        assert!(!identity_b.authorizes(worker_a));
        assert_ne!(identity_a.fingerprint(), identity_b.fingerprint());
        assert_ne!(identity_a.envelope_key(), identity_b.envelope_key());
    }

    #[test]
    fn legacy_group_token_does_not_claim_a_dedicated_worker_identity() {
        let token = "legacy-group-token-with-sufficient-entropy-0123456789";
        let authentication =
            WorkerAuthentication::new(Some(WorkerCredential::from_token(token)), HashMap::new());
        let identity = authentication.authenticate(&headers(token)).unwrap();
        let worker = Uuid::new_v4();
        assert!(identity.authorizes(worker));
        assert!(!identity.has_dedicated_identity(worker));
    }
}
