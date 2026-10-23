"""Regression comparison API over strict recorded replay."""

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
    "RegressionDiagnostic",
    "RegressionDifference",
    "RegressionError",
    "RegressionResult",
    "RegressionRunner",
]
