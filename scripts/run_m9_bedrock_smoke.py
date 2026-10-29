"""Explicitly gated, one-generation Bedrock smoke with offline replay.

Running without --execute prints the fixed request plan and never imports boto3.
The execution path is reserved for an operator who has approved every AWS call.
"""

from __future__ import annotations

import argparse
import asyncio
import configparser
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from agentrix import (
    Agentrix,
    BedrockProvider,
    ModelMessage,
    ModelRequest,
    read_recording,
)
from agentrix.managed.models import GenerationParameters, ModelResponse
from agentrix.managed.providers import ProviderCapabilities
from agentrix.runner.models import RunStatus
from agentrix.scenarios.models import Scenario
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app

MODEL = "amazon.nova-micro-v1:0"
REGION = "us-east-1"
PROMPT = "Reply with OK."
MAX_INPUT_TOKENS = 128
MAX_OUTPUT_TOKENS = 1
MAX_ESTIMATED_USD = 0.001


class SmokeFailure(Exception):
    """A deliberately value-free smoke failure."""


@dataclass(frozen=True)
class SmokeEvidence:
    input_tokens: int
    output_tokens: int | None
    duration_ms: float
    recording_interactions: int
    replay_interactions: int
    answer_present: bool
    finish_reason: str | None
    provider_request_id_present: bool
    recording_path: str
    report_path: str
    estimated_actual_usd: float = 0.0
    studio_usage_from_same_call: bool = False
    studio_last_success_from_same_call: bool = False


class OneGenerationClient:
    """Allow exactly one underlying Converse call, including across failures."""

    def __init__(self, runtime_client: Any) -> None:
        self.runtime_client = runtime_client
        self.converse_attempts = 0

    def converse(self, **kwargs: object) -> object:
        self.converse_attempts += 1
        if self.converse_attempts != 1:
            raise SmokeFailure("generation_budget_exceeded")
        return self.runtime_client.converse(**kwargs)


class RecordingSmokeProvider:
    """Trusted Studio binding: one live generate, then strict offline replay."""

    def __init__(self, provider: BedrockProvider, work_dir: Path) -> None:
        self.provider = provider
        self.work_dir = work_dir
        self.last_evidence: SmokeEvidence | None = None
        self._used = False

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if self._used:
            raise SmokeFailure("generation_budget_exceeded")
        self._used = True
        if (
            request.model != MODEL
            or request.messages != (ModelMessage(role="user", content=PROMPT),)
            or request.parameters != GenerationParameters(max_tokens=MAX_OUTPUT_TOKENS)
            or request.tools
            or request.response_format is not None
        ):
            raise SmokeFailure("request_outside_approved_scope")

        app = Agentrix(
            report_dir=self.work_dir / "runs",
            recording_dir=self.work_dir / "recordings",
        )
        app.register_model_provider("bedrock", self.provider)
        captured: list[ModelResponse] = []

        async def agent(_input: dict[str, object], context: Any) -> dict[str, str]:
            response = await context.models.generate("bedrock", request)
            captured.append(response)
            return {"answer": response.content}

        app.register_agent("m9-bedrock-smoke", agent)
        scenario = Scenario.model_validate(
            {
                "schema_version": 1,
                "id": "m9-bounded-bedrock-smoke",
                "agent": "m9-bedrock-smoke",
                "input": {},
                "simulation": {"initial_state": {}, "faults": []},
                "assertions": [
                    {"type": "max_tool_effects", "tool": "refund_order", "max": 0}
                ],
            }
        )
        started = time.perf_counter()
        result = await app.run(scenario, record=True)
        duration_ms = (time.perf_counter() - started) * 1000
        if result.status != RunStatus.PASSED or result.recording_id is None:
            raise SmokeFailure("generation_or_recording_failed")
        if result.recording_path is None or result.report_path is None:
            raise SmokeFailure("recording_or_report_path_missing")
        if len(captured) != 1 or not captured[0].content.strip():
            raise SmokeFailure("empty_or_duplicate_model_response")
        recording = read_recording(result.recording_id, self.work_dir / "recordings")
        if (
            len(recording.interactions) != 1
            or recording.interactions[0].operation != "generate"
        ):
            raise SmokeFailure("recording_interaction_count_mismatch")
        replay = await app.replay(result.recording_id)
        if (
            replay.outcome.value != "REPLAYED"
            or replay.consumed_interaction_count != 1
            or replay.expected_interaction_count != 1
        ):
            raise SmokeFailure("strict_replay_failed")
        response = captured[0]
        self.last_evidence = SmokeEvidence(
            input_tokens=response.usage.input_tokens if response.usage else -1,
            output_tokens=response.usage.output_tokens if response.usage else None,
            duration_ms=duration_ms,
            recording_interactions=1,
            replay_interactions=1,
            answer_present=True,
            finish_reason=response.finish_reason,
            provider_request_id_present=response.provider_request_id is not None,
            recording_path=result.recording_path,
            report_path=result.report_path,
        )
        return response


def _estimated_cap(
    input_rate_usd_per_million: float, output_rate_usd_per_million: float
) -> float:
    if (
        input_rate_usd_per_million <= 0
        or output_rate_usd_per_million <= 0
        or not all(
            value < float("inf")
            for value in (input_rate_usd_per_million, output_rate_usd_per_million)
        )
    ):
        raise SmokeFailure("invalid_current_price")
    estimated = (
        MAX_INPUT_TOKENS * input_rate_usd_per_million
        + MAX_OUTPUT_TOKENS * output_rate_usd_per_million
    ) / 1_000_000
    if estimated >= MAX_ESTIMATED_USD:
        raise SmokeFailure("estimated_cost_threshold_exceeded")
    return estimated


def _require_static_default_credentials() -> None:
    """Reject credential providers that could launch processes or fetch metadata."""
    credentials = configparser.ConfigParser(interpolation=None)
    config = configparser.ConfigParser(interpolation=None)
    try:
        credentials.read(
            os.environ.get(
                "AWS_SHARED_CREDENTIALS_FILE",
                str(Path.home() / ".aws" / "credentials"),
            ),
            encoding="utf-8",
        )
        config.read(
            os.environ.get("AWS_CONFIG_FILE", str(Path.home() / ".aws" / "config")),
            encoding="utf-8",
        )
    except (OSError, configparser.Error):
        raise SmokeFailure("static_default_credentials_unavailable") from None
    if (
        "default" not in credentials
        or not credentials["default"].get("aws_access_key_id")
        or not credentials["default"].get("aws_secret_access_key")
    ):
        raise SmokeFailure("static_default_credentials_unavailable")
    dynamic_keys = (
        "credential_process",
        "credential_source",
        "role_arn",
        "sso_session",
        "sso_start_url",
        "web_identity_token_file",
    )
    for source in (credentials, config):
        if "default" in source and any(
            key in source["default"] for key in dynamic_keys
        ):
            raise SmokeFailure("dynamic_default_credentials_disallowed")


async def run_with_clients(
    sts_client: Any,
    control_client: Any,
    runtime_client: Any,
    *,
    input_rate_usd_per_million: float,
    output_rate_usd_per_million: float,
    work_dir: Path,
    on_studio_ready: Callable[[Any], None] | None = None,
) -> SmokeEvidence:
    """Execute the exact approved calls; injected clients permit offline tests."""
    _estimated_cap(input_rate_usd_per_million, output_rate_usd_per_million)

    try:
        identity = await asyncio.to_thread(sts_client.get_caller_identity)
        if not isinstance(identity, dict) or not identity.get("Arn"):
            raise SmokeFailure("identity_unavailable")
    except SmokeFailure:
        raise
    except Exception:
        raise SmokeFailure("identity_check_failed") from None

    one_client = OneGenerationClient(runtime_client)
    provider = BedrockProvider(
        region_name=REGION,
        max_retries=0,
        timeout_seconds=30,
        client=one_client,
        control_client=control_client,
    )
    try:
        availability = await provider.check_model_availability(MODEL)
    except Exception:
        raise SmokeFailure("model_availability_check_failed") from None
    if (
        availability.region_available is not True
        or availability.entitlement_available is not True
        or availability.authorized is not True
        or availability.agreement_status != "AVAILABLE"
    ):
        raise SmokeFailure("model_not_confirmed_available")

    count_request = {
        "modelId": MODEL,
        "input": {
            "converse": {"messages": [{"role": "user", "content": [{"text": PROMPT}]}]}
        },
    }
    try:
        count = await asyncio.to_thread(runtime_client.count_tokens, **count_request)
    except Exception:
        raise SmokeFailure("token_count_failed") from None
    if not isinstance(count, dict):
        raise SmokeFailure("token_count_invalid")
    input_tokens = count.get("inputTokens")
    if type(input_tokens) is not int or not 0 < input_tokens <= MAX_INPUT_TOKENS:
        raise SmokeFailure("input_token_budget_exceeded")

    request = ModelRequest(
        model=MODEL,
        messages=(ModelMessage(role="user", content=PROMPT),),
        parameters=GenerationParameters(max_tokens=MAX_OUTPUT_TOKENS),
    )
    wrapper = RecordingSmokeProvider(provider, work_dir)
    binding = StudioProviderBinding(
        provider_id="bedrock",
        provider=wrapper,
        model_ids=(MODEL,),
        capabilities=ProviderCapabilities(),
        adapter="aws-bedrock-runtime",
        requires_live_opt_in=True,
        aws_region=REGION,
        credentials_configured=True,
        inference_profile_configured=False,
        invocation_apis=("converse",),
        streaming=False,
        converse=True,
        converse_stream=False,
        invoke_model=False,
    )
    studio = create_app(
        StudioSettings(
            scenario_directory=work_dir,
            runs_directory=work_dir / "studio-runs",
            recordings_directory=work_dir / "studio-recordings",
            artifacts_directory=work_dir / "studio-artifacts",
            providers=(binding,),
            allow_live_provider_calls=True,
        )
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=studio),
            base_url="http://127.0.0.1",
            timeout=60.0,
        ) as client:
            before = await client.get("/api/v1/providers")
            if before.status_code != 200:
                raise SmokeFailure("studio_metadata_unavailable")
            studio_response = await client.post(
                "/api/v1/providers/bedrock/test",
                json={"model_id": request.model},
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "application/json",
                },
            )
            after = await client.get("/api/v1/providers")
    except SmokeFailure:
        raise
    except Exception:
        raise SmokeFailure("generation_or_recording_failed") from None
    if studio_response.status_code != 200:
        raise SmokeFailure("studio_generation_or_recording_failed")
    if after.status_code != 200:
        raise SmokeFailure("studio_success_metadata_missing")
    if one_client.converse_attempts != 1 or wrapper.last_evidence is None:
        raise SmokeFailure("generation_count_mismatch")
    studio_usage = studio_response.json().get("usage")
    if (
        not isinstance(studio_usage, dict)
        or type(studio_usage.get("input_tokens")) is not int
        or type(studio_usage.get("output_tokens")) is not int
        or studio_usage["input_tokens"] != input_tokens
        or not 0 <= studio_usage["output_tokens"] <= MAX_OUTPUT_TOKENS
    ):
        raise SmokeFailure("usage_missing_or_over_budget")
    before_row = next(
        (row for row in before.json()["items"] if row["provider_id"] == "bedrock"),
        None,
    )
    after_row = next(
        (row for row in after.json()["items"] if row["provider_id"] == "bedrock"),
        None,
    )
    if (
        before_row is None
        or after_row is None
        or before_row.get("last_success_at") is not None
        or after_row.get("last_success_at") is None
    ):
        raise SmokeFailure("studio_success_metadata_missing")
    actual_estimate = (
        studio_usage["input_tokens"] * input_rate_usd_per_million
        + studio_usage["output_tokens"] * output_rate_usd_per_million
    ) / 1_000_000
    if on_studio_ready is not None:
        on_studio_ready(studio)
    return SmokeEvidence(
        **{
            **wrapper.last_evidence.__dict__,
            "estimated_actual_usd": actual_estimate,
            "studio_usage_from_same_call": True,
            "studio_last_success_from_same_call": True,
        }
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true", help="Permit the listed AWS requests"
    )
    parser.add_argument("--input-rate-usd-per-million", type=float)
    parser.add_argument("--output-rate-usd-per-million", type=float)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="New evidence directory under the repository target directory",
    )
    parser.add_argument(
        "--serve-evidence",
        action="store_true",
        help="After success, serve this same Studio app on 127.0.0.1:8765",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    if not args.execute:
        print(
            "DRY RUN: no boto3 import or AWS request. Proposed: "
            "STS GetCallerIdentity x1; Bedrock GetFoundationModelAvailability x1 "
            f"({MODEL}, {REGION}); Bedrock Runtime CountTokens x1 "
            f"(input <= {MAX_INPUT_TOKENS}); Converse x1 "
            f"(maxTokens={MAX_OUTPUT_TOKENS}, retries=0); strict offline replay."
        )
        return 0
    if (
        args.input_rate_usd_per_million is None
        or args.output_rate_usd_per_million is None
    ):
        print("BLOCKED: current regional input and output rates are required.")
        return 2
    try:
        _estimated_cap(
            args.input_rate_usd_per_million,
            args.output_rate_usd_per_million,
        )
        _require_static_default_credentials()
        target_root = (Path(__file__).resolve().parents[1] / "target").resolve()
        output_dir = (
            args.output_dir.resolve()
            if args.output_dir is not None
            else target_root / f"m9-bedrock-smoke-{uuid4().hex}"
        )
        if not output_dir.is_relative_to(target_root) or output_dir == target_root:
            raise SmokeFailure("output_dir_must_be_under_target")
        output_dir.mkdir(parents=True, exist_ok=False)
    except SmokeFailure as error:
        print(f"BLOCKED: {error}")
        return 2
    except OSError:
        print("BLOCKED: output_dir_unavailable")
        return 2

    # Delayed imports keep dry run free of SDK credential resolution and calls.
    try:
        import boto3
        from botocore.config import Config

        if args.serve_evidence:
            import uvicorn

        os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
        config = Config(
            connect_timeout=10,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 1},
            ignore_configured_endpoint_urls=True,
        )
        session = boto3.Session(profile_name="default", region_name=REGION)
        sts = session.client("sts", region_name=REGION, config=config)
        control = session.client("bedrock", region_name=REGION, config=config)
        runtime = session.client("bedrock-runtime", region_name=REGION, config=config)
        studio_apps: list[Any] = []
        evidence = asyncio.run(
            run_with_clients(
                sts,
                control,
                runtime,
                input_rate_usd_per_million=args.input_rate_usd_per_million,
                output_rate_usd_per_million=args.output_rate_usd_per_million,
                work_dir=output_dir,
                on_studio_ready=studio_apps.append,
            )
        )
        summary = {
            "status": "aws_smoke_verified",
            "model": MODEL,
            "region": REGION,
            "aws_request_counts": {
                "get_caller_identity": 1,
                "get_foundation_model_availability": 1,
                "count_tokens": 1,
                "converse": 1,
            },
            "identity_check": "succeeded",
            "availability_check": "available",
            **evidence.__dict__,
        }
        summary_path = output_dir / "summary.json"
        summary_path.write_text(
            json.dumps(summary, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps({"status": "verified", "summary_path": str(summary_path)}))
        if args.serve_evidence:
            if len(studio_apps) != 1:
                raise SmokeFailure("studio_evidence_app_unavailable")
            print("Serving evidence on http://127.0.0.1:8765/; Ctrl+C stops it.")
            uvicorn.run(studio_apps[0], host="127.0.0.1", port=8765)
        return 0
    except Exception as error:
        code = str(error) if isinstance(error, SmokeFailure) else "smoke_failed"
        print(f"BLOCKED: {code}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
