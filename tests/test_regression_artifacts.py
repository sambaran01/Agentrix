from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentrix.regression.artifacts import (
    RegressionArtifact,
    RegressionArtifactWriteError,
    write_regression_artifact,
)
from agentrix.regression.models import ComparisonStatus, RegressionResult


def _result(
    status: ComparisonStatus = ComparisonStatus.MATCH, **changes
) -> RegressionResult:
    values = {
        "regression_id": str(uuid4()),
        "source_recording_id": None,
        "source_run_id": None,
        "replay_id": None,
        "agent_identifier": "trusted-example",
        "status": status,
        "evidence": (),
        "started_at": datetime(2026, 1, 1, tzinfo=UTC),
        "ended_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(changes)
    return RegressionResult.model_validate(values)


@pytest.mark.parametrize(
    "status",
    [ComparisonStatus.MATCH, ComparisonStatus.REGRESSION, ComparisonStatus.UNAVAILABLE],
)
def test_write_regression_artifact_round_trips_typed_result(
    tmp_path: Path, status: ComparisonStatus
) -> None:
    result = _result(status)

    path = write_regression_artifact(result, tmp_path / "regressions")

    assert path == tmp_path / "regressions" / result.regression_id / "regression.json"
    document = RegressionArtifact.model_validate_json(path.read_bytes())
    assert document.regression_schema_version == 1
    assert document.artifact_id == result.regression_id
    assert document.result == result


def test_regression_artifact_requires_canonical_matching_uuid() -> None:
    result = _result()

    with pytest.raises(ValidationError):
        RegressionArtifact(
            regression_schema_version=1,
            artifact_id="NOT-A-UUID",
            result=result,
        )
    with pytest.raises(ValidationError):
        RegressionArtifact(
            regression_schema_version=1,
            artifact_id=str(uuid4()),
            result=result,
        )
    with pytest.raises(ValidationError):
        RegressionArtifact(
            regression_schema_version=2,
            artifact_id=result.regression_id,
            result=result,
        )


@pytest.mark.parametrize("version", [True, 1.0])
def test_regression_artifact_rejects_non_integer_schema_version(
    version: bool | float,
) -> None:
    result = _result()

    with pytest.raises(ValidationError):
        RegressionArtifact(
            regression_schema_version=version,  # type: ignore[arg-type]
            artifact_id=result.regression_id,
            result=result,
        )


def test_writer_rejects_symlinked_artifact_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _result()
    root = tmp_path / "regressions"
    root.mkdir()
    original_is_symlink = Path.is_symlink

    def root_is_symlink(path: Path) -> bool:
        return path == root or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", root_is_symlink)

    with pytest.raises(RegressionArtifactWriteError, match="symbolic link"):
        write_regression_artifact(result, root)

    assert not (root / result.regression_id).exists()


def test_writer_rejects_oversized_typed_result(tmp_path: Path) -> None:
    result = _result(
        diagnostics=tuple({"code": "large", "message": "x" * 512} for _ in range(2400))
    )

    with pytest.raises(RegressionArtifactWriteError, match="size limit"):
        write_regression_artifact(result, tmp_path / "regressions")

    assert not (tmp_path / "regressions").exists()
