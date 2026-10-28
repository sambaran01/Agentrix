from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

import pytest

from agentrix.evaluation import comparison
from agentrix.evaluation.comparison import (
    ComparisonConfig,
    ComparisonTarget,
    compare_models,
)
from agentrix.evaluation.datasets import (
    ComparisonSample,
    ExpectedToolCall,
    ModelComparisonDataset,
)
from agentrix.managed.models import ModelMessage, ModelResponse, ModelToolCall
from agentrix.managed.providers import ModelProviderRegistry


@pytest.fixture(autouse=True)
def immediate_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    async def immediate(awaitable, timeout):
        del timeout
        return await awaitable

    monkeypatch.setattr(asyncio, "wait_for", immediate)


def _run_immediate[Result](coroutine: Coroutine[Any, Any, Result]) -> Result:
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    coroutine.close()
    raise AssertionError("offline comparison unexpectedly suspended")


class _SequenceProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request):  # type: ignore[no-untyped-def]
        del request
        self.calls += 1
        return ModelResponse(
            content='{"answer":"expected"}'
            if self.calls == 1
            else '{"answer":"different"}',
            tool_calls=(
                (ModelToolCall(name="lookup", arguments={"id": 1}),)
                if self.calls == 1
                else (ModelToolCall(name="lookup", arguments={"id": 2}),)
            ),
        )


def test_expected_evidence_is_prepared_once_per_sample_and_per_comparison(
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    expected_output = {"answer": "expected"}
    expected_tool_calls = (ExpectedToolCall(name="lookup", arguments={"id": 1}),)
    dataset = ModelComparisonDataset(
        dataset_id="cache-check",
        dataset_version="1",
        samples=(
            ComparisonSample(
                sample_id="case",
                messages=(ModelMessage(role="user", content="answer"),),
                expect_json=True,
                expected_output=expected_output,
                expected_tool_calls=expected_tool_calls,
            ),
        ),
    )
    provider = _SequenceProvider()
    registry = ModelProviderRegistry()
    registry.register("fake", provider)
    canonicalized_expected: list[object] = []
    canonicalize = comparison.canonicalize_json_value

    def track(value: object, *, max_bytes: int | None = None) -> str:
        if value is dataset.samples[0].expected_output or (
            type(value) is list
            and len(value) == 1
            and isinstance(value[0], dict)
            and value[0].get("arguments") is expected_tool_calls[0].arguments
        ):
            canonicalized_expected.append(value)
        return canonicalize(value, max_bytes=max_bytes)

    monkeypatch.setattr(comparison, "canonicalize_json_value", track)

    result = _run_immediate(
        compare_models(
            dataset=dataset,
            targets=(
                ComparisonTarget(provider_id="fake", model_id="a"),
                ComparisonTarget(provider_id="fake", model_id="b"),
            ),
            providers=registry,
            config=ComparisonConfig(trials=2),
        )
    )

    assert provider.calls == 4
    assert len(canonicalized_expected) == 2
    assert [row.assertion_passed for row in result.targets[0].samples] == [
        True,
        False,
    ]
    assert [row.tool_call_correct for row in result.targets[0].samples] == [
        True,
        False,
    ]


def test_expectations_are_recomputed_for_each_comparison_after_input_mutation() -> None:
    expected_output = {"answer": "first"}
    sample = ComparisonSample(
        sample_id="case",
        messages=(ModelMessage(role="user", content="answer"),),
        expect_json=True,
        expected_output=expected_output,
    )
    dataset = ModelComparisonDataset(
        dataset_id="mutation-check", dataset_version="1", samples=(sample,)
    )
    provider = _SequenceProvider()
    registry = ModelProviderRegistry()
    registry.register("fake", provider)
    target = (ComparisonTarget(provider_id="fake", model_id="a"),)

    first = _run_immediate(
        compare_models(dataset=dataset, targets=target, providers=registry)
    )
    sample.expected_output["answer"] = "different"
    second = _run_immediate(
        compare_models(dataset=dataset, targets=target, providers=registry)
    )

    assert first.targets[0].samples[0].assertion_passed is False
    assert second.targets[0].samples[0].assertion_passed is True
