# M11.1 Inference Architecture

## Current boundary and state

The Rust coordinator owns workflow/run state, lease claims, attempt fencing,
M7 policy checks, and PostgreSQL persistence. Redis is only a wake-up channel.
The Python worker authenticates to the coordinator with the configured worker
credential and claims one task at a time. The Python provider adapters are
managed SDK code; the durable worker does not currently construct them.

The provider vault is coordinator-owned. `provider_credentials` binds AES-256-GCM
ciphertext to a local operator credential ID and provider ID. The master key is
loaded from `AGENTRIX_CREDENTIAL_MASTER_KEY`, outside PostgreSQL. Studio receives
only credential metadata. Operator identity comes from a bearer credential or
an HttpOnly session validated against the persisted operator authority; it is
not supplied by workflow JSON.

Typed dataflow v1 is opt-in. The coordinator resolves references to immutable
workflow input or completed direct-dependency output while claiming an attempt.
Resolved input belongs to that run/attempt and retains the existing 1 MiB and
64-level limits. Legacy values retain literal semantics.

## M11.1 target trust boundary

New workflow submissions bind an immutable `owner_credential_id` from the
authenticated operator context. Ownerless historical runs remain ownerless and
are not backfilled. BYOK inference is rejected for them. A worker credential
identifies a trusted worker group; the coordinator still verifies worker ID,
registration generation, active run/step/attempt, lease expiry, fencing token,
credential reference, provider match, and run/credential owner match before
authorizing an attempt-scoped use.

If a worker needs secret bytes, the coordinator-to-worker channel must be
authenticated and protect the bytes in transit. A loopback HTTP deployment
cannot rely on TLS; it must use a short-lived application-layer AEAD envelope
whose associated data binds run, step, attempt, worker generation, fencing
token, credential ID, and provider. The envelope key is a separate secret
outside PostgreSQL, shared only by coordinator and trusted workers. Plaintext
exists only in process memory for the provider call and is zeroized where the
runtime permits. No generic secret retrieval route is acceptable.

## External inference state machine

Inference is non-repeatable unless a provider documents and Agentrix verifies a
strong idempotency contract. A PostgreSQL commit cannot be atomic with a remote
provider response, so exactly-once inference is not claimed.

```text
PREPARED -> DISPATCH_RESERVED -> DISPATCHED -> SUCCEEDED
                                      |           \
                                      |            -> FAILED_CONFIRMED
                                      -> OUTCOME_UNKNOWN
PREPARED -> CANCELLED_BEFORE_DISPATCH
```

Admission (live-call policy, provider budget, M7 authorization, current lease,
and credential ownership) occurs before dispatch reservation. The durable
reservation is committed before sending the request. Any crash, lease loss, or
timeout after dispatch may have begun becomes `OUTCOME_UNKNOWN`; the coordinator
must not automatically issue another paid request. A response is recorded
sanitized and durably before the step succeeds or releases dependencies.
Explicit recovery decisions are audited and must distinguish confirmed result
from authorization to make a new request.

The deterministic local provider uses the same handler registration and worker
execution path, but does not access credentials or networks and is not evidence
of live provider behavior. Strict replay must consume recordings and must never
resolve credentials or call providers.

## Compatibility and acceptance state

Owner columns are nullable for historical runs. Ownerless legacy runs retain
their existing execution semantics but cannot use credentials or be promoted
to an authenticated owner. New authenticated submissions retain the existing
workflow JSON, handler IDs, dependency edges, dataflow version, retry contract,
and M7 policy snapshot. Schema changes are forward-only SQLx migrations.

This document describes the target M11.1 contract. In this revision the
authenticated owner-binding and database foundations are implemented;
credential delivery, inference state transitions, and worker dispatch are not.
Evidence and limitations are tracked separately in `M11_1_RUNTIME_ACCEPTANCE.md`,
`M11_1_SECURITY_ACCEPTANCE.md`, and `M11_1_BROWSER_ACCEPTANCE.md`; no behavior is
accepted solely because it is specified here.
