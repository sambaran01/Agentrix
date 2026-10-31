from __future__ import annotations

import asyncio
import selectors
import time
from pathlib import Path

import pytest

from agentrix.managed.errors import ProviderEndpointProbeError
from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.managed.providers import ProviderCapabilities
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app
from agentrix.studio.service import StudioRuntime


class _SandboxedSelector(selectors.SelectSelector):
    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(min(timeout, 0.01))
            return []
        return super().select(timeout)


class _SandboxedLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__(selector=_SandboxedSelector())

    def _make_self_pipe(self) -> None:
        self._ssock = None
        self._csock = None
        self._internal_fds = 0

    def _write_to_self(self) -> None:
        pass

    def _close_self_pipe(self) -> None:
        pass


def _run(coroutine):  # type: ignore[no-untyped-def]
    with asyncio.Runner(loop_factory=_SandboxedLoop) as runner:
        return runner.run(coroutine)


class _EndpointProvider:
    capabilities = ProviderCapabilities(
        system_instructions=True,
        multi_turn=True,
        endpoint_check=True,
    )

    def __init__(
        self,
        *,
        probe_error: bool | None = None,
    ) -> None:
        self.probe_error = probe_error
        self.probe_calls = 0
        self.generate_calls = 0

    async def check_endpoint(self) -> None:
        self.probe_calls += 1
        if self.probe_error is not None:
            raise ProviderEndpointProbeError(self.probe_error)

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.generate_calls += 1
        return ModelResponse(content="OK", provider_model_id=request.model)


class _UnsupportedProvider:
    capabilities = ProviderCapabilities()

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        return ModelResponse(content="OK", provider_model_id=request.model)


class _ModelListingProvider(_EndpointProvider):
    capabilities = ProviderCapabilities(model_listing=True)

    async def list_models(self) -> tuple[str, ...]:
        self.probe_calls += 1
        return ("fixture-model",)


def _settings(tmp_path: Path, *, providers: tuple[StudioProviderBinding, ...]):
    return StudioSettings(
        scenario_directory=tmp_path / "scenarios",
        providers=providers,
        allow_live_provider_calls=True,
    )


def _binding(
    provider: object, *, provider_id: str = "fixture"
) -> StudioProviderBinding:
    return StudioProviderBinding(
        provider_id=provider_id,
        provider=provider,  # type: ignore[arg-type]
        model_ids=("fixture-model",),
        capabilities=provider.capabilities,  # type: ignore[attr-defined]
        adapter="fixture-provider",
        secret_configured=True,
    )


def test_provider_page_does_not_probe_endpoint_on_page_load(tmp_path: Path) -> None:
    provider = _EndpointProvider()
    runtime = StudioRuntime(_settings(tmp_path, providers=(_binding(provider),)))

    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "fixture"
    )

    assert provider.probe_calls == 0
    assert provider.generate_calls == 0
    assert row.endpoint_status == "not_checked"
    assert row.health_status == "not_checked"


@pytest.mark.parametrize(
    ("error_reachable", "expected_endpoint_status"),
    [(True, "reachable"), (False, "unreachable")],
)
def test_explicit_health_check_separates_endpoint_from_provider_health(
    tmp_path: Path,
    error_reachable: bool,
    expected_endpoint_status: str,
) -> None:
    import httpx

    provider = _EndpointProvider(probe_error=error_reachable)
    app = create_app(_settings(tmp_path, providers=(_binding(provider),)))

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            checked = await client.post("/api/v1/providers/fixture/health")
            listed = await client.get("/api/v1/providers")
        return checked, listed

    checked, listed = _run(request())
    body = checked.json()
    row = next(
        item for item in listed.json()["items"] if item["provider_id"] == "fixture"
    )

    assert checked.status_code == 200
    assert body["status"] == "unavailable"
    assert body["endpoint_reachable"] is error_reachable
    assert row["endpoint_status"] == expected_endpoint_status
    assert row["health_status"] == "unavailable"
    assert row["last_success_at"] is None
    assert provider.probe_calls == 1
    assert provider.generate_calls == 0


def test_explicit_health_check_success_does_not_mark_model_invocation_verified(
    tmp_path: Path,
) -> None:
    import httpx

    provider = _EndpointProvider()
    app = create_app(_settings(tmp_path, providers=(_binding(provider),)))

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            checked = await client.post("/api/v1/providers/fixture/health")
            listed = await client.get("/api/v1/providers")
        return checked, listed

    checked, listed = _run(request())
    body = checked.json()
    row = next(
        item for item in listed.json()["items"] if item["provider_id"] == "fixture"
    )

    assert checked.status_code == 200
    assert body["status"] == "available"
    assert body["endpoint_reachable"] is True
    assert row["endpoint_status"] == "reachable"
    assert row["health_status"] == "available"
    assert row["last_success_at"] is None
    assert provider.probe_calls == 1
    assert provider.generate_calls == 0


def test_provider_test_does_not_run_a_separate_endpoint_probe(tmp_path: Path) -> None:
    import httpx

    provider = _EndpointProvider()
    app = create_app(_settings(tmp_path, providers=(_binding(provider),)))

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            tested = await client.post(
                "/api/v1/providers/fixture/test",
                json={"model_id": "fixture-model"},
            )
            listed = await client.get("/api/v1/providers")
        return tested, listed

    tested, listed = _run(request())
    body = tested.json()
    row = next(
        item for item in listed.json()["items"] if item["provider_id"] == "fixture"
    )

    assert tested.status_code == 200
    assert body["status"] == "available"
    assert provider.probe_calls == 0
    assert provider.generate_calls == 1
    assert row["last_success_at"] is not None


def test_unsupported_custom_provider_is_reported_as_unsupported(
    tmp_path: Path,
) -> None:
    import httpx

    provider = _UnsupportedProvider()
    binding = StudioProviderBinding(
        provider_id="custom",
        provider=provider,  # type: ignore[arg-type]
        model_ids=("fixture-model",),
        adapter="custom-provider",
        secret_configured=False,
    )
    app = create_app(_settings(tmp_path, providers=(binding,)))

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            checked = await client.post("/api/v1/providers/custom/health")
            listed = await client.get("/api/v1/providers")
        return checked, listed

    checked, listed = _run(request())
    row = next(
        item for item in listed.json()["items"] if item["provider_id"] == "custom"
    )

    assert checked.status_code == 409
    assert checked.json()["error"]["code"] == "HEALTH_CHECK_UNSUPPORTED"
    assert row["endpoint_status"] == "unsupported"


def test_metadata_health_check_is_allowed_without_inference_opt_in(
    tmp_path: Path,
) -> None:
    import httpx

    provider = _EndpointProvider()
    binding = _binding(provider)
    settings = StudioSettings(
        scenario_directory=tmp_path / "scenarios",
        providers=(binding,),
        allow_live_provider_calls=False,
    )
    app = create_app(settings)

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            return await client.post("/api/v1/providers/fixture/health")

    checked = _run(request())

    assert checked.status_code == 200
    assert checked.json()["status"] == "available"
    assert provider.probe_calls == 1
    assert provider.generate_calls == 0
    assert checked.json()["verification_level"] == "reachable"
    assert checked.json()["error_code"] is None


def test_health_check_reports_model_availability_without_claiming_inference(
    tmp_path: Path,
) -> None:
    import httpx

    provider = _ModelListingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path / "scenarios",
            providers=(_binding(provider),),
            allow_live_provider_calls=False,
        )
    )

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            return await client.post("/api/v1/providers/fixture/health")

    checked = _run(request())
    assert checked.status_code == 200
    assert checked.json()["verification_level"] == "model_available"
    assert checked.json()["configured_model_available"] is True
    assert provider.generate_calls == 0


def test_live_inference_test_remains_gated_when_metadata_is_allowed(
    tmp_path: Path,
) -> None:
    import httpx

    provider = _EndpointProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path / "scenarios",
            providers=(_binding(provider),),
            allow_live_provider_calls=False,
        )
    )

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            return await client.post(
                "/api/v1/providers/fixture/test",
                json={"model_id": "fixture-model"},
            )

    tested = _run(request())
    assert tested.status_code == 409
    assert tested.json()["error"]["code"] == "LIVE_CALLS_DISABLED"
    assert provider.generate_calls == 0


def test_cloud_whitespace_api_key_is_reported_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "   \t")
    monkeypatch.setenv("AGENTRIX_OPENAI_MODEL", "configured-model")
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))

    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "openai"
    )

    assert row.configured is True
    assert row.secret_configured is False
    assert row.endpoint_status == "not_checked"
    assert row.last_success_at is None


@pytest.mark.parametrize("provider_id", ["openai", "gemini", "anthropic", "openrouter"])
def test_cloud_whitespace_api_key_does_not_probe_or_claim_reachability(
    provider_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    monkeypatch.setenv(f"{provider_id.upper()}_API_KEY", " \t ")
    monkeypatch.setenv(f"AGENTRIX_{provider_id.upper()}_MODEL", "configured-model")
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path / "scenarios",
            allow_live_provider_calls=True,
        )
    )

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Origin": "http://127.0.0.1:5173"},
        ) as client:
            checked = await client.post(f"/api/v1/providers/{provider_id}/health")
            listed = await client.get("/api/v1/providers")
        return checked, listed

    checked, listed = _run(request())
    body = checked.json()
    row = next(
        item for item in listed.json()["items"] if item["provider_id"] == provider_id
    )

    assert checked.status_code == 200
    assert body["status"] == "unavailable"
    assert body["endpoint_reachable"] is None
    assert row["secret_configured"] is False
    assert row["endpoint_status"] == "not_checked"
    assert row["last_success_at"] is None


@pytest.mark.parametrize("provider_id", ["openai", "gemini", "anthropic", "openrouter"])
def test_cloud_adapter_exposes_non_generative_endpoint_check(provider_id: str) -> None:
    from agentrix.managed.anthropic import AnthropicProvider
    from agentrix.managed.gemini import GeminiProvider
    from agentrix.managed.openrouter import OpenRouterProvider
    from agentrix.managed.providers import OpenAIProvider

    provider_type = {
        "openai": OpenAIProvider,
        "gemini": GeminiProvider,
        "anthropic": AnthropicProvider,
        "openrouter": OpenRouterProvider,
    }[provider_id]
    provider = provider_type(client=object())

    assert provider.capabilities.endpoint_check is True
    assert provider.capabilities.model_listing is False
    assert callable(provider.check_endpoint)


def test_cloud_provider_probe_error_only_contains_reachability() -> None:
    error = ProviderEndpointProbeError(endpoint_reachable=True)

    assert error.endpoint_reachable is True
    assert "api_key" not in str(error).casefold()
    assert "response" not in str(error).casefold()


def test_openai_endpoint_check_uses_one_non_generative_catalog_request() -> None:
    httpx = pytest.importorskip("httpx")
    openai_sdk = pytest.importorskip("openai")
    requests: list[tuple[str, str, str]] = []

    def respond(request):  # type: ignore[no-untyped-def]
        requests.append((request.method, request.url.host, request.url.path))
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "gpt-fixture",
                        "object": "model",
                        "created": 1,
                        "owned_by": "fixture",
                    }
                ],
            },
        )

    async def run() -> None:
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openai-key",
            base_url="https://api.openai.com/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.providers import OpenAIProvider

            await OpenAIProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert requests == [("GET", "api.openai.com", "/v1/models")]


def test_openai_endpoint_check_does_not_read_catalog_body() -> None:
    httpx = pytest.importorskip("httpx")
    openai_sdk = pytest.importorskip("openai")

    class TrackingBody(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.read_count = 0

        async def __aiter__(self):  # type: ignore[no-untyped-def]
            self.read_count += 1
            yield b'{"object":"list","data":[],"padding":"' + (b"x" * 100_000) + b'"}'

        async def aclose(self) -> None:
            return None

    body = TrackingBody()

    def respond(request):  # type: ignore[no-untyped-def]
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=body,
        )

    async def run() -> None:
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openai-key",
            base_url="https://api.openai.com/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.providers import OpenAIProvider

            await OpenAIProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert body.read_count == 0


def test_openrouter_endpoint_check_does_not_read_catalog_body() -> None:
    httpx = pytest.importorskip("httpx")
    openai_sdk = pytest.importorskip("openai")

    class TrackingBody(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.read_count = 0

        async def __aiter__(self):  # type: ignore[no-untyped-def]
            self.read_count += 1
            yield b'{"data":[],"padding":"' + (b"x" * 100_000) + b'"}'

        async def aclose(self) -> None:
            return None

    body = TrackingBody()
    requests: list[tuple[str, str]] = []

    def respond(request):  # type: ignore[no-untyped-def]
        requests.append((request.method, request.url.host))
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=body,
        )

    async def run() -> None:
        from agentrix.managed.openrouter import OpenRouterProvider

        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            await OpenRouterProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert requests == [("GET", "openrouter.ai")]
    assert body.read_count == 0


@pytest.mark.parametrize("status_code", [400, 401, 429, 500])
def test_openai_http_errors_still_prove_endpoint_reachability(status_code: int) -> None:
    httpx = pytest.importorskip("httpx")
    openai_sdk = pytest.importorskip("openai")
    request_seen = False

    def respond(request):  # type: ignore[no-untyped-def]
        nonlocal request_seen
        request_seen = True
        return httpx.Response(
            status_code,
            json={"error": {"message": "sensitive response fixture"}},
        )

    async def run() -> ProviderEndpointProbeError:
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openai-key",
            base_url="https://api.openai.com/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.providers import OpenAIProvider

            with pytest.raises(ProviderEndpointProbeError) as caught:
                await OpenAIProvider(client=client, timeout_seconds=2).check_endpoint()
            return caught.value
        finally:
            await transport.aclose()

    error = _run(run())

    assert request_seen is True
    assert error.endpoint_reachable is True
    assert "sensitive response fixture" not in str(error)
    assert "fixture-openai-key" not in str(error)


def test_openai_connection_failure_reports_unreachable_without_details() -> None:
    httpx = pytest.importorskip("httpx")
    openai_sdk = pytest.importorskip("openai")

    def respond(request):  # type: ignore[no-untyped-def]
        raise httpx.ConnectError("credential fixture must not escape", request=request)

    async def run() -> ProviderEndpointProbeError:
        transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openai-key",
            base_url="https://api.openai.com/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.providers import OpenAIProvider

            with pytest.raises(ProviderEndpointProbeError) as caught:
                await OpenAIProvider(client=client, timeout_seconds=2).check_endpoint()
            return caught.value
        finally:
            await transport.aclose()

    error = _run(run())

    assert error.endpoint_reachable is False
    assert "credential fixture" not in str(error)


def test_gemini_endpoint_check_uses_bounded_model_catalog_request() -> None:
    httpx = pytest.importorskip("httpx")
    genai = pytest.importorskip("google.genai")
    requests: list[tuple[str, str, str]] = []

    def respond(request):  # type: ignore[no-untyped-def]
        requests.append((request.method, request.url.host, request.url.path))
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-fixture",
                        "displayName": "Fixture",
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            },
        )

    async def run() -> None:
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
            from agentrix.managed.gemini import GeminiProvider

            await GeminiProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert requests == [("GET", "generativelanguage.googleapis.com", "/v1beta/models")]


def test_anthropic_endpoint_check_uses_one_non_generative_catalog_request() -> None:
    httpx2 = pytest.importorskip("httpx2")
    anthropic_sdk = pytest.importorskip("anthropic")
    requests: list[tuple[str, str, str, object]] = []

    def respond(request):  # type: ignore[no-untyped-def]
        requests.append(
            (
                request.method,
                request.url.host,
                request.url.path,
                request.url.params.get("limit"),
            )
        )
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": "claude-fixture",
                        "type": "model",
                        "display_name": "Fixture",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ],
                "has_more": False,
                "first_id": "claude-fixture",
                "last_id": "claude-fixture",
            },
        )

    async def run() -> None:
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = anthropic_sdk.AsyncAnthropic(
            api_key="fixture-anthropic-key",
            base_url="https://api.anthropic.com",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.anthropic import AnthropicProvider

            await AnthropicProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert requests == [("GET", "api.anthropic.com", "/v1/models", "1")]


def test_openrouter_endpoint_check_uses_its_pinned_catalog_host() -> None:
    httpx2 = pytest.importorskip("httpx2")
    openai_sdk = pytest.importorskip("openai")
    requests: list[tuple[str, str, str]] = []

    def respond(request):  # type: ignore[no-untyped-def]
        requests.append((request.method, request.url.host, request.url.path))
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": "openai/fixture-model",
                        "object": "model",
                        "created": 1,
                        "owned_by": "fixture",
                    }
                ]
            },
        )

    async def run() -> None:
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        client = openai_sdk.AsyncOpenAI(
            api_key="fixture-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
            http_client=transport,
            max_retries=0,
        )
        try:
            from agentrix.managed.openrouter import OpenRouterProvider

            await OpenRouterProvider(client=client, timeout_seconds=2).check_endpoint()
        finally:
            await transport.aclose()

    _run(run())

    assert requests == [("GET", "openrouter.ai", "/api/v1/models")]
