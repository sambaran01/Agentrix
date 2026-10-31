//! Short-lived, loopback Studio sessions layered over the existing M7 operator token.
//! Session cookies are HttpOnly and only a digest of the cookie token is retained.

use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use axum::http::{HeaderMap, header::COOKIE};
use chrono::{DateTime, Utc};
use ring::rand::{SecureRandom, SystemRandom};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use zeroize::Zeroizing;

use crate::operator_auth::AuthenticatedOperator;

pub const COOKIE_NAME: &str = "agentrix_provider_session";
pub const SESSION_TTL: Duration = Duration::from_secs(30 * 60);

#[derive(Clone, Default)]
pub struct ProviderSessionStore(Arc<Mutex<HashMap<[u8; 32], Session>>>);

#[derive(Clone)]
struct Session {
    operator: AuthenticatedOperator,
    csrf_token: Zeroizing<String>,
    csrf_digest: [u8; 32],
    expires_at: Instant,
    expires_at_utc: DateTime<Utc>,
}

#[derive(Clone)]
pub struct SessionIdentity {
    pub operator: AuthenticatedOperator,
    token_digest: [u8; 32],
    csrf_digest: [u8; 32],
    pub expires_at_utc: DateTime<Utc>,
}

impl ProviderSessionStore {
    pub fn new() -> Self {
        Self(Arc::new(Mutex::new(HashMap::new())))
    }

    pub fn issue(
        &self,
        operator: AuthenticatedOperator,
    ) -> Option<(String, String, DateTime<Utc>)> {
        let token = random_hex()?;
        let csrf = random_hex()?;
        let token_digest: [u8; 32] = Sha256::digest(token.as_bytes()).into();
        let csrf_digest: [u8; 32] = Sha256::digest(csrf.as_bytes()).into();
        let expires_at = Instant::now().checked_add(SESSION_TTL)?;
        let expires_at_utc = Utc::now() + chrono::Duration::from_std(SESSION_TTL).ok()?;
        let mut sessions = self.0.lock().ok()?;
        sessions.retain(|_, session| session.expires_at > Instant::now());
        sessions.insert(
            token_digest,
            Session {
                operator,
                csrf_token: Zeroizing::new(csrf.clone()),
                csrf_digest,
                expires_at,
                expires_at_utc,
            },
        );
        Some((token, csrf, expires_at_utc))
    }

    pub fn authenticate(&self, headers: &HeaderMap) -> Option<SessionIdentity> {
        let token = cookie_value(headers)?;
        let token_digest: [u8; 32] = Sha256::digest(token.as_bytes()).into();
        let mut sessions = self.0.lock().ok()?;
        sessions.retain(|_, session| session.expires_at > Instant::now());
        let session = sessions.get(&token_digest)?;
        Some(SessionIdentity {
            operator: session.operator,
            token_digest,
            csrf_digest: session.csrf_digest,
            expires_at_utc: session.expires_at_utc,
        })
    }

    pub fn csrf_for(&self, identity: &SessionIdentity) -> Option<String> {
        let sessions = self.0.lock().ok()?;
        let session = sessions.get(&identity.token_digest)?;
        if session.expires_at <= Instant::now() {
            return None;
        }
        Some(session.csrf_token.to_string())
    }

    pub fn validate_csrf(headers: &HeaderMap, identity: &SessionIdentity) -> bool {
        let mut values = headers.get_all("x-agentrix-csrf").iter();
        let Some(value) = values.next() else {
            return false;
        };
        if values.next().is_some() {
            return false;
        }
        let Ok(value) = value.to_str() else {
            return false;
        };
        if value.len() != 64 || !value.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return false;
        }
        let digest: [u8; 32] = Sha256::digest(value.as_bytes()).into();
        identity.csrf_digest.ct_eq(&digest).unwrap_u8() == 1
    }

    pub fn revoke(&self, identity: &SessionIdentity) -> bool {
        self.0
            .lock()
            .is_ok_and(|mut sessions| sessions.remove(&identity.token_digest).is_some())
    }
}

fn cookie_value(headers: &HeaderMap) -> Option<String> {
    let mut found = None;
    for header in headers.get_all(COOKIE).iter() {
        let value = header.to_str().ok()?;
        for cookie in value.split(';').map(str::trim) {
            let Some((name, token)) = cookie.split_once('=') else {
                continue;
            };
            if name == COOKIE_NAME {
                if found.is_some()
                    || token.len() != 64
                    || !token.bytes().all(|byte| byte.is_ascii_hexdigit())
                {
                    return None;
                }
                found = Some(token.to_owned());
            }
        }
    }
    found
}

fn random_hex() -> Option<String> {
    let mut bytes = [0_u8; 32];
    SystemRandom::new().fill(&mut bytes).ok()?;
    Some(hex(&bytes))
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut encoded = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        encoded.push(DIGITS[(byte >> 4) as usize] as char);
        encoded.push(DIGITS[(byte & 0x0f) as usize] as char);
    }
    encoded
}

#[cfg(test)]
mod tests {
    use axum::http::{HeaderMap, HeaderValue};
    use uuid::Uuid;

    use crate::operator_auth::AuthenticatedOperator;

    use super::{COOKIE_NAME, ProviderSessionStore};

    fn operator() -> AuthenticatedOperator {
        AuthenticatedOperator {
            credential_id: Uuid::new_v4(),
            generation: 1,
        }
    }

    #[test]
    fn sessions_are_cookie_scoped_and_require_csrf_for_mutations() {
        let store = ProviderSessionStore::new();
        let owner = operator();
        let (cookie, csrf, _) = store.issue(owner).unwrap();
        let mut headers = HeaderMap::new();
        headers.insert(
            "cookie",
            HeaderValue::from_str(&format!("{COOKIE_NAME}={cookie}")).unwrap(),
        );
        let identity = store.authenticate(&headers).unwrap();
        assert_eq!(identity.operator, owner);
        assert!(!ProviderSessionStore::validate_csrf(&headers, &identity));
        headers.insert("x-agentrix-csrf", HeaderValue::from_str(&csrf).unwrap());
        assert!(ProviderSessionStore::validate_csrf(&headers, &identity));
        assert!(store.revoke(&identity));
        assert!(store.authenticate(&headers).is_none());
    }

    #[test]
    fn malformed_and_ambiguous_session_cookies_are_rejected() {
        let store = ProviderSessionStore::new();
        let mut headers = HeaderMap::new();
        headers.insert(
            "cookie",
            HeaderValue::from_static("agentrix_provider_session=bad"),
        );
        assert!(store.authenticate(&headers).is_none());
        headers.insert("cookie", HeaderValue::from_static("agentrix_provider_session=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; agentrix_provider_session=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"));
        assert!(store.authenticate(&headers).is_none());
    }
}
