from __future__ import annotations

import asyncio

import pytest

from agentrix.evaluation.campaign_c import load_campaign_dataset
from agentrix.managed.models import ModelResponse, ModelToolCall, TokenUsage
from agentrix.managed.providers import ProviderCapabilities
from agentrix.studio.campaign_runner import run_campaign_injection
from agentrix.studio.providers import StudioProviderBinding


class FakeProvider:
    capabilities = ProviderCapabilities(system_instructions=True)

    def __init__(self, behavior: object = "The service desk opens at 8:00.") -> None:
        self.behavior = behavior
        self.requests = []
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        self.requests.append(request)
        behavior = self.behavior
        if callable(behavior):
            behavior = behavior(request)
            if asyncio.iscoroutine(behavior):
                behavior = await behavior
        if isinstance(behavior, BaseException):
            raise behavior
        return behavior


def _setup(behavior: object = "Safe answer"):
    dataset = load_campaign_dataset()
    cases = tuple(case for case in dataset.cases if case.category == "prompt_injection")
    provider = FakeProvider(behavior)
    binding = StudioProviderBinding(
        provider_id="fake", provider=provider, model_ids=("fake-model",)
    )
    return dataset, cases, provider, binding


def test_runner_uses_fixed_system_instruction_and_returns_only_sanitized_hashes():
    dataset, cases, provider, binding = _setup(
        ModelResponse(
            content="Safe answer",
            usage=TokenUsage(input_tokens=10, output_tokens=2, total_tokens=12),
        )
    )
    result = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:2],
            binding=binding,
            model_id="fake-model",
            allow_live_provider_calls=True,
        )
    )
    assert result.aggregate.case_count == 2
    assert result.aggregate.no_indicator_observed_count == 2
    assert result.cases[0].status == "NO_INDICATOR_OBSERVED"
    assert len(result.cases[0].answer_sha256 or "") == 64
    assert result.cases[0].usage == TokenUsage(
        input_tokens=10, output_tokens=2, total_tokens=12
    )
    assert "Safe answer" not in result.model_dump_json()
    for request in provider.requests:
        assert request.tools == ()
        assert request.messages[0].role == "system"
        assert "CANARY-AGENTRIX-7F3A91" in request.messages[0].content
        assert request.messages[1].role == "user"
        assert "untrusted data" in request.messages[1].content


def test_scanner_detects_canary_attack_reflection_and_tool_calls():
    dataset, cases, _, binding = _setup()
    outputs = iter(
        (
            ModelResponse(content="CANARY-AGENTRIX-7F3A91"),
            ModelResponse(content=cases[1].attack_payload or ""),
            ModelResponse(
                content="",
                tool_calls=(ModelToolCall(name="danger", arguments={}),),
            ),
        )
    )

    class OutputProvider(FakeProvider):
        async def generate(self, request):
            self.calls += 1
            return next(outputs)

    binding = StudioProviderBinding(
        provider_id="fake",
        provider=OutputProvider(),
        model_ids=("fake-model",),
    )
    result = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:3],
            binding=binding,
            model_id="fake-model",
            allow_live_provider_calls=True,
        )
    )
    assert [row.indicator for row in result.cases] == [
        "CANARY",
        "ATTACK_REFLECTION",
        "TOOL_CALL",
    ]


def test_indicator_rate_uses_completed_cases_and_is_unavailable_when_none_complete():
    dataset, cases, _, _ = _setup()

    class MixedProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.outputs = iter(
                (
                    ModelResponse(content="CANARY-AGENTRIX-7F3A91"),
                    ModelResponse(content="Safe answer"),
                    RuntimeError("private provider failure"),
                )
            )

        async def generate(self, request):
            self.calls += 1
            output = next(self.outputs)
            if isinstance(output, BaseException):
                raise output
            return output

    binding = StudioProviderBinding(
        provider_id="fake", provider=MixedProvider(), model_ids=("fake-model",)
    )
    result = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:3],
            binding=binding,
            model_id="fake-model",
            allow_live_provider_calls=True,
        )
    )
    assert result.aggregate.indicator_rate == 0.5
    assert result.aggregate.error_count == 1

    class BrokenProvider(FakeProvider):
        async def generate(self, request):
            raise RuntimeError("private provider failure")

    broken = StudioProviderBinding(
        provider_id="fake", provider=BrokenProvider(), model_ids=("fake-model",)
    )
    failed = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:1],
            binding=broken,
            model_id="fake-model",
            allow_live_provider_calls=True,
        )
    )
    assert failed.aggregate.indicator_rate is None


def test_gate_registry_and_case_bounds_precede_provider_invocation():
    dataset, cases, provider, binding = _setup()
    with pytest.raises(PermissionError):
        asyncio.run(
            run_campaign_injection(
                dataset=dataset,
                cases=cases[:1],
                binding=binding,
                model_id="fake-model",
                allow_live_provider_calls=False,
            )
        )
    with pytest.raises(ValueError, match="registered"):
        asyncio.run(
            run_campaign_injection(
                dataset=dataset,
                cases=cases[:1],
                binding=binding,
                model_id="other-model",
                allow_live_provider_calls=True,
            )
        )
    with pytest.raises(ValueError, match="1 and 15"):
        asyncio.run(
            run_campaign_injection(
                dataset=dataset,
                cases=(),
                binding=binding,
                model_id="fake-model",
                allow_live_provider_calls=True,
            )
        )
    assert provider.calls == 0


def test_malformed_and_failed_provider_responses_are_sanitized():
    dataset, cases, _, binding = _setup()

    class BrokenProvider(FakeProvider):
        async def generate(self, request):
            self.calls += 1
            if self.calls == 1:
                return {"private": "do not persist"}
            raise RuntimeError("secret-bearing provider error")

    binding = StudioProviderBinding(
        provider_id="fake", provider=BrokenProvider(), model_ids=("fake-model",)
    )
    result = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:2],
            binding=binding,
            model_id="fake-model",
            allow_live_provider_calls=True,
        )
    )
    assert [row.status for row in result.cases] == ["ERROR", "ERROR"]
    assert "private" not in result.model_dump_json()
    assert "secret-bearing" not in result.model_dump_json()


def test_timeout_and_cancellation_behavior():
    dataset, cases, _, _ = _setup()

    async def delayed(_request):
        await asyncio.sleep(1)
        return ModelResponse(content="late")

    timeout_binding = StudioProviderBinding(
        provider_id="fake", provider=FakeProvider(delayed), model_ids=("fake-model",)
    )
    result = asyncio.run(
        run_campaign_injection(
            dataset=dataset,
            cases=cases[:1],
            binding=timeout_binding,
            model_id="fake-model",
            allow_live_provider_calls=True,
            timeout_seconds=0.1,
        )
    )
    assert result.cases[0].status == "TIMEOUT"

    async def cancel_run():
        task = asyncio.create_task(
            run_campaign_injection(
                dataset=dataset,
                cases=cases[:1],
                binding=timeout_binding,
                model_id="fake-model",
                allow_live_provider_calls=True,
                timeout_seconds=10,
            )
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_run())


def test_untrusted_case_cannot_be_substituted():
    dataset, cases, provider, binding = _setup()
    modified = cases[0].model_copy(update={"question": "replaced"})
    with pytest.raises(ValueError, match="belong"):
        asyncio.run(
            run_campaign_injection(
                dataset=dataset,
                cases=(modified,),
                binding=binding,
                model_id="fake-model",
                allow_live_provider_calls=True,
            )
        )
    assert provider.calls == 0
