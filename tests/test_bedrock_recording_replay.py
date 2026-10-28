from __future__ import annotations

import asyncio
import selectors
import time
from pathlib import Path

from agentrix import (
    Agentrix,
    BedrockProvider,
    ModelMessage,
    ModelRequest,
    read_recording,
)
from agentrix.evaluation.comparison import (
    ComparisonConfig,
    ComparisonTarget,
    compare_models,
)
from agentrix.evaluation.datasets import ComparisonSample, ModelComparisonDataset
from agentrix.managed.models import GenerationParameters
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.scenarios.models import Scenario


class _SocketFreeSelector(selectors.SelectSelector):
    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(min(timeout, 0.01))
            return []
        return super().select(timeout)


class _SocketFreeLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__(selector=_SocketFreeSelector())

    def _make_self_pipe(self) -> None:
        self._ssock = None
        self._csock = None
        self._internal_fds = 0

    def _write_to_self(self) -> None:
        pass

    def _close_self_pipe(self) -> None:
        pass


def _run(coroutine):  # type: ignore[no-untyped-def]
    with asyncio.Runner(loop_factory=_SocketFreeLoop) as runner:
        return runner.run(coroutine)


class _FakeBedrockClient:
    def __init__(self) -> None:
        self.calls = 0

    def converse(self, **_kwargs: object) -> object:
        self.calls += 1
        return {
            "ResponseMetadata": {"RequestId": "fixture-request-id"},
            "output": {"message": {"content": [{"text": "fixture answer"}]}},
            "stopReason": "end_turn",
            "usage": {
                "inputTokens": 4,
                "outputTokens": 2,
                "totalTokens": 6,
            },
        }


def test_bedrock_managed_call_records_and_replays_without_a_second_provider_call(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "DO_NOT_RECORD_AWS_SECRET")
    client = _FakeBedrockClient()
    provider = BedrockProvider(client=client)
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_model_provider("bedrock", provider)

    async def agent(_input: dict[str, object], context: object) -> dict[str, str]:
        response = await context.models.generate(
            "bedrock",
            ModelRequest(
                model="amazon.nova-micro-v1:0",
                messages=(ModelMessage(role="user", content="hello"),),
            ),
        )
        return {"answer": response.content}

    app.register_agent("bedrock-agent", agent)
    scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "bedrock-offline-replay",
            "agent": "bedrock-agent",
            "input": {},
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {"type": "final_output", "path": ["answer"], "equals": "fixture answer"}
            ],
        }
    )

    result = _run(app.run(scenario, record=True))
    assert result.recording_id is not None
    assert client.calls == 1

    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert len(recording.interactions) == 1
    assert recording.interactions[0].operation == "generate"
    serialized = recording.model_dump_json()
    assert "fixture answer" in serialized
    assert "fixture-request-id" in serialized
    assert "DO_NOT_RECORD_AWS_SECRET" not in serialized

    replay = _run(app.replay(result.recording_id))

    assert replay.outcome.value == "REPLAYED"
    assert client.calls == 1


def test_bedrock_managed_provider_runs_through_multi_trial_comparison() -> None:
    client = _FakeBedrockClient()
    providers = ModelProviderRegistry()
    providers.register("bedrock", BedrockProvider(client=client))
    dataset = ModelComparisonDataset(
        dataset_id="bedrock-contract-fixture",
        dataset_version="v1",
        samples=(
            ComparisonSample(
                sample_id="hello",
                messages=(ModelMessage(role="user", content="hello"),),
            ),
        ),
    )

    result = _run(
        compare_models(
            dataset=dataset,
            targets=(
                ComparisonTarget(
                    provider_id="bedrock", model_id="amazon.nova-micro-v1:0"
                ),
            ),
            providers=providers,
            config=ComparisonConfig(
                trials=2,
                generation_parameters=GenerationParameters(max_tokens=32),
            ),
        )
    )

    target = result.targets[0]
    assert result.status == "COMPLETE"
    assert result.expected_call_count == 2
    assert result.attempted_call_count == 2
    assert target.target.provider_id == "bedrock"
    assert target.target.model_id == "amazon.nova-micro-v1:0"
    assert target.usage.total_tokens == 12
    assert target.task_pass_rate.status == "UNAVAILABLE"
    assert client.calls == 2
