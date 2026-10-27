"""Zero-network acceptance against the installed official provider SDKs."""

from __future__ import annotations

import asyncio
import json
import selectors
import time
from types import SimpleNamespace

import pytest

from agentrix.integrations.gemini_embeddings import GeminiEmbeddings
from agentrix.integrations.vectordb import pgvector as pgvector_module
from agentrix.integrations.vectordb.base import VectorIndexProfile
from agentrix.integrations.vectordb.pgvector import PgVectorRetriever
from agentrix.managed.anthropic import AnthropicProvider
from agentrix.managed.gemini import GeminiProvider
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
    RetrievalRequest,
    StructuredOutputSpec,
)
from agentrix.managed.openrouter import OpenRouterProvider

httpx = pytest.importorskip("httpx")
httpx2 = pytest.importorskip("httpx2")
genai = pytest.importorskip("google.genai")
anthropic_sdk = pytest.importorskip("anthropic")
openai_sdk = pytest.importorskip("openai")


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


def test_google_sdk_serializes_gemini_request_and_normalizes_response() -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(
            (
                request.url.host,
                request.url.path,
                json.loads(request.content),
            )
        )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": "Gemini reply"}],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 3,
                    "candidatesTokenCount": 2,
                    "totalTokenCount": 5,
                },
                "modelVersion": "gemini-3.8-flash",
            },
        )

    request = ModelRequest(
        model="gemini-3.8-flash",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="Say hello."),
        ),
        parameters=GenerationParameters(max_tokens=12),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = genai.Client(
            api_key="fixture-gemini-key",
            http_options=genai.types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                api_version="v1beta",
                httpx_async_client=transport,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )
        try:
            return await GeminiProvider(client=client, timeout_seconds=2).generate(
                request
            )
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "Gemini reply"
    assert response.provider_model_id == "gemini-3.8-flash"
    assert response.finish_reason == "STOP"
    assert response.usage is not None and response.usage.total_tokens == 5
    assert len(requests) == 1
    host, path, body = requests[0]
    assert host == "generativelanguage.googleapis.com"
    assert path == "/v1beta/models/gemini-3.8-flash:generateContent"
    assert body["systemInstruction"] == {
        "parts": [{"text": "Be concise."}],
        "role": "user",
    }
    assert body["contents"] == [{"role": "user", "parts": [{"text": "Say hello."}]}]
    assert body["generationConfig"] == {"maxOutputTokens": 12}


def test_anthropic_sdk_serializes_messages_and_normalizes_usage() -> None:
    requests: list[tuple[str, str, dict[str, object], object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(
            (
                request.url.host,
                request.url.path,
                json.loads(request.content),
                request.headers.get("authorization"),
            )
        )
        return httpx2.Response(
            200,
            json={
                "id": "msg_fixture",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [{"type": "text", "text": "Claude reply"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 4, "output_tokens": 3},
            },
        )

    request = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(
            ModelMessage(role="system", content="Be concise."),
            ModelMessage(role="user", content="Say hello."),
        ),
        parameters=GenerationParameters(max_tokens=12),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key="fixture-anthropic-key",
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        try:
            return await AnthropicProvider(client=client, timeout_seconds=2).generate(
                request
            )
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "Claude reply"
    assert response.provider_model_id == "claude-sonnet-5-5"
    assert response.finish_reason == "end_turn"
    assert response.usage is not None and response.usage.total_tokens == 7
    assert len(requests) == 1
    host, path, body, credential = requests[0]
    assert host == "api.anthropic.com"
    assert path == "/v1/messages"
    assert credential == "Bearer fixture-anthropic-key"
    assert body["model"] == "claude-sonnet-5-5"
    assert body["system"] == "Be concise."
    assert body["messages"] == [{"role": "user", "content": "Say hello."}]
    assert body["max_tokens"] == 12
    assert "temperature" not in body
    assert "top_p" not in body


def test_openai_sdk_serializes_openrouter_request_and_normalizes_usage() -> None:
    requests: list[tuple[str, str, dict[str, object], object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(
            (
                request.url.host,
                request.url.path,
                json.loads(request.content),
                request.headers.get("authorization"),
            )
        )
        return httpx2.Response(
            200,
            json={
                "id": "gen_fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-6.1-terra-pro",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "OpenRouter reply",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 3,
                    "total_tokens": 7,
                },
            },
        )

    request = ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(ModelMessage(role="user", content="Say hello."),),
        parameters=GenerationParameters(max_tokens=12),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            return await OpenRouterProvider(client=client, timeout_seconds=2).generate(
                request
            )
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "OpenRouter reply"
    assert response.provider_model_id == "openai/gpt-6.1-terra-pro"
    assert response.finish_reason == "stop"
    assert response.usage is not None and response.usage.total_tokens == 7
    assert len(requests) == 1
    host, path, body, credential = requests[0]
    assert host == "openrouter.ai"
    assert path == "/api/v1/chat/completions"
    assert credential == "Bearer fixture-openrouter-key"
    assert body["model"] == "openai/gpt-6.1-terra-pro"
    assert body["messages"] == [{"role": "user", "content": "Say hello."}]
    assert body["max_tokens"] == 12


def test_google_sdk_serializes_function_tool_declaration() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": "I can look that up."}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    query = ModelRequest(
        model="gemini-3.8-flash",
        messages=(ModelMessage(role="user", content="Find policy P-1."),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                description="Look up a policy by ID.",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                    "required": ["policy_id"],
                    "additionalProperties": False,
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = genai.Client(
            api_key="fixture-gemini-key",
            http_options=genai.types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                api_version="v1beta",
                httpx_async_client=transport,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )
        try:
            return await GeminiProvider(client=client).generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "I can look that up."
    assert requests[0]["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "lookup_policy",
                    "description": "Look up a policy by ID.",
                    "parameters_json_schema": {
                        "type": "object",
                        "properties": {"policy_id": {"type": "string"}},
                        "required": ["policy_id"],
                        "additionalProperties": False,
                    },
                }
            ]
        }
    ]


def test_google_sdk_serializes_json_schema_output() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": '{"answer":"yes"}'}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    query = ModelRequest(
        model="gemini-3.8-flash",
        messages=(ModelMessage(role="user", content="Return an answer."),),
        response_format=StructuredOutputSpec(
            type="json_schema",
            name="answer",
            schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = genai.Client(
            api_key="fixture-gemini-key",
            http_options=genai.types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                api_version="v1beta",
                httpx_async_client=transport,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )
        try:
            return await GeminiProvider(client=client).generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == '{"answer":"yes"}'
    assert requests[0]["generationConfig"] == {
        "responseMimeType": "application/json",
        "responseJsonSchema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
        },
    }


def test_anthropic_sdk_serializes_tool_definitions() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_tool_fixture",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [{"type": "text", "text": "I can look that up."}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 4, "output_tokens": 3},
            },
        )

    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Find policy P-1."),),
        parameters=GenerationParameters(max_tokens=12),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                description="Look up a policy by ID.",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                    "required": ["policy_id"],
                    "additionalProperties": False,
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key="fixture-anthropic-key",
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = AnthropicProvider(
                client=client,
                model_capabilities={"claude-sonnet-5-5": ("tool_calls",)},
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "I can look that up."
    assert requests[0]["tools"] == [
        {
            "name": "lookup_policy",
            "description": "Look up a policy by ID.",
            "input_schema": {
                "type": "object",
                "properties": {"policy_id": {"type": "string"}},
                "required": ["policy_id"],
                "additionalProperties": False,
            },
        }
    ]


def test_anthropic_sdk_serializes_json_schema_output_config() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_json_fixture",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [{"type": "text", "text": '{"answer":"yes"}'}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 4, "output_tokens": 3},
            },
        )

    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Return an answer."),),
        parameters=GenerationParameters(max_tokens=12),
        response_format=StructuredOutputSpec(
            type="json_schema",
            name="answer",
            schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key="fixture-anthropic-key",
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = AnthropicProvider(
                client=client,
                model_capabilities={"claude-sonnet-5-5": ("structured_outputs",)},
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == '{"answer":"yes"}'
    assert requests[0]["output_config"] == {
        "format": {
            "type": "json_schema",
            "schema": {"type": "object", "properties": {"answer": {"type": "string"}}},
        }
    }


def test_openai_sdk_serializes_openrouter_tool_definitions() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "gen_tool_fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-6.1-terra-pro",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "I can look it up.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 3,
                    "total_tokens": 7,
                },
            },
        )

    query = ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(ModelMessage(role="user", content="Find policy P-1."),),
        parameters=GenerationParameters(max_tokens=12),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                description="Look up a policy by ID.",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                    "required": ["policy_id"],
                    "additionalProperties": False,
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = OpenRouterProvider(
                client=client,
                model_capabilities={
                    "openai/gpt-6.1-terra-pro": ("tool_calls",),
                },
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == "I can look it up."
    assert requests[0]["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup_policy",
                "description": "Look up a policy by ID.",
                "parameters": {
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                    "required": ["policy_id"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
        }
    ]


def test_openai_sdk_serializes_openrouter_json_schema_response_format() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "gen_json_fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-6.1-terra-pro",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"answer":"yes"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 3,
                    "total_tokens": 7,
                },
            },
        )

    query = ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(ModelMessage(role="user", content="Return an answer."),),
        parameters=GenerationParameters(max_tokens=12),
        response_format=StructuredOutputSpec(
            type="json_schema",
            name="answer",
            schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = OpenRouterProvider(
                client=client,
                model_capabilities={
                    "openai/gpt-6.1-terra-pro": ("structured_outputs",),
                },
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert response.content == '{"answer":"yes"}'
    assert requests[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "answer",
            "strict": True,
            "schema": {"type": "object", "properties": {"answer": {"type": "string"}}},
        },
    }


def test_google_sdk_serializes_embedding_batch_profile_and_order() -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []
    vectors = ([0.1] * 128, [0.2] * 128)

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(
            (
                request.url.host,
                request.url.path,
                json.loads(request.content),
            )
        )
        return httpx.Response(
            200,
            json={"embeddings": [{"values": list(vector)} for vector in vectors]},
        )

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    client = genai.Client(
        api_key="fixture-gemini-key",
        http_options=genai.types.HttpOptions(
            base_url="https://generativelanguage.googleapis.com",
            api_version="v1beta",
            httpx_client=transport,
            retry_options=genai.types.HttpRetryOptions(attempts=1),
        ),
    )
    try:
        embeddings = GeminiEmbeddings(dimension=128, client=client)
        actual = embeddings.embed_documents(("doc-a", "doc-b"))
    finally:
        transport.close()

    assert actual == tuple(tuple(vector) for vector in vectors)
    assert len(requests) == 1
    host, path, body = requests[0]
    assert host == "generativelanguage.googleapis.com"
    assert path == "/v1beta/models/gemini-embedding-001:batchEmbedContents"
    assert body["requests"] == [
        {
            "model": "models/gemini-embedding-001",
            "content": {"role": "user", "parts": [{"text": "doc-a"}]},
            "taskType": "RETRIEVAL_DOCUMENT",
            "outputDimensionality": 128,
        },
        {
            "model": "models/gemini-embedding-001",
            "content": {"role": "user", "parts": [{"text": "doc-b"}]},
            "taskType": "RETRIEVAL_DOCUMENT",
            "outputDimensionality": 128,
        },
    ]


def test_gemini_query_embeddings_reach_pgvector_with_matching_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedding_requests: list[dict[str, object]] = []
    query_vector = [0.7] * 128

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        embedding_requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"embeddings": [{"values": query_vector}]},
        )

    vector_arguments: list[tuple[object, ...]] = []
    query_arguments: list[tuple[object, ...]] = []

    class FakeCursor:
        def __init__(self, rows: tuple[tuple[object, ...], ...]) -> None:
            self.rows = rows

        def fetchone(self):  # type: ignore[no-untyped-def]
            return self.rows[0] if self.rows else None

        def fetchall(self):  # type: ignore[no-untyped-def]
            return list(self.rows)

    class FakeVector(list):
        def __init__(self, values) -> None:  # type: ignore[no-untyped-def]
            vector_arguments.append(tuple(values))
            super().__init__(values)

    class FakeConnection:
        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_exc) -> None:  # type: ignore[no-untyped-def]
            return None

        def execute(self, sql, parameters=()):  # type: ignore[no-untyped-def]
            query_arguments.append((sql, *parameters))
            if "pg_extension" in sql:
                return FakeCursor(((True,),))
            if "set_config" in sql:
                return FakeCursor(())
            return FakeCursor(
                (
                    (
                        "refund-policy-v1",
                        "Refunds are available within 30 days.",
                        {"source_id": "refund-policy"},
                        "policy-v1",
                        0.1,
                    ),
                )
            )

    connection = FakeConnection()
    fake_psycopg = SimpleNamespace(connect=lambda *_args, **_kwargs: connection)
    fake_pgvector = SimpleNamespace(Vector=FakeVector)
    fake_pgvector_psycopg = SimpleNamespace(register_vector=lambda _connection: None)

    def import_vector_dependency(name: str) -> object:
        return {
            "psycopg": fake_psycopg,
            "pgvector": fake_pgvector,
            "pgvector.psycopg": fake_pgvector_psycopg,
        }[name]

    monkeypatch.setattr(
        pgvector_module,
        "importlib",
        SimpleNamespace(import_module=import_vector_dependency),
    )

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    client = genai.Client(
        api_key="fixture-gemini-key",
        http_options=genai.types.HttpOptions(
            base_url="https://generativelanguage.googleapis.com",
            api_version="v1beta",
            httpx_client=transport,
            retry_options=genai.types.HttpRetryOptions(attempts=1),
        ),
    )
    try:
        embeddings = GeminiEmbeddings(dimension=128, client=client)
        profile = VectorIndexProfile(
            index_id="public.agentrix_rag_documents",
            embedding=embeddings.profile,
        )
        retriever = PgVectorRetriever(
            "postgresql://fixture.invalid/agentrix",
            embedding_provider=embeddings,
            index_profile=profile,
        )
        response = _run(
            retriever.search(
                RetrievalRequest(query="What is the refund period?", top_k=1)
            )
        )
    finally:
        transport.close()

    assert len(embedding_requests) == 1
    embedding_body = embedding_requests[0]
    assert len(embedding_body["requests"]) == 1
    assert embedding_body["requests"][0]["taskType"] == "RETRIEVAL_QUERY"
    assert embedding_body["requests"][0]["outputDimensionality"] == 128
    assert vector_arguments == [tuple(query_vector), tuple(query_vector)]
    assert len(query_arguments) == 3
    assert "SELECT" in query_arguments[2][0]
    assert "INSERT" not in query_arguments[2][0]
    assert len(response.documents) == 1
    assert response.documents[0].document_id == "refund-policy-v1"
    assert response.documents[0].metadata == {"source_id": "refund-policy"}
    assert response.documents[0].score == pytest.approx(0.9)


def test_google_sdk_parses_function_call_response_shape() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "functionCall": {
                                        "id": "call_gemini_1",
                                        "name": "lookup_policy",
                                        "args": {"policy_id": "P-7"},
                                    },
                                    "thoughtSignature": "Zml4dHVyZS1zaWduYXR1cmU=",
                                }
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "modelVersion": "gemini-3.8-flash",
            },
        )

    query = ModelRequest(
        model="gemini-3.8-flash",
        messages=(ModelMessage(role="user", content="Find policy P-7."),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = genai.Client(
            api_key="fixture-gemini-key",
            http_options=genai.types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                api_version="v1beta",
                httpx_async_client=transport,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )
        try:
            return await GeminiProvider(client=client).generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert len(requests) == 1
    assert response.content == ""
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].call_id == "call_gemini_1"
    assert response.tool_calls[0].name == "lookup_policy"
    assert response.tool_calls[0].arguments == {"policy_id": "P-7"}


def test_anthropic_sdk_parses_tool_use_response_block() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_tool_response",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_anthropic_1",
                        "name": "lookup_policy",
                        "input": {"policy_id": "P-7"},
                    }
                ],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 4, "output_tokens": 2},
            },
        )

    query = ModelRequest(
        model="claude-sonnet-5-5",
        messages=(ModelMessage(role="user", content="Find policy P-7."),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key="fixture-anthropic-key",
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = AnthropicProvider(
                client=client,
                model_capabilities={"claude-sonnet-5-5": ("tool_calls",)},
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert len(requests) == 1
    assert response.content == ""
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].call_id == "toolu_anthropic_1"
    assert response.tool_calls[0].name == "lookup_policy"
    assert response.tool_calls[0].arguments == {"policy_id": "P-7"}


def test_openrouter_sdk_parses_tool_call_response_shape() -> None:
    requests: list[dict[str, object]] = []

    def respond(request) -> object:  # type: ignore[no-untyped-def]
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "gen_tool_response",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-6.1-terra-pro",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_openrouter_1",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup_policy",
                                        "arguments": '{"policy_id":"P-7"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 2,
                    "total_tokens": 6,
                },
            },
        )

    query = ModelRequest(
        model="openai/gpt-6.1-terra-pro",
        messages=(ModelMessage(role="user", content="Find policy P-7."),),
        tools=(
            ModelToolDefinition(
                name="lookup_policy",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string"}},
                },
            ),
        ),
    )

    async def generate():  # type: ignore[no-untyped-def]
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            provider = OpenRouterProvider(
                client=client,
                model_capabilities={
                    "openai/gpt-6.1-terra-pro": ("tool_calls",),
                },
            )
            return await provider.generate(query)
        finally:
            await transport.aclose()

    response = _run(generate())

    assert len(requests) == 1
    assert response.content == ""
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].call_id == "call_openrouter_1"
    assert response.tool_calls[0].name == "lookup_policy"
    assert response.tool_calls[0].arguments == {"policy_id": "P-7"}
