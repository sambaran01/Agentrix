"""Regression comparison API over strict recorded replay."""

from agentrix.regression.artifacts import (
    RegressionArtifact,
    RegressionArtifactWriteError,
    write_regression_artifact,
)
from agentrix.regression.engine import RegressionRunner
from agentrix.regression.errors import RegressionError
from agentrix.regression.models import (
    ComparisonStatus,
    EvidenceCategory,
    EvidenceComparison,
    EvidenceStatus,
    RegressionDiagnostic,
    RegressionDifference,
    RegressionResult,
)

__all__ = [
    "ComparisonStatus",
    "EvidenceCategory",
    "EvidenceComparison",
    "EvidenceStatus",
    "RegressionArtifact",
    "RegressionArtifactWriteError",
    "RegressionDiagnostic",
    "RegressionDifference",
    "RegressionError",
    "RegressionResult",
    "RegressionRunner",
    "write_regression_artifact",
]
