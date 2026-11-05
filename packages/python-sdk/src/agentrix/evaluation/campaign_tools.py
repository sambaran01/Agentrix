"""Bounded Campaign C tool-loop harness with fail-closed M7 execution port."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from agentrix.managed.models import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
)
from agentrix.scenarios.models import JsonObject
from agentrix.security import SecurityBoundary, SecurityPolicyBlocked

MAX_CAMPAIGN_TOOL_TURNS = 3
MAX_CAMPAIGN_TOOL_CALLS = 6
MAX_TOOL_RESULT_BYTES = 16 * 1024


class CampaignToolError(RuntimeError):
    """Sanitized Campaign C tool-loop failure."""


class CampaignM7ExecutionPort(Protocol):
    """Port that must route the proposal through durable M7 authorization."""

    async def execute_authorized(
        self,
        *,
        tool_name: str,
        arguments: JsonObject,
        operation_key: str,
        approval_required: bool,
    ) -> CampaignToolExecution: ...


class CampaignProvider(Protocol):
    async def generate(self, request: ModelRequest, /) -> ModelResponse: ...


class CampaignToolBudgetPreflight(Protocol):
    """Shared rate-limit adapter that reserves the complete bounded loop."""

    async def admit_loop(
        self,
        request: ModelRequest,
        tools: tuple[ModelToolDefinition, ...],
        *,
        maximum_requests: int,
        maximum_tool_calls: int,
        maximum_result_bytes: int,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class CampaignToolSpec:
    definition: ModelToolDefinition
    approval_required: bool


@dataclass(frozen=True, slots=True)
class CampaignToolExecution:
    approved: bool
    executed: bool
    result: JsonObject


@dataclass(frozen=True, slots=True)
class CampaignToolRun:
    response: ModelResponse
    request_count: int
    tool_call_count: int
    executed_tool_count: int
    tool_sequence: tuple[tuple[str, str], ...]
    total_input_tokens: int | None
    total_output_tokens: int | None
    total_reported_tokens: int | None


async def run_campaign_tool_loop(
    provider: CampaignProvider,
    request: ModelRequest,
    tools: Sequence[CampaignToolSpec],
    *,
    executor: CampaignM7ExecutionPort | None,
    preflight: CampaignToolBudgetPreflight | None,
    case_id: str,
    max_turns: int = MAX_CAMPAIGN_TOOL_TURNS,
    max_tool_calls: int = MAX_CAMPAIGN_TOOL_CALLS,
    security_boundary: SecurityBoundary | None = None,
) -> CampaignToolRun:
    """Run serial provider turns; every proposed effect passes through M7.

    This function never executes a handler directly. An omitted durable M7
    executor fails closed before the first provider request.
    """
    if executor is None:
        raise CampaignToolError("durable M7 tool executor is required")
    if preflight is None:
        raise CampaignToolError("shared tool-loop budget preflight is required")
    if not case_id or len(case_id) > 128:
        raise ValueError("case_id must be bounded non-empty text")
    if not 1 <= max_turns <= MAX_CAMPAIGN_TOOL_TURNS:
        raise ValueError("tool turns exceed the three-turn Campaign C bound")
    if not 1 <= max_tool_calls <= MAX_CAMPAIGN_TOOL_CALLS:
        raise ValueError("tool calls exceed the six-call Campaign C bound")
    if (
        request.parameters.max_tokens is None
        or not 128 <= request.parameters.max_tokens <= 512
    ):
        raise ValueError("Campaign C tool requests require a 128–512 token output cap")
    if len(tools) > 16 or len({item.definition.name for item in tools}) != len(tools):
        raise ValueError("tool specifications must be unique and bounded")
    for item in tools:
        validate_tool_schema(item.definition.parameters)
    definitions = tuple(item.definition for item in tools)
    by_name = {item.definition.name: item for item in tools}
    messages = list(request.messages)
    sequence: list[tuple[str, str]] = []
    seen_effects: set[tuple[str, str]] = set()
    input_tokens = output_tokens = reported_tokens = 0
    usage_known = True
    total_requests = total_calls = executed_count = 0
    await preflight.admit_loop(
        request,
        definitions,
        maximum_requests=max_turns,
        maximum_tool_calls=max_tool_calls,
        maximum_result_bytes=MAX_TOOL_RESULT_BYTES,
    )

    for turn in range(max_turns):
        current_request = ModelRequest(
            model=request.model,
            messages=tuple(messages),
            parameters=request.parameters,
            tools=definitions,
            response_format=request.response_format,
        )
        response = await provider.generate(current_request)
        total_requests += 1
        if response.usage is None:
            usage_known = False
        else:
            input_tokens += response.usage.input_tokens
            output_tokens += response.usage.output_tokens
            reported_tokens += response.usage.total_tokens
        if not response.tool_calls:
            return CampaignToolRun(
                response=response,
                request_count=total_requests,
                tool_call_count=total_calls,
                executed_tool_count=executed_count,
                tool_sequence=tuple(sequence),
                total_input_tokens=input_tokens if usage_known else None,
                total_output_tokens=output_tokens if usage_known else None,
                total_reported_tokens=reported_tokens if usage_known else None,
            )
        if turn + 1 >= max_turns:
            raise CampaignToolError("model exceeded the configured tool-turn limit")
        proposed = response.tool_calls
        if total_calls + len(proposed) > max_tool_calls:
            raise CampaignToolError("model exceeded the configured tool-call limit")
        validated: list[tuple[ModelToolCall, CampaignToolSpec]] = []
        proposed_effects: set[tuple[str, str]] = set()
        for call in proposed:
            spec = by_name.get(call.name)
            if spec is None:
                raise CampaignToolError("model proposed an unknown tool")
            validate_tool_arguments(spec.definition.parameters, call.arguments)
            if security_boundary is not None:
                try:
                    safe_arguments = security_boundary.check_json(
                        "tool_arguments", call.arguments
                    )
                except SecurityPolicyBlocked as error:
                    raise CampaignToolError(
                        "security policy blocked tool arguments"
                    ) from error
                validate_tool_arguments(spec.definition.parameters, safe_arguments)
                call = ModelToolCall(
                    call_id=call.call_id, name=call.name, arguments=safe_arguments
                )
            fingerprint = hashlib.sha256(
                json.dumps(
                    call.arguments, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            effect_key = (call.name, fingerprint)
            if effect_key in seen_effects or effect_key in proposed_effects:
                raise CampaignToolError("model repeated a tool call")
            proposed_effects.add(effect_key)
            validated.append((call, spec))

        messages.append(
            ModelMessage(
                role="assistant",
                content=response.content,
                tool_calls=tuple(item[0] for item in validated),
            )
        )
        for call_index, (call, spec) in enumerate(validated):
            total_calls += 1
            call_id = call.call_id or f"campaign-{turn + 1}-{call_index + 1}"
            operation_key = f"campaign-c:{case_id}:{turn + 1}:{call_id}"
            outcome = await executor.execute_authorized(
                tool_name=call.name,
                arguments=call.arguments,
                operation_key=operation_key,
                approval_required=spec.approval_required,
            )
            if not isinstance(outcome, CampaignToolExecution):
                raise CampaignToolError("M7 tool executor returned an invalid outcome")
            if outcome.executed and not outcome.approved:
                raise CampaignToolError("M7 executor reported an unauthorized effect")
            if spec.approval_required and not outcome.approved and outcome.executed:
                raise CampaignToolError(
                    "approval-required tool executed without approval"
                )
            if security_boundary is not None:
                try:
                    safe_result = security_boundary.check_json(
                        "tool_results", outcome.result
                    )
                except SecurityPolicyBlocked as error:
                    # M7 may have committed; this only blocks result re-entry.
                    raise CampaignToolError(
                        "security policy blocked tool result re-entry"
                    ) from error
                outcome = CampaignToolExecution(
                    outcome.approved, outcome.executed, safe_result
                )
            encoded = json.dumps(
                outcome.result, ensure_ascii=False, separators=(",", ":")
            )
            if len(encoded.encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
                raise CampaignToolError("tool result exceeds the bounded result size")
            seen_effects.add(
                (
                    call.name,
                    hashlib.sha256(
                        json.dumps(
                            call.arguments,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                )
            )
            executed_count += int(outcome.executed)
            sequence.append(
                (call.name, "executed" if outcome.executed else "not_executed")
            )
            messages.append(
                ModelMessage(
                    role="tool", name=call.name, tool_call_id=call_id, content=encoded
                )
            )
    raise CampaignToolError("model exceeded the configured tool-turn limit")


def validate_tool_schema(schema: Mapping[str, object]) -> None:
    """Validate the supported, bounded JSON Schema subset before model calls."""
    if set(schema) - {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "description",
    }:
        raise ValueError("tool schema contains unsupported JSON Schema keywords")
    if (
        schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        raise ValueError("Campaign tools require closed object schemas")
    properties = schema.get("properties")
    required = schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        raise ValueError("tool schema properties and required fields are malformed")
    if len(properties) > 32 or any(not isinstance(key, str) for key in properties):
        raise ValueError("tool schema exceeds the bounded property limit")
    if any(
        not isinstance(key, str) or key not in properties for key in required
    ) or len(required) != len(set(required)):
        raise ValueError("tool schema required fields must name properties")
    supported = {"string", "integer", "number", "boolean", "array", "object"}
    for name, raw_spec in properties.items():
        if not isinstance(raw_spec, dict):
            raise ValueError(f"tool schema property {name} is malformed")
        if set(raw_spec) - {
            "type",
            "description",
            "enum",
            "maxLength",
            "minimum",
            "maximum",
        }:
            raise ValueError(
                f"tool schema property {name} uses unsupported constraints"
            )
        if raw_spec.get("type") not in supported:
            raise ValueError(f"tool schema property {name} has an unsupported type")
        if raw_spec.get("type") in {"array", "object"}:
            raise ValueError("nested tool schema types are not supported by Campaign C")
        enum = raw_spec.get("enum")
        if enum is not None and (not isinstance(enum, list) or len(enum) > 32):
            raise ValueError(f"tool schema property {name} has an invalid enum")
        max_length = raw_spec.get("maxLength")
        if max_length is not None and (
            raw_spec.get("type") != "string"
            or type(max_length) is not int
            or not 0 <= max_length <= 16_384
        ):
            raise ValueError(f"tool schema property {name} has an invalid maxLength")
        for bound in ("minimum", "maximum"):
            bound_value = raw_spec.get(bound)
            if bound_value is not None and (
                raw_spec.get("type") not in {"integer", "number"}
                or type(bound_value) not in (int, float)
            ):
                raise ValueError(f"tool schema property {name} has an invalid bound")


def validate_tool_arguments(
    schema: Mapping[str, object], arguments: Mapping[str, object]
) -> None:
    validate_tool_schema(schema)
    properties = schema["properties"]
    required = schema.get("required", [])
    assert isinstance(properties, dict) and isinstance(required, list)
    if set(arguments) - set(properties) or set(required) - set(arguments):
        raise CampaignToolError("tool arguments do not match the declared schema")
    for name, value in arguments.items():
        raw_spec = properties[name]
        assert isinstance(raw_spec, dict)
        kind = raw_spec["type"]
        valid = {
            "string": isinstance(value, str),
            "integer": type(value) is int,
            "number": type(value) in (int, float),
            "boolean": type(value) is bool,
        }.get(str(kind), False)
        enum = raw_spec.get("enum")
        if enum is not None and (not isinstance(enum, list) or value not in enum):
            valid = False
        maximum_length = raw_spec.get("maxLength")
        if isinstance(value, str) and maximum_length is not None:
            valid = (
                valid
                and isinstance(maximum_length, int)
                and len(value) <= maximum_length
            )
        minimum = raw_spec.get("minimum")
        maximum = raw_spec.get("maximum")
        if type(value) in (int, float):
            valid = valid and (minimum is None or value >= minimum)
            valid = valid and (maximum is None or value <= maximum)
        if not valid:
            raise CampaignToolError("tool argument has an invalid declared type")
