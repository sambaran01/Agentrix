from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from agentrix import (
    Agentrix,
    DeterministicFakeProvider,
    FixtureRetriever,
    ManagedCallError,
    ManagedCallLimitError,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
    ProviderTimeoutError,
    ReplayUnavailableError,
    RetrievalDocument,
    RetrievalRequest,
    StructuredOutputSpec,
    TokenUsage,
    read_recording,
)
from agentrix.managed.errors import ProviderRateLimitError, RetrievalTimeoutError
from agentrix.managed.providers import ProviderCapabilities
from agentrix.regression.models import ComparisonStatus
from agentrix.replay.models import ReplayOutcome
from agentrix.runner.models import RunStatus
from agentrix.scenarios.models import Scenario


def _scenario(
    *,
    assertions: list[dict[str, object]],
    faults: list[dict[str, object]] | None = None,
    limits: dict[str, object] | None = None,
    query: str = "refund policy",
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "managed-rag-run",
            "agent": "rag-agent",
            "input": {"query": query},
            "simulation": {
                "initial_state": {},
                "faults": [] if faults is None else faults,
            },
            "assertions": assertions,
            "limits": {} if limits is None else limits,
        }
    )


def _citation_assertions(decision: str) -> list[dict[str, object]]:
    return [
        {"type": "final_output", "path": ["decision"], "equals": decision},
        {"type": "citations_supported", "path": ["citations"]},
    ]


def _register_rag(
    app: Agentrix, *, stale: bool = False, agent: object | None = None
) -> None:
    app.register_model_provider(
        "offline",
        DeterministicFakeProvider(
            {"support-v1": ModelResponse(content="Refunds are allowed by policy.")}
        ),
    )
    app.register_retriever(
        "policies",
        FixtureRetriever(
            [
                RetrievalDocument(
                    document_id="refund-policy-v1",
                    content="The refund policy allows a refund within 30 days.",
                    version="v1",
                ),
                RetrievalDocument(
                    document_id="shipping-policy-v1",
                    content="The shipping policy is five business days.",
                    version="v1",
                ),
            ],
            stale_documents=(
                [
                    RetrievalDocument(
                        document_id="refund-policy-v0",
                        content="The refund policy allows a refund within 90 days.",
                        version="v0",
                    )
                ]
                if stale
                else ()
            ),
        ),
    )

    app.register_agent("rag-agent", agent if agent is not None else default_agent)


async def default_agent(
    input_data: dict[str, object], context: object
) -> dict[str, object]:
    query = input_data["query"]
    execution = context
    retrieved = await execution.retrievers.search(
        "policies", RetrievalRequest(query=query, top_k=1)
    )
    if not retrieved.documents:
        return {"decision": "insufficient_evidence", "citations": []}
    evidence = "\n".join(item.content for item in retrieved.documents)
    response = await execution.models.generate(
        "offline",
        ModelRequest(
            model="support-v1",
            messages=(
                ModelMessage(role="system", content="Use only supplied evidence."),
                ModelMessage(role="user", content=f"{query}\n{evidence}"),
            ),
        ),
    )
    return {
        "decision": "answered",
        "answer": response.content,
        "citations": [item.document_id for item in retrieved.documents],
    }


def test_run_records_model_and_retrieval_with_one_global_sequence(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("answered"),
                limits={"max_model_calls": 1, "max_retrieval_calls": 1},
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.managed_call_counts == {"model": 1, "retriever": 1}
    assert result.retrieved_document_ids == ("refund-policy-v1",)
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 2
    assert [item.boundary_type for item in recording.interactions] == [
        "retriever",
        "model",
    ]
    assert [item.operation for item in recording.interactions] == ["search", "generate"]
    assert all(not item.effect_ids for item in recording.interactions)


def test_empty_retrieval_is_observed_and_agent_returns_insufficient_evidence(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app)
    scenario = _scenario(
        assertions=_citation_assertions("insufficient_evidence"),
        faults=[
            {
                "target_type": "retriever",
                "target": "policies",
                "occurrence": 1,
                "behavior": "empty_results",
            }
        ],
    )
    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.output == {"decision": "insufficient_evidence", "citations": []}
    assert result.managed_call_counts == {"model": 0, "retriever": 1}
    assert result.retrieved_document_ids == ()
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.interactions[0].fault_behavior == "empty_results"
    assert recording.interactions[0].response is not None


def test_model_timeout_is_typed_recorded_and_does_not_invoke_fake_provider(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def catches_timeout(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            await context.models.generate(
                "offline",
                ModelRequest(
                    model="support-v1",
                    messages=(ModelMessage(role="user", content="refund"),),
                ),
            )
        except ProviderTimeoutError:
            return {"decision": "provider_timeout", "citations": []}
        raise AssertionError("Injected timeout did not occur.")

    _register_rag(app, agent=catches_timeout)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("provider_timeout"),
                faults=[
                    {
                        "target_type": "model",
                        "target": "offline",
                        "occurrence": 1,
                        "behavior": "provider_timeout",
                    }
                ],
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    interaction = recording.interactions[0]
    assert interaction.outcome.value == "provider_timeout"
    assert interaction.response is None
    assert interaction.error is not None


def test_model_call_limit_counts_requests_and_returns_typed_error(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def calls_twice(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        request = ModelRequest(
            model="support-v1",
            messages=(ModelMessage(role="user", content="refund"),),
        )
        await context.models.generate("offline", request)
        try:
            await context.models.generate("offline", request)
        except ManagedCallLimitError:
            return {"decision": "limit_reached", "citations": []}
        raise AssertionError("Second model call was not limited.")

    _register_rag(app, agent=calls_twice)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("limit_reached"),
                limits={"max_model_calls": 1},
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.managed_call_counts == {"model": 2, "retriever": 0}
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert [item.outcome.value for item in recording.interactions] == [
        "success_response",
        "managed_call_limit",
    ]


def test_recorded_model_limit_replays_with_the_typed_limit_error(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def catches_limit(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        request = ModelRequest(
            model="support-v1",
            messages=(ModelMessage(role="user", content="refund"),),
        )
        await context.models.generate("offline", request)
        try:
            await context.models.generate("offline", request)
        except ManagedCallLimitError:
            return {"decision": "limit_reached", "citations": []}
        raise AssertionError("Second model call was not limited.")

    _register_rag(app, agent=catches_limit)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("limit_reached"),
                limits={"max_model_calls": 1},
            ),
            record=True,
        )
    )

    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    limit_error = recording.interactions[1].error
    assert limit_error is not None
    assert limit_error.limit == 1
    assert limit_error.invocation_number == 2
    replay = asyncio.run(app.replay(result.recording_id))
    assert replay.outcome is ReplayOutcome.REPLAYED


def test_retrieval_timeout_is_typed_and_fault_occurrence_is_run_local(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def retrieval_agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            response = await context.retrievers.search(
                "policies", RetrievalRequest(query="refund")
            )
        except RetrievalTimeoutError:
            return {"decision": "retrieval_timeout", "citations": []}
        return {
            "decision": "retrieved",
            "citations": [d.document_id for d in response.documents],
        }

    _register_rag(app, agent=retrieval_agent)
    scenario = _scenario(
        assertions=_citation_assertions("retrieval_timeout"),
        faults=[
            {
                "target_type": "retriever",
                "target": "policies",
                "occurrence": 1,
                "behavior": "retrieval_timeout",
            }
        ],
    )

    first = asyncio.run(app.run(scenario, record=True))
    second = asyncio.run(app.run(scenario, record=True))

    assert first.status is RunStatus.PASSED
    assert second.status is RunStatus.PASSED
    assert (
        first.managed_call_counts
        == second.managed_call_counts
        == {
            "model": 0,
            "retriever": 1,
        }
    )
    assert first.recording_id is not None and second.recording_id is not None
    first_recording = read_recording(first.recording_id, tmp_path / "recordings")
    second_recording = read_recording(second.recording_id, tmp_path / "recordings")
    assert first_recording.interactions[0].outcome.value == "retrieval_timeout"
    assert second_recording.interactions[0].outcome.value == "retrieval_timeout"


def test_stale_retrieval_requires_and_returns_explicit_stale_fixture(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app, stale=True, agent=_async_stale_agent)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("answered"),
                faults=[
                    {
                        "target_type": "retriever",
                        "target": "policies",
                        "occurrence": 1,
                        "behavior": "stale_document",
                    }
                ],
            )
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.retrieved_document_ids == ("refund-policy-v0",)


def test_recorded_rag_replays_without_invoking_live_model_or_retriever(
    tmp_path: Path,
) -> None:
    class CountingProvider:
        calls = 0

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            return ModelResponse(content="Refunds are allowed by policy.")

    class CountingRetriever:
        calls = 0

        async def search(self, request: RetrievalRequest):
            self.calls += 1
            return await FixtureRetriever(
                [
                    RetrievalDocument(
                        document_id="refund-policy-v1",
                        content="The refund policy allows a refund within 30 days.",
                        version="v1",
                    )
                ]
            ).search(request)

    provider = CountingProvider()
    retriever = CountingRetriever()
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    app.register_model_provider("offline", provider)
    app.register_retriever("policies", retriever)
    app.register_agent("rag-agent", default_agent)
    scenario = _scenario(
        assertions=_citation_assertions("answered"),
        limits={"max_model_calls": 1, "max_retrieval_calls": 1},
    )

    run_result = asyncio.run(app.run(scenario, record=True))

    assert run_result.status is RunStatus.PASSED
    assert run_result.recording_id is not None
    assert provider.calls == retriever.calls == 1
    replay_result = asyncio.run(app.replay(run_result.recording_id))
    assert replay_result.outcome is ReplayOutcome.REPLAYED, (
        replay_result.mismatch,
        replay_result.error,
        replay_result.consumed_interaction_count,
    )
    assert replay_result.consumed_interaction_count == 2
    assert provider.calls == retriever.calls == 1


def test_unchanged_recorded_rag_regresses_to_match(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app)
    result = asyncio.run(
        app.run(
            _scenario(assertions=_citation_assertions("answered")),
            record=True,
        )
    )

    assert result.recording_id is not None
    regression = asyncio.run(app.regress(result.recording_id))
    assert regression.status is ComparisonStatus.MATCH, (
        regression.replay_outcome,
        regression.differences,
        regression.diagnostics,
    )


def test_recorded_model_timeout_replays_as_provider_timeout(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def catches_timeout(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            await context.models.generate(
                "offline",
                ModelRequest(
                    model="support-v1",
                    messages=(ModelMessage(role="user", content="refund"),),
                ),
            )
        except ProviderTimeoutError:
            return {"decision": "provider_timeout", "citations": []}
        raise AssertionError("Injected timeout did not occur.")

    _register_rag(app, agent=catches_timeout)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("provider_timeout"),
                faults=[
                    {
                        "target_type": "model",
                        "target": "offline",
                        "occurrence": 1,
                        "behavior": "provider_timeout",
                    }
                ],
            ),
            record=True,
        )
    )
    assert result.recording_id is not None
    replay = asyncio.run(app.replay(result.recording_id))
    assert replay.outcome is ReplayOutcome.REPLAYED


def test_provider_metadata_is_versioned_recorded_and_replayed(tmp_path: Path) -> None:
    class Provider:
        calls = 0

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            return ModelResponse(
                content="answer",
                usage=TokenUsage(input_tokens=2, output_tokens=1, total_tokens=3),
                provider_model_id="provider-selected-model",
                provider_request_id="req-live-1",
            )

    async def agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        response = await context.models.generate(
            "openai-alias",
            ModelRequest(
                model="requested-model",
                messages=(ModelMessage(role="user", content="question"),),
            ),
        )
        return {
            "provider_model_id": response.provider_model_id,
            "provider_request_id": response.provider_request_id,
        }

    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = Provider()
    app.register_model_provider("openai-alias", provider)
    app.register_agent("rag-agent", agent)
    scenario = _scenario(
        assertions=[
            {
                "type": "final_output",
                "path": ["provider_model_id"],
                "equals": "provider-selected-model",
            }
        ]
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 4
    interaction = recording.interactions[0]
    assert interaction.tool_identifier == "openai-alias"
    assert interaction.duration_seconds >= 0
    assert interaction.request_arguments.canonical_json is not None
    request_payload = json.loads(interaction.request_arguments.canonical_json)
    assert request_payload["model"] == "requested-model"
    assert recording.interactions[0].response is not None
    response_payload = json.loads(interaction.response.canonical_json)
    assert response_payload["provider_model_id"] == "provider-selected-model"
    assert response_payload["provider_request_id"] == "req-live-1"
    assert response_payload["usage"] == {
        "input_tokens": 2,
        "output_tokens": 1,
        "total_tokens": 3,
    }

    replay_result = asyncio.run(app.replay(result.recording_id))

    assert replay_result.outcome is ReplayOutcome.REPLAYED
    assert provider.calls == 1


def test_extended_provider_contract_records_schema_v6_and_replays_strictly(
    tmp_path: Path,
) -> None:
    class Provider:
        calls = 0

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            return ModelResponse(
                content='{"answer":"grounded"}',
                finish_reason="STOP",
                provider_metadata={"region": "us-central1"},
            )

    async def agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        response = await context.models.generate(
            "gemini",
            ModelRequest(
                model="configured-model",
                messages=(ModelMessage(role="user", content="question"),),
                response_format=StructuredOutputSpec(type="json_object"),
            ),
        )
        return {"answer": response.content}

    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = Provider()
    app.register_model_provider("gemini", provider)
    app.register_agent("rag-agent", agent)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=[
                    {
                        "type": "final_output",
                        "path": ["answer"],
                        "equals": '{"answer":"grounded"}',
                    }
                ]
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 6
    request_payload = json.loads(
        recording.interactions[0].request_arguments.canonical_json or "{}"
    )
    assert request_payload["response_format"]["type"] == "json_object"
    replay = asyncio.run(app.replay(result.recording_id))
    assert replay.outcome is ReplayOutcome.REPLAYED
    assert provider.calls == 1


def test_gemini_tool_continuation_records_schema_v7_and_replays_strictly(
    tmp_path: Path,
) -> None:
    class Provider:
        capabilities = ProviderCapabilities(
            tool_calls=True,
            multi_turn=True,
            continuation_metadata=("gemini_thought_signature",),
        )
        calls = 0
        signature = "b3BhcXVlLWdlbWluaS1jb250aW51YXRpb24tc2lnbmF0dXJl"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            if self.calls == 1:
                return ModelResponse(
                    tool_calls=(
                        ModelToolCall(
                            call_id="call-gemini-1",
                            name="lookup_policy",
                            arguments={"region": "west"},
                            provider_metadata={
                                "gemini_thought_signature": self.signature
                            },
                        ),
                    ),
                    finish_reason="STOP",
                )
            assert request.messages[1].tool_calls[0].provider_metadata == {
                "gemini_thought_signature": self.signature
            }
            return ModelResponse(content="The policy allows refunds.")

    async def agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        del input_data
        first = await context.models.generate(
            "gemini",
            ModelRequest(
                model="gemini-3.8-flash",
                messages=(ModelMessage(role="user", content="Find the policy"),),
            ),
        )
        answer = await context.models.generate(
            "gemini",
            ModelRequest(
                model="gemini-3.8-flash",
                messages=(
                    ModelMessage(role="user", content="Find the policy"),
                    ModelMessage(
                        role="assistant", content="", tool_calls=first.tool_calls
                    ),
                    ModelMessage(
                        role="tool",
                        name="lookup_policy",
                        tool_call_id="call-gemini-1",
                        content='{"allowed":true}',
                    ),
                ),
            ),
        )
        return {"answer": answer.content}

    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = Provider()
    app.register_model_provider("gemini", provider)
    app.register_agent("rag-agent", agent)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=[
                    {
                        "type": "final_output",
                        "path": ["answer"],
                        "equals": "The policy allows refunds.",
                    }
                ]
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 7
    response_payload = json.loads(
        recording.interactions[0].response.canonical_json or "{}"
    )
    assert response_payload["tool_calls"][0]["provider_metadata"] == {
        "gemini_thought_signature": provider.signature
    }
    replay = asyncio.run(app.replay(result.recording_id))
    assert replay.outcome is ReplayOutcome.REPLAYED
    assert provider.calls == 2


def test_provider_failure_request_id_is_versioned_and_replayed(tmp_path: Path) -> None:
    class Provider:
        calls = 0

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            raise ProviderRateLimitError(provider_request_id="req-rate-limit-1")

    async def agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            await context.models.generate(
                "openai-alias",
                ModelRequest(
                    model="requested-model",
                    messages=(ModelMessage(role="user", content="question"),),
                ),
            )
        except ProviderRateLimitError as error:
            return {"provider_request_id": error.provider_request_id}
        raise AssertionError("The provider rate limit should be preserved.")

    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider = Provider()
    app.register_model_provider("openai-alias", provider)
    app.register_agent("rag-agent", agent)
    scenario = _scenario(
        assertions=[
            {
                "type": "final_output",
                "path": ["provider_request_id"],
                "equals": "req-rate-limit-1",
            }
        ]
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 4
    assert recording.interactions[0].error is not None
    assert recording.interactions[0].error.provider_request_id == "req-rate-limit-1"

    replay_result = asyncio.run(app.replay(result.recording_id))

    assert replay_result.outcome is ReplayOutcome.REPLAYED
    assert provider.calls == 1


@pytest.mark.parametrize(
    ("behavior", "outcome"),
    [
        ("provider_timeout", "provider_timeout"),
        ("provider_error", "provider_error"),
        ("rate_limit", "rate_limit"),
        ("malformed_output", "malformed_model_response"),
    ],
)
def test_model_faults_are_structured_and_never_fabricate_responses(
    tmp_path: Path, behavior: str, outcome: str
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def catches_managed_failure(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            await context.models.generate(
                "offline",
                ModelRequest(
                    model="support-v1",
                    messages=(ModelMessage(role="user", content="refund"),),
                ),
            )
        except ManagedCallError:
            return {"decision": "failure", "citations": []}
        return {"decision": "unexpected", "citations": []}

    _register_rag(app, agent=catches_managed_failure)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("failure"),
                faults=[
                    {
                        "target_type": "model",
                        "target": "offline",
                        "occurrence": 1,
                        "behavior": behavior,
                    }
                ],
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.recording_id is not None
    interaction = read_recording(
        result.recording_id, tmp_path / "recordings"
    ).interactions[0]
    assert interaction.outcome.value == outcome
    assert interaction.response is None
    assert interaction.error is not None


@pytest.mark.parametrize(
    ("behavior", "outcome"),
    [
        ("retrieval_timeout", "retrieval_timeout"),
        ("backend_error", "retrieval_error"),
        ("malformed_response", "malformed_retrieval_response"),
    ],
)
def test_retrieval_failures_are_recorded_without_synthetic_documents(
    tmp_path: Path, behavior: str, outcome: str
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def catches_managed_failure(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        try:
            await context.retrievers.search(
                "policies", RetrievalRequest(query="refund policy")
            )
        except ManagedCallError:
            return {"decision": "failure", "citations": []}
        return {"decision": "unexpected", "citations": []}

    _register_rag(app, agent=catches_managed_failure)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("failure"),
                faults=[
                    {
                        "target_type": "retriever",
                        "target": "policies",
                        "occurrence": 1,
                        "behavior": behavior,
                    }
                ],
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.retrieved_document_ids == ()
    assert result.recording_id is not None
    interaction = read_recording(
        result.recording_id, tmp_path / "recordings"
    ).interactions[0]
    assert interaction.outcome.value == outcome
    assert interaction.response is None
    assert interaction.error is not None


def test_partial_retrieval_captures_only_observed_documents(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def requests_two_documents(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        retrieved = await context.retrievers.search(
            "policies", RetrievalRequest(query="policy", top_k=5)
        )
        return {
            "decision": "answered" if retrieved.documents else "insufficient_evidence",
            "citations": [document.document_id for document in retrieved.documents],
        }

    _register_rag(app, agent=requests_two_documents)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("answered"),
                faults=[
                    {
                        "target_type": "retriever",
                        "target": "policies",
                        "occurrence": 1,
                        "behavior": "partial_results",
                    }
                ],
            ),
            record=True,
        )
    )

    assert result.status is RunStatus.PASSED
    assert len(result.retrieved_document_ids) == 1
    assert result.retrieved_document_ids[0] in {
        "refund-policy-v1",
        "shipping-policy-v1",
    }
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.interactions[0].fault_behavior == "partial_results"
    assert recording.interactions[0].response is not None


def test_partial_retrieval_returns_an_empty_subset_for_one_document(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=_citation_assertions("insufficient_evidence"),
                faults=[
                    {
                        "target_type": "retriever",
                        "target": "policies",
                        "occurrence": 1,
                        "behavior": "partial_results",
                    }
                ],
            )
        )
    )

    assert result.status is RunStatus.PASSED
    assert result.retrieved_document_ids == ()


def test_concurrent_runs_have_isolated_managed_counts_and_recordings(
    tmp_path: Path,
) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    _register_rag(app)
    scenario = _scenario(
        assertions=_citation_assertions("answered"),
        limits={"max_model_calls": 1, "max_retrieval_calls": 1},
    )

    async def run_both():
        return await asyncio.gather(
            app.run(scenario, record=True), app.run(scenario, record=True)
        )

    first, second = asyncio.run(run_both())

    assert first.run_id != second.run_id
    assert first.recording_id != second.recording_id
    assert first.status is second.status is RunStatus.PASSED
    assert (
        first.managed_call_counts
        == second.managed_call_counts
        == {
            "model": 1,
            "retriever": 1,
        }
    )


def test_cancellation_propagates_through_a_managed_model_call(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")
    provider_started = asyncio.Event()

    class WaitingProvider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            provider_started.set()
            await asyncio.Event().wait()

    async def calls_model(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        await context.models.generate(
            "waiting",
            ModelRequest(
                model="support-v1",
                messages=(ModelMessage(role="user", content="refund"),),
            ),
        )
        return {"decision": "unexpected"}

    app.register_model_provider("waiting", WaitingProvider())
    app.register_agent("rag-agent", calls_model)

    async def cancel_run() -> None:
        run_task = asyncio.create_task(
            app.run(_scenario(assertions=_citation_assertions("answered")), record=True)
        )
        await asyncio.wait_for(provider_started.wait(), timeout=1)
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError) as cancellation:
            await run_task
        assert run_task.done()
        assert any(
            "Requested recording" in note
            for note in getattr(cancellation.value, "__notes__", ())
        )
        recording_files = tuple((tmp_path / "recordings").glob("*/recording.json"))
        assert len(recording_files) == 1
        recording = read_recording(
            recording_files[0].parent.name, tmp_path / "recordings"
        )
        assert recording.completeness.status.value == "COMPLETE"
        assert recording.execution_metadata is not None
        assert recording.execution_metadata.run_status.value == "ERROR"
        assert recording.interactions[0].outcome.value == "cancelled"

    asyncio.run(cancel_run())


async def _async_stale_agent(
    input_data: dict[str, object], context: object
) -> dict[str, object]:
    retrieved = await context.retrievers.search(
        "policies", RetrievalRequest(query="refund policy")
    )
    response = await context.models.generate(
        "offline",
        ModelRequest(
            model="support-v1",
            messages=(ModelMessage(role="user", content="policy"),),
        ),
    )
    return {
        "decision": "answered",
        "answer": response.content,
        "citations": [document.document_id for document in retrieved.documents],
    }


def test_changed_model_request_diverges_during_strict_replay(tmp_path: Path) -> None:
    recording_dir = tmp_path / "recordings"
    source_app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recording_dir)
    _register_rag(source_app)
    source_result = asyncio.run(
        source_app.run(
            _scenario(assertions=_citation_assertions("answered")), record=True
        )
    )
    assert source_result.recording_id is not None

    async def changed_agent(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        retrieved = await context.retrievers.search(
            "policies", RetrievalRequest(query="refund policy", top_k=1)
        )
        response = await context.models.generate(
            "offline",
            ModelRequest(
                model="changed-model",
                messages=(
                    ModelMessage(role="system", content="Use only supplied evidence."),
                    ModelMessage(
                        role="user",
                        content=(
                            "refund policy\n"
                            + "\n".join(item.content for item in retrieved.documents)
                        ),
                    ),
                ),
            ),
        )
        return {
            "decision": "answered",
            "answer": response.content,
            "citations": [document.document_id for document in retrieved.documents],
        }

    replay_app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recording_dir)
    replay_app.register_agent("rag-agent", changed_agent)
    replay = asyncio.run(replay_app.replay(source_result.recording_id))

    assert replay.outcome is ReplayOutcome.DIVERGED
    assert replay.mismatch is not None
    assert replay.mismatch.sequence == 2


def test_sensitive_model_request_is_unavailable_for_replay(tmp_path: Path) -> None:
    app = Agentrix(report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings")

    async def exposes_secret_schema(
        input_data: dict[str, object], context: object
    ) -> dict[str, object]:
        await context.retrievers.search(
            "policies", RetrievalRequest(query="refund policy")
        )
        response = await context.models.generate(
            "offline",
            ModelRequest(
                model="support-v1",
                messages=(ModelMessage(role="user", content="policy"),),
                tools=(
                    ModelToolDefinition(
                        name="lookup",
                        parameters={"properties": {"api_token": {"type": "string"}}},
                    ),
                ),
            ),
        )
        return {"answer": response.content}

    _register_rag(app, agent=exposes_secret_schema)
    result = asyncio.run(
        app.run(
            _scenario(
                assertions=[
                    {
                        "type": "final_output",
                        "path": ["answer"],
                        "equals": "Refunds are allowed by policy.",
                    }
                ]
            ),
            record=True,
        )
    )

    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert recording.interactions[1].request_arguments.availability == "redacted"
    with pytest.raises(ReplayUnavailableError, match="request arguments.*unavailable"):
        asyncio.run(app.replay(result.recording_id))


def test_changed_agent_output_is_reported_as_regression(tmp_path: Path) -> None:
    recording_dir = tmp_path / "recordings"

    def agent_with_answer(answer: str):
        async def agent(
            input_data: dict[str, object], context: object
        ) -> dict[str, object]:
            retrieved = await context.retrievers.search(
                "policies", RetrievalRequest(query="refund policy")
            )
            response = await context.models.generate(
                "offline",
                ModelRequest(
                    model="support-v1",
                    messages=(ModelMessage(role="user", content="policy"),),
                ),
            )
            return {
                "decision": "answered",
                "answer": answer,
                "provider_text": response.content,
                "citations": [document.document_id for document in retrieved.documents],
            }

        return agent

    source_app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recording_dir)
    _register_rag(source_app, agent=agent_with_answer("Refunds are allowed."))
    source_result = asyncio.run(
        source_app.run(
            _scenario(assertions=_citation_assertions("answered")), record=True
        )
    )
    assert source_result.recording_id is not None

    regression_app = Agentrix(report_dir=tmp_path / "runs", recording_dir=recording_dir)
    regression_app.register_agent(
        "rag-agent", agent_with_answer("Refunds are never allowed.")
    )
    regression = asyncio.run(regression_app.regress(source_result.recording_id))

    assert regression.status is ComparisonStatus.REGRESSION
    assert any(
        difference.category.value == "agent_output"
        for difference in regression.differences
    )
