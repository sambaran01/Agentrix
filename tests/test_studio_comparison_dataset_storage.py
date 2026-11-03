"""Local, immutable storage tests for versioned comparison datasets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentrix.evaluation.datasets import ComparisonSample, ModelComparisonDataset
from agentrix.managed.models import ModelMessage
from agentrix.studio.dataset_storage import (
    DatasetCatalogReadError,
    DatasetSnapshotConflictError,
    ModelComparisonDatasetReadError,
    ModelComparisonDatasetWriteError,
    list_model_comparison_datasets,
    read_model_comparison_dataset,
    write_model_comparison_dataset,
)


def _dataset(
    version: str = "v1", prompt: str = "What is 2 + 2?"
) -> ModelComparisonDataset:
    return ModelComparisonDataset(
        dataset_id="math-smoke",
        dataset_version=version,
        samples=(
            ComparisonSample(
                sample_id="case-1",
                messages=(ModelMessage(role="user", content=prompt),),
            ),
        ),
    )


def test_dataset_snapshot_round_trip_and_idempotent_write(tmp_path: Path) -> None:
    dataset = _dataset()

    first_path = write_model_comparison_dataset(dataset, tmp_path / "datasets")
    second_path = write_model_comparison_dataset(dataset, tmp_path / "datasets")

    assert first_path == second_path
    assert (
        read_model_comparison_dataset("math-smoke", "v1", tmp_path / "datasets")
        == dataset
    )
    assert (
        json.loads(first_path.read_text(encoding="utf-8"))["artifact_schema_version"]
        == 1
    )


def test_dataset_version_is_immutable_but_new_version_is_allowed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "datasets"
    write_model_comparison_dataset(_dataset(), root)

    with pytest.raises(DatasetSnapshotConflictError):
        write_model_comparison_dataset(_dataset(prompt="Changed prompt"), root)

    write_model_comparison_dataset(_dataset(version="v2", prompt="New version"), root)

    page = list_model_comparison_datasets(root)
    assert {(item.dataset_id, item.dataset_version) for item in page.items} == {
        ("math-smoke", "v1"),
        ("math-smoke", "v2"),
    }
    assert page.candidate_count == 2
    assert page.invalid_count == 0


def test_catalog_pagination_is_stable_and_bounded(tmp_path: Path) -> None:
    root = tmp_path / "datasets"
    for version in ("v1", "v2", "v3"):
        write_model_comparison_dataset(_dataset(version=version), root)

    first = list_model_comparison_datasets(root, limit=2)
    second = list_model_comparison_datasets(root, limit=2, offset=2)

    assert first.limit == 2
    assert first.offset == 0
    assert first.has_more
    assert first.next_offset == 2
    assert len(first.items) == 2
    assert not second.has_more
    assert second.next_offset == 3
    assert len(second.items) == 1
    assert {item.dataset_version for item in (*first.items, *second.items)} == {
        "v1",
        "v2",
        "v3",
    }


def test_read_rejects_invalid_identity_and_tampering(tmp_path: Path) -> None:
    root = tmp_path / "datasets"
    path = write_model_comparison_dataset(_dataset(), root)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["dataset"]["samples"][0]["messages"][0]["content"] = "tampered"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ModelComparisonDatasetReadError):
        read_model_comparison_dataset("math-smoke", "v1", root)
    with pytest.raises(ModelComparisonDatasetReadError):
        read_model_comparison_dataset("../outside", "v1", root)


def test_write_enforces_dataset_contract_and_catalog_symlink_boundary(
    tmp_path: Path,
) -> None:
    root = tmp_path / "datasets"
    write_model_comparison_dataset(_dataset(), root)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / ("0" * 64)
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable on this host")

    page = list_model_comparison_datasets(root)
    assert page.invalid_count == 1
    assert [(item.dataset_id, item.dataset_version) for item in page.items] == [
        ("math-smoke", "v1")
    ]

    with pytest.raises(ModelComparisonDatasetWriteError):
        write_model_comparison_dataset("not-a-dataset", root)  # type: ignore[arg-type]
    invalid_identity = ModelComparisonDataset.model_construct(
        dataset_id="../outside", dataset_version="v1", samples=()
    )
    with pytest.raises(ModelComparisonDatasetWriteError):
        write_model_comparison_dataset(invalid_identity, tmp_path / "other")
    assert not (tmp_path / "outside").exists()


def test_catalog_bounds_directory_scan_including_unrelated_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agentrix.studio.dataset_storage as storage

    root = tmp_path / "datasets"
    root.mkdir()
    (root / "unrelated-one").touch()
    (root / "unrelated-two").touch()
    monkeypatch.setattr(storage, "MAX_DATASET_CATALOG_ENTRIES", 1)

    with pytest.raises(DatasetCatalogReadError, match="scan exceeds"):
        list_model_comparison_datasets(root)
