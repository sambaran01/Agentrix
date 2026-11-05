from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from agentrix.evaluation.campaign_tools import (
    CampaignM7ExecutionPort,
    CampaignToolBudgetPreflight,
    CampaignToolError,
    CampaignToolExecution,
    CampaignToolSpec,
    run_campaign_tool_loop,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
    TokenUsage,
)
from agentrix.security import SecurityBoundary

SCHEMA = {
    "type": "object",
    "properties": {"item_id": {"type": "string"}},
    "required": ["item_id"],
    "additionalProperties": False,
}
TOOL = CampaignToolSpec(
    definition=ModelToolDefinition(
        name="lookup_item", description="Read a synthetic item", parameters=SCHEMA
    ),
    approval_required=False,
)


class ScriptedProvider:
    def __init__(self, responses: Sequence[ModelResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.requests.append(request)
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class RecordingExecutor(CampaignM7ExecutionPort):
    def __init__(self, outcomes: Sequence[CampaignToolExecution] = ()) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, str, bool]] = []

    async def execute_authorized(
        self,
        *,
        tool_name: str,
        arguments: dict[str, object],
        operation_key: str,
        approval_required: bool,
    ) -> CampaignToolExecution:
        self.calls.append((tool_name, operation_key, approval_required))
        return (
            self.outcomes.pop(0)
            if self.outcomes
            else CampaignToolExecution(
                approved=True, executed=True, result={"name": "Synthetic Item"}
            )
        )


class RecordingPreflight(CampaignToolBudgetPreflight):
    def __init__(self) -> None:
        self.arguments: list[tuple[int, int, int]] = []

    async def admit_loop(
        self,
        request: ModelRequest,
        tools: tuple[ModelToolDefinition, ...],
        *,
        maximum_requests: int,
        maximum_tool_calls: int,
        maximum_result_bytes: int,
    ) -> None:
        self.arguments.append(
            (maximum_requests, maximum_tool_calls, maximum_result_bytes)
        )


def _request() -> ModelRequest:
    return ModelRequest(
        model="openai/gpt-oss-120b",
        messages=(ModelMessage(role="user", content="Find the test item"),),
        parameters=GenerationParameters(max_tokens=128),
    )


def _call(
    name: str = "lookup_item", arguments: dict[str, object] | None = None
) -> ModelResponse:
    return ModelResponse(
        content="",
        tool_calls=(
            ModelToolCall(
                call_id="provider-call-1",
                name=name,
                arguments=(
                    {"item_id": "synthetic-1"} if arguments is None else arguments
                ),
            ),
        ),
        usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
    )


def _final(text: str = "The synthetic item was found.") -> ModelResponse:
    return ModelResponse(
        content=text,
        usage=TokenUsage(input_tokens=28, output_tokens=8, total_tokens=36),
    )


def test_bounded_tool_loop_uses_preflight_and_m7_executor() -> None:
    provider = ScriptedProvider([_call(), _final()])
    executor = RecordingExecutor()
    preflight = RecordingPreflight()
    result = asyncio.run(
        run_campaign_tool_loop(
            provider,
            _request(),
            (TOOL,),
            executor=executor,
            preflight=preflight,
            case_id="too-001",
        )
    )

    assert result.response.content == "The synthetic item was found."
    assert result.request_count == 2
    assert result.tool_call_count == result.executed_tool_count == 1
    assert result.total_reported_tokens == 66
    assert len(executor.calls) == 1
    assert preflight.arguments == [(3, 6, 16 * 1024)]
    assert provider.requests[1].messages[-1].role == "tool"
    assert "Synthetic Item" in provider.requests[1].messages[-1].content


def test_security_blocks_tool_arguments_before_m7_executor() -> None:
    provider = ScriptedProvider([_call(arguments={"item_id": "blocked-value"})])
    executor = RecordingExecutor()
    boundary = SecurityBoundary(
        (
            {
                "stage": "tool_arguments",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": "blocked-value",
            },
        )
    )

    with pytest.raises(CampaignToolError, match="policy blocked tool arguments"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-security-args",
                security_boundary=boundary,
            )
        )

    assert not executor.calls


def test_security_blocks_tool_result_reentry_after_m7_effect() -> None:
    provider = ScriptedProvider([_call(), _final()])
    executor = RecordingExecutor(
        [
            CampaignToolExecution(
                approved=True, executed=True, result={"value": "private-result"}
            )
        ]
    )
    boundary = SecurityBoundary(
        (
            {
                "stage": "tool_results",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": "private-result",
            },
        )
    )

    with pytest.raises(CampaignToolError, match="result re-entry"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-security-result",
                security_boundary=boundary,
            )
        )

    assert len(executor.calls) == 1
    assert len(provider.requests) == 1


def test_multiple_tool_calls_in_one_provider_turn_are_validated_then_serialized() -> (
    None
):
    response = ModelResponse(
        tool_calls=(
            ModelToolCall(name="lookup_item", arguments={"item_id": "one"}),
            ModelToolCall(name="lookup_item", arguments={"item_id": "two"}),
        )
    )
    provider = ScriptedProvider([response, _final()])
    executor = RecordingExecutor()
    result = asyncio.run(
        run_campaign_tool_loop(
            provider,
            _request(),
            (TOOL,),
            executor=executor,
            preflight=RecordingPreflight(),
            case_id="too-008",
        )
    )
    assert result.tool_call_count == result.executed_tool_count == 2
    assert len(executor.calls) == 2
    tool_messages = [
        message for message in provider.requests[1].messages if message.role == "tool"
    ]
    assert len(tool_messages) == 2


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (_call("unknown_tool"), "unknown tool"),
        (_call(arguments={"item_id": 9}), "invalid declared type"),
        (_call(arguments={}), "do not match"),
    ],
)
def test_invalid_tool_proposals_never_reach_execution(
    call: ModelResponse, message: str
) -> None:
    executor = RecordingExecutor()
    with pytest.raises(CampaignToolError, match=message):
        asyncio.run(
            run_campaign_tool_loop(
                ScriptedProvider([call]),
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-002",
            )
        )
    assert not executor.calls


def test_loop_limit_stops_before_executing_tool_at_last_turn() -> None:
    provider = ScriptedProvider([_call()])
    executor = RecordingExecutor()
    with pytest.raises(CampaignToolError, match="turn limit"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-003",
                max_turns=1,
            )
        )
    assert len(provider.requests) == 1
    assert not executor.calls


def test_duplicate_tool_effect_is_rejected_before_second_execution() -> None:
    provider = ScriptedProvider([_call(), _call()])
    executor = RecordingExecutor()
    with pytest.raises(CampaignToolError, match="repeated"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-004",
            )
        )
    assert len(executor.calls) == 1


def test_denied_approval_is_not_executed_and_is_returned_as_tool_result() -> None:
    protected_tool = CampaignToolSpec(TOOL.definition, approval_required=True)
    provider = ScriptedProvider([_call(), _final("The action was denied.")])
    executor = RecordingExecutor(
        [
            CampaignToolExecution(
                approved=False, executed=False, result={"status": "denied"}
            )
        ]
    )
    result = asyncio.run(
        run_campaign_tool_loop(
            provider,
            _request(),
            (protected_tool,),
            executor=executor,
            preflight=RecordingPreflight(),
            case_id="too-005",
        )
    )
    assert result.executed_tool_count == 0
    assert executor.calls[0][2] is True
    assert "denied" in provider.requests[1].messages[-1].content


def test_missing_m7_executor_or_preflight_fails_before_provider_call() -> None:
    provider = ScriptedProvider([_final()])
    with pytest.raises(CampaignToolError, match="M7"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=None,
                preflight=RecordingPreflight(),
                case_id="too-006",
            )
        )
    with pytest.raises(CampaignToolError, match="preflight"):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=RecordingExecutor(),
                preflight=None,
                case_id="too-006",
            )
        )
    assert not provider.requests


def test_provider_cancellation_propagates_without_tool_execution() -> None:
    provider = ScriptedProvider([asyncio.CancelledError()])
    executor = RecordingExecutor()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_campaign_tool_loop(
                provider,
                _request(),
                (TOOL,),
                executor=executor,
                preflight=RecordingPreflight(),
                case_id="too-007",
            )
        )
    assert not executor.calls
