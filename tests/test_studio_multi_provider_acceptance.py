from __future__ import annotations

import asyncio
import builtins
import importlib
import selectors
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.rag.embeddings import configured_embedding_provider
from agentrix.studio import StudioSettings, create_app
from agentrix.studio.providers import default_provider_bindings
from agentrix.studio.service import StudioRuntime

_CLOUD_PROVIDERS = ("openai", "gemini", "anthropic", "openrouter")
_OPTIONAL_SDKS = ("openai", "anthropic", "google.genai")


@pytest.fixture(autouse=True)
def isolated_provider_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for provider_id in (*_CLOUD_PROVIDERS, "ollama"):
        monkeypatch.delenv(f"AGENTRIX_{provider_id.upper()}_MODEL", raising=False)
        monkeypatch.delenv(f"{provider_id.upper()}_API_KEY", raising=False)
    for name in (
        "AGENTRIX_EMBEDDING_PROVIDER",
        "AGENTRIX_EMBEDDING_MODEL",
        "AGENTRIX_EMBEDDING_DIMENSION",
        "AGENTRIX_OLLAMA_ENDPOINT",
    ):
        monkeypatch.delenv(name, raising=False)


def _forbid_optional_sdks(monkeypatch: pytest.MonkeyPatch) -> None:
    original_import = builtins.__import__
    original_import_module = importlib.import_module

    def check(name: str) -> None:
        if any(name == sdk or name.startswith(f"{sdk}.") for sdk in _OPTIONAL_SDKS):
            pytest.fail("Studio configuration must not import an optional provider SDK")

    def guarded_import(name, *args, **kwargs):  # type: ignore[no-untyped-def]
        check(name)
        return original_import(name, *args, **kwargs)

    def guarded_import_module(name: str, package: str | None = None):
        check(name)
        return original_import_module(name, package)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(importlib, "import_module", guarded_import_module)


@pytest.mark.parametrize("provider_id", _CLOUD_PROVIDERS)
@pytest.mark.parametrize("credential_present", [False, True])
def test_cloud_registry_is_lazy_and_reports_configuration_separately_from_health(
    provider_id: str,
    credential_present: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "test-only-credential-never-a-real-key"
    monkeypatch.setenv(f"AGENTRIX_{provider_id.upper()}_MODEL", "explicit-model")
    if credential_present:
        monkeypatch.setenv(f"{provider_id.upper()}_API_KEY", secret)
    _forbid_optional_sdks(monkeypatch)

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    rows = {row.provider_id: row for row in runtime.provider_page().items}
    row = rows[provider_id]

    assert tuple(runtime.provider_bindings) == (provider_id,)
    assert row.configured is True
    assert row.model_ids == ("explicit-model",)
    assert row.secret_configured is credential_present
    assert row.live_calls_enabled is False
    assert row.health_status == "not_checked"
    assert row.last_success_at is None
    assert row.last_error_at is None
    assert row.last_error_code is None
    assert secret not in runtime.provider_page().model_dump_json()
    assert all(
        not rows[other].configured for other in _CLOUD_PROVIDERS if other != provider_id
    )


@pytest.mark.parametrize("provider_id", _CLOUD_PROVIDERS)
def test_studio_chat_capabilities_match_the_registered_adapter(
    provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(f"AGENTRIX_{provider_id.upper()}_MODEL", "explicit-model")
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        row for row in runtime.provider_page().items if row.provider_id == provider_id
    )
    adapter = runtime.provider_bindings[provider_id].provider.capabilities

    for capability in (
        "tool_calls",
        "model_listing",
        "system_instructions",
        "multi_turn",
        "structured_outputs",
        "supports_seed",
        "conditional_capabilities",
    ):
        assert getattr(row, capability) == getattr(adapter, capability), capability


def test_credentials_alone_do_not_register_cloud_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for provider_id in _CLOUD_PROVIDERS:
        monkeypatch.setenv(f"{provider_id.upper()}_API_KEY", "test-only-credential")
    _forbid_optional_sdks(monkeypatch)
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))

    assert runtime.providers == ()
    for row in runtime.provider_page().items:
        assert row.configured is False
        assert row.model_ids == ()
        assert row.health_status == "not_checked"
        assert row.secret_configured is (row.provider_id in _CLOUD_PROVIDERS)


@pytest.mark.parametrize("provider_id", _CLOUD_PROVIDERS)
def test_credential_values_cannot_be_reflected_as_registered_model_ids(
    provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "test-only-credential-never-a-real-key"
    monkeypatch.setenv(f"{provider_id.upper()}_API_KEY", secret)
    monkeypatch.setenv(f"AGENTRIX_{provider_id.upper()}_MODEL", f"prefix-{secret}")
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))

    assert provider_id not in runtime.provider_bindings
    assert secret not in runtime.provider_page().model_dump_json()


def test_gemini_embedding_profile_selection_is_explicit_and_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {
        "AGENTRIX_GEMINI_MODEL": "explicit-chat-model",
        "AGENTRIX_EMBEDDING_PROVIDER": "gemini",
        "AGENTRIX_EMBEDDING_MODEL": "gemini-embedding-001",
        "AGENTRIX_EMBEDDING_DIMENSION": "768",
    }
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    _forbid_optional_sdks(monkeypatch)

    embeddings = configured_embedding_provider(config)
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        row for row in runtime.provider_page().items if row.provider_id == "gemini"
    )

    assert row.embeddings is True
    assert (
        row.embedding_model_id == embeddings.profile.model_id == "gemini-embedding-001"
    )
    assert row.embedding_dimensions == embeddings.dimension == 768
    assert row.embedding_profile == "gemini:gemini-embedding-001:768"
    assert row.model_ids == ("explicit-chat-model",)
    assert row.secret_configured is False
    assert row.health_status == "not_checked"


class _SocketFreeSelector(selectors.SelectSelector):
    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(timeout)
            return []
        return super().select(timeout)


class _SocketFreeLoop(asyncio.SelectorEventLoop):
    """In-process ASGI requests do not need Windows socketpair initialization."""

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


@pytest.mark.parametrize("provider_id", _CLOUD_PROVIDERS)
def test_cloud_calls_require_explicit_registered_test_and_server_opt_in(
    provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "test-only-credential-never-a-real-key"
    monkeypatch.setenv(f"{provider_id.upper()}_API_KEY", secret)
    monkeypatch.setenv(f"AGENTRIX_{provider_id.upper()}_MODEL", "explicit-model")
    binding = default_provider_bindings()[0]
    requests: list[ModelRequest] = []

    class FakeTransport:
        async def generate(self, request: ModelRequest, /) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content=secret)

    # Keep the real registry metadata and replace only the external call boundary.
    settings = StudioSettings(
        scenario_directory=tmp_path,
        providers=(replace(binding, provider=FakeTransport()),),
    )
    disabled_app = create_app(settings)
    enabled_app = create_app(replace(settings, allow_live_provider_calls=True))
    _forbid_optional_sdks(monkeypatch)

    async def exercise() -> None:
        for app, enabled in ((disabled_app, False), (enabled_app, True)):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as client:
                response = await client.get("/api/v1/providers")
                assert response.status_code == 200
                assert secret not in response.text
                assert requests == []

                response = await client.post(
                    f"/api/v1/providers/{provider_id}/test",
                    json={"model_id": "unregistered-model"},
                    headers={"Origin": "http://127.0.0.1:5173"},
                )
                assert response.status_code == 422
                assert requests == []

                response = await client.post(
                    f"/api/v1/providers/{provider_id}/test",
                    json={"model_id": "explicit-model"},
                    headers={"Origin": "http://127.0.0.1:5173"},
                )
                assert secret not in response.text
                assert response.status_code == (200 if enabled else 409)
                assert len(requests) == (1 if enabled else 0)
                if not enabled:
                    assert response.json()["error"]["code"] == "LIVE_CALLS_DISABLED"

    with asyncio.Runner(loop_factory=_SocketFreeLoop) as runner:
        runner.run(exercise())

    assert requests[0].model == "explicit-model"
    assert requests[0].messages[0].content == "Reply with OK."
    assert requests[0].parameters.max_tokens == 1
