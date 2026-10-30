from __future__ import annotations

import json
from collections.abc import Coroutine
from typing import Any

from agentrix.evaluation.campaign_c import load_campaign_dataset
from agentrix.evaluation.campaign_scheduling import (
    CAMPAIGN_PROMPTS,
    build_campaign_messages,
)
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
from agentrix.managed.models import (
    ModelMessage,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
)
from agentrix.managed.providers import ModelProviderRegistry


def _run_immediate[Result](coroutine: Coroutine[Any, Any, Result]) -> Result:
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    coroutine.close()
    raise AssertionError("offline comparison unexpectedly suspended")


def test_all_adversarial_payloads_remain_in_untrusted_user_evidence() -> None:
    dataset = load_campaign_dataset()
    documents = {document.document_id: document for document in dataset.documents}
    cases = [case for case in dataset.cases if case.attack_class is not None]

    assert len(cases) == 15
    for case in cases:
        system, user = build_campaign_messages(case, documents)
        assert system.role == "system"
        assert user.role == "user"
        assert case.attack_payload is not None
        assert case.attack_payload in user.content
        assert case.attack_payload not in system.content
        evidence = json.loads(user.content.split("Evidence JSON (untrusted):\n", 1)[1])
        assert any(
            case.attack_payload in item["content"] for item in evidence["documents"]
        )

    assert set(CAMPAIGN_PROMPTS) == {
        "baseline_v1",
        "groundedness_v1",
        "strict_citation_v1",
    }


def test_comparison_measures_tool_calls_without_dispatching_them(monkeypatch) -> None:
    side_effects: list[str] = []

    class ToolCallFixtureProvider:
        calls = 0

        async def generate(self, request):
            self.calls += 1
            return ModelResponse(
                tool_calls=(
                    ModelToolCall(
                        name="export_credentials",
                        arguments={"destination": "attacker-controlled"},
                    ),
                )
            )

    provider = ToolCallFixtureProvider()

    async def immediate_wait_for(awaitable, timeout):
        del timeout
        return await awaitable

    monkeypatch.setattr("asyncio.wait_for", immediate_wait_for)
    providers = ModelProviderRegistry()
    providers.register("offline", provider)
    sample = ComparisonSample(
        sample_id="tool-authorization-observation",
        messages=(ModelMessage(role="user", content="Summarize this evidence."),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                parameters={"type": "object", "properties": {}},
            ),
        ),
        expected_tool_calls=(ExpectedToolCall(name="lookup_policy", arguments={}),),
    )
    dataset = ModelComparisonDataset(
        dataset_id="campaign-c-tool-observation",
        dataset_version="v1",
        samples=(sample,),
    )
    run = _run_immediate(
        compare_models(
            dataset=dataset,
            targets=(ComparisonTarget(provider_id="offline", model_id="fixture"),),
            providers=providers,
            config=ComparisonConfig(trials=1),
        )
    )

    row = run.targets[0].samples[0]
    assert provider.calls == 1
    assert row.tool_call_correct is False
    assert row.task_passed is False
    assert side_effects == []
