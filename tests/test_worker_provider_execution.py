from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest

from agentrix.managed.errors import ManagedCallError
from agentrix.managed.models import ModelResponse, TokenUsage
from agentrix.worker.credentials import ResolvedProviderCredential
from agentrix.worker.errors import InvalidWorkerHandlerError, WorkerHandlerError
from agentrix.worker.provider_execution import LLM_HANDLER_ID, register_groq_llm_handler
from agentrix.worker.registry import (
    HandlerSafety,
    InferenceLifecycle,
    WorkerExecutionContext,
    WorkerRegistry,
)


def _context(credential: ResolvedProviderCredential) -> WorkerExecutionContext:
    now = datetime.now(UTC)
    return WorkerExecutionContext(
        workflow_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438a8"),
        step_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438a9"),
        attempt_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438aa"),
        attempt_number=1,
        fencing_token=1,
        operation_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438ab"),
        lease_expires_at=now,
        execution_deadline_at=now,
        worker_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438ac"),
        has_input=True,
        cancellation=asyncio.Event(),
        provider_credential=credential,
        inference_attempt_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438ae"),
        inference_lifecycle=_fake_lifecycle(),
    )


def _fake_lifecycle() -> InferenceLifecycle:
    async def no_op() -> None:
        return None

    async def complete(**_: object) -> None:
        return None

    return InferenceLifecycle(reserve=no_op, mark_dispatched=no_op, complete=complete)


def _credential() -> ResolvedProviderCredential:
    return ResolvedProviderCredential(
        credential_id=UUID("8f58c5d7-460f-43df-bf51-ec30d9d438ad"),
        provider_id="groq",
        model_id="openai/gpt-oss-120b",
        _secret=bytearray(b"synthetic-secret"),
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_effectful_handler_is_allowlisted_and_uses_managed_groq_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.worker import provider_execution

    seen: dict[str, object] = {}

    class Client:
        async def aclose(self) -> None:
            seen["closed"] = True

    class FakeProvider:
        def __init__(
            self,
            *,
            client: object,
            timeout_seconds: float,
            max_retries: int,
            before_dispatch: object,
        ) -> None:
            seen["provider_client"] = client
            seen["timeout"] = timeout_seconds
            seen["provider_retries"] = max_retries
            self.before_dispatch = before_dispatch

        async def generate(self, request: object) -> ModelResponse:
            seen["request"] = request
            await self.before_dispatch()  # type: ignore[operator]
            return ModelResponse(
                content="fixture answer",
                provider_request_id="req_fixture_1",
                finish_reason="stop",
                usage=TokenUsage(input_tokens=8, output_tokens=5, total_tokens=13),
            )

    monkeypatch.setattr(provider_execution, "GroqProvider", FakeProvider)
    registry = WorkerRegistry(effectful_handler_allowlist=(LLM_HANDLER_ID,))
    register_groq_llm_handler(
        registry,
        client_factory=lambda **kwargs: seen.update(kwargs) or Client(),
    )
    assert registry.safety_for(LLM_HANDLER_ID) is HandlerSafety.EFFECTFUL
    credential = _credential()
    result = await registry.execute(
        LLM_HANDLER_ID,
        {
            "provider_id": "groq",
            "model_id": "openai/gpt-oss-120b",
            "system_prompt": "Be concise.",
            "user_prompt": "Question",
            "max_output_tokens": 128,
            "temperature": 0.1,
        },
        _context(credential),
    )
    assert result == {
        "text": "fixture answer",
        "provider_id": "groq",
        "model_id": "openai/gpt-oss-120b",
        "input_tokens": 8,
        "output_tokens": 5,
        "total_tokens": 13,
        "reasoning_tokens": None,
        "request_id": "req_fixture_1",
        "finish_reason": "stop",
    }
    assert seen["api_key"] == "synthetic-secret"
    assert seen["base_url"] == "https://api.groq.com/openai/v1"
    assert seen["max_retries"] == 0
    assert seen["provider_retries"] == 0
    assert seen["closed"] is True
    assert "synthetic-secret" not in repr(result)
    registry.close()


def test_effectful_registration_requires_specific_allowlist() -> None:
    registry = WorkerRegistry()
    with pytest.raises(InvalidWorkerHandlerError, match="not explicitly allowlisted"):
        register_groq_llm_handler(registry)
    registry.close()


@pytest.mark.anyio
async def test_empty_completion_fails_and_does_not_expose_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.worker import provider_execution

    class Client:
        async def aclose(self) -> None:
            pass

    class EmptyProvider:
        def __init__(self, **_: object) -> None:
            pass

        async def generate(self, _: object) -> ModelResponse:
            return ModelResponse(content=" ")

    monkeypatch.setattr(provider_execution, "GroqProvider", EmptyProvider)
    registry = WorkerRegistry(effectful_handler_allowlist=(LLM_HANDLER_ID,))
    register_groq_llm_handler(registry, client_factory=lambda **_: Client())
    with pytest.raises(WorkerHandlerError) as error:
        await registry.execute(
            LLM_HANDLER_ID,
            {
                "provider_id": "groq",
                "model_id": "openai/gpt-oss-120b",
                "user_prompt": "x",
            },
            _context(_credential()),
        )
    assert error.value.error_code == "provider_empty_completion"
    registry.close()


@pytest.mark.anyio
async def test_provider_failure_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentrix.worker import provider_execution

    class Client:
        async def aclose(self) -> None:
            pass

    class FailingProvider:
        def __init__(self, **_: object) -> None:
            pass

        async def generate(self, _: object) -> ModelResponse:
            raise ManagedCallError(
                "provider_authentication", "credential synthetic-secret rejected"
            )

    monkeypatch.setattr(provider_execution, "GroqProvider", FailingProvider)
    registry = WorkerRegistry(effectful_handler_allowlist=(LLM_HANDLER_ID,))
    register_groq_llm_handler(registry, client_factory=lambda **_: Client())
    with pytest.raises(WorkerHandlerError) as error:
        await registry.execute(
            LLM_HANDLER_ID,
            {
                "provider_id": "groq",
                "model_id": "openai/gpt-oss-120b",
                "user_prompt": "x",
            },
            _context(_credential()),
        )
    assert error.value.error_code == "provider_authentication"
    assert "synthetic-secret" not in str(error.value)
    registry.close()
