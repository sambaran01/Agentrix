from __future__ import annotations

import asyncio
import json
import selectors
import time
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi import Request

from agentrix.evaluation.comparison_artifacts import read_model_comparison_artifact
from agentrix.managed.bedrock import BedrockModelAvailability, BedrockProvider
from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.managed.providers import ProviderCapabilities
from agentrix.scenarios.models import Fault
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app
from agentrix.studio.server import validate_loopback_host
from agentrix.studio.service import StudioAPIError, _await_request_operation

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


class _SandboxedSelector(selectors.SelectSelector):
    """Keep in-process ASGI tests independent from Windows socketpair setup."""

    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(timeout)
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


def _scenario_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "scenarios"
    directory.mkdir()
    (directory / "safe-refund.yaml").write_text(
        """schema_version: 1
id: studio-safe-refund
agent: safe-refund
input:
  order_id: secret-order-123
simulation:
  initial_state:
    orders:
      secret-order-123:
        paid: true
        refunded: false
  faults:
    - tool: refund_order
      occurrence: 1
      behavior: timeout_after_commit
assertions:
  - type: max_tool_effects
    tool: refund_order
    max: 1
  - type: final_state
    path: [orders, secret-order-123, refund_count]
    equals: 1
""",
        encoding="utf-8",
    )
    return directory


async def _request(
    app: object,
    method: str,
    path: str,
    *,
    json: object | None = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cast(object, app)),
        base_url="http://127.0.0.1",
        timeout=5.0,
    ) as client:
        return await client.request(
            method,
            path,
            json=json,
            content=content,
            headers=headers,
        )


def _mutation_headers(origin: str = ALLOWED_ORIGIN) -> dict[str, str]:
    return {"Origin": origin, "Content-Type": "application/json"}


def test_health_and_registered_scenarios_are_bounded_and_do_not_expose_inputs(
    tmp_path: Path,
) -> None:
    scenario_directory = _scenario_dir(tmp_path)
    app = create_app(StudioSettings(scenario_directory=scenario_directory))

    health = _run(_request(app, "GET", "/api/v1/health"))
    scenarios = _run(_request(app, "GET", "/api/v1/scenarios?limit=10"))

    assert health.status_code == 200
    assert health.json()["api_version"] == 1
    assert scenarios.status_code == 200
    assert scenarios.json()["items"][0]["scenario_id"] == "studio-safe-refund"
    assert scenarios.json()["items"][0]["agent_id"] == "safe-refund"
    assert "secret-order-123" not in scenarios.text


def test_agents_endpoint_returns_a_bounded_typed_page(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/agents?limit=1&offset=0"))

    assert response.status_code == 200
    body = response.json()
    assert body["limit"] == 1
    assert body["offset"] == 0
    assert len(body["items"]) <= 1
    assert body["total"] >= len(body["items"])


def test_scenario_detail_exposes_validated_graph_metadata_without_inputs(
    tmp_path: Path,
) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/scenarios/studio-safe-refund"))

    assert response.status_code == 200
    body = response.json()
    assert body["item"]["scenario_id"] == "studio-safe-refund"
    assert body["faults"] == [
        {
            "target_type": "tool",
            "target": "refund_order",
            "occurrence": 1,
            "behavior": "timeout_after_commit",
            "transforms": [],
            "seed": 0,
            "latency_ms": 100,
        }
    ]
    fault_recipe = body["faults"][0]
    reconstructed = Fault.model_validate(
        {
            "tool": fault_recipe["target"],
            "target_type": fault_recipe["target_type"],
            "occurrence": fault_recipe["occurrence"],
            "behavior": fault_recipe["behavior"],
            "transforms": fault_recipe["transforms"],
            "seed": fault_recipe["seed"],
            "latency_ms": fault_recipe["latency_ms"],
        },
        strict=True,
    )
    assert (
        reconstructed
        == app.state.studio.catalog.get(
            "studio-safe-refund"
        ).scenario.simulation.faults[0]
    )
    assert body["assertion_types"] == ["max_tool_effects", "final_state"]
    assert "secret-order-123" not in response.text
    assert "initial_state" not in response.text


@pytest.mark.parametrize("field", ["scenario_id", "agent_id", "fault_target"])
def test_catalog_skips_scenarios_outside_studio_response_bounds(
    tmp_path: Path, field: str
) -> None:
    scenario_directory = _scenario_dir(tmp_path)
    scenario_file = scenario_directory / "safe-refund.yaml"
    contents = scenario_file.read_text(encoding="utf-8")
    if field == "scenario_id":
        contents = contents.replace("id: studio-safe-refund", f"id: {'s' * 129}")
    elif field == "agent_id":
        contents = contents.replace("agent: safe-refund", f"agent: {'a' * 129}")
    else:
        contents = contents.replace("tool: refund_order", f"tool: {'t' * 257}")
    scenario_file.write_text(contents, encoding="utf-8")

    app = create_app(StudioSettings(scenario_directory=scenario_directory))
    scenarios = _run(_request(app, "GET", "/api/v1/scenarios"))
    health = _run(_request(app, "GET", "/api/v1/health"))

    assert scenarios.status_code == 200
    assert scenarios.json()["items"] == []
    assert health.status_code == 200
    assert health.json()["scenario_count"] == 0
    if field != "scenario_id":
        detail = _run(_request(app, "GET", "/api/v1/scenarios/studio-safe-refund"))
        assert detail.status_code == 404


def test_validate_and_execute_registered_scenario_return_only_safe_run_summary(
    tmp_path: Path,
) -> None:
    scenario_directory = _scenario_dir(tmp_path)
    settings = StudioSettings(
        scenario_directory=scenario_directory,
        artifacts_directory=tmp_path / "studio-artifacts",
        runs_directory=tmp_path / "runs",
        recordings_directory=tmp_path / "recordings",
    )
    app = create_app(settings)

    validated = _run(
        _request(
            app,
            "POST",
            "/api/v1/scenarios/validate",
            json={"scenario_id": "studio-safe-refund"},
            headers=_mutation_headers(),
        )
    )
    executed = _run(
        _request(
            app,
            "POST",
            "/api/v1/runs",
            json={"scenario_id": "studio-safe-refund", "faults": []},
            headers=_mutation_headers(),
        )
    )

    assert validated.status_code == 200
    assert validated.json()["valid"] is True
    assert executed.status_code == 201, executed.text
    result = executed.json()["result"]
    assert result["status"] == "PASSED"
    assert result["effect_count"] == 1
    assert result["recording_id"]
    assert "secret-order-123" not in executed.text

    report = _run(_request(app, "GET", f"/api/v1/runs/{result['run_id']}"))
    assert report.status_code == 200
    assert report.json()["result"]["run_id"] == result["run_id"]
    assert "secret-order-123" not in report.text


def test_scenario_input_rejects_unknown_ids_and_paths(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    unknown = _run(
        _request(
            app,
            "POST",
            "/api/v1/scenarios/validate",
            json={"scenario_id": "../../README.md"},
            headers=_mutation_headers(),
        )
    )

    assert unknown.status_code in (404, 422)
    assert "README" not in unknown.text


def test_mutations_require_an_explicit_local_origin(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    disallowed = _run(
        _request(
            app,
            "POST",
            "/api/v1/scenarios/validate",
            json={"scenario_id": "studio-safe-refund"},
            headers=_mutation_headers("https://attacker.example"),
        )
    )
    missing = _run(
        _request(
            app,
            "POST",
            "/api/v1/scenarios/validate",
            json={"scenario_id": "studio-safe-refund"},
            headers={"Content-Type": "application/json"},
        )
    )

    assert disallowed.status_code == 403
    assert missing.status_code == 403
    assert "attacker.example" not in disallowed.text


def test_request_body_size_limit_precedes_json_validation(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/scenarios/validate",
            content=b"{" + (b" " * (1024 * 1024 + 1)),
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "REQUEST_TOO_LARGE"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.4", "localhost"])
def test_server_rejects_non_literal_loopback_bind_hosts(host: str) -> None:
    with pytest.raises(ValueError, match="loopback IP literal"):
        validate_loopback_host(host)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_server_accepts_loopback_bind_hosts(host: str) -> None:
    assert validate_loopback_host(host) == host


def test_rag_evaluation_is_deterministic_and_persisted_as_versioned_artifact(
    tmp_path: Path,
) -> None:
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=tmp_path / "studio-artifacts",
        )
    )
    payload = {
        "dataset_id": "support-eval",
        "dataset_version": "2026-10",
        "corpus_version": "policy-v3",
        "k": 2,
        "samples": [
            {
                "query_id": "query-1",
                "ranked_document_ids": ["d1", "d2"],
                "relevance": {"d1": 1, "d2": 0},
                "retrieval_latency_ms": 4.5,
            }
        ],
    }

    result = _run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/rag",
            json=payload,
            headers=_mutation_headers(),
        )
    )

    assert result.status_code == 201, result.text
    value = result.json()
    assert value["result"]["recall_at_k"]["mean"] == 1.0
    artifact_id = value["artifact_id"]
    loaded = _run(_request(app, "GET", f"/api/v1/evaluations/rag/{artifact_id}"))
    assert loaded.status_code == 200
    assert loaded.json() == value


class _CountingProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.last_request: ModelRequest | None = None

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.calls += 1
        self.last_request = request
        return ModelResponse(content=f"answer for {request.model}")


class _ListingProvider(_CountingProvider):
    async def list_models(self) -> tuple[str, ...]:
        return ("fixture-v1", "other-v1")


class _SecretFailureProvider(_CountingProvider):
    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.calls += 1
        raise RuntimeError("sk-provider-secret must never escape")


class _GroundednessProvider(_CountingProvider):
    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.calls += 1
        self.last_request = request
        return ModelResponse(
            content=json.dumps({"score": 4, "label": "fully_supported"})
        )


class _BlockingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return ModelResponse(content=f"answer for {request.model}")


def test_provider_configuration_limit_accounts_for_default_rows(
    tmp_path: Path,
) -> None:
    provider = _CountingProvider()
    bindings = tuple(
        StudioProviderBinding(
            provider_id=f"custom-{index}",
            provider=provider,
            model_ids=("fixture-v1",),
            requires_live_opt_in=False,
        )
        for index in range(58)
    )
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=bindings,
        )
    )

    health = _run(_request(app, "GET", "/api/v1/health"))
    providers = _run(_request(app, "GET", "/api/v1/providers"))

    assert health.status_code == 200
    assert health.json()["provider_count"] == 64
    assert providers.status_code == 200
    assert len(providers.json()["items"]) == 64
    with pytest.raises(ValueError, match="at most 58"):
        StudioSettings(
            providers=(
                *bindings,
                StudioProviderBinding(
                    provider_id="custom-58",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=False,
                ),
            )
        )


def test_bedrock_health_does_not_claim_runtime_endpoint_reachability(
    tmp_path: Path, monkeypatch
) -> None:
    provider = BedrockProvider(region_name="us-west-2")
    calls: list[str] = []

    async def check_model_availability(model_id: str) -> BedrockModelAvailability:
        calls.append(model_id)
        return BedrockModelAvailability(
            model_id=model_id,
            region="us-west-2",
            region_available=True,
            entitlement_available=True,
            authorized=True,
            agreement_status="AVAILABLE",
        )

    monkeypatch.setattr(provider, "check_model_availability", check_model_availability)
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="bedrock",
                    provider=provider,
                    model_ids=("amazon.nova-micro-v1:0",),
                    capabilities=ProviderCapabilities(endpoint_check=True),
                    adapter="aws-bedrock-runtime",
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    metadata = _run(_request(app, "GET", "/api/v1/providers"))
    assert metadata.status_code == 200
    assert calls == []

    health = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/bedrock/health",
            headers=_mutation_headers(),
        )
    )

    assert health.status_code == 200
    assert health.json()["status"] == "available"
    assert health.json()["configured_model_available"] is True
    assert health.json()["region_available"] is True
    assert health.json()["entitlement_available"] is True
    assert health.json()["model_authorized"] is True
    assert health.json()["agreement_status"] == "AVAILABLE"
    assert health.json()["endpoint_reachable"] is None
    assert calls == ["amazon.nova-micro-v1:0"]


def test_provider_live_test_is_disabled_by_default(tmp_path: Path) -> None:
    provider = _CountingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=True,
                ),
            ),
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/fixture/test",
            json={"model_id": "fixture-v1"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LIVE_CALLS_DISABLED"
    assert provider.calls == 0


def test_provider_live_test_requires_server_opt_in_even_when_called_directly(
    tmp_path: Path,
) -> None:
    """A forged direct request cannot turn a UI opt-in into server authorization."""
    provider = _CountingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=True,
                ),
            ),
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/fixture/test",
            json={"model_id": "fixture-v1"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LIVE_CALLS_DISABLED"
    assert provider.calls == 0


def test_provider_live_test_rejects_cross_origin_before_provider_execution(
    tmp_path: Path,
) -> None:
    provider = _CountingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/fixture/test",
            json={"model_id": "fixture-v1"},
            headers=_mutation_headers("https://attacker.example"),
        )
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    assert provider.calls == 0


def test_provider_live_test_uses_a_fixed_bounded_prompt_and_redacts_response(
    tmp_path: Path,
) -> None:
    provider = _CountingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/fixture/test",
            json={"model_id": "fixture-v1"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 200, response.text
    value = response.json()
    assert value["status"] == "available"
    assert value["provider_id"] == "fixture"
    assert value["model_id"] == "fixture-v1"
    assert value["usage"] is None
    assert "answer for" not in response.text
    assert provider.calls == 1
    assert provider.last_request is not None
    assert provider.last_request.messages[0].content == "Reply with OK."
    assert provider.last_request.parameters.max_tokens == 1
    assert provider.last_request.parameters.temperature is None


def test_provider_health_only_lists_models_without_generating(tmp_path: Path) -> None:
    provider = _ListingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            allow_live_provider_calls=True,
            providers=(
                StudioProviderBinding(
                    provider_id="ollama",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    capabilities=ProviderCapabilities(model_listing=True),
                    adapter="ollama-local",
                    requires_live_opt_in=True,
                ),
            ),
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/ollama/health",
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider_id"] == "ollama"
    assert body["status"] == "available"
    assert body["installed_model_ids"] == ["fixture-v1", "other-v1"]
    assert body["configured_model_available"] is True
    assert 0 <= body["duration_ms"] < 300_000
    assert provider.calls == 0


def test_provider_live_test_does_not_generate_an_uninstalled_local_model(
    tmp_path: Path,
) -> None:
    provider = _ListingProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="ollama",
                    provider=provider,
                    model_ids=("not-installed",),
                    capabilities=ProviderCapabilities(model_listing=True),
                    adapter="ollama-local",
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/ollama/test",
            json={"model_id": "not-installed"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MODEL_NOT_INSTALLED"
    assert "downloaded" in response.json()["error"]["message"]
    assert provider.calls == 0


def test_provider_live_test_redacts_provider_exceptions(tmp_path: Path) -> None:
    provider = _SecretFailureProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-v1",),
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/providers/fixture/test",
            json={"model_id": "fixture-v1"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "PROVIDER_TEST_FAILED"
    assert "sk-provider-secret" not in response.text


def _groundedness_payload() -> dict[str, object]:
    return {
        "provider_id": "judge",
        "model_id": "judge-v1",
        "dataset_id": "support-cases",
        "dataset_version": "3",
        "corpus_version": "handbook-12",
        "query": "Does the policy allow a return?",
        "candidate_answer": "The policy permits a return within 30 days.",
        "evidence": [
            {
                "document_id": "policy-1",
                "content": "Customers may return eligible items within 30 days.",
                "metadata": {},
            }
        ],
    }


def test_groundedness_judge_is_disabled_without_server_live_opt_in(
    tmp_path: Path,
) -> None:
    provider = _GroundednessProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="judge",
                    provider=provider,
                    model_ids=("judge-v1",),
                    requires_live_opt_in=True,
                ),
            ),
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/groundedness",
            json=_groundedness_payload(),
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LIVE_CALLS_DISABLED"
    assert provider.calls == 0


def test_groundedness_judge_persists_only_safe_provenance_and_score(
    tmp_path: Path,
) -> None:
    provider = _GroundednessProvider()
    artifacts = tmp_path / "artifacts"
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=artifacts,
            providers=(
                StudioProviderBinding(
                    provider_id="judge",
                    provider=provider,
                    model_ids=("judge-v1",),
                    requires_live_opt_in=True,
                ),
            ),
            allow_live_provider_calls=True,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/groundedness",
            json=_groundedness_payload(),
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["result"]["kind"] == "groundedness"
    assert body["result"]["status"] == "AVAILABLE"
    assert body["result"]["score"] == 4
    assert body["result"]["label"] == "fully_supported"
    assert body["result"]["provider_id"] == "judge"
    assert body["result"]["model_id"] == "judge-v1"
    assert body["result"]["prompt_version"] == "agentrix-rag-judge-v1"
    assert body["result"]["raw_response"] is None
    assert "Customers may return" not in response.text
    assert provider.calls == 1

    artifact_files = list(artifacts.rglob("groundedness.json"))
    assert len(artifact_files) == 1
    artifact_text = artifact_files[0].read_text(encoding="utf-8")
    assert "Customers may return" not in artifact_text
    artifact_id = body["artifact_id"]
    loaded = _run(
        _request(app, "GET", f"/api/v1/evaluations/groundedness/{artifact_id}")
    )
    assert loaded.status_code == 200
    assert loaded.json() == body


def _comparison_payload(model_id: str = "fixture-v1") -> dict[str, object]:
    return {
        "dataset": {
            "schema_version": 1,
            "dataset_id": "offline-cases",
            "dataset_version": "1",
            "samples": [
                {
                    "sample_id": "case-1",
                    "messages": [{"role": "user", "content": "private prompt"}],
                }
            ],
        },
        "targets": [{"provider_id": "fixture", "model_id": model_id}],
        "config": {
            "trials": 1,
            "base_seed": 0,
            "request_timeout_seconds": 1.0,
            "generation_parameters": {"max_tokens": 32},
        },
    }


def test_model_comparison_uses_registered_provider_and_stores_safe_artifact(
    tmp_path: Path,
) -> None:
    provider = _CountingProvider()
    binding = StudioProviderBinding(
        provider_id="fixture",
        provider=provider,
        model_ids=("fixture-v1",),
        capabilities=ProviderCapabilities(tool_calls=True),
        requires_live_opt_in=False,
        supports_seed=False,
    )
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=tmp_path / "studio-artifacts",
            providers=(binding,),
        )
    )

    created = _run(
        _request(
            app,
            "POST",
            "/api/v1/comparisons",
            json=_comparison_payload(),
            headers=_mutation_headers(),
        )
    )

    assert created.status_code == 201, created.text
    value = created.json()
    assert value["comparison"]["status"] == "COMPLETE"
    assert provider.calls == 1
    assert "private prompt" not in created.text
    loaded = _run(_request(app, "GET", f"/api/v1/comparisons/{value['artifact_id']}"))
    assert loaded.status_code == 200
    assert loaded.json() == value


def test_comparison_rejects_unregistered_model_and_disabled_live_provider(
    tmp_path: Path,
) -> None:
    provider = _CountingProvider()
    binding = StudioProviderBinding(
        provider_id="fixture",
        provider=provider,
        model_ids=("fixture-v1",),
        capabilities=ProviderCapabilities(),
        requires_live_opt_in=True,
    )
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(binding,),
            allow_live_provider_calls=False,
        )
    )

    unknown_model = _run(
        _request(
            app,
            "POST",
            "/api/v1/comparisons",
            json=_comparison_payload("unregistered-model"),
            headers=_mutation_headers(),
        )
    )
    live_disabled = _run(
        _request(
            app,
            "POST",
            "/api/v1/comparisons",
            json=_comparison_payload(),
            headers=_mutation_headers(),
        )
    )

    assert unknown_model.status_code == 422
    assert live_disabled.status_code == 409, live_disabled.text
    assert provider.calls == 0


def test_comparison_concurrency_is_bounded(tmp_path: Path) -> None:
    provider = _BlockingProvider()
    binding = StudioProviderBinding(
        provider_id="fixture",
        provider=provider,
        model_ids=("fixture-v1",),
        capabilities=ProviderCapabilities(),
        requires_live_opt_in=False,
    )
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=tmp_path / "studio-artifacts",
            providers=(binding,),
            max_concurrent_operations=1,
        )
    )

    async def exercise() -> tuple[httpx.Response, httpx.Response]:
        first_task = asyncio.create_task(
            _request(
                app,
                "POST",
                "/api/v1/comparisons",
                json=_comparison_payload(),
                headers=_mutation_headers(),
            )
        )
        await asyncio.wait_for(provider.started.wait(), timeout=1)
        second = await _request(
            app,
            "POST",
            "/api/v1/comparisons",
            json=_comparison_payload(),
            headers=_mutation_headers(),
        )
        provider.release.set()
        first = await first_task
        return first, second

    first, second = _run(exercise())

    assert first.status_code == 201, first.text
    assert second.status_code == 429


def test_comparison_timeout_persists_partial_artifact(tmp_path: Path) -> None:
    provider = _BlockingProvider()
    binding = StudioProviderBinding(
        provider_id="fixture",
        provider=provider,
        model_ids=("fixture-v1",),
        requires_live_opt_in=False,
    )
    artifacts = tmp_path / "studio-artifacts"
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=artifacts,
            providers=(binding,),
            operation_timeout_seconds=0.1,
        )
    )

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/comparisons",
            json=_comparison_payload(),
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 408
    assert provider.cancelled.is_set()
    message = response.json()["error"]["message"]
    assert "partial result" in message
    artifact_id = message.split()[-3]
    artifact = read_model_comparison_artifact(
        artifacts / "comparisons" / artifact_id / "comparison.json"
    )
    assert artifact.comparison.status == "PARTIAL"
    assert artifact.comparison.attempted_call_count == 1


def test_comparison_disconnect_persists_partial_artifact(tmp_path: Path) -> None:
    provider = _BlockingProvider()
    binding = StudioProviderBinding(
        provider_id="fixture",
        provider=provider,
        model_ids=("fixture-v1",),
        requires_live_opt_in=False,
    )
    artifacts = tmp_path / "studio-artifacts"
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=artifacts,
            providers=(binding,),
        )
    )
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/api/v1/comparisons"
    )
    disconnect = asyncio.Event()

    class DisconnectingRequest:
        scope = {"state": {"studio_disconnect_event": disconnect}}

        async def body(self) -> bytes:
            return json.dumps(_comparison_payload()).encode("utf-8")

    async def exercise() -> str:
        operation = asyncio.create_task(endpoint(DisconnectingRequest()))
        await asyncio.wait_for(provider.started.wait(), timeout=1)
        disconnect.set()
        with pytest.raises(StudioAPIError) as failure:
            await operation
        assert failure.value.code == "COMPARISON_CANCELLED"
        assert provider.cancelled.is_set()
        return failure.value.message.split()[-3]

    artifact_id = _run(exercise())
    artifact = read_model_comparison_artifact(
        artifacts / "comparisons" / artifact_id / "comparison.json"
    )
    assert artifact.comparison.status == "PARTIAL"
    assert artifact.comparison.attempted_call_count == 1


def test_operation_cancellation_reaches_the_running_sdk_call() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    disconnected = asyncio.Event()

    class DisconnectingRequest:
        scope = {"state": {"studio_disconnect_event": disconnected}}

    async def operation() -> str:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def exercise() -> None:
        async def disconnect_after_start() -> None:
            await started.wait()
            disconnected.set()

        disconnect_task = asyncio.create_task(disconnect_after_start())
        with pytest.raises(asyncio.CancelledError):
            await _await_request_operation(
                cast(Request, DisconnectingRequest()),
                operation(),
                timeout_seconds=1,
            )
        await disconnect_task

    _run(exercise())
    assert cancelled.is_set()


def test_operation_deadline_cancels_the_running_sdk_call() -> None:
    cancelled = asyncio.Event()
    never_disconnected = asyncio.Event()

    class ConnectedRequest:
        scope = {"state": {"studio_disconnect_event": never_disconnected}}

    async def operation() -> str:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def exercise() -> None:
        with pytest.raises(TimeoutError):
            await _await_request_operation(
                cast(Request, ConnectedRequest()),
                operation(),
                timeout_seconds=0.05,
            )

    _run(exercise())
    assert cancelled.is_set()


def test_oversized_versioned_artifact_is_not_returned(tmp_path: Path) -> None:
    artifact_id = "a3555907-a20d-4d41-a5ba-a4f84ef1b3f0"
    artifact = (
        tmp_path / "studio-artifacts" / "evaluations" / artifact_id / "evaluation.json"
    )
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"x" * (1024 * 1024 + 1))
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            artifacts_directory=tmp_path / "studio-artifacts",
        )
    )

    response = _run(_request(app, "GET", f"/api/v1/evaluations/rag/{artifact_id}"))

    assert response.status_code == 404
    assert str(artifact) not in response.text


def test_provider_metadata_exposes_secret_presence_but_never_secret_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "agentrix-test-credential-not-real"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/providers"))

    assert response.status_code == 200
    assert secret not in response.text
    openai = next(
        item for item in response.json()["items"] if item["provider_id"] == "openai"
    )
    assert openai["secret_configured"] is True
    assert openai["health_status"] == "not_checked"
    assert openai["system_instructions"] is True
    assert openai["structured_outputs"] is True
    assert "last_success_at" in openai
    assert secret not in response.text


def test_provider_page_lists_multi_provider_adapters_without_probing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-secret")
    monkeypatch.setenv("AGENTRIX_GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test-secret")
    monkeypatch.setenv("AGENTRIX_ANTHROPIC_MODEL", "claude-sonnet-current")
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-test-secret")
    monkeypatch.setenv("AGENTRIX_OPENROUTER_MODEL", "vendor/model")
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/providers"))

    assert response.status_code == 200
    assert all(
        provider_id in {item["provider_id"] for item in response.json()["items"]}
        for provider_id in ("gemini", "anthropic", "openrouter", "openai", "ollama")
    )
    rows = {item["provider_id"]: item for item in response.json()["items"]}
    assert rows["gemini"]["configured"] is True
    assert rows["gemini"]["embeddings"] is True
    assert rows["gemini"]["secret_configured"] is True
    assert rows["openrouter"]["conditional_capabilities"]
    assert "gemini-test-secret" not in response.text
    assert "anthropic-test-secret" not in response.text
    assert "router-test-secret" not in response.text


def test_groq_provider_page_exposes_local_campaign_budget_without_provider_call(
    tmp_path: Path,
) -> None:
    class _RateLimitMetricsProvider(_CountingProvider):
        @property
        def rate_limit_metrics(self) -> dict[str, object]:
            return {
                "requests_attempted": 2,
                "requests_completed": 1,
                "requests_failed": 1,
                "requests_throttled": 0,
                "estimated_tokens": {"input": 30, "reserved_output": 512, "total": 542},
                "observed_tokens": {
                    "input": 28,
                    "output": 64,
                    "reasoning": 12,
                    "total": 92,
                },
                "mean_latency_ms": 321.0,
                "campaign_budget_consumed": {"requests": 2, "tokens_reserved": 600},
                "remaining_local_campaign_budget": {"requests": 98, "tokens": 39_400},
                "account_quota_is_estimate": True,
                "cooldown_until": None,
                "headers": {"x-ratelimit-remaining-requests": "28"},
            }

    provider = _RateLimitMetricsProvider()
    app = create_app(
        StudioSettings(
            scenario_directory=_scenario_dir(tmp_path),
            providers=(
                StudioProviderBinding(
                    provider_id="groq",
                    provider=provider,
                    model_ids=("openai/gpt-oss-120b",),
                    requires_live_opt_in=True,
                ),
            ),
        )
    )

    response = _run(_request(app, "GET", "/api/v1/providers"))

    assert response.status_code == 200
    groq = next(
        item for item in response.json()["items"] if item["provider_id"] == "groq"
    )
    assert groq["campaign_rate_limits"]["requests_attempted"] == 2
    assert groq["campaign_rate_limits"]["observed_tokens"]["reasoning"] == 12
    assert groq["campaign_rate_limits"]["account_quota_is_estimate"] is True
    assert provider.calls == 0


def test_provider_page_reports_explicit_model_capabilities_without_probing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test-secret")
    monkeypatch.setenv("AGENTRIX_ANTHROPIC_MODEL", "claude-sonnet-current")
    monkeypatch.setenv(
        "AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES", "tool_calls,structured_outputs"
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-test-secret")
    monkeypatch.setenv("AGENTRIX_OPENROUTER_MODEL", "vendor/model")
    monkeypatch.setenv("AGENTRIX_OPENROUTER_MODEL_CAPABILITIES", "tool_calls,seed")
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/providers"))

    assert response.status_code == 200
    rows = {item["provider_id"]: item for item in response.json()["items"]}
    assert rows["anthropic"]["tool_calls"] is True
    assert rows["anthropic"]["structured_outputs"] is True
    assert rows["anthropic"]["conditional_capabilities"] == []
    assert rows["openrouter"]["tool_calls"] is True
    assert rows["openrouter"]["supports_seed"] is True
    assert rows["openrouter"]["structured_outputs"] is False
    assert rows["openrouter"]["conditional_capabilities"] == []
    assert rows["anthropic"]["health_status"] == "not_checked"
    assert rows["openrouter"]["health_status"] == "not_checked"
    assert "anthropic-test-secret" not in response.text
    assert "router-test-secret" not in response.text


def test_provider_page_rejects_invalid_model_capability_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test-secret")
    monkeypatch.setenv("AGENTRIX_ANTHROPIC_MODEL", "claude-sonnet-current")
    monkeypatch.setenv("AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES", "tool_calls,network")

    with pytest.raises(ValueError, match="AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES"):
        create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))


def test_bad_payload_shape_is_returned_as_sanitized_error(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/rag",
            json={"dataset_id": "secret-value", "unexpected": "reflect-this"},
            headers=_mutation_headers(),
        )
    )

    assert response.status_code == 422
    assert "reflect-this" not in response.text
    assert "secret-value" not in response.text


def test_path_traversal_is_rejected_before_artifact_read(tmp_path: Path) -> None:
    app = create_app(StudioSettings(scenario_directory=_scenario_dir(tmp_path)))

    response = _run(_request(app, "GET", "/api/v1/comparisons/not-a-uuid"))

    assert response.status_code == 422
