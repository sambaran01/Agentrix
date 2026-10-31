"""Attempt-bound credential envelope validation and decryption for workers.

The envelope key is derived from the worker bearer token, so every worker that
shares that token belongs to the same cryptographic trust group. Coordinator
authorization must scope envelope issuance to authenticated worker assignments;
use distinct tokens when workers should not share credential trust.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .protocol import CredentialEnvelope, TaskAssignment

_PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
_MAX_SECRET_BYTES = 4096


@dataclass(slots=True)
class ResolvedProviderCredential:
    """Short-lived secret handle; representation always omits secret material."""

    credential_id: UUID
    provider_id: str
    model_id: str
    _secret: bytearray = field(repr=False)

    @property
    def is_cleared(self) -> bool:
        return not self._secret or not any(self._secret)

    def reveal_api_key(self) -> str:
        if self.is_cleared:
            raise RuntimeError("provider credential has been cleared")
        return self._secret.decode("ascii")

    def clear(self) -> None:
        for index in range(len(self._secret)):
            self._secret[index] = 0
        self._secret.clear()

    def __repr__(self) -> str:
        return (
            "ResolvedProviderCredential("
            f"credential_id={self.credential_id!r}, provider_id={self.provider_id!r}, "
            f"model_id={self.model_id!r}, secret=<redacted>)"
        )


def expected_associated_data(
    assignment: TaskAssignment, *, credential_id: UUID, provider_id: str
) -> str:
    """Build the authenticated context exclusively from trusted assignment fields."""

    return (
        "agentrix:worker-credential:v1:"
        f"{assignment.worker_id}:{assignment.registration_generation}:"
        f"{assignment.workflow_id}:{assignment.step_id}:{assignment.attempt_id}:"
        f"{assignment.fencing_token}:{credential_id}:{provider_id}"
    )


def decrypt_credential_envelope(
    envelope: CredentialEnvelope,
    *,
    assignment: TaskAssignment,
    worker_token: str,
) -> ResolvedProviderCredential:
    """Resolve an encrypted credential only for the exact assigned attempt."""

    step_input = assignment.input
    if not isinstance(step_input, dict):
        raise ValueError("provider credential could not be resolved")
    credential_id_raw = step_input.get("credential_id")
    provider_id = step_input.get("provider_id")
    model_id = step_input.get("model_id")
    try:
        if (
            not isinstance(credential_id_raw, str)
            or str(UUID(credential_id_raw)) != credential_id_raw
        ):
            raise ValueError
        credential_id = UUID(credential_id_raw)
    except ValueError:
        raise ValueError("provider credential could not be resolved") from None
    if (
        not isinstance(provider_id, str)
        or not _PROVIDER_ID.fullmatch(provider_id)
        or not isinstance(model_id, str)
        or not _MODEL_ID.fullmatch(model_id)
        or envelope.credential_id != credential_id
        or envelope.provider_id != provider_id
        or envelope.model_id != model_id
    ):
        raise ValueError("provider credential does not match this attempt")
    expected_aad = expected_associated_data(
        assignment, credential_id=credential_id, provider_id=provider_id
    )
    if envelope.associated_data != expected_aad:
        raise ValueError("provider credential does not match this attempt")
    if not isinstance(worker_token, str) or not worker_token:
        raise ValueError("provider credential could not be resolved")
    try:
        key_material = hashlib.sha256(
            b"agentrix:worker-envelope:v1\0" + worker_token.encode("ascii")
        ).digest()
        plaintext = AESGCM(key_material).decrypt(
            bytes.fromhex(envelope.nonce_hex),
            bytes.fromhex(envelope.ciphertext_hex),
            expected_aad.encode("ascii"),
        )
        if (
            not plaintext
            or len(plaintext) > _MAX_SECRET_BYTES
            or any(byte < 0x21 or byte > 0x7E for byte in plaintext)
        ):
            raise ValueError
        return ResolvedProviderCredential(
            credential_id=credential_id,
            provider_id=provider_id,
            model_id=model_id,
            _secret=bytearray(plaintext),
        )
    except (InvalidTag, ValueError, UnicodeEncodeError):
        raise ValueError("provider credential could not be resolved") from None
