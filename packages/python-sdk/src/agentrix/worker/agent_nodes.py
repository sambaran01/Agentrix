"""Pure, deterministic Agentrix workflow nodes for offline worker acceptance.

These nodes exercise the existing durable worker protocol without granting a
worker arbitrary provider credentials or network access. Live BYOK inference
must use a separate effect-aware coordinator contract before it is registered.
"""

from __future__ import annotations

import re
from collections.abc import Callable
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
from .provider_execution import LLM_HANDLER_ID, register_groq_llm_handler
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

    return _build_agent_registry(model_id=model_id, response=response)


def build_groq_byok_agent_registry(
    *, client_factory: Callable[..., object] | None = None
) -> WorkerRegistry:
    """Create the real four-node workflow handlers with managed Groq BYOK.

    This entry point is intended for an explicitly trusted Python worker app.
    The provider adapter and its request lifecycle are identical to production;
    ``client_factory`` exists so local acceptance can route requests to a local
    OpenAI-compatible endpoint without changing the provider adapter.
    """
    registry = WorkerRegistry(effectful_handler_allowlist=(LLM_HANDLER_ID,))
    _register_input_prompt_output(registry)
    register_groq_llm_handler(registry, client_factory=client_factory)
    return registry


def _build_agent_registry(*, model_id: str, response: ModelResponse) -> WorkerRegistry:
    providers = ModelProviderRegistry()
    providers.register(
        "agentrix_fixture", DeterministicFakeProvider({model_id: response})
    )
    registry = WorkerRegistry()
    _register_input_prompt_output(registry)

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
        if maximum is not None and (
            not isinstance(maximum, int) or isinstance(maximum, bool)
        ):
            raise WorkerHandlerError("invalid_model_parameters")
        if temperature is not None and (
            not isinstance(temperature, (int, float)) or isinstance(temperature, bool)
        ):
            raise WorkerHandlerError("invalid_model_parameters")
        try:
            parameters = GenerationParameters(
                max_tokens=maximum,
                temperature=None if temperature is None else float(temperature),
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
        parsed_response = ModelResponse.model_validate(result, strict=True)
        elapsed_ms = max(0, (perf_counter_ns() - started) // 1_000_000)
        usage = parsed_response.usage
        return {
            "text": parsed_response.content,
            "provider": "agentrix_fixture",
            "model": parsed_response.provider_model_id or model_id,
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
            "request_id": parsed_response.provider_request_id,
            "finish_reason": parsed_response.finish_reason,
        }

    registry.register(
        "python.agentrix.llm_fixture", llm_model_call, safety=HandlerSafety.PURE
    )
    return registry


def _register_input_prompt_output(registry: WorkerRegistry) -> None:

    async def workflow_input(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_node_input")
        return payload

    async def prompt_template(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_prompt_template")
        template = payload.get("template")
        if not isinstance(template, str):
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

        rendered = _PLACEHOLDER.sub(render, template)
        if "{{" in rendered or "}}" in rendered:
            raise WorkerHandlerError("invalid_template_reference")
        return {"prompt": rendered}

    async def workflow_output(
        payload: JsonValue | None, _context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_output_input")
        if "value" not in payload:
            raise WorkerHandlerError("missing_output_value")
        return cast(JsonObject, {"result": payload["value"]})

    for identifier, handler in (
        ("python.agentrix.workflow_input", workflow_input),
        ("python.agentrix.prompt_template", prompt_template),
        ("python.agentrix.workflow_output", workflow_output),
    ):
        registry.register(identifier, handler, safety=HandlerSafety.PURE)
