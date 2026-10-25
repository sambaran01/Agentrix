"""Versioned, bounded persistence for local regression results."""

from pathlib import Path
from typing import Literal, Self

from pydantic import field_validator, model_validator

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    is_canonical_artifact_id,
)
from agentrix.regression.models import RegressionModel, RegressionResult

MAX_REGRESSION_ARTIFACT_BYTES = 1024 * 1024


class RegressionArtifact(RegressionModel):
    """Value-free, versioned comparison result suitable for local import."""

    regression_schema_version: Literal[1]
    artifact_id: str
    result: RegressionResult

    @field_validator("regression_schema_version", mode="before")
    @classmethod
    def require_integer_schema_version(cls, value: object) -> object:
        # Literal[1] alone accepts bool and float values equal to 1.
        if type(value) is not int or value != 1:
            raise ValueError("regression schema version must be integer 1")
        return value

    @field_validator("artifact_id")
    @classmethod
    def validate_artifact_id(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("artifact identifier must be a canonical UUID")
        return value

    @model_validator(mode="after")
    def match_result_id(self) -> Self:
        if not is_canonical_artifact_id(self.result.regression_id):
            raise ValueError("result identifier must be a canonical UUID")
        if self.artifact_id != self.result.regression_id:
            raise ValueError("artifact identifier must match result identifier")
        return self


class RegressionArtifactWriteError(Exception):
    """A regression artifact could not be safely persisted."""


def write_regression_artifact(
    result: RegressionResult,
    directory: Path = Path(".agentrix/regressions"),
) -> Path:
    """Atomically save one typed result beneath its UUID directory."""
    if not is_canonical_artifact_id(result.regression_id):
        raise RegressionArtifactWriteError(
            "Regression result has an invalid identifier."
        )

    try:
        artifact = RegressionArtifact(
            regression_schema_version=1,
            artifact_id=result.regression_id,
            result=result,
        )
        payload = artifact.model_dump_json(indent=2).encode("utf-8")
        if len(payload) > MAX_REGRESSION_ARTIFACT_BYTES:
            raise RegressionArtifactWriteError(
                "Regression artifact exceeds the configured size limit."
            )
        return atomic_write_json_artifact(
            Path(directory),
            artifact.artifact_id,
            "regression.json",
            payload,
            temporary_prefix=".regression-",
            label="Regression artifact",
            check_root_symlink=True,
        )
    except RegressionArtifactWriteError:
        raise
    except ArtifactPathError as error:
        raise RegressionArtifactWriteError(str(error)) from None
    except (OSError, TypeError, ValueError):
        raise RegressionArtifactWriteError(
            "Regression artifact could not be persisted."
        ) from None
