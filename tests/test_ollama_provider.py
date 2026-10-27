from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from agentrix import (
    Agentrix,
    ExecutionContext,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
)
from agentrix.managed.errors import (
    MalformedModelResponseError,
    OptionalProviderDependencyError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.ollama import OllamaProvider
from agentrix.managed.providers import ProviderCapabilities, provider_capabilities
from agentrix.replay.models import ReplayOutcome
from agentrix.scenarios.models import Scenario


def request() -> ModelRequest:
    return ModelRequest(
        model="local:latest", messages=(ModelMessage(role="user", content="Hi"),)
    )


def completion(**overrides: object) -> dict[str, object]:
    return {
        "model": "local:latest",
        "message": {"role": "assistant", "content": "Hello"},
        "done": True,
        **overrides,
    }


def test_chat_sends_nonstreaming_request_and_maps_observed_counts() -> None:
    def handle(raw: httpx.Request) -> httpx.Response:
        assert raw.url == "http://127.0.0.1:11434/api/chat"
        assert json.loads(raw.content) == {
            "model": "local:latest",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": False,
            "options": {},
        }
        return httpx.Response(200, json=completion(prompt_eval_count=3, eval_count=2))

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            response = await OllamaProvider(client=client).generate(request())
        assert response.content == "Hello"
        assert response.provider_model_id == "local:latest"
        assert response.provider_request_id is None
        assert response.usage is not None
        assert response.usage.model_dump() == {
            "input_tokens": 3,
            "output_tokens": 2,
            "total_tokens": 5,
        }

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload",
    [
        completion(done=False),
        {},
        completion(message={}),
        completion(message={"role": "assistant", "content": ""}),
        completion(prompt_eval_count=True, eval_count=2),
        completion(model=""),
        completion(
            message={
                "role": "assistant",
                "content": "Hi",
                "tool_calls": [{"function": {"name": "x"}}],
            }
        ),
    ],
)
def test_malformed_results_fail_closed(payload: dict[str, object]) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        ) as client:
            with pytest.raises(MalformedModelResponseError):
                await OllamaProvider(client=client).generate(request())

    asyncio.run(run())


@pytest.mark.parametrize(
    "status,error_type,attempts",
    [
        (404, ProviderModelNotFoundError, 1),
        (429, ProviderRateLimitError, 3),
        (503, ProviderConnectionError, 3),
    ],
)
def test_status_errors_are_sanitized_and_retries_bounded(
    status: int, error_type: type[Exception], attempts: int
) -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": "secret-body"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with pytest.raises(error_type) as raised:
                await OllamaProvider(client=client, max_retries=2).generate(request())
            assert "secret-body" not in str(raised.value)

    asyncio.run(run())
    assert calls == attempts


@pytest.mark.parametrize(
    "error,error_type",
    [
        (httpx.ConnectError("secret"), ProviderConnectionError),
        (httpx.ReadTimeout("secret"), ProviderTimeoutError),
    ],
)
def test_transport_failures_are_typed(
    error: Exception, error_type: type[Exception]
) -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        raise error

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with pytest.raises(error_type):
                await OllamaProvider(client=client).generate(request())

    asyncio.run(run())


def test_cancellation_propagates_and_wall_clock_timeout_is_enforced() -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = OllamaProvider(client=client, timeout_seconds=0.01)
            with pytest.raises(ProviderTimeoutError):
                await provider.generate(request())
            task = asyncio.create_task(provider.generate(request()))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_health_lists_only_installed_models_and_missing_model_is_clear() -> None:
    def handle(raw: httpx.Request) -> httpx.Response:
        assert raw.method == "GET" and raw.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "local:latest"}]})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = OllamaProvider(client=client, model="local:latest")
            assert await provider.health_check() == ("local:latest",)
            with pytest.raises(ProviderModelNotFoundError):
                await provider.health_check(model="absent")

    asyncio.run(run())


def test_unsupported_tools_are_rejected_before_network() -> None:
    async def run() -> None:
        provider = OllamaProvider()
        with pytest.raises(ProviderConfigurationError):
            await provider.generate(
                request().model_copy(
                    update={
                        "tools": (ModelToolDefinition(name="lookup", parameters={}),)
                    }
                )
            )

    asyncio.run(run())


def test_capabilities_are_explicit_without_breaking_legacy_providers() -> None:
    assert provider_capabilities(OllamaProvider()).streaming is False
    assert provider_capabilities(OllamaProvider()).tool_calls is False
    assert provider_capabilities(object()) == ProviderCapabilities()


def test_missing_httpx_is_an_optional_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.managed import ollama

    def unavailable(_: str) -> object:
        raise ImportError

    monkeypatch.setattr(ollama.importlib, "import_module", unavailable)
    with pytest.raises(OptionalProviderDependencyError, match=r"agentrix\[ollama\]"):
        ollama._httpx()


@pytest.mark.parametrize("counts", [{}, {"prompt_eval_count": 3}])
def test_absent_or_partial_counts_do_not_fabricate_usage(
    counts: dict[str, int],
) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=completion(**counts))
            )
        ) as client:
            response = await OllamaProvider(client=client).generate(request())
            assert response.usage is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "content",
    [b"not-json", b"[]", b"x" * (256 * 1024 + 1), b"[" * 20_000 + b"0" + b"]" * 20_000],
    ids=["non-json", "non-object", "oversize", "deeply-nested-within-byte-limit"],
)
def test_invalid_json_and_oversize_responses_are_bounded(content: bytes) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=content)
            )
        ) as client:
            with pytest.raises(MalformedModelResponseError):
                await OllamaProvider(client=client).generate(request())

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload", [{}, {"models": None}, {"models": [{"name": ""}]}, {"models": [None]}]
)
def test_malformed_model_lists_fail_closed(payload: dict[str, object]) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        ) as client:
            with pytest.raises(MalformedModelResponseError):
                await OllamaProvider(client=client).list_models()

    asyncio.run(run())


def test_retry_recovers_and_maps_generation_options() -> None:
    from agentrix.managed.models import GenerationParameters

    calls = 0

    def handle(raw: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert json.loads(raw.content)["options"] == {
            "temperature": 0.0,
            "top_p": 0.8,
            "num_predict": 16,
            "seed": 3,
            "stop": ["END"],
        }
        if calls == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=completion())

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            response = await OllamaProvider(client=client, max_retries=1).generate(
                request().model_copy(
                    update={
                        "parameters": GenerationParameters(
                            temperature=0.0,
                            top_p=0.8,
                            max_tokens=16,
                            seed=3,
                            stop=("END",),
                        )
                    }
                )
            )
            assert response.content == "Hello"

    asyncio.run(run())
    assert calls == 2


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com",
        "http://user:secret@127.0.0.1:11434",
        "http://127.0.0.1:11434/?token=x",
        "file:///tmp/socket",
    ],
)
def test_endpoint_rejects_remote_hosts_credentials_and_query(endpoint: str) -> None:
    with pytest.raises(ValueError):
        OllamaProvider(endpoint=endpoint)


def test_strict_replay_never_calls_ollama(tmp_path: Path) -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert calls == 1, "Replay must never contact Ollama"
        return httpx.Response(200, json=completion())

    async def run() -> None:
        app = Agentrix(
            report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            app.register_model_provider("ollama", OllamaProvider(client=client))

            async def agent(
                _input: object, context: ExecutionContext
            ) -> dict[str, str]:
                response = await context.models.generate("ollama", request())
                return {"answer": response.content}

            app.register_agent("ollama-agent", agent)
            scenario = Scenario.model_validate(
                {
                    "schema_version": 1,
                    "id": "ollama-replay",
                    "agent": "ollama-agent",
                    "input": {},
                    "simulation": {"initial_state": {}, "faults": []},
                    "assertions": [
                        {"type": "final_output", "path": ["answer"], "equals": "Hello"}
                    ],
                }
            )
            result = await app.run(scenario, record=True)
            assert result.recording_id is not None
            replay = await app.replay(result.recording_id)
            assert replay.outcome is ReplayOutcome.REPLAYED

    asyncio.run(run())
    assert calls == 1
