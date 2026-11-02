from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentrix.studio.providers import default_provider_bindings

_FIXTURE_ENV = (
    "AGENTRIX_TEST_PROVIDER_BASE_URL",
    "AGENTRIX_TEST_PROVIDER_KEY",
    "AGENTRIX_TEST_MODEL_ID",
)


def _clear_provider_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        *_FIXTURE_ENV,
        "OPENAI_API_KEY",
        "AGENTRIX_OPENAI_MODEL",
        "GROQ_API_KEY",
        "AGENTRIX_GROQ_MODEL",
        "GEMINI_API_KEY",
        "AGENTRIX_GEMINI_MODEL",
        "ANTHROPIC_API_KEY",
        "AGENTRIX_ANTHROPIC_MODEL",
        "OPENROUTER_API_KEY",
        "AGENTRIX_OPENROUTER_MODEL",
        "AGENTRIX_OLLAMA_MODEL",
        "AGENTRIX_BEDROCK_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_default_provider_registry_ignores_unconfigured_local_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_environment(monkeypatch)

    bindings = default_provider_bindings()

    assert all(binding.provider_id != "local-fixture" for binding in bindings)


def test_default_provider_registry_adds_only_explicit_loopback_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_environment(monkeypatch)
    captured: dict[str, object] = {}

    def async_openai(**options: object) -> object:
        captured.update(options)
        return SimpleNamespace()

    monkeypatch.setitem(
        __import__("sys").modules,
        "openai",
        SimpleNamespace(AsyncOpenAI=async_openai),
    )
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_BASE_URL", "http://127.0.0.1:18765/v1")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_KEY", "fixture-secret")
    monkeypatch.setenv("AGENTRIX_TEST_MODEL_ID", "agentrix-local-openai-v1")

    binding = next(
        item
        for item in default_provider_bindings()
        if item.provider_id == "local-fixture"
    )

    assert binding.model_ids == ("agentrix-local-openai-v1",)
    assert binding.adapter == "openai-compatible-loopback"
    assert binding.secret_configured is True
    assert binding.requires_live_opt_in is True
    assert captured == {
        "api_key": "fixture-secret",
        "base_url": "http://127.0.0.1:18765/v1",
        "timeout": 30.0,
        "max_retries": 0,
    }


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:18765/v1",
        "http://example.com:18765/v1",
        "http://127.0.0.1:18765/v1/",
        "http://user@127.0.0.1:18765/v1",
        "http://127.0.0.1:18765/v1?next=https://example.com",
    ],
)
def test_default_provider_registry_rejects_nonlocal_fixture_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    _clear_provider_environment(monkeypatch)
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_BASE_URL", endpoint)
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_KEY", "fixture-secret")
    monkeypatch.setenv("AGENTRIX_TEST_MODEL_ID", "agentrix-local-openai-v1")

    with pytest.raises(ValueError, match="loopback"):
        default_provider_bindings()


def test_default_provider_registry_rejects_partial_fixture_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_environment(monkeypatch)
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_BASE_URL", "http://127.0.0.1:18765/v1")

    with pytest.raises(ValueError, match="configured together"):
        default_provider_bindings()
