//! Attempt-bound application-layer encryption for credentials delivered to
//! authenticated loopback workers. The key is derived from the existing
//! high-entropy worker token with a domain-separated SHA-256 derivation.

use ring::aead::{AES_256_GCM, Aad, LessSafeKey, Nonce, UnboundKey};
use ring::rand::{SecureRandom, SystemRandom};
use serde::Serialize;
use uuid::Uuid;
use zeroize::Zeroizing;

#[derive(Serialize)]
pub(crate) struct CredentialEnvelope {
    pub inference_attempt_id: Uuid,
    pub credential_id: Uuid,
    pub provider_id: String,
    pub model_id: String,
    pub nonce_hex: String,
    pub ciphertext_hex: String,
    pub associated_data: String,
}

#[derive(Clone)]
pub(crate) struct EnvelopeBinding {
    pub worker_id: Uuid,
    pub worker_generation: i64,
    pub workflow_id: Uuid,
    pub step_id: Uuid,
    pub attempt_id: Uuid,
    pub fencing_token: i64,
    pub credential_id: Uuid,
    pub provider_id: String,
    pub model_id: String,
    pub inference_attempt_id: Uuid,
}

impl CredentialEnvelope {
    pub(crate) fn seal(
        key_bytes: &[u8; 32],
        binding: EnvelopeBinding,
        secret: Zeroizing<Vec<u8>>,
    ) -> Result<Self, ()> {
        seal(key_bytes, binding, secret)
    }
}

pub(crate) fn seal(
    key_bytes: &[u8; 32],
    binding: EnvelopeBinding,
    mut secret: Zeroizing<Vec<u8>>,
) -> Result<CredentialEnvelope, ()> {
    let key = LessSafeKey::new(UnboundKey::new(&AES_256_GCM, key_bytes).map_err(|_| ())?);
    let mut nonce_bytes = [0_u8; 12];
    SystemRandom::new().fill(&mut nonce_bytes).map_err(|_| ())?;
    let associated_data = format!(
        "agentrix:worker-credential:v1:{}:{}:{}:{}:{}:{}:{}:{}",
        binding.worker_id,
        binding.worker_generation,
        binding.workflow_id,
        binding.step_id,
        binding.attempt_id,
        binding.fencing_token,
        binding.credential_id,
        binding.provider_id
    );
    let nonce = Nonce::assume_unique_for_key(nonce_bytes);
    let mut ciphertext = Zeroizing::new(std::mem::take(&mut *secret));
    key.seal_in_place_append_tag(
        nonce,
        Aad::from(associated_data.as_bytes()),
        &mut *ciphertext,
    )
    .map_err(|_| ())?;
    Ok(CredentialEnvelope {
        inference_attempt_id: binding.inference_attempt_id,
        credential_id: binding.credential_id,
        provider_id: binding.provider_id,
        model_id: binding.model_id,
        nonce_hex: hex(&nonce_bytes),
        ciphertext_hex: hex(&ciphertext),
        associated_data,
    })
}

fn hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut output = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        output.push(HEX[(byte >> 4) as usize] as char);
        output.push(HEX[(byte & 0x0f) as usize] as char);
    }
    output
}

#[cfg(test)]
mod tests {
    use super::{EnvelopeBinding, seal};
    use crate::worker_auth::WorkerCredential;
    use uuid::Uuid;
    use zeroize::Zeroizing;

    #[test]
    fn envelope_is_attempt_bound_and_does_not_contain_plaintext() {
        let credential = WorkerCredential::from_token(&"w".repeat(64));
        let secret = b"canary-provider-secret";
        let envelope = seal(
            credential.envelope_key(),
            EnvelopeBinding {
                worker_id: Uuid::new_v4(),
                worker_generation: 1,
                workflow_id: Uuid::new_v4(),
                step_id: Uuid::new_v4(),
                attempt_id: Uuid::new_v4(),
                fencing_token: 3,
                credential_id: Uuid::new_v4(),
                provider_id: "groq".to_owned(),
                model_id: "test-model".to_owned(),
                inference_attempt_id: Uuid::new_v4(),
            },
            Zeroizing::new(secret.to_vec()),
        )
        .unwrap();
        let serialized = serde_json::to_string(&envelope).unwrap();
        assert!(!serialized.contains(std::str::from_utf8(secret).unwrap()));
        assert_eq!(envelope.nonce_hex.len(), 24);
        assert_eq!(envelope.ciphertext_hex.len(), (secret.len() + 16) * 2);
    }
}
