from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ProviderConfigurationError,
)
from agentrix.managed.groq import GroqProvider, _reasoning_tokens
from agentrix.managed.models import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    managed_model_response_payload,
)
from agentrix.managed.providers import _parse_openai_response
from agentrix.managed.rate_limits import (
    DailyQuotaExhaustedError,
    RateLimitPolicy,
    SQLiteRateLimitStore,
    estimate_request_tokens,
    key_for_account_model,
    parse_rate_limit_headers,
)
from agentrix.studio.contracts import CampaignRateLimitSummary


def test_enforces_all_four_limits_and_reconciles_reserved_tokens(
    tmp_path: Path,
) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(
        requests_per_minute=2,
        requests_per_day=3,
        tokens_per_minute=100,
        tokens_per_day=150,
        max_concurrent_requests=2,
    )
    first = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=20,
        reserved_output_tokens=30,
        now=1000,
    )
    store.reconcile(first, actual_input_tokens=15, actual_output_tokens=25, now=1001)
    second = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=20,
        reserved_output_tokens=30,
        now=1001,
    )
    with pytest.raises(TimeoutError, match="campaign rate limit"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=10,
            reserved_output_tokens=10,
            now=1002,
            wait=False,
        )
    store.release(second, now=1002)
    # One-minute limits roll independently from the daily request/token limits.
    first = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=10,
        reserved_output_tokens=10,
        now=1061,
        wait=False,
    )
    with pytest.raises(TimeoutError, match="daily quota"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=10,
            reserved_output_tokens=10,
            now=1062,
            wait=False,
        )
    store.release(second, now=1062)


def test_shared_sqlite_budget_and_restart_persistence(tmp_path: Path) -> None:
    path = tmp_path / "limits.sqlite3"
    policy = RateLimitPolicy(
        requests_per_minute=1,
        requests_per_day=2,
        tokens_per_minute=100,
        tokens_per_day=200,
    )
    SQLiteRateLimitStore(path).reserve(
        "acct/model",
        policy,
        estimated_input_tokens=1,
        reserved_output_tokens=1,
        now=1000,
    )
    with pytest.raises(TimeoutError):
        SQLiteRateLimitStore(path).reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            now=1001,
            wait=False,
        )


def test_daily_token_budget_is_independent_from_daily_request_budget(
    tmp_path: Path,
) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(
        requests_per_minute=20,
        requests_per_day=100,
        tokens_per_minute=100,
        tokens_per_day=10,
    )
    store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=7,
        reserved_output_tokens=2,
        now=1000,
    )
    with pytest.raises(TimeoutError, match="daily quota"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=2,
            reserved_output_tokens=1,
            now=1001,
            wait=False,
        )


def test_concurrent_workers_use_one_atomic_budget(tmp_path: Path) -> None:
    path = tmp_path / "limits.sqlite3"
    policy = RateLimitPolicy(
        requests_per_minute=10,
        requests_per_day=10,
        tokens_per_minute=100,
        tokens_per_day=100,
        max_concurrent_requests=10,
    )

    def reserve(_: int) -> None:
        SQLiteRateLimitStore(path).reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            now=1000,
            wait=False,
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(reserve, range(10)))
    assert (
        SQLiteRateLimitStore(path).snapshot("acct/model", policy, now=1000).requests_day
        == 10
    )


def test_unknown_usage_keeps_reservation_conservative(tmp_path: Path) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(
        requests_per_minute=5,
        requests_per_day=5,
        tokens_per_minute=100,
        tokens_per_day=100,
    )
    reservation = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=10,
        reserved_output_tokens=20,
        now=1000,
    )
    store.reconcile(
        reservation, actual_input_tokens=None, actual_output_tokens=None, now=1001
    )
    assert store.snapshot("acct/model", policy, now=1002).tokens_reserved_day == 30


def test_observed_reasoning_and_request_outcomes_persist_in_shared_budget(
    tmp_path: Path,
) -> None:
    path = tmp_path / "limits.sqlite3"
    store = SQLiteRateLimitStore(path)
    policy = RateLimitPolicy(
        requests_per_minute=5,
        requests_per_day=5,
        tokens_per_minute=100,
        tokens_per_day=200,
    )
    key = "acct/model"
    completed = store.reserve(
        key, policy, estimated_input_tokens=20, reserved_output_tokens=30, now=1000
    )
    store.reconcile(
        completed,
        actual_input_tokens=12,
        actual_output_tokens=25,
        actual_reasoning_tokens=18,
        latency_ms=345,
        now=1001,
    )
    failed = SQLiteRateLimitStore(path).reserve(
        key, policy, estimated_input_tokens=10, reserved_output_tokens=20, now=1001
    )
    SQLiteRateLimitStore(path).finish(failed, outcome="throttled", latency_ms=50)
    snapshot = SQLiteRateLimitStore(path).snapshot(key, policy, now=1002)
    assert snapshot.attempted == 2
    assert snapshot.completed == 1
    assert snapshot.throttled == 1
    assert snapshot.observed_input_tokens_day == 12
    assert snapshot.observed_output_tokens_day == 25
    assert snapshot.observed_reasoning_tokens_day == 18
    assert snapshot.mean_latency_ms == 197.5


def test_cooldown_and_campaign_concurrency_share_state(tmp_path: Path) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(
        requests_per_minute=5,
        requests_per_day=5,
        tokens_per_minute=100,
        tokens_per_day=100,
        max_concurrent_requests=1,
    )
    store.set_cooldown("acct/model", until=1010, now=1000)
    with pytest.raises(TimeoutError, match="cooldown"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            now=1001,
            wait=False,
        )
    first = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=1,
        reserved_output_tokens=1,
        now=1010,
    )
    with pytest.raises(TimeoutError):
        SQLiteRateLimitStore(tmp_path / "limits.sqlite3").reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            now=1011,
            wait=False,
        )
    store.release(first, now=1011)


def test_confirmed_daily_provider_quota_exhaustion_is_persisted(
    tmp_path: Path,
) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(10, 100, 4000, 40_000)
    store.set_daily_exhaustion("acct/model", until=90_000, now=1000)

    with pytest.raises(DailyQuotaExhaustedError, match="zero remaining daily"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            now=1001,
            wait=False,
        )


def test_provider_reported_remaining_quota_caps_shared_admission(
    tmp_path: Path,
) -> None:
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(10, 100, 100, 400)
    store.set_provider_quota(
        "acct/model",
        remaining_requests=3,
        remaining_tokens=10,
        requests_reset_at=90_000,
        tokens_reset_at=1_060,
        requests_limit=2,
        tokens_limit=7,
    )
    reservation = store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=1,
        reserved_output_tokens=4,
        now=1_000,
        wait=False,
    )
    snapshot = store.snapshot("acct/model", policy, now=1_001)
    assert snapshot.provider_requests_remaining == 2
    assert snapshot.provider_tokens_remaining == 5
    assert snapshot.provider_requests_limit == 2
    assert snapshot.provider_tokens_limit == 7

    with pytest.raises(TimeoutError, match="admission blocked"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=5,
            now=1_002,
            wait=False,
        )
    store.release(reservation, now=1_003)
    # Once Groq's token reset has passed, the provider cap expires independently.
    store.reserve(
        "acct/model",
        policy,
        estimated_input_tokens=1,
        reserved_output_tokens=5,
        now=1_060,
        wait=False,
    )
    with pytest.raises(TimeoutError, match="provider-reported token limit"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=7,
            now=1_061,
            wait=False,
        )
    with pytest.raises(TimeoutError, match="daily quota"):
        store.reserve(
            "acct/model",
            policy,
            estimated_input_tokens=1,
            reserved_output_tokens=0,
            now=1_062,
            wait=False,
        )


def test_groq_zero_remaining_request_header_stops_shared_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("AGENTRIX_GROQ_ACCOUNT_ID", raising=False)
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    provider = GroqProvider(client=object(), rate_limit_store=store)
    model = "openai/gpt-oss-120b"
    rate_key = key_for_account_model("injected-client", model)
    provider._observe_headers(
        rate_key,
        {
            "x-ratelimit-limit-requests": "30",
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": "1h",
        },
    )
    snapshot = provider.rate_limit_snapshot(model)
    assert snapshot.provider_requests_limit == 30
    assert snapshot.provider_tokens_limit == 8000

    with pytest.raises(DailyQuotaExhaustedError):
        store.reserve(
            rate_key,
            provider._policy_for(model),
            estimated_input_tokens=1,
            reserved_output_tokens=1,
            wait=False,
        )


def test_groq_studio_metrics_validate_header_and_local_budget_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("AGENTRIX_GROQ_ACCOUNT_ID", raising=False)
    provider = GroqProvider(
        client=object(),
        rate_limit_store=SQLiteRateLimitStore(tmp_path / "limits.sqlite3"),
    )
    provider._last_model = "openai/gpt-oss-120b"
    provider._observe_headers(
        key_for_account_model("injected-client", provider._last_model),
        {
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-requests": "900",
            "x-ratelimit-remaining-tokens": "7000",
        },
    )

    metrics = CampaignRateLimitSummary.model_validate(provider.rate_limit_metrics)

    assert metrics.account_quota_is_estimate is True
    assert metrics.provider_reported_remaining == {
        "requests": 900,
        "tokens": 7000,
        "requests_limit": 1000,
        "tokens_limit": 8000,
    }
    assert metrics.headers["limit_requests"] == 1000


def test_explicit_transient_retry_is_bounded_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    request_arguments: list[dict[str, object]] = []

    class _RetryClient:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def with_options(self, **_: object) -> _RetryClient:
            return self

        async def create(self, **kwargs: object) -> object:
            nonlocal calls
            calls += 1
            request_arguments.append(kwargs)
            if calls == 1:
                error = RuntimeError("private rate-limit response")
                error.status_code = 429  # type: ignore[attr-defined]
                raise error
            return SimpleNamespace(
                _request_id="req-fixture",
                model=kwargs["model"],
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="Complete synthetic answer.",
                            tool_calls=None,
                            refusal=None,
                        ),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=10,
                    completion_tokens=8,
                    total_tokens=18,
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=3),
                ),
            )

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr("agentrix.managed.groq.asyncio.sleep", no_wait)
    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    provider = GroqProvider(
        client=_RetryClient(),
        max_retries=1,
        rate_limit_store=store,
    )
    request = ModelRequest(
        model="openai/gpt-oss-120b",
        messages=(ModelMessage(role="user", content="Answer the fixture."),),
    )
    operation = provider.generate(request)
    with pytest.raises(StopIteration) as completed:
        operation.send(None)
    response = completed.value.value
    assert response.content == "Complete synthetic answer."
    snapshot = provider.rate_limit_snapshot(request.model)
    assert calls == 2
    assert snapshot.attempted == 2
    assert snapshot.throttled == 1
    assert snapshot.completed == 1
    assert request_arguments[0]["max_completion_tokens"] == 512
    assert "max_tokens" not in request_arguments[0]
    assert provider.last_call_metrics is not None
    assert provider.last_call_metrics["reasoning_tokens"] == 3


def test_estimator_and_rate_limit_header_parser_are_bounded() -> None:
    assert estimate_request_tokens(("hello", "你好")) >= len("hello你好".encode())
    headers = parse_rate_limit_headers(
        {
            "retry-after": "2.5",
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": "1s",
            "x-ratelimit-remaining-tokens": "0",
            "x-ratelimit-reset-tokens": "2s",
        }
    )
    assert headers.retry_after_seconds == 2.5
    assert headers.limit_requests == 1000
    assert headers.limit_tokens == 8000
    assert headers.remaining_requests == 0
    assert headers.cooldown_seconds == 2.5


def test_gpt_oss_uses_lower_campaign_limits_and_reserves_reasoning_output(
    tmp_path: Path,
) -> None:
    provider = GroqProvider(
        rate_limit_store=SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    )
    policy = provider._policy_for("openai/gpt-oss-120b")
    assert (policy.requests_per_minute, policy.tokens_per_minute) == (10, 4_000)
    assert (policy.requests_per_day, policy.tokens_per_day) == (100, 40_000)
    assert policy.max_concurrent_requests == 1
    request = ModelRequest(
        model="openai/gpt-oss-120b",
        messages=(ModelMessage(role="user", content="Explain the answer."),),
    )
    assert provider._bounded_request(request).parameters.max_tokens == 512
    with pytest.raises(ProviderConfigurationError, match="cannot exceed 512"):
        provider._bounded_request(
            request.model_copy(
                update={
                    "parameters": request.parameters.model_copy(
                        update={"max_tokens": 1024}
                    )
                }
            )
        )

    reasoning = _reasoning_tokens(
        SimpleNamespace(
            usage=SimpleNamespace(
                completion_tokens=80,
                completion_tokens_details=SimpleNamespace(reasoning_tokens=60),
            )
        )
    )
    assert reasoning == 60
    response_payload = managed_model_response_payload(
        ModelResponse(
            content="answer",
            usage=TokenUsage(input_tokens=50, output_tokens=80, total_tokens=130),
        )
    )
    assert response_payload["usage"] == {
        "input_tokens": 50,
        "output_tokens": 80,
        "total_tokens": 130,
    }


def test_empty_visible_completion_is_not_a_valid_answer() -> None:
    raw = SimpleNamespace(
        _request_id="req-empty",
        model="openai/gpt-oss-120b",
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="", tool_calls=None, refusal=None),
                finish_reason="length",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=1, total_tokens=11),
    )
    with pytest.raises(MalformedModelResponseError):
        _parse_openai_response(raw)


def test_async_admission_can_be_cancelled_without_consuming_a_queued_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agentrix.managed.rate_limits as rate_limits

    store = SQLiteRateLimitStore(tmp_path / "limits.sqlite3")
    policy = RateLimitPolicy(
        requests_per_minute=1,
        requests_per_day=2,
        tokens_per_minute=100,
        tokens_per_day=200,
    )
    first = store.reserve(
        "acct/model", policy, estimated_input_tokens=1, reserved_output_tokens=1
    )

    async def cancel_sleep(_: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(rate_limits.asyncio, "sleep", cancel_sleep)
    queued = store.acquire("acct/model", policy, 1, 1)
    with pytest.raises(asyncio.CancelledError):
        queued.send(None)
    queued.close()
    store.release(first)
    assert store.snapshot("acct/model", policy).requests_day == 1
