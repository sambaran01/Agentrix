"""Explicitly allowlisted BYOK model-call worker handler."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any, cast

from agentrix.managed.errors import ManagedCallError
from agentrix.managed.groq import GROQ_API_BASE_URL, GroqProvider
from agentrix.managed.models import GenerationParameters, ModelMessage, ModelRequest
from agentrix.scenarios.models import JsonValue

from .errors import WorkerHandlerError
from .registry import HandlerSafety, WorkerExecutionContext, WorkerRegistry

LLM_HANDLER_ID = "python.agentrix.llm_model_call"


def register_groq_llm_handler(
    registry: WorkerRegistry,
    *,
    client_factory: Callable[..., object] | None = None,
) -> None:
    """Register Groq BYOK only; WorkerRegistry enforces explicit allowlisting."""

    async def execute(
        payload: JsonValue | None, context: WorkerExecutionContext
    ) -> JsonValue:
        if not isinstance(payload, dict):
            raise WorkerHandlerError("invalid_llm_input")
        credential = context.provider_credential
        if credential is None or credential.provider_id != "groq":
            raise WorkerHandlerError("provider_credential_unavailable")
        model_id = payload.get("model_id")
        if model_id != credential.model_id:
            raise WorkerHandlerError("provider_model_mismatch")
        system_prompt = payload.get("system_prompt", "")
        user_prompt = payload.get("user_prompt")
        if (
            not isinstance(user_prompt, str)
            or not user_prompt.strip()
            or len(user_prompt.encode("utf-8")) > 256 * 1024
            or not isinstance(system_prompt, str)
            or len(system_prompt.encode("utf-8")) > 256 * 1024
        ):
            raise WorkerHandlerError("invalid_llm_prompt")
        max_tokens_value = payload.get("max_output_tokens", 512)
        temperature_value = payload.get("temperature")
        if (
            not isinstance(max_tokens_value, int)
            or isinstance(max_tokens_value, bool)
            or not 1 <= max_tokens_value <= 4096
        ):
            raise WorkerHandlerError("invalid_llm_parameters")
        temperature: float | None
        if temperature_value is None:
            temperature = None
        elif isinstance(temperature_value, (int, float)) and not isinstance(
            temperature_value, bool
        ):
            temperature = float(temperature_value)
            if not 0 <= temperature <= 2:
                raise WorkerHandlerError("invalid_llm_parameters")
        else:
            raise WorkerHandlerError("invalid_llm_parameters")
        max_tokens = max_tokens_value
        lifecycle = context.inference_lifecycle
        if lifecycle is None or context.inference_attempt_id is None:
            raise WorkerHandlerError("inference_admission_unavailable")
        if client_factory is None:
            try:
                openai = importlib.import_module("openai")
            except ImportError:
                raise WorkerHandlerError("provider_dependency_missing") from None
            factory = cast(Any, openai).AsyncOpenAI
        else:
            factory = client_factory
        try:
            client = factory(
                api_key=credential.reveal_api_key(),
                base_url=GROQ_API_BASE_URL,
                timeout=30.0,
                max_retries=0,
            )
        except Exception:
            raise WorkerHandlerError("provider_client_configuration") from None
        provider = GroqProvider(
            client=client,
            timeout_seconds=30,
            max_retries=0,
            before_dispatch=lifecycle.mark_dispatched,
        )
        messages: list[ModelMessage] = []
        if system_prompt:
            messages.append(ModelMessage(role="system", content=system_prompt))
        messages.append(ModelMessage(role="user", content=user_prompt))
        try:
            request = ModelRequest(
                model=credential.model_id,
                messages=tuple(messages),
                parameters=GenerationParameters(
                    max_tokens=max_tokens, temperature=temperature
                ),
            )
            await lifecycle.reserve()
            try:
                response = await provider.generate(request)
            except ManagedCallError as error:
                code = _safe_provider_error_code(error.code)
                raise WorkerHandlerError(code) from None
            except WorkerHandlerError:
                raise
            except Exception:
                raise WorkerHandlerError("provider_call_failed") from None
        except ManagedCallError as error:
            raise WorkerHandlerError(_safe_provider_error_code(error.code)) from None
        except WorkerHandlerError:
            raise
        except Exception:
            raise WorkerHandlerError("provider_call_failed") from None
        finally:
            close = getattr(client, "close", None)
            async_close = getattr(client, "aclose", None)
            try:
                if callable(async_close):
                    await async_close()
                elif callable(close):
                    close()
            except Exception:
                pass
        if not response.content.strip():
            raise WorkerHandlerError("provider_empty_completion")
        usage = response.usage
        result: dict[str, JsonValue] = {
            "text": response.content,
            "provider_id": "groq",
            "model_id": credential.model_id,
            "input_tokens": 0 if usage is None else usage.input_tokens,
            "output_tokens": 0 if usage is None else usage.output_tokens,
            "total_tokens": 0 if usage is None else usage.total_tokens,
            "reasoning_tokens": _optional_reasoning_tokens(provider),
            "request_id": response.provider_request_id,
            "finish_reason": response.finish_reason,
        }
        try:
            await lifecycle.complete(
                request_id=response.provider_request_id,
                input_tokens=None if usage is None else usage.input_tokens,
                output_tokens=None if usage is None else usage.output_tokens,
                reasoning_tokens=_optional_reasoning_tokens(provider),
                latency_ms=_provider_latency(provider),
                finish_reason=response.finish_reason,
                result=result,
            )
        except Exception:
            raise WorkerHandlerError("inference_result_persistence_failed") from None
        return result

    registry.register(LLM_HANDLER_ID, execute, safety=HandlerSafety.EFFECTFUL)


def _safe_provider_error_code(code: str) -> str:
    allowed = {
        "provider_authentication",
        "provider_model_not_found",
        "provider_rate_limit",
        "provider_timeout",
        "provider_connection",
        "provider_unavailable",
        "malformed_model_response",
        "provider_safety_blocked",
    }
    return code if code in allowed else "provider_call_failed"


def _provider_metrics(provider: object) -> dict[str, object]:
    metrics = getattr(provider, "last_call_metrics", None)
    return metrics if isinstance(metrics, dict) else {}


def _optional_reasoning_tokens(provider: object) -> int | None:
    value = _provider_metrics(provider).get("reasoning_tokens")
    return value if type(value) is int and value >= 0 else None


def _provider_latency(provider: object) -> int:
    value = _provider_metrics(provider).get("latency_ms")
    return (
        max(0, min(3_600_000, round(value))) if isinstance(value, (int, float)) else 0
    )
