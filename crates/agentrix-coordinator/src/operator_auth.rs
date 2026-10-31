use std::fmt::{self, Write as _};

use axum::http::{HeaderMap, header::AUTHORIZATION};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use uuid::Uuid;

const TOKEN_PREFIX: &str = "agx_op_v1_";
const TOKEN_HEX_BYTES: usize = 64;
const TOKEN_BYTES: usize = TOKEN_PREFIX.len() + TOKEN_HEX_BYTES;
const BEARER_PREFIX: &str = "Bearer ";
const VERIFIER_DOMAIN: &[u8] = b"agentrix:operator:v1\0";

/// A token plus the verifier material required to persist its authority.
///
/// The raw token is deliberately omitted from `Debug`. Callers can persist the
/// verifier first and consume the token only after the write succeeds.
pub struct GeneratedOperatorCredential {
    token: String,
    credential_id: Uuid,
    verifier: [u8; 32],
}

impl GeneratedOperatorCredential {
    pub fn generate() -> Self {
        // UUID v4 uses the operating system CSPRNG. Two independent values
        // provide 244 random bits after RFC 4122 version/variant bits are set.
        let first = Uuid::new_v4();
        let second = Uuid::new_v4();
        let mut token = String::with_capacity(TOKEN_BYTES);
        token.push_str(TOKEN_PREFIX);
        for byte in first.as_bytes().iter().chain(second.as_bytes()) {
            write!(&mut token, "{byte:02x}").expect("writing into String cannot fail");
        }
        let verifier = verifier_for_token(&token).expect("generated token has a valid format");

        Self {
            token,
            credential_id: Uuid::new_v4(),
            verifier,
        }
    }

    pub const fn credential_id(&self) -> Uuid {
        self.credential_id
    }

    pub const fn verifier(&self) -> [u8; 32] {
        self.verifier
    }

    /// Consume and reveal the token only after its verifier has been committed.
    pub fn into_token(self) -> String {
        self.token
    }
}

impl fmt::Debug for GeneratedOperatorCredential {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("GeneratedOperatorCredential")
            .field("token", &"[REDACTED]")
            .field("credential_id", &self.credential_id)
            .field("verifier", &"[REDACTED]")
            .finish()
    }
}

/// The persisted verifier loaded for a request. The bearer token is never
/// retained after verification.
#[derive(Clone, PartialEq, Eq)]
pub struct OperatorAuthority {
    credential_id: Uuid,
    verifier: [u8; 32],
    generation: i64,
}

impl OperatorAuthority {
    pub const fn new(credential_id: Uuid, verifier: [u8; 32], generation: i64) -> Self {
        Self {
            credential_id,
            verifier,
            generation,
        }
    }

    pub const fn credential_id(&self) -> Uuid {
        self.credential_id
    }

    pub const fn generation(&self) -> i64 {
        self.generation
    }

    /// Authenticate exactly one bounded versioned Bearer credential.
    pub fn authenticate(&self, headers: &HeaderMap) -> Option<AuthenticatedOperator> {
        let mut values = headers.get_all(AUTHORIZATION).iter();
        let value = values.next()?;
        if values.next().is_some() {
            return None;
        }
        let value = value.to_str().ok()?;
        if value.len() > BEARER_PREFIX.len() + TOKEN_BYTES {
            return None;
        }
        let token = value.strip_prefix(BEARER_PREFIX)?;
        let supplied = verifier_for_token(token)?;
        (self.verifier.ct_eq(&supplied).unwrap_u8() == 1).then_some(AuthenticatedOperator {
            credential_id: self.credential_id,
            generation: self.generation,
        })
    }
}

impl fmt::Debug for OperatorAuthority {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("OperatorAuthority")
            .field("credential_id", &self.credential_id)
            .field("verifier", &"[REDACTED]")
            .field("generation", &self.generation)
            .finish()
    }
}

/// Authenticated identity derived only from the matched persisted credential.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AuthenticatedOperator {
    pub credential_id: Uuid,
    pub generation: i64,
}

impl AuthenticatedOperator {
    pub const fn actor(self) -> &'static str {
        "local_operator"
    }
}

/// Return a domain-separated, fixed-size verifier for a well-formed token.
pub fn verifier_for_token(token: &str) -> Option<[u8; 32]> {
    if token.len() != TOKEN_BYTES || !token.starts_with(TOKEN_PREFIX) {
        return None;
    }
    let suffix = token.as_bytes().get(TOKEN_PREFIX.len()..)?;
    if suffix.len() != TOKEN_HEX_BYTES
        || !suffix
            .iter()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(byte))
    {
        return None;
    }

    let mut hasher = Sha256::new();
    hasher.update(VERIFIER_DOMAIN);
    hasher.update(token.as_bytes());
    Some(hasher.finalize().into())
}

#[cfg(test)]
mod tests {
    use axum::http::{HeaderMap, HeaderValue, header::AUTHORIZATION};

    use super::{
        AuthenticatedOperator, GeneratedOperatorCredential, OperatorAuthority, verifier_for_token,
    };

    #[test]
    fn generated_token_has_versioned_high_entropy_shape_and_redacted_debug() {
        let generated = GeneratedOperatorCredential::generate();
        let debug = format!("{generated:?}");
        assert!(debug.contains("[REDACTED]"));
        assert!(!debug.contains("agx_op_v1_"));

        let verifier = generated.verifier();
        let token = generated.into_token();
        assert_eq!(token.len(), "agx_op_v1_".len() + 64);
        assert!(token.strip_prefix("agx_op_v1_").is_some_and(|suffix| {
            suffix.len() == 64
                && suffix
                    .bytes()
                    .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        }));
        assert_eq!(verifier_for_token(&token), Some(verifier));
    }

    #[test]
    fn missing_malformed_worker_and_wrong_tokens_are_rejected() {
        let generated = GeneratedOperatorCredential::generate();
        let verifier = generated.verifier();
        let token = generated.into_token();
        let authority = OperatorAuthority::new(uuid::Uuid::new_v4(), verifier, 2);

        assert!(authority.authenticate(&HeaderMap::new()).is_none());
        for value in [
            "Basic abc",
            "Bearer ",
            "Bearer worker-token-that-is-long-enough-to-be-accepted-by-worker-auth",
            &format!("Bearer {}", token.to_uppercase()),
            &format!("Bearer {} ", token),
            &format!("Bearer {}{}", token, "0"),
        ] {
            let mut headers = HeaderMap::new();
            headers.insert(AUTHORIZATION, HeaderValue::from_str(value).unwrap());
            assert!(
                authority.authenticate(&headers).is_none(),
                "rejected credential was accepted"
            );
        }

        let other_token = GeneratedOperatorCredential::generate().into_token();
        let mut headers = HeaderMap::new();
        headers.insert(
            AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {other_token}")).unwrap(),
        );
        assert!(authority.authenticate(&headers).is_none());
    }

    #[test]
    fn duplicate_authorization_headers_are_rejected() {
        let generated = GeneratedOperatorCredential::generate();
        let verifier = generated.verifier();
        let token = generated.into_token();
        let authority = OperatorAuthority::new(uuid::Uuid::new_v4(), verifier, 1);
        let mut headers = HeaderMap::new();
        headers.append(
            AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );
        headers.append(AUTHORIZATION, HeaderValue::from_static("Bearer second"));
        assert!(authority.authenticate(&headers).is_none());
    }

    #[test]
    fn valid_token_returns_identity_from_authority_record() {
        let generated = GeneratedOperatorCredential::generate();
        let credential_id = generated.credential_id();
        let verifier = generated.verifier();
        let token = generated.into_token();
        let authority = OperatorAuthority::new(credential_id, verifier, 7);
        let mut headers = HeaderMap::new();
        headers.insert(
            AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );

        assert_eq!(
            authority.authenticate(&headers),
            Some(AuthenticatedOperator {
                credential_id,
                generation: 7,
            })
        );
        assert_eq!(
            authority.authenticate(&headers).unwrap().actor(),
            "local_operator"
        );
    }

    #[test]
    fn verifier_and_authority_debug_do_not_expose_token_material() {
        let generated = GeneratedOperatorCredential::generate();
        let credential_id = generated.credential_id();
        let verifier = generated.verifier();
        let token = generated.into_token();
        let authority = OperatorAuthority::new(credential_id, verifier, 1);
        let debug = format!("{authority:?}");
        assert!(debug.contains("[REDACTED]"));
        assert!(!debug.contains(&token));
        assert!(!debug.contains(&format!("{verifier:?}")));
    }

    #[test]
    fn invalid_token_shapes_do_not_produce_verifiers() {
        for token in [
            "",
            "agx_op_v2_0000000000000000000000000000000000000000000000000000000000000000",
            "agx_op_v1_000000000000000000000000000000000000000000000000000000000000000G",
        ] {
            assert!(verifier_for_token(token).is_none());
        }
    }
}
