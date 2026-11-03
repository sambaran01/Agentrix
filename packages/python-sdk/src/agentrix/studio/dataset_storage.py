"""Bounded, immutable local storage for versioned comparison datasets.

Datasets can contain prompts, expected outputs, and retrieved text. This module
stores them only beneath the configured local Studio artifact directory; it does
not provide an HTTP or multi-user access boundary.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from agentrix.artifacts import contains_symlink_component
from agentrix.evaluation.datasets import (
    MAX_COMPARISON_DATASET_BYTES,
    ComparisonDatasetModel,
    ModelComparisonDataset,
)
from agentrix.recording.canonical import canonicalize_json_value, parse_canonical_json

MAX_DATASET_ARTIFACT_BYTES = MAX_COMPARISON_DATASET_BYTES + 16 * 1024
MAX_DATASET_CATALOG_ENTRIES = 10_000
_DATASET_KEY_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ModelComparisonDatasetWriteError(Exception):
    """A local dataset snapshot could not be persisted safely."""


class DatasetSnapshotConflictError(ModelComparisonDatasetWriteError):
    """A dataset ID/version already exists with different immutable content."""


class ModelComparisonDatasetReadError(ValueError):
    """A dataset snapshot is absent, malformed, unsafe, or tampered."""


class DatasetCatalogReadError(ValueError):
    """The local dataset catalog is unsafe or exceeds its scan bound."""


@dataclass(frozen=True, slots=True)
class ModelComparisonDatasetCatalogItem:
    dataset_id: str
    dataset_version: str
    corpus_version: str | None
    sample_count: int
    dataset_sha256: str


@dataclass(frozen=True, slots=True)
class ModelComparisonDatasetCatalogPage:
    items: tuple[ModelComparisonDatasetCatalogItem, ...]
    limit: int
    offset: int
    next_offset: int
    candidate_count: int
    invalid_count: int
    has_more: bool


class _ModelComparisonDatasetArtifact(ComparisonDatasetModel):
    """Versioned envelope with a content digest over the immutable snapshot."""

    artifact_schema_version: Literal[1] = 1
    dataset_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    dataset: ModelComparisonDataset

    @model_validator(mode="after")
    def digest_matches_dataset(self) -> _ModelComparisonDatasetArtifact:
        if self.dataset_sha256 != _dataset_digest(self.dataset):
            raise ValueError("comparison dataset integrity check failed")
        return self


def write_model_comparison_dataset(
    dataset: ModelComparisonDataset, directory: str | Path
) -> Path:
    """Persist an immutable ID/version snapshot; identical writes are idempotent."""
    if not isinstance(dataset, ModelComparisonDataset):
        raise ModelComparisonDatasetWriteError(
            "Comparison dataset has an invalid shape."
        )
    root = Path(directory)
    try:
        key = _dataset_key(dataset.dataset_id, dataset.dataset_version)
        artifact_directory = root / key
        artifact_path = artifact_directory / "dataset.json"
        if contains_symlink_component(root):
            raise OSError("unsafe dataset root")
        root.mkdir(parents=True, exist_ok=True)
        artifact_directory.mkdir(exist_ok=True)
        if contains_symlink_component(artifact_directory) or artifact_path.is_symlink():
            raise OSError("unsafe dataset path")
        envelope = _ModelComparisonDatasetArtifact(
            artifact_schema_version=1,
            dataset_sha256=_dataset_digest(dataset),
            dataset=dataset,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"), max_bytes=MAX_DATASET_ARTIFACT_BYTES
        ).encode("utf-8")
        if len(payload) > MAX_DATASET_ARTIFACT_BYTES:
            raise ValueError("dataset artifact exceeds its size limit")
        if artifact_path.exists():
            _ensure_same_snapshot(artifact_path, dataset)
            return artifact_path

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".dataset-",
                suffix=".tmp",
                dir=artifact_directory,
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(payload)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            try:
                # Hard-link creation is atomic and fails if another writer has
                # already published this immutable ID/version.
                os.link(temporary_path, artifact_path)
            except FileExistsError:
                _ensure_same_snapshot(artifact_path, dataset)
            return artifact_path
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
    except DatasetSnapshotConflictError:
        raise
    except (OSError, TypeError, ValueError, RecursionError):
        raise ModelComparisonDatasetWriteError(
            "Comparison dataset could not be persisted safely."
        ) from None


def read_model_comparison_dataset(
    dataset_id: str, dataset_version: str, directory: str | Path
) -> ModelComparisonDataset:
    """Read one snapshot by its validated logical ID and version."""
    try:
        key = _dataset_key(dataset_id, dataset_version)
    except ValueError:
        raise ModelComparisonDatasetReadError("Invalid dataset identity.") from None
    path = Path(directory) / key / "dataset.json"
    artifact = _read_dataset_artifact(path)
    if (
        artifact.dataset.dataset_id != dataset_id
        or artifact.dataset.dataset_version != dataset_version
    ):
        raise ModelComparisonDatasetReadError(
            "Dataset snapshot identity does not match its requested ID."
        )
    return artifact.dataset


def list_model_comparison_datasets(
    directory: str | Path,
    *,
    limit: int = 50,
    offset: int = 0,
) -> ModelComparisonDatasetCatalogPage:
    """List safe snapshot metadata with bounded scanning and stable pagination."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise DatasetCatalogReadError("limit must be between 1 and 100")
    if type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise DatasetCatalogReadError("offset is outside the configured bound")
    root = Path(directory)
    if contains_symlink_component(root):
        raise DatasetCatalogReadError("Dataset catalog root is unsafe.")
    if not root.exists():
        return ModelComparisonDatasetCatalogPage(
            items=(),
            limit=limit,
            offset=offset,
            next_offset=offset,
            candidate_count=0,
            invalid_count=0,
            has_more=False,
        )
    try:
        entries: list[str] = []
        scanned_count = 0
        with os.scandir(root) as iterator:
            for entry in iterator:
                if scanned_count >= MAX_DATASET_CATALOG_ENTRIES:
                    raise DatasetCatalogReadError(
                        "Dataset catalog scan exceeds its entry limit."
                    )
                scanned_count += 1
                if _DATASET_KEY_PATTERN.fullmatch(entry.name):
                    entries.append(entry.name)
    except DatasetCatalogReadError:
        raise
    except OSError:
        raise DatasetCatalogReadError("Dataset catalog could not be read.") from None

    entries.sort()
    page_entries = entries[offset : offset + limit]
    items: list[ModelComparisonDatasetCatalogItem] = []
    invalid_count = 0
    for key in page_entries:
        try:
            artifact = _read_dataset_artifact(root / key / "dataset.json")
            if (
                _dataset_key(
                    artifact.dataset.dataset_id, artifact.dataset.dataset_version
                )
                != key
            ):
                raise ModelComparisonDatasetReadError(
                    "Dataset snapshot is stored under an invalid key."
                )
        except ModelComparisonDatasetReadError:
            invalid_count += 1
            continue
        items.append(
            ModelComparisonDatasetCatalogItem(
                dataset_id=artifact.dataset.dataset_id,
                dataset_version=artifact.dataset.dataset_version,
                corpus_version=artifact.dataset.corpus_version,
                sample_count=len(artifact.dataset.samples),
                dataset_sha256=artifact.dataset_sha256,
            )
        )
    next_offset = offset + len(page_entries)
    return ModelComparisonDatasetCatalogPage(
        items=tuple(items),
        limit=limit,
        offset=offset,
        next_offset=next_offset,
        candidate_count=len(entries),
        invalid_count=invalid_count,
        has_more=next_offset < len(entries),
    )


def _ensure_same_snapshot(path: Path, dataset: ModelComparisonDataset) -> None:
    artifact = _read_dataset_artifact(path)
    if artifact.dataset_sha256 != _dataset_digest(dataset):
        raise DatasetSnapshotConflictError(
            "Dataset ID/version is already stored with different content."
        )


def _read_dataset_artifact(path: Path) -> _ModelComparisonDatasetArtifact:
    if contains_symlink_component(path):
        raise ModelComparisonDatasetReadError("Dataset snapshot path is unsafe.")
    try:
        with path.open("rb") as artifact_file:
            payload = artifact_file.read(MAX_DATASET_ARTIFACT_BYTES + 1)
    except FileNotFoundError:
        raise ModelComparisonDatasetReadError(
            "Dataset snapshot was not found."
        ) from None
    except OSError:
        raise ModelComparisonDatasetReadError(
            "Dataset snapshot could not be read."
        ) from None
    if len(payload) > MAX_DATASET_ARTIFACT_BYTES:
        raise ModelComparisonDatasetReadError(
            "Dataset snapshot exceeds its size limit."
        )
    try:
        text = payload.decode("utf-8")
        parse_canonical_json(text)
        artifact = _ModelComparisonDatasetArtifact.model_validate_json(
            payload, strict=True
        )
        if artifact.artifact_schema_version != 1:
            raise ValueError
        return artifact
    except (UnicodeDecodeError, RecursionError, TypeError, ValueError, ValidationError):
        raise ModelComparisonDatasetReadError(
            "Dataset snapshot is malformed or fails integrity validation."
        ) from None


def _dataset_digest(dataset: ModelComparisonDataset) -> str:
    canonical = canonicalize_json_value(
        dataset.model_dump(mode="json"), max_bytes=MAX_COMPARISON_DATASET_BYTES
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _dataset_key(dataset_id: str, dataset_version: str) -> str:
    for name, value in (
        ("dataset_id", dataset_id),
        ("dataset_version", dataset_version),
    ):
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value.encode("utf-8")) > 128
            or any(ord(character) < 32 for character in value)
        ):
            raise ValueError(f"{name} is invalid")
    identity = canonicalize_json_value(
        {"dataset_id": dataset_id, "dataset_version": dataset_version},
        max_bytes=1024,
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()
