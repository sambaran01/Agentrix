from __future__ import annotations

import hashlib
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agentrix.worker.credentials import (
    ResolvedProviderCredential,
    decrypt_credential_envelope,
)
from agentrix.worker.protocol import (
    CredentialEnvelope,
    InferenceCompletionRequest,
    InferenceLifecycleRequest,
    TaskAssignment,
    WorkerCredentialRequest,
    WorkerCredentialResponse,
)

_WORKER_ID = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a4")
_WORKFLOW_ID = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a5")
_STEP_ID = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a6")
_ATTEMPT_ID = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a7")
_CREDENTIAL_ID = UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a8")
_TOKEN = "local-worker-token-with-at-least-thirty-two-characters"
_MODEL_ID = "openai/gpt-oss-120b"
_PROVIDER_ID = "groq"


def _assignment(*, fencing_token: int = 17) -> TaskAssignment:
    return TaskAssignment.model_validate(
        {
            "protocol_version": "worker-protocol/v1",
            "worker_id": str(_WORKER_ID),
            "registration_generation": 3,
            "workflow_id": str(_WORKFLOW_ID),
            "step_id": str(_STEP_ID),
            "attempt_id": str(_ATTEMPT_ID),
            "attempt_number": 1,
            "handler_id": "python.agentrix.llm_model_call",
            "input": {
                "credential_id": str(_CREDENTIAL_ID),
                "provider_id": _PROVIDER_ID,
                "model_id": _MODEL_ID,
            },
            "operation_id": str(UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a9")),
            "fencing_token": fencing_token,
            "lease_expires_at": "2026-10-31T10:00:30Z",
            "execution_deadline_at": "2026-10-31T10:01:00Z",
            "execution_timeout_ms": 30_000,
            "retry_policy": {
                "max_attempts": 1,
                "initial_delay_ms": 50,
                "max_delay_ms": 50,
                "backoff_multiplier_milli": 1000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
                "handler_safety": "NON_REPEATABLE",
            },
        }
    )


def _aad(assignment: TaskAssignment) -> str:
    return (
        "agentrix:worker-credential:v1:"
        f"{assignment.worker_id}:{assignment.registration_generation}:"
        f"{assignment.workflow_id}:{assignment.step_id}:{assignment.attempt_id}:"
        f"{assignment.fencing_token}:{_CREDENTIAL_ID}:{_PROVIDER_ID}"
    )


def _envelope(
    assignment: TaskAssignment,
    *,
    token: str = _TOKEN,
    plaintext: bytes = b"synthetic-provider-key",
    associated_data: str | None = None,
) -> CredentialEnvelope:
    key = hashlib.sha256(b"agentrix:worker-envelope:v1\0" + token.encode()).digest()
    nonce = bytes(range(12))
    aad = _aad(assignment) if associated_data is None else associated_data
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad.encode())
    return CredentialEnvelope(
        credential_id=_CREDENTIAL_ID,
        provider_id=_PROVIDER_ID,
        model_id=_MODEL_ID,
        nonce_hex=nonce.hex(),
        ciphertext_hex=ciphertext.hex(),
        associated_data=aad,
    )


def test_decrypts_only_for_the_exact_live_attempt_and_redacts_secret_repr() -> None:
    assignment = _assignment()
    credential = decrypt_credential_envelope(
        _envelope(assignment), assignment=assignment, worker_token=_TOKEN
    )
    assert isinstance(credential, ResolvedProviderCredential)
    assert credential.provider_id == "groq"
    assert credential.model_id == _MODEL_ID
    assert credential.credential_id == _CREDENTIAL_ID
    assert credential.reveal_api_key() == "synthetic-provider-key"
    assert "synthetic-provider-key" not in repr(credential)
    credential.clear()
    assert credential.is_cleared
    with pytest.raises(RuntimeError, match="cleared"):
        credential.reveal_api_key()


def test_wrong_worker_key_or_tampered_ciphertext_fails_closed() -> None:
    assignment = _assignment()
    envelope = _envelope(assignment)
    with pytest.raises(ValueError, match="could not be resolved"):
        decrypt_credential_envelope(
            envelope, assignment=assignment, worker_token="z" * 48
        )

    value = envelope.model_dump()
    ciphertext = bytes.fromhex(value["ciphertext_hex"])
    value["ciphertext_hex"] = (ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])).hex()
    tampered = CredentialEnvelope.model_validate(value)
    with pytest.raises(ValueError, match="could not be resolved"):
        decrypt_credential_envelope(
            tampered, assignment=assignment, worker_token=_TOKEN
        )


@pytest.mark.parametrize(
    "change",
    [
        {"fencing_token": 18},
        {"registration_generation": 4},
        {"worker_id": UUID("c0e5f34f-444f-4e85-b2b9-d31a433a1999")},
        {"attempt_id": UUID("c0e5f34f-444f-4e85-b2b9-d31a433a1998")},
    ],
)
def test_envelope_cannot_be_moved_to_another_attempt(change: dict[str, object]) -> None:
    assignment = _assignment()
    envelope = _envelope(assignment)
    stale = assignment.model_copy(update=change)
    with pytest.raises(ValueError, match="does not match this attempt"):
        decrypt_credential_envelope(envelope, assignment=stale, worker_token=_TOKEN)


def test_envelope_schema_is_exact_and_bounded() -> None:
    with pytest.raises(ValueError):
        CredentialEnvelope.model_validate(
            {
                "credential_id": str(_CREDENTIAL_ID),
                "provider_id": _PROVIDER_ID,
                "model_id": _MODEL_ID,
                "nonce_hex": "0" * 24,
                "ciphertext_hex": "0" * 64,
                "associated_data": _aad(_assignment()),
                "api_key": "must-not-be-accepted",
            }
        )


def test_effectful_registration_requires_nonrepeatable_safety() -> None:
    from agentrix.worker.registry import HandlerSafety
    from agentrix.worker.runtime import validate_handler_execution_contract

    assignment = _assignment()
    assert (
        validate_handler_execution_contract(HandlerSafety.EFFECTFUL, assignment) is None
    )
    pure_retry = assignment.model_copy(
        update={
            "retry_policy": assignment.retry_policy.model_copy(
                update={"handler_safety": "PURE"}
            )
        }
    )
    assert (
        validate_handler_execution_contract(HandlerSafety.EFFECTFUL, pure_retry)
        == "handler_safety_mismatch"
    )
    pure_assignment = assignment.model_copy(
        update={
            "retry_policy": assignment.retry_policy.model_copy(
                update={"handler_safety": "PURE"}
            )
        }
    )
    assert (
        validate_handler_execution_contract(HandlerSafety.PURE, pure_assignment) is None
    )


def test_worker_credential_and_inference_route_contracts_are_bound() -> None:
    assignment = _assignment()
    request = WorkerCredentialRequest(
        registration_generation=assignment.registration_generation,
        workflow_id=assignment.workflow_id,
        step_id=assignment.step_id,
        attempt_id=assignment.attempt_id,
        fencing_token=assignment.fencing_token,
        credential_id=_CREDENTIAL_ID,
        provider_id=_PROVIDER_ID,
        model_id=_MODEL_ID,
    )
    assert request.model_dump(mode="json") == {
        "registration_generation": 3,
        "workflow_id": str(_WORKFLOW_ID),
        "step_id": str(_STEP_ID),
        "attempt_id": str(_ATTEMPT_ID),
        "fencing_token": 17,
        "credential_id": str(_CREDENTIAL_ID),
        "provider_id": "groq",
        "model_id": _MODEL_ID,
    }
    lifecycle = InferenceLifecycleRequest(
        registration_generation=3,
        workflow_id=_WORKFLOW_ID,
        step_id=_STEP_ID,
        attempt_id=_ATTEMPT_ID,
        fencing_token=17,
        inference_attempt_id=UUID("c0e5f34f-444f-4e85-b2b9-d31a433a1997"),
    )
    completion = InferenceCompletionRequest(
        **lifecycle.model_dump(),
        request_id="req_test",
        input_tokens=3,
        output_tokens=4,
        reasoning_tokens=1,
        latency_ms=22,
        finish_reason="stop",
        result={"text": "safe"},
    )
    assert completion.reasoning_tokens == 1
    envelope = _envelope(assignment)
    response = WorkerCredentialResponse(
        **envelope.model_dump(),
        inference_attempt_id=UUID("c0e5f34f-444f-4e85-b2b9-d31a433a1997"),
    )
    assert response.envelope() == envelope
