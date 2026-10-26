//! Strict, deterministic workflow policy contracts for M7.
//!
//! Policies are data-only exact handler matches. They do not execute code or
//! inspect arbitrary request expressions. A policy snapshot is validated
//! before persistence and its content is included in approval fingerprints.

use std::collections::HashSet;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use thiserror::Error;
use uuid::Uuid;

pub const POLICY_SCHEMA_VERSION: u32 = 1;
pub const MAX_POLICY_ID_BYTES: usize = 64;
pub const MAX_POLICY_RULES: usize = 128;
pub const MAX_POLICY_BYTES: usize = 32 * 1024;
const MAX_HANDLER_ID_BYTES: usize = 64;

/// A deterministic decision applied to a registered operation.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum PolicyDecision {
    Allow,
    Deny,
    RequireApproval,
}

/// One exact handler identity match in a workflow policy.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct PolicyRule {
    pub handler_id: String,
    pub decision: PolicyDecision,
}

/// Immutable versioned policy data attached to a workflow definition.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct WorkflowPolicy {
    pub schema_version: u32,
    pub policy_id: String,
    /// Caller-managed immutable policy revision, starting at one.
    pub version: u32,
    pub default_decision: PolicyDecision,
    pub rules: Vec<PolicyRule>,
}

impl WorkflowPolicy {
    /// Reject unsupported versions, unbounded or malformed identifiers, and
    /// ambiguous duplicate exact matches.
    pub fn validate(&self) -> Result<(), PolicyError> {
        if self.schema_version != POLICY_SCHEMA_VERSION {
            return Err(PolicyError::UnsupportedSchemaVersion);
        }
        if !valid_identifier(&self.policy_id, MAX_POLICY_ID_BYTES) {
            return Err(PolicyError::InvalidPolicyId);
        }
        if self.version == 0 || self.version > i32::MAX as u32 {
            return Err(PolicyError::InvalidPolicyVersion);
        }
        if self.rules.len() > MAX_POLICY_RULES {
            return Err(PolicyError::TooManyRules);
        }

        let mut handler_ids = HashSet::with_capacity(self.rules.len());
        for rule in &self.rules {
            if !valid_identifier(&rule.handler_id, MAX_HANDLER_ID_BYTES) {
                return Err(PolicyError::InvalidHandlerId);
            }
            if !handler_ids.insert(rule.handler_id.as_str()) {
                return Err(PolicyError::DuplicateHandlerRule);
            }
        }

        let canonical = self.canonicalized();
        let encoded = serde_json::to_vec(&canonical).map_err(|_| PolicyError::Serialization)?;
        if encoded.len() > MAX_POLICY_BYTES {
            return Err(PolicyError::PolicyTooLarge);
        }
        Ok(())
    }

    /// Resolve a handler by exact identifier, using the explicit policy
    /// default when it has no exact match (including an absent handler ID).
    /// Call [`Self::validate`] before evaluating untrusted policy data.
    pub fn decision_for_handler(&self, handler_id: Option<&str>) -> PolicyDecision {
        handler_id
            .and_then(|id| self.rules.iter().find(|rule| rule.handler_id == id))
            .map_or(self.default_decision, |rule| rule.decision)
    }

    /// Hash the normalized policy representation with a versioned domain
    /// prefix. Rule order has no precedence, so it is normalized by handler ID.
    pub fn fingerprint(&self) -> Result<[u8; 32], PolicyError> {
        self.validate()?;
        let encoded =
            serde_json::to_vec(&self.canonicalized()).map_err(|_| PolicyError::Serialization)?;
        let mut hasher = Sha256::new();
        hasher.update(b"agentrix:workflow-policy:fingerprint:v1\0");
        hasher.update(encoded);
        Ok(hasher.finalize().into())
    }

    fn canonicalized(&self) -> CanonicalPolicy<'_> {
        let mut rules: Vec<_> = self.rules.iter().collect();
        rules.sort_by(|left, right| left.handler_id.cmp(&right.handler_id));
        CanonicalPolicy {
            schema_version: self.schema_version,
            policy_id: &self.policy_id,
            version: self.version,
            default_decision: self.default_decision,
            rules,
        }
    }
}

/// Compute the stable authorization binding from persisted operation fields.
/// The caller must supply effective input from PostgreSQL (use JSON `null` if
/// the persisted input is absent), never a payload copied from a worker claim.
pub fn operation_fingerprint(
    workflow_id: Uuid,
    step_id: Uuid,
    operation_key: Uuid,
    handler_id: Option<&str>,
    effective_input: &Value,
    policy: &WorkflowPolicy,
) -> Result<[u8; 32], PolicyError> {
    let policy_fingerprint = policy.fingerprint()?;
    let binding = OperationBinding {
        binding_version: 1,
        workflow_id,
        step_id,
        operation_key,
        handler_id,
        effective_input,
        schema_version: policy.schema_version,
        policy_id: &policy.policy_id,
        policy_version: policy.version,
        policy_fingerprint,
    };
    let encoded = serde_json::to_vec(&binding).map_err(|_| PolicyError::Serialization)?;
    let mut hasher = Sha256::new();
    hasher.update(b"agentrix:workflow-operation-authorization:v1\0");
    hasher.update(encoded);
    Ok(hasher.finalize().into())
}

#[derive(Serialize)]
struct CanonicalPolicy<'a> {
    schema_version: u32,
    policy_id: &'a str,
    version: u32,
    default_decision: PolicyDecision,
    rules: Vec<&'a PolicyRule>,
}

#[derive(Serialize)]
struct OperationBinding<'a> {
    binding_version: u32,
    workflow_id: Uuid,
    step_id: Uuid,
    operation_key: Uuid,
    handler_id: Option<&'a str>,
    effective_input: &'a Value,
    schema_version: u32,
    policy_id: &'a str,
    policy_version: u32,
    policy_fingerprint: [u8; 32],
}

fn valid_identifier(value: &str, max_bytes: usize) -> bool {
    let bytes = value.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= max_bytes
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes
            .iter()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"._-".contains(byte))
}

#[derive(Clone, Copy, Debug, Error, Eq, PartialEq)]
pub enum PolicyError {
    #[error("unsupported policy schema version")]
    UnsupportedSchemaVersion,
    #[error("invalid policy identifier")]
    InvalidPolicyId,
    #[error("invalid policy version")]
    InvalidPolicyVersion,
    #[error("policy has too many rules")]
    TooManyRules,
    #[error("invalid handler identifier")]
    InvalidHandlerId,
    #[error("policy contains duplicate handler rules")]
    DuplicateHandlerRule,
    #[error("policy exceeds the maximum encoded size")]
    PolicyTooLarge,
    #[error("could not encode policy fingerprint")]
    Serialization,
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn policy() -> WorkflowPolicy {
        WorkflowPolicy {
            schema_version: POLICY_SCHEMA_VERSION,
            policy_id: "local-ops".to_owned(),
            version: 1,
            default_decision: PolicyDecision::Deny,
            rules: vec![PolicyRule {
                handler_id: "payment.refund".to_owned(),
                decision: PolicyDecision::RequireApproval,
            }],
        }
    }

    #[test]
    fn policy_uses_exact_matches_and_explicit_default() {
        let policy = policy();
        policy.validate().unwrap();
        assert_eq!(
            policy.decision_for_handler(Some("payment.refund")),
            PolicyDecision::RequireApproval
        );
        assert_eq!(
            policy.decision_for_handler(Some("payment.refund.extra")),
            PolicyDecision::Deny
        );
        assert_eq!(policy.decision_for_handler(None), PolicyDecision::Deny);
    }

    #[test]
    fn malformed_or_ambiguous_policy_fails_closed() {
        let mut unsupported_schema = policy();
        unsupported_schema.schema_version = 2;
        assert_eq!(
            unsupported_schema.validate(),
            Err(PolicyError::UnsupportedSchemaVersion)
        );

        let mut invalid_version = policy();
        invalid_version.version = 0;
        assert_eq!(
            invalid_version.validate(),
            Err(PolicyError::InvalidPolicyVersion)
        );

        let mut version_outside_storage_range = policy();
        version_outside_storage_range.version = i32::MAX as u32 + 1;
        assert_eq!(
            version_outside_storage_range.validate(),
            Err(PolicyError::InvalidPolicyVersion)
        );

        let mut invalid_policy_id = policy();
        invalid_policy_id.policy_id = "../operator".to_owned();
        assert_eq!(
            invalid_policy_id.validate(),
            Err(PolicyError::InvalidPolicyId)
        );

        let mut duplicate_rule = policy();
        duplicate_rule.rules.push(duplicate_rule.rules[0].clone());
        assert_eq!(
            duplicate_rule.validate(),
            Err(PolicyError::DuplicateHandlerRule)
        );
    }

    #[test]
    fn deserialization_rejects_unknown_fields_and_invalid_decisions() {
        let unknown = json!({
            "schema_version": 1,
            "policy_id": "local-ops",
            "version": 1,
            "default_decision": "DENY",
            "rules": [],
            "expression": "true"
        });
        assert!(serde_json::from_value::<WorkflowPolicy>(unknown).is_err());

        let unknown_decision = json!({
            "schema_version": 1,
            "policy_id": "local-ops",
            "version": 1,
            "default_decision": "MAYBE",
            "rules": []
        });
        assert!(serde_json::from_value::<WorkflowPolicy>(unknown_decision).is_err());

        let rule_unknown = json!({
            "schema_version": 1,
            "policy_id": "local-ops",
            "version": 1,
            "default_decision": "DENY",
            "rules": [{"handler_id":"payment.refund", "decision":"ALLOW", "when":"true"}]
        });
        assert!(serde_json::from_value::<WorkflowPolicy>(rule_unknown).is_err());
    }

    #[test]
    fn policy_fingerprint_is_stable_across_rule_order_only() {
        let mut left = policy();
        left.rules.push(PolicyRule {
            handler_id: "json.identity".to_owned(),
            decision: PolicyDecision::Allow,
        });
        let mut right = left.clone();
        right.rules.reverse();
        assert_eq!(left.fingerprint().unwrap(), right.fingerprint().unwrap());

        right.version += 1;
        assert_ne!(left.fingerprint().unwrap(), right.fingerprint().unwrap());
    }

    #[test]
    fn operation_fingerprint_binds_all_identity_and_input_fields() {
        let workflow_id = Uuid::from_u128(1);
        let step_id = Uuid::from_u128(2);
        let operation_key = Uuid::from_u128(3);
        let input = json!({"amount": 50, "account": "acct-1"});
        let base = operation_fingerprint(
            workflow_id,
            step_id,
            operation_key,
            Some("payment.refund"),
            &input,
            &policy(),
        )
        .unwrap();
        assert_eq!(
            base,
            operation_fingerprint(
                workflow_id,
                step_id,
                operation_key,
                Some("payment.refund"),
                &json!({"account": "acct-1", "amount": 50}),
                &policy(),
            )
            .unwrap()
        );

        assert_ne!(
            base,
            operation_fingerprint(
                workflow_id,
                step_id,
                operation_key,
                Some("payment.refund"),
                &json!({"amount": 51, "account": "acct-1"}),
                &policy(),
            )
            .unwrap()
        );
        assert_ne!(
            base,
            operation_fingerprint(
                workflow_id,
                step_id,
                Uuid::from_u128(4),
                Some("payment.refund"),
                &input,
                &policy(),
            )
            .unwrap()
        );
    }
}
