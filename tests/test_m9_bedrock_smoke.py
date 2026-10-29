from __future__ import annotations

import asyncio
import selectors
import sys
import time
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from agentrix import BedrockProvider, ModelMessage, ModelRequest
from agentrix.managed.models import GenerationParameters
from agentrix.managed.providers import ProviderCapabilities
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_m9_bedrock_smoke import (  # noqa: E402
    MAX_OUTPUT_TOKENS,
    MODEL,
    PROMPT,
    OneGenerationClient,
    RecordingSmokeProvider,
    SmokeFailure,
    _require_static_default_credentials,
    main,
    run_with_clients,
)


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


class _STS:
    calls = 0

    def get_caller_identity(self) -> dict[str, str]:
        self.calls += 1
        return {"Arn": "arn:aws:iam::000000000000:user/fixture"}


class _Control:
    def __init__(self, *, authorized: str = "AUTHORIZED") -> None:
        self.calls = 0
        self.authorized = authorized

    def get_foundation_model_availability(self, **kwargs: object) -> object:
        self.calls += 1
        assert kwargs == {"modelId": MODEL}
        return {
            "modelId": MODEL,
            "regionAvailability": "AVAILABLE",
            "entitlementAvailability": "AVAILABLE",
            "authorizationStatus": self.authorized,
            "agreementAvailability": {"status": "AVAILABLE"},
        }


class _Runtime:
    def __init__(self, *, input_tokens: int = 8, fail: bool = False) -> None:
        self.count_calls = 0
        self.converse_calls = 0
        self.input_tokens = input_tokens
        self.fail = fail

    def count_tokens(self, **kwargs: object) -> object:
        self.count_calls += 1
        assert kwargs == {
            "modelId": MODEL,
            "input": {
                "converse": {
                    "messages": [{"role": "user", "content": [{"text": PROMPT}]}]
                }
            },
        }
        return {"inputTokens": self.input_tokens}

    def converse(self, **kwargs: object) -> object:
        self.converse_calls += 1
        assert kwargs == {
            "modelId": MODEL,
            "messages": [{"role": "user", "content": [{"text": PROMPT}]}],
            "inferenceConfig": {"maxTokens": MAX_OUTPUT_TOKENS},
        }
        if self.fail:
            raise RuntimeError("secret backend text must not be surfaced")
        return {
            "ResponseMetadata": {"RequestId": "fixture-request"},
            "output": {"message": {"content": [{"text": "O"}]}},
            "stopReason": "max_tokens",
            "usage": {
                "inputTokens": self.input_tokens,
                "outputTokens": 1,
                "totalTokens": self.input_tokens + 1,
            },
        }


def _request() -> ModelRequest:
    return ModelRequest(
        model=MODEL,
        messages=(ModelMessage(role="user", content=PROMPT),),
        parameters=GenerationParameters(max_tokens=1),
    )


def test_dry_run_never_imports_boto3_or_calls_aws(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["run_m9_bedrock_smoke.py"])
    monkeypatch.setitem(sys.modules, "boto3", None)
    assert main() == 0
    assert "DRY RUN" in capsys.readouterr().out


def test_static_credential_guard_rejects_process_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = tmp_path / "credentials"
    config = tmp_path / "config"
    credentials.write_text(
        "[default]\naws_access_key_id=fake\naws_secret_access_key=fake\n",
        encoding="utf-8",
    )
    config.write_text("[default]\ncredential_process=fake-command\n", encoding="utf-8")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(credentials))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    with pytest.raises(SmokeFailure, match="dynamic_default_credentials_disallowed"):
        _require_static_default_credentials()


def test_one_generation_records_and_replays_without_second_call(tmp_path: Path) -> None:
    sts, control, runtime = _STS(), _Control(), _Runtime()
    studio_apps: list[object] = []
    evidence = _run(
        run_with_clients(
            sts,
            control,
            runtime,
            input_rate_usd_per_million=0.035,
            output_rate_usd_per_million=0.14,
            work_dir=tmp_path,
            on_studio_ready=studio_apps.append,
        )
    )
    assert (sts.calls, control.calls, runtime.count_calls, runtime.converse_calls) == (
        1,
        1,
        1,
        1,
    )
    assert evidence.recording_interactions == 1
    assert evidence.replay_interactions == 1
    assert evidence.answer_present is True
    assert evidence.output_tokens == 1
    assert evidence.studio_usage_from_same_call is True
    assert evidence.studio_last_success_from_same_call is True
    assert Path(evidence.recording_path).is_file()
    assert Path(evidence.report_path).is_file()
    assert len(studio_apps) == 1
    second = _run(_studio_request(studio_apps[0]))
    assert second.status_code == 502
    after = _run(_studio_providers(studio_apps[0]))
    assert after.status_code == 200
    bedrock = next(
        item for item in after.json()["items"] if item["provider_id"] == "bedrock"
    )
    assert bedrock["last_success_at"] is not None
    assert (sts.calls, control.calls, runtime.count_calls, runtime.converse_calls) == (
        1,
        1,
        1,
        1,
    )


@pytest.mark.parametrize(
    ("control", "runtime", "expected"),
    [
        (
            _Control(authorized="NOT_AUTHORIZED"),
            _Runtime(),
            "model_not_confirmed_available",
        ),
        (_Control(), _Runtime(input_tokens=129), "input_token_budget_exceeded"),
    ],
)
def test_preflight_failure_stops_before_generation(
    tmp_path: Path, control: _Control, runtime: _Runtime, expected: str
) -> None:
    with pytest.raises(SmokeFailure, match=expected):
        _run(
            run_with_clients(
                _STS(),
                control,
                runtime,
                input_rate_usd_per_million=0.035,
                output_rate_usd_per_million=0.14,
                work_dir=tmp_path,
            )
        )
    assert runtime.converse_calls == 0


def test_unverified_price_stops_before_identity_lookup(tmp_path: Path) -> None:
    sts = _STS()
    with pytest.raises(SmokeFailure, match="estimated_cost_threshold_exceeded"):
        _run(
            run_with_clients(
                sts,
                _Control(),
                _Runtime(),
                input_rate_usd_per_million=100,
                output_rate_usd_per_million=100,
                work_dir=tmp_path,
            )
        )
    assert sts.calls == 0


def test_generation_failure_is_sanitized_and_never_retried(tmp_path: Path) -> None:
    runtime = _Runtime(fail=True)
    with pytest.raises(SmokeFailure, match="generation_or_recording_failed") as error:
        _run(
            run_with_clients(
                _STS(),
                _Control(),
                runtime,
                input_rate_usd_per_million=0.035,
                output_rate_usd_per_million=0.14,
                work_dir=tmp_path,
            )
        )
    assert "secret backend" not in str(error.value)
    assert runtime.converse_calls == 1


async def _studio_request(app: object) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cast(Any, app)),
        base_url="http://127.0.0.1",
        timeout=5.0,
    ) as client:
        return await client.post(
            "/api/v1/providers/bedrock/test",
            json={"model_id": MODEL},
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Content-Type": "application/json",
            },
        )


async def _studio_providers(app: object) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cast(Any, app)),
        base_url="http://127.0.0.1",
        timeout=5.0,
    ) as client:
        return await client.get("/api/v1/providers")


@pytest.mark.parametrize("auth_mode", [None, "api_key", "iam", "aws_profile"])
def test_trusted_studio_binding_displays_real_usage_from_one_recorded_call(
    tmp_path: Path,
    auth_mode: str | None,
) -> None:
    runtime = _Runtime()
    one_client = OneGenerationClient(runtime)
    provider = BedrockProvider(
        region_name="us-east-1",
        max_retries=0,
        client=one_client,
        auth_mode=auth_mode,
    )
    wrapper = RecordingSmokeProvider(provider, tmp_path / "recorded")
    binding = StudioProviderBinding(
        provider_id="bedrock",
        provider=wrapper,
        model_ids=(MODEL,),
        capabilities=ProviderCapabilities(),
        requires_live_opt_in=True,
        aws_region="us-east-1",
        credentials_configured=True,
        auth_mode=provider.auth_mode,
    )
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path,
            providers=(binding,),
            allow_live_provider_calls=True,
            runs_directory=tmp_path / "studio-runs",
            recordings_directory=tmp_path / "studio-recordings",
            artifacts_directory=tmp_path / "studio-artifacts",
        )
    )
    result = _run(_studio_request(app))
    assert result.status_code == 200, result.text
    assert result.json()["usage"] == {
        "input_tokens": 8,
        "output_tokens": 1,
        "total_tokens": 9,
    }
    assert runtime.converse_calls == 1
    assert wrapper.last_evidence is not None
    assert wrapper.last_evidence.replay_interactions == 1


def test_trusted_wrapper_rejects_second_generation(tmp_path: Path) -> None:
    runtime = _Runtime()
    wrapper = RecordingSmokeProvider(
        BedrockProvider(region_name="us-east-1", client=OneGenerationClient(runtime)),
        tmp_path,
    )
    _run(wrapper.generate(_request()))
    with pytest.raises(SmokeFailure, match="generation_budget_exceeded"):
        _run(wrapper.generate(_request()))
    assert runtime.converse_calls == 1
