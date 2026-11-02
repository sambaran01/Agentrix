"""Canonical safe artifacts for bounded Studio LLM-lab runs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

from pydantic import Field, ValidationError, field_validator, model_validator

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    contains_symlink_component,
    is_canonical_artifact_id,
)
from agentrix.recording.canonical import canonicalize_json_value, parse_canonical_json
from agentrix.studio.campaign_runner import CampaignInjectionResult
from agentrix.studio.contracts import StudioContract
from agentrix.studio.lab_contracts import (
    CampaignInjectionArtifact,
    RagLabArtifact,
)
from agentrix.studio.rag_lab import StudioRagEvidence

_MAX_ARTIFACT_BYTES = 1024 * 1024


class _CampaignEnvelope(StudioContract):
    artifact_schema_version: Literal[1] = 1
    artifact_id: str = Field(min_length=36, max_length=36)
    result_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    result: CampaignInjectionResult

    @field_validator("artifact_id")
    @classmethod
    def canonical_id(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("artifact ID must be a UUID")
        return value

    @model_validator(mode="after")
    def digest_matches(self) -> _CampaignEnvelope:
        if self.result_sha256 != _digest(self.result.model_dump(mode="json")):
            raise ValueError("campaign artifact integrity check failed")
        return self


class _RagEnvelope(StudioContract):
    artifact_schema_version: Literal[1] = 1
    artifact_id: str = Field(min_length=36, max_length=36)
    result_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    result: StudioRagEvidence

    @field_validator("artifact_id")
    @classmethod
    def canonical_id(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("artifact ID must be a UUID")
        return value

    @model_validator(mode="after")
    def digest_matches(self) -> _RagEnvelope:
        if self.result_sha256 != _digest(self.result.model_dump(mode="json")):
            raise ValueError("RAG lab artifact integrity check failed")
        return self


class LabArtifactReadError(ValueError):
    """Artifact is absent, malformed, unsafe, or tampered."""


class LabArtifactWriteError(Exception):
    """Artifact could not be atomically persisted."""


def write_campaign_artifact(
    result: CampaignInjectionResult, directory: str | Path
) -> CampaignInjectionArtifact:
    artifact_id = str(uuid4())
    try:
        envelope = _CampaignEnvelope(
            artifact_id=artifact_id,
            result_sha256=_digest(result.model_dump(mode="json")),
            result=result,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"), max_bytes=_MAX_ARTIFACT_BYTES
        ).encode("utf-8")
        atomic_write_json_artifact(
            Path(directory),
            artifact_id,
            "campaign.json",
            payload,
            temporary_prefix=".campaign-",
            label="Studio campaign artifact",
            check_root_symlink=True,
        )
        return CampaignInjectionArtifact(artifact_id=artifact_id, result=result)
    except (ArtifactPathError, OSError, TypeError, ValueError, RecursionError):
        raise LabArtifactWriteError(
            "Campaign result could not be persisted safely."
        ) from None


def read_campaign_artifact(
    artifact_id: str, directory: str | Path
) -> CampaignInjectionArtifact:
    envelope = _read_envelope(
        artifact_id, directory, "campaign.json", _CampaignEnvelope
    )
    return CampaignInjectionArtifact(
        artifact_id=envelope.artifact_id, result=envelope.result
    )


def write_rag_lab_artifact(
    result: StudioRagEvidence, directory: str | Path
) -> RagLabArtifact:
    artifact_id = str(uuid4())
    try:
        envelope = _RagEnvelope(
            artifact_id=artifact_id,
            result_sha256=_digest(result.model_dump(mode="json")),
            result=result,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"), max_bytes=_MAX_ARTIFACT_BYTES
        ).encode("utf-8")
        atomic_write_json_artifact(
            Path(directory),
            artifact_id,
            "rag_lab.json",
            payload,
            temporary_prefix=".rag-lab-",
            label="Studio RAG lab artifact",
            check_root_symlink=True,
        )
        return RagLabArtifact(artifact_id=artifact_id, result=result)
    except (ArtifactPathError, OSError, TypeError, ValueError, RecursionError):
        raise LabArtifactWriteError(
            "RAG lab result could not be persisted safely."
        ) from None


def read_rag_lab_artifact(artifact_id: str, directory: str | Path) -> RagLabArtifact:
    envelope = _read_envelope(artifact_id, directory, "rag_lab.json", _RagEnvelope)
    return RagLabArtifact(artifact_id=envelope.artifact_id, result=envelope.result)


def _read_envelope[T: _CampaignEnvelope | _RagEnvelope](
    artifact_id: str,
    directory: str | Path,
    filename: str,
    envelope_type: type[T],
) -> T:
    if not is_canonical_artifact_id(artifact_id):
        raise LabArtifactReadError("Invalid artifact identifier.")
    path = Path(directory) / artifact_id / filename
    if contains_symlink_component(path):
        raise LabArtifactReadError("Artifact path is unsafe.")
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        raise LabArtifactReadError("Artifact was not found.") from None
    except OSError:
        raise LabArtifactReadError("Artifact could not be read.") from None
    if len(payload) > _MAX_ARTIFACT_BYTES:
        raise LabArtifactReadError("Artifact exceeds its size limit.")
    try:
        text = payload.decode("utf-8")
        parse_canonical_json(text)
        envelope = envelope_type.model_validate_json(text, strict=True)
        if envelope.artifact_id != artifact_id:
            raise ValueError
        return cast(T, envelope)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
        ValidationError,
    ):
        raise LabArtifactReadError(
            "Artifact is malformed or fails integrity validation."
        ) from None


def _digest(value: object) -> str:
    canonical = canonicalize_json_value(value, max_bytes=_MAX_ARTIFACT_BYTES)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
