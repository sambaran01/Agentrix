"""GroqCloud adapter over the provider's OpenAI-compatible API."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from agentrix.managed.errors import (
    ManagedCallError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    endpoint_reachability_from_error,
)
from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.managed.providers import (
    ProviderCapabilities,
    _client_with_retry_policy,
    _create_chat_completion,
    _parse_openai_response,
    require_provider_capabilities,
)
from agentrix.managed.rate_limits import (
    CAMPAIGN_C_GROQ_LIMITS,
    GROQ_GPT_OSS_ACCOUNT_LIMITS,
    RateLimitPolicy,
    RateLimitSnapshot,
    SQLiteRateLimitStore,
    estimate_request_tokens,
    key_for_account_model,
    parse_rate_limit_headers,
)

GROQ_API_BASE_URL = "https://api.groq.com/openai/v1"


class GroqProvider:
    """Groq API adapter with pinned endpoint, bounded retries and cached listing."""

    capabilities = ProviderCapabilities(
        endpoint_check=True,
        model_listing=True,
        system_instructions=True,
        multi_turn=True,
        conditional_capabilities=("tool_calls", "structured_outputs", "seed"),
    )

    def __init__(
        self,
        *,
        api_key_env: str = "GROQ_API_KEY",
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        model_capabilities: Mapping[str, tuple[str, ...]] | None = None,
        model_cache_ttl_seconds: float = 300.0,
        client: object | None = None,
        rate_limit_store: SQLiteRateLimitStore | None = None,
        before_dispatch: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive.")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 through 5.")
        if (
            type(model_cache_ttl_seconds) not in (int, float)
            or not math.isfinite(model_cache_ttl_seconds)
            or not 0 <= model_cache_ttl_seconds <= 3600
        ):
            raise ValueError("model_cache_ttl_seconds must be between 0 and 3600.")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ValueError("api_key_env must name an environment variable.")
        self._api_key_env = api_key_env
        self._timeout = float(timeout_seconds)
        self._max_retries = max_retries
        self._cache_ttl = float(model_cache_ttl_seconds)
        self._model_capabilities = model_capabilities
        self._client = client
        self._before_dispatch = before_dispatch
        self._models_cache: tuple[float, tuple[str, ...]] | None = None
        self._last_model_list_status: int | None = None
        self._last_model_list_cache_hit = False
        self._rate_limit_store = rate_limit_store or SQLiteRateLimitStore(
            os.environ.get(
                "AGENTRIX_GROQ_RATE_LIMIT_DB", ".agentrix/groq-rate-limits.sqlite3"
            )
        )
        self._attempted = self._completed = self._failed = self._throttled = 0
        self._last_rate_limit_headers: dict[str, float | int | None] = {}
        self._last_model: str | None = None
        self._last_call_metrics: dict[str, object] | None = None

    def capabilities_for_model(self, model_id: str) -> ProviderCapabilities | None:
        from agentrix.managed.providers import (
            _effective_model_capabilities,
            _freeze_model_capabilities,
        )

        frozen = _freeze_model_capabilities(
            self._model_capabilities,
            conditional_capabilities=self.capabilities.conditional_capabilities,
        )
        features = frozen.get(model_id)
        return (
            None
            if features is None
            else _effective_model_capabilities(self.capabilities, features)
        )

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        require_provider_capabilities(self, request)
        self._last_model = request.model
        self._last_call_metrics = None
        client = self._get_client()
        policy = self._policy_for(request.model)
        api_key = os.environ.get(self._api_key_env, "injected-client")
        key = key_for_account_model(
            api_key,
            request.model,
            account_id=os.environ.get("AGENTRIX_GROQ_ACCOUNT_ID"),
        )
        bounded_request = self._bounded_request(request)
        request_json = json.dumps(
            bounded_request.model_dump(mode="json"), ensure_ascii=False
        )
        prompt_tokens = estimate_request_tokens((request_json,))
        output_reservation = bounded_request.parameters.max_tokens or 512
        configured = _client_with_retry_policy(client, max_retries=0)
        throttled_responses = 0
        for attempt in range(self._max_retries + 1):
            reservation = await self._rate_limit_store.acquire(
                key, policy, prompt_tokens, output_reservation
            )
            self._attempted += 1
            started = time.monotonic()
            raw: object | None = None
            if self._before_dispatch is not None:
                try:
                    await self._before_dispatch()
                except asyncio.CancelledError:
                    self._rate_limit_store.finish(
                        reservation,
                        outcome="failed",
                        latency_ms=(time.monotonic() - started) * 1000,
                    )
                    self._failed += 1
                    raise
                except Exception:
                    self._rate_limit_store.finish(
                        reservation,
                        outcome="failed",
                        latency_ms=(time.monotonic() - started) * 1000,
                    )
                    self._failed += 1
                    raise
            try:
                raw = await _create_chat_completion(
                    configured,
                    bounded_request,
                    timeout=self._timeout,
                    raw_response=True,
                    max_completion_tokens=True,
                    stream=False,
                )
                headers = _response_headers(raw)
                self._observe_headers(key, headers)
                parsed_raw = _parse_raw_response(raw)
                reasoning_tokens = _reasoning_tokens(parsed_raw)
                input_tokens, output_tokens, total_tokens = _raw_token_counts(
                    parsed_raw
                )
                latency_ms = (time.monotonic() - started) * 1000
                self._last_call_metrics = {
                    "http_status": _response_status(raw),
                    "provider_request_id": _response_request_id(raw),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "reasoning_tokens": reasoning_tokens,
                    "total_tokens": total_tokens,
                    "latency_ms": latency_ms,
                    "headers": dict(self._last_rate_limit_headers),
                }
                if input_tokens is None or output_tokens is None:
                    self._rate_limit_store.finish(
                        reservation,
                        outcome="completed",
                        latency_ms=latency_ms,
                    )
                else:
                    self._rate_limit_store.reconcile(
                        reservation,
                        actual_input_tokens=input_tokens,
                        actual_output_tokens=output_tokens,
                        actual_reasoning_tokens=reasoning_tokens,
                        latency_ms=latency_ms,
                    )
                self._completed += 1
                return _parse_openai_response(parsed_raw)
            except asyncio.CancelledError:
                self._rate_limit_store.finish(
                    reservation,
                    outcome="failed",
                    latency_ms=(time.monotonic() - started) * 1000,
                )
                self._failed += 1
                raise
            except Exception as error:
                headers = _response_headers(error)
                self._observe_headers(key, headers)
                if (
                    isinstance(error, ManagedCallError)
                    and error.provider_request_id is None
                    and raw is not None
                ):
                    error.provider_request_id = _response_request_id(raw)
                if self._last_call_metrics is None:
                    self._last_call_metrics = {
                        "http_status": _response_status(error),
                        "input_tokens": None,
                        "output_tokens": None,
                        "reasoning_tokens": None,
                        "total_tokens": None,
                        "latency_ms": (time.monotonic() - started) * 1000,
                        "headers": dict(self._last_rate_limit_headers),
                    }
                try:
                    _raise_groq_error(error)
                except ManagedCallError as managed_error:
                    self._failed += 1
                    if managed_error.code == "provider_rate_limit":
                        self._throttled += 1
                        throttled_responses += 1
                    self._rate_limit_store.finish(
                        reservation,
                        outcome="throttled"
                        if managed_error.code == "provider_rate_limit"
                        else "failed",
                        latency_ms=(time.monotonic() - started) * 1000,
                    )
                    if (
                        attempt < self._max_retries
                        and managed_error.code
                        in {
                            "provider_rate_limit",
                            "provider_timeout",
                            "provider_connection",
                        }
                        and not (
                            managed_error.code == "provider_rate_limit"
                            and throttled_responses >= 2
                        )
                    ):
                        await asyncio.sleep(min(30.0, 0.5 * (2**attempt)))
                        continue
                    raise managed_error from None
        raise AssertionError("unreachable Groq retry state")

    @property
    def rate_limit_metrics(self) -> dict[str, object]:
        if self._last_model is not None:
            policy = self._policy_for(self._last_model)
            snapshot = self.rate_limit_snapshot(self._last_model)
            return {
                "requests_attempted": snapshot.attempted,
                "requests_completed": snapshot.completed,
                "requests_failed": snapshot.failed,
                "requests_throttled": snapshot.throttled,
                "estimated_tokens": {
                    "input": snapshot.estimated_input_tokens_day,
                    "reserved_output": snapshot.reserved_output_tokens_day,
                    "total": snapshot.estimated_tokens_day,
                },
                "observed_tokens": {
                    "input": snapshot.observed_input_tokens_day,
                    "output": snapshot.observed_output_tokens_day,
                    "reasoning": snapshot.observed_reasoning_tokens_day,
                    "total": (
                        snapshot.observed_input_tokens_day
                        + snapshot.observed_output_tokens_day
                        if snapshot.observed_input_tokens_day is not None
                        and snapshot.observed_output_tokens_day is not None
                        else None
                    ),
                },
                "mean_latency_ms": snapshot.mean_latency_ms,
                "campaign_budget_consumed": {
                    "requests": snapshot.requests_day,
                    "tokens_reserved": snapshot.tokens_reserved_day,
                },
                "remaining_local_campaign_budget": {
                    "requests": max(0, policy.requests_per_day - snapshot.requests_day),
                    "tokens": max(
                        0, policy.tokens_per_day - snapshot.tokens_reserved_day
                    ),
                },
                "account_quota_is_estimate": True,
                "provider_reported_remaining": {
                    "requests": snapshot.provider_requests_remaining,
                    "tokens": snapshot.provider_tokens_remaining,
                    "requests_limit": snapshot.provider_requests_limit,
                    "tokens_limit": snapshot.provider_tokens_limit,
                },
                "cooldown_until": snapshot.cooldown_until,
                "daily_quota_exhausted_until": snapshot.daily_quota_exhausted_until,
                "headers": dict(self._last_rate_limit_headers),
            }
        return {
            "requests_attempted": self._attempted,
            "requests_completed": self._completed,
            "requests_failed": self._failed,
            "requests_throttled": self._throttled,
            "headers": dict(self._last_rate_limit_headers),
        }

    @property
    def last_call_metrics(self) -> dict[str, object] | None:
        """Usage and latency for the most recent provider response, if any."""
        return (
            None if self._last_call_metrics is None else dict(self._last_call_metrics)
        )

    def rate_limit_snapshot(self, model: str) -> RateLimitSnapshot:
        policy = self._policy_for(model)
        key = key_for_account_model(
            os.environ.get(self._api_key_env, "injected-client"),
            model,
            account_id=os.environ.get("AGENTRIX_GROQ_ACCOUNT_ID"),
        )
        return self._rate_limit_store.snapshot(key, policy)

    def _policy_for(self, model: str) -> RateLimitPolicy:
        if model == "openai/gpt-oss-120b":
            return RateLimitPolicy(
                requests_per_minute=min(
                    GROQ_GPT_OSS_ACCOUNT_LIMITS.requests_per_minute,
                    CAMPAIGN_C_GROQ_LIMITS.requests_per_minute,
                ),
                requests_per_day=min(
                    GROQ_GPT_OSS_ACCOUNT_LIMITS.requests_per_day,
                    CAMPAIGN_C_GROQ_LIMITS.requests_per_day,
                ),
                tokens_per_minute=min(
                    GROQ_GPT_OSS_ACCOUNT_LIMITS.tokens_per_minute,
                    CAMPAIGN_C_GROQ_LIMITS.tokens_per_minute,
                ),
                tokens_per_day=min(
                    GROQ_GPT_OSS_ACCOUNT_LIMITS.tokens_per_day,
                    CAMPAIGN_C_GROQ_LIMITS.tokens_per_day,
                ),
                max_concurrent_requests=CAMPAIGN_C_GROQ_LIMITS.max_concurrent_requests,
            )
        return GROQ_GPT_OSS_ACCOUNT_LIMITS

    @staticmethod
    def _bounded_request(request: ModelRequest) -> ModelRequest:
        maximum = request.parameters.max_tokens
        if request.model == "openai/gpt-oss-120b":
            if maximum is not None and maximum > 512:
                raise ProviderConfigurationError(
                    "GPT-OSS-120B Campaign C output limit cannot exceed 512 tokens."
                )
            maximum = maximum or 512
        elif maximum is None:
            maximum = 512
        return request.model_copy(
            update={
                "parameters": request.parameters.model_copy(
                    update={"max_tokens": maximum}
                )
            }
        )

    def _observe_headers(self, key: str, raw: object | None) -> None:
        headers = parse_rate_limit_headers(raw if isinstance(raw, Mapping) else {})
        now = time.time()
        self._last_rate_limit_headers = {
            "limit_requests": headers.limit_requests,
            "limit_tokens": headers.limit_tokens,
            "retry_after_seconds": headers.retry_after_seconds,
            "remaining_requests": headers.remaining_requests,
            "remaining_tokens": headers.remaining_tokens,
            "reset_requests_seconds": headers.reset_requests_seconds,
            "reset_tokens_seconds": headers.reset_tokens_seconds,
        }
        self._rate_limit_store.set_provider_quota(
            key,
            remaining_requests=headers.remaining_requests,
            remaining_tokens=headers.remaining_tokens,
            requests_reset_at=(
                None
                if headers.reset_requests_seconds is None
                else now + headers.reset_requests_seconds
            ),
            tokens_reset_at=(
                now + (headers.reset_tokens_seconds or 60.0)
                if headers.remaining_tokens == 0
                else (
                    None
                    if headers.reset_tokens_seconds is None
                    else now + headers.reset_tokens_seconds
                )
            ),
            requests_limit=headers.limit_requests,
            tokens_limit=headers.limit_tokens,
        )
        if headers.cooldown_seconds is not None and headers.cooldown_seconds > 0:
            self._rate_limit_store.set_cooldown(
                key, until=now + headers.cooldown_seconds
            )
        if headers.remaining_requests == 0:
            self._rate_limit_store.set_daily_exhaustion(
                key,
                until=now + (headers.reset_requests_seconds or 86_400.0),
            )

    async def list_models(self) -> tuple[str, ...]:
        now = time.monotonic()
        if self._models_cache is not None and now < self._models_cache[0]:
            self._last_model_list_cache_hit = True
            return self._models_cache[1]
        self._last_model_list_cache_hit = False
        self._last_model_list_status = None
        client = self._get_client(retries=0)
        try:
            configured = _client_with_retry_policy(client, max_retries=0)
            async with asyncio.timeout(self._timeout):
                models_resource = cast(Any, configured).models
                raw_resource = getattr(models_resource, "with_raw_response", None)
                if raw_resource is None:
                    response = await models_resource.list()
                else:
                    raw_response = await raw_resource.list()
                    http_response = getattr(raw_response, "http_response", None)
                    status = getattr(http_response, "status_code", None)
                    if type(status) is int and 100 <= status <= 599:
                        self._last_model_list_status = status
                    response = raw_response.parse()
            data = getattr(response, "data", None)
            if not isinstance(data, (list, tuple)):
                raise ValueError("malformed model list")
            models = tuple(
                sorted(
                    {
                        model_id
                        for item in data
                        if isinstance(
                            (model_id := _safe_model_id(getattr(item, "id", None))), str
                        )
                    }
                )
            )[:256]
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _raise_groq_error(error)
        if self._cache_ttl:
            self._models_cache = (time.monotonic() + self._cache_ttl, models)
        return models

    @property
    def last_model_list_status(self) -> int | None:
        """HTTP status from the latest uncached metadata request, if known."""
        return None if self._last_model_list_cache_hit else self._last_model_list_status

    async def check_endpoint(self) -> None:
        # Listing is a non-generative authenticated endpoint check.
        await self.list_models()

    def _get_client(self, *, retries: int | None = None) -> object:
        if self._client is not None:
            return self._client
        api_key = os.environ.get(self._api_key_env)
        if api_key is None or not api_key.strip():
            raise ProviderConfigurationError(
                f"Set {self._api_key_env} to use the Groq provider."
            )
        try:
            from openai import AsyncOpenAI
        except ImportError:
            raise OptionalProviderDependencyError(provider="groq") from None
        try:
            self._client = AsyncOpenAI(
                api_key=api_key,
                base_url=GROQ_API_BASE_URL,
                timeout=self._timeout,
                max_retries=self._max_retries if retries is None else retries,
            )
        except Exception:
            raise ProviderConfigurationError(
                "The Groq client could not be configured."
            ) from None
        return self._client


def _safe_model_id(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(ch) < 32 for ch in value)
    ):
        return None
    return value


def _raise_groq_error(error: Exception) -> None:
    if isinstance(error, ManagedCallError):
        raise error from None
    request_id = _safe_model_id(
        getattr(error, "request_id", None) or getattr(error, "_request_id", None)
    )
    status = getattr(error, "status_code", None)
    if type(status) is not int:
        status = getattr(getattr(error, "response", None), "status_code", None)
    if type(status) is not int:
        status = None
    name = type(error).__name__.casefold()
    if isinstance(error, TimeoutError) or "timeout" in name or status in (408, 504):
        raise ProviderTimeoutError(provider_request_id=request_id) from None
    if status in (401, 403) or "authentication" in name:
        raise ProviderAuthenticationError(provider_request_id=request_id) from None
    if status == 429 or "ratelimit" in name or "rate_limit" in name:
        raise ProviderRateLimitError(provider_request_id=request_id) from None
    if status == 404 or "notfound" in name:
        raise ProviderModelNotFoundError() from None
    if (
        status is not None
        and status >= 500
        or isinstance(error, ConnectionError)
        or "connection" in name
    ):
        raise ProviderConnectionError() from None
    if status is not None and 400 <= status < 500:
        raise ProviderConfigurationError(
            "Groq rejected the request; check the model ID and supported parameters."
        ) from None
    reachability = endpoint_reachability_from_error(error)
    if reachability is False:
        raise ProviderConnectionError() from None
    raise ModelProviderError(
        exception_type=type(error).__name__, provider_request_id=request_id
    ) from None


def _response_headers(value: object) -> Mapping[str, object] | None:
    response = getattr(value, "response", None)
    http_response = getattr(value, "http_response", None)
    headers = getattr(response, "headers", None) or getattr(value, "headers", None)
    headers = headers or getattr(http_response, "headers", None)
    return headers if isinstance(headers, Mapping) else None


def _response_status(value: object) -> int | None:
    for candidate in (
        value,
        getattr(value, "response", None),
        getattr(value, "http_response", None),
    ):
        status = getattr(candidate, "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            return status
    return None


def _response_request_id(value: object) -> str | None:
    for candidate in (
        value,
        getattr(value, "response", None),
        getattr(value, "http_response", None),
    ):
        request_id = _safe_model_id(
            getattr(candidate, "_request_id", None)
            or getattr(candidate, "request_id", None)
        )
        if request_id is not None:
            return request_id
    headers = _response_headers(value)
    if headers is not None:
        for header_name in ("x-request-id", "x-groq-request-id", "request-id"):
            request_id = _safe_model_id(
                next(
                    (
                        header_value
                        for name, header_value in headers.items()
                        if str(name).casefold() == header_name
                    ),
                    None,
                )
            )
            if request_id is not None:
                return request_id
    return None


def _parse_raw_response(value: object) -> object:
    parse = getattr(value, "parse", None)
    return parse() if callable(parse) else value


def _reasoning_tokens(value: object) -> int | None:
    usage = getattr(value, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    if (
        type(reasoning) is int
        and type(completion) is int
        and 0 <= reasoning <= completion
    ):
        return reasoning
    return None


def _raw_token_counts(value: object) -> tuple[int | None, int | None, int | None]:
    usage = getattr(value, "usage", None)
    values = (
        getattr(usage, "prompt_tokens", None),
        getattr(usage, "completion_tokens", None),
        getattr(usage, "total_tokens", None),
    )
    normalized = tuple(
        item if type(item) is int and item >= 0 else None for item in values
    )
    return normalized  # type: ignore[return-value]
