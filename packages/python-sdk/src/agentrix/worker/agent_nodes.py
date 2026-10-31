"""Pure, deterministic Agentrix workflow nodes for offline worker acceptance.

These nodes exercise the existing durable worker protocol without granting a
worker arbitrary provider credentials or network access. Live BYOK inference
must use a separate effect-aware coordinator contract before it is registered.
"""

from __future__ import annotations

import re
from time import perf_counter_ns
from typing import cast

from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from agentrix.managed.providers import DeterministicFakeProvider, ModelProviderRegistry
from agentrix.scenarios.models import JsonObject, JsonValue

from .errors import WorkerHandlerError
from .registry import HandlerSafety, WorkerExecutionContext, WorkerRegistry

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")


def build_deterministic_agent_registry(
    *, model_id: str, response: ModelResponse
) -> WorkerRegistry:
    """Create the four pure workflow handlers using a local fixture provider.

    The fixture provider is configured by trusted worker code; workflow input
    cannot choose the returned text or instantiate a provider. This builder is
    intended for local acceptance and offline execution only.
    """
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("fixture model ID must be non-empty")

    providers = ModelProviderRegistry()
    providers.register(
        "agentrix_fixture", DeterministicFakeProvider({model_id: response})
    )
    registry = WorkerRegistry()

    async def workflow_input(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_node_input")
        return payload

    async def prompt_template(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict) or not isinstance(
            payload.get("template"), str
        ):
            raise WorkerHandlerError("invalid_prompt_template")
        values = payload.get("values", {})
        if not isinstance(values, dict):
            raise WorkerHandlerError("invalid_prompt_values")

        def render(match: re.Match[str]) -> str:
            value: object = values
            for part in match.group(1).split("."):
                if not isinstance(value, dict) or part not in value:
                    raise WorkerHandlerError("missing_template_reference")
                value = value[part]
            if isinstance(value, str):
                return value
            import json

            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

        rendered = _PLACEHOLDER.sub(render, payload["template"])
        if "{{" in rendered or "}}" in rendered:
            raise WorkerHandlerError("invalid_template_reference")
        return {"prompt": rendered}

    async def llm_model_call(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_model_input")
        prompt = payload.get("user_prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise WorkerHandlerError("missing_model_prompt")
        system_prompt = payload.get("system_prompt")
        if system_prompt is not None and not isinstance(system_prompt, str):
            raise WorkerHandlerError("invalid_system_prompt")
        configured_model = payload.get("model", model_id)
        if configured_model != model_id:
            raise WorkerHandlerError("fixture_model_unavailable")
        maximum = payload.get("max_output_tokens", 128)
        temperature = payload.get("temperature")
        try:
            parameters = GenerationParameters(
                max_tokens=maximum, temperature=temperature
            )
        except (TypeError, ValueError):
            raise WorkerHandlerError("invalid_model_parameters") from None
        messages = []
        if isinstance(system_prompt, str) and system_prompt:
            messages.append(ModelMessage(role="system", content=system_prompt))
        messages.append(ModelMessage(role="user", content=prompt))
        request = ModelRequest(
            model=model_id, messages=tuple(messages), parameters=parameters
        )
        started = perf_counter_ns()
        result = await providers.get("agentrix_fixture").generate(request)
        if not result.content.strip():
            raise WorkerHandlerError("empty_model_response")
        response = ModelResponse.model_validate(result, strict=True)
        elapsed_ms = max(0, (perf_counter_ns() - started) // 1_000_000)
        usage = response.usage
        return {
            "text": response.content,
            "provider": "agentrix_fixture",
            "model": response.provider_model_id or model_id,
            "usage": (
                None
                if usage is None
                else {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_tokens": usage.total_tokens,
                }
            ),
            "latency_ms": elapsed_ms,
            "request_id": response.provider_request_id,
            "finish_reason": response.finish_reason,
        }

    async def workflow_output(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_output_input")
        if "value" not in payload:
            raise WorkerHandlerError("missing_output_value")
        return cast(JsonObject, {"result": payload["value"]})

    handlers = (
        ("python.agentrix.workflow_input", workflow_input),
        ("python.agentrix.prompt_template", prompt_template),
        ("python.agentrix.llm_fixture", llm_model_call),
        ("python.agentrix.workflow_output", workflow_output),
    )
    for identifier, handler in handlers:
        registry.register(identifier, handler, safety=HandlerSafety.PURE)
    return registry
