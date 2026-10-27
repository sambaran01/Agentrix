"""Redaction helpers for recording payloads."""

from typing import cast

from agentrix.recording.canonical import parse_canonical_json
from agentrix.recording.models import CapturedPayload, Recording
from agentrix.scenarios.models import JsonValue
from agentrix.sensitive import is_sensitive_name


def _sensitive_paths(value: JsonValue, path: str = "$") -> tuple[str, ...]:
    paths: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if is_sensitive_name(key, child):
                paths.append(child_path)
            else:
                paths.extend(_sensitive_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            paths.extend(_sensitive_paths(child, f"{path}[{index}]"))
    return tuple(paths)


def redact_payload(payload: CapturedPayload, *, force: bool = False) -> CapturedPayload:
    if payload.availability != "available" or payload.canonical_json is None:
        return payload
    if force:
        paths: tuple[str, ...] = ("$",)
    else:
        value = parse_canonical_json(payload.canonical_json)
        paths = _sensitive_paths(cast(JsonValue, value))
    if not paths:
        return payload
    return CapturedPayload(
        availability="redacted",
        unavailable_reason="sensitive_field",
        unavailable_paths=paths,
    )


def redact_recording(recording: Recording) -> Recording:
    if recording.canonicalization_version != "agentrix-json-v1":
        unavailable = CapturedPayload(
            availability="unavailable",
            unavailable_reason="unsupported_canonicalization",
        )
        interactions = tuple(
            interaction.model_copy(
                update={
                    "request_arguments": (
                        unavailable
                        if interaction.request_arguments.availability == "available"
                        else interaction.request_arguments
                    ),
                    "idempotency_key": (
                        unavailable
                        if interaction.idempotency_key is not None
                        and interaction.idempotency_key.availability == "available"
                        else interaction.idempotency_key
                    ),
                    "response": (
                        unavailable
                        if interaction.response is not None
                        and interaction.response.availability == "available"
                        else interaction.response
                    ),
                }
            )
            for interaction in recording.interactions
        )
        return recording.model_copy(
            update={
                "agent_input": (
                    unavailable
                    if recording.agent_input is not None
                    and recording.agent_input.availability == "available"
                    else recording.agent_input
                ),
                "interactions": interactions,
            }
        )

    interactions = tuple(
        interaction.model_copy(
            update={
                "request_arguments": redact_payload(interaction.request_arguments),
                "idempotency_key": (
                    None
                    if interaction.idempotency_key is None
                    else redact_payload(interaction.idempotency_key, force=True)
                ),
                "response": (
                    None
                    if interaction.response is None
                    else redact_payload(interaction.response)
                ),
            }
        )
        for interaction in recording.interactions
    )
    return recording.model_copy(
        update={
            "agent_input": (
                None
                if recording.agent_input is None
                else redact_payload(recording.agent_input)
            ),
            "interactions": interactions,
        }
    )
