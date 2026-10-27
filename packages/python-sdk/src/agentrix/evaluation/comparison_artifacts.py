"""Versioned, canonical, tamper-checked local model-comparison artifacts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    contains_symlink_component,
    is_canonical_artifact_id,
)
from agentrix.evaluation.comparison import (
    MAX_COMPARISON_RESULT_BYTES,
    ComparisonModel,
    ModelComparisonRun,
)
from agentrix.recording.canonical import canonicalize_json_value, parse_canonical_json

MAX_COMPARISON_ARTIFACT_BYTES = 1024 * 1024


class ComparisonArtifact(ComparisonModel):
    artifact_schema_version: Literal[1] = 1
    artifact_id: str = Field(min_length=36, max_length=36)
    comparison_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    comparison: ModelComparisonRun

    @field_validator("artifact_schema_version", mode="before")
    @classmethod
    def schema_version_must_be_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("comparison artifact schema must be integer 1")
        return value

    @field_validator("artifact_id")
    @classmethod
    def artifact_id_must_be_canonical(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("comparison artifact ID must be a canonical UUID")
        return value

    @model_validator(mode="after")
    def artifact_matches_comparison(self) -> ComparisonArtifact:
        if self.artifact_id != self.comparison.comparison_id:
            raise ValueError("comparison artifact ID does not match its result")
        expected = _comparison_digest(self.comparison)
        if self.comparison_sha256 != expected:
            raise ValueError("comparison artifact integrity check failed")
        return self


class ComparisonArtifactReadError(ValueError):
    """An artifact is absent, unsafe, malformed, tampered, or unsupported."""


class ComparisonArtifactWriteError(Exception):
    """An artifact could not be safely written beneath its local UUID path."""


def write_model_comparison_artifact(
    comparison: ModelComparisonRun,
    directory: str | Path = Path(".agentrix/comparisons"),
) -> Path:
    """Write one bounded canonical artifact in an atomic UUID-scoped directory."""
    if not isinstance(comparison, ModelComparisonRun):
        raise ComparisonArtifactWriteError("Comparison result has an invalid shape.")
    try:
        envelope = ComparisonArtifact(
            artifact_schema_version=1,
            artifact_id=comparison.comparison_id,
            comparison_sha256=_comparison_digest(comparison),
            comparison=comparison,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"), max_bytes=MAX_COMPARISON_ARTIFACT_BYTES
        ).encode("utf-8")
        return atomic_write_json_artifact(
            Path(directory),
            envelope.artifact_id,
            "comparison.json",
            payload,
            temporary_prefix=".comparison-",
            label="Model comparison artifact",
            check_root_symlink=True,
        )
    except ArtifactPathError as error:
        raise ComparisonArtifactWriteError(str(error)) from None
    except ComparisonArtifactWriteError:
        raise
    except (OSError, TypeError, ValueError, RecursionError):
        raise ComparisonArtifactWriteError(
            "Model comparison artifact could not be persisted."
        ) from None


def read_model_comparison_artifact(
    path: str | Path,
    *,
    max_bytes: int = MAX_COMPARISON_ARTIFACT_BYTES,
) -> ComparisonArtifact:
    """Read and verify a canonical artifact without executing or importing it."""
    if (
        type(max_bytes) is not int
        or not 1 <= max_bytes <= MAX_COMPARISON_ARTIFACT_BYTES
    ):
        raise ValueError("max_bytes must be between 1 byte and 1 MiB")
    artifact_path = Path(path)
    if artifact_path.is_dir():
        artifact_path = artifact_path / "comparison.json"
    if contains_symlink_component(artifact_path):
        raise ComparisonArtifactReadError("Comparison artifact path is unsafe.")
    try:
        with artifact_path.open("rb") as artifact_file:
            payload = artifact_file.read(max_bytes + 1)
    except FileNotFoundError:
        raise ComparisonArtifactReadError(
            "Comparison artifact was not found."
        ) from None
    except OSError:
        raise ComparisonArtifactReadError(
            "Comparison artifact could not be read."
        ) from None
    if len(payload) > max_bytes:
        raise ComparisonArtifactReadError("Comparison artifact exceeds its size limit.")
    try:
        document = parse_canonical_json(payload.decode("utf-8"))
        if not isinstance(document, dict):
            raise ValueError
        artifact = ComparisonArtifact.model_validate_json(payload, strict=True)
    except (UnicodeDecodeError, ValueError, RecursionError, ValidationError):
        raise ComparisonArtifactReadError(
            "Comparison artifact is malformed or fails integrity validation."
        ) from None
    return artifact


def _comparison_digest(comparison: ModelComparisonRun) -> str:
    payload = canonicalize_json_value(
        comparison.model_dump(mode="json"), max_bytes=MAX_COMPARISON_RESULT_BYTES
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()
