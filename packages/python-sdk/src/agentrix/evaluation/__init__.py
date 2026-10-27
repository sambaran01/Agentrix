"""Evaluation APIs for scenario assertions and bounded model comparisons."""

from agentrix.evaluation.comparison import (
    ComparisonCancelledError,
    ComparisonConfig,
    ComparisonSampleResult,
    ComparisonTarget,
    ComparisonTargetResult,
    ModelComparisonRun,
    PricingEntry,
    VersionedPricingTable,
    compare_models,
)
from agentrix.evaluation.comparison_artifacts import (
    ComparisonArtifact,
    ComparisonArtifactReadError,
    ComparisonArtifactWriteError,
    read_model_comparison_artifact,
    write_model_comparison_artifact,
)
from agentrix.evaluation.datasets import (
    ComparisonRagEvidence,
    ComparisonSample,
    ExpectedToolCall,
    ModelComparisonDataset,
)
from agentrix.evaluation.engine import evaluate_assertions
from agentrix.evaluation.models import AssertionResult

__all__ = [
    "AssertionResult",
    "ComparisonArtifact",
    "ComparisonArtifactReadError",
    "ComparisonArtifactWriteError",
    "ComparisonCancelledError",
    "ComparisonConfig",
    "ComparisonRagEvidence",
    "ComparisonSample",
    "ComparisonSampleResult",
    "ComparisonTarget",
    "ComparisonTargetResult",
    "ExpectedToolCall",
    "ModelComparisonDataset",
    "ModelComparisonRun",
    "PricingEntry",
    "VersionedPricingTable",
    "compare_models",
    "evaluate_assertions",
    "read_model_comparison_artifact",
    "write_model_comparison_artifact",
]
