"""Async HTTP client for durable workflows executed by the Rust coordinator."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
from collections.abc import Sequence
from time import monotonic
from uuid import UUID

try:
    import httpx
except ImportError:
    from agentrix.durable.errors import DurableDependencyError

    raise DurableDependencyError() from None

from pydantic import BaseModel, ValidationError

from agentrix.durable.errors import (
    AmbiguousMutationCancelledError,
    AmbiguousMutationError,
    AmbiguousWorkflowSubmissionCancelledError,
    AmbiguousWorkflowSubmissionError,
    CoordinatorApiError,
    CoordinatorProtocolError,
    CoordinatorTimeoutError,
    CoordinatorUnavailableError,
    WorkerInspectionAuthError,
    WorkflowWaitTimeoutError,
)
from agentrix.durable.models import (
    DurableAttempt,
    DurableEvent,
    DurableExternalOperation,
    DurableStep,
    DurableStepInput,
    DurableStepResolution,
    DurableStepResult,
    DurableTimelinePage,
    DurableTracePage,
    DurableWorker,
    DurableWorkerPage,
    DurableWorkflow,
    DurableWorkflowExplanation,
    DurableWorkflowGraph,
    DurableWorkflowInput,
    DurableWorkflowMetricsResponse,
    DurableWorkflowPolicy,
    WorkflowStatus,
)
from agentrix.scenarios.models import JsonValue

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_PAGE_SIZE = 100
MAX_OFFSET = 1_000_000
MIN_POLL_INTERVAL = 0.05
MAX_POLL_INTERVAL = 60.0
_SAFE_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OPERATOR_CREDENTIAL = re.compile(r"^agx_op_v1_[0-9a-f]{64}$")


class _UnsetInput:
    pass


_UNSET_INPUT = _UnsetInput()


class AsyncDurableClient:
    """Call the Rust coordinator; it never executes or serializes Python agents."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        connect_timeout: float = 5.0,
        read_timeout: float = 30.0,
        total_timeout: float = 35.0,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        worker_auth_token: str | None = None,
        operator_credential: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed_url = httpx.URL(base_url)
        if (
            parsed_url.scheme not in {"http", "https"}
            or parsed_url.host is None
            or parsed_url.username
            or parsed_url.password
            or parsed_url.path not in {"", "/"}
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError(
                "base_url must be an HTTP(S) origin without credentials or path"
            )
        if not all(
            math.isfinite(timeout) and timeout > 0
            for timeout in (connect_timeout, read_timeout, total_timeout)
        ):
            raise ValueError("request timeouts must be positive")
        if not 1024 <= max_response_bytes <= MAX_RESPONSE_BYTES:
            raise ValueError("max_response_bytes must be between 1024 and 2097152")

        phase_timeout = httpx.Timeout(
            read_timeout,
            connect=connect_timeout,
            read=read_timeout,
            write=connect_timeout,
            pool=connect_timeout,
        )
        self._total_timeout = total_timeout
        self._max_response_bytes = max_response_bytes
        if worker_auth_token is not None and (
            not 32 <= len(worker_auth_token) <= 4096
            or not worker_auth_token.isascii()
            or any(
                not char.isprintable() or char.isspace() for char in worker_auth_token
            )
        ):
            raise ValueError(
                "worker_auth_token must be visible ASCII of bounded length"
            )
        self._worker_auth_token = worker_auth_token
        if operator_credential is not None and not _OPERATOR_CREDENTIAL.fullmatch(
            operator_credential
        ):
            raise ValueError(
                "operator_credential must be a versioned local operator token"
            )
        if operator_credential is not None:
            _require_loopback_operator_origin(parsed_url)
        self._operator_credential = operator_credential
        self._client = httpx.AsyncClient(
            base_url=str(parsed_url).rstrip("/"),
            timeout=phase_timeout,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            headers={"accept": "application/json"},
            trust_env=False,
            transport=transport,
        )

    async def __aenter__(self) -> AsyncDurableClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def create_workflow(
        self,
        *,
        name: str,
        steps: Sequence[DurableStepInput],
        input: JsonValue | _UnsetInput = _UNSET_INPUT,
        policy: DurableWorkflowPolicy | None = None,
    ) -> DurableWorkflow:
        """Submit a Rust-handler workflow once; a transport timeout is ambiguous."""
        if policy is None:
            request = DurableWorkflowInput(
                name=name,
                input={} if isinstance(input, _UnsetInput) else input,
                steps=list(steps),
            )
        else:
            request = DurableWorkflowInput(
                name=name,
                input={} if isinstance(input, _UnsetInput) else input,
                steps=list(steps),
                policy=policy,
            )
        response = await self._request(
            "POST",
            "/v1/workflows",
            payload=request.model_dump(mode="json"),
            mutation="create",
            operator_auth=policy is not None or self._operator_credential is not None,
        )
        return _parse_model(response, DurableWorkflow)

    async def get_workflow(self, workflow_id: UUID | str) -> DurableWorkflow:
        return _parse_model(
            await self._request("GET", f"/v1/workflows/{_uuid_path(workflow_id)}"),
            DurableWorkflow,
        )

    async def get_workflow_graph(self, workflow_id: UUID | str) -> DurableWorkflowGraph:
        return _parse_model(
            await self._request(
                "GET", f"/v1/workflows/{_uuid_path(workflow_id)}/graph"
            ),
            DurableWorkflowGraph,
        )

    async def list_steps(
        self, workflow_id: UUID | str, *, limit: int = 50, offset: int = 0
    ) -> list[DurableStep]:
        _validate_page(limit)
        if not 0 <= offset <= MAX_OFFSET:
            raise ValueError(f"offset must be between 0 and {MAX_OFFSET}")
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/steps",
            params={"limit": limit, "offset": offset},
        )
        return _parse_list(body, DurableStep)

    async def list_results(
        self,
        workflow_id: UUID | str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[DurableStepResult]:
        _validate_page(limit)
        if not 0 <= offset <= MAX_OFFSET:
            raise ValueError(f"offset must be between 0 and {MAX_OFFSET}")
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/results",
            params={"limit": limit, "offset": offset},
        )
        return _parse_list(body, DurableStepResult)

    async def list_events(
        self,
        workflow_id: UUID | str,
        *,
        limit: int = 50,
        after_sequence: int = 0,
    ) -> list[DurableEvent]:
        _validate_page(limit)
        if after_sequence < 0:
            raise ValueError("after_sequence must be nonnegative")
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/events",
            params={"limit": limit, "after_sequence": after_sequence},
        )
        return _parse_list(body, DurableEvent)

    async def get_workflow_timeline(
        self, workflow_id: UUID | str, *, limit: int = 50, offset: int = 0
    ) -> DurableTimelinePage:
        _validate_page(limit)
        if not 0 <= offset <= MAX_OFFSET:
            raise ValueError(f"offset must be between 0 and {MAX_OFFSET}")
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/timeline",
            params={"limit": limit, "offset": offset},
        )
        return _parse_model(body, DurableTimelinePage)

    async def get_workflow_trace(
        self, workflow_id: UUID | str, *, limit: int = 50, offset: int = 0
    ) -> DurableTracePage:
        _validate_page(limit)
        if not 0 <= offset <= MAX_OFFSET:
            raise ValueError(f"offset must be between 0 and {MAX_OFFSET}")
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/trace",
            params={"limit": limit, "offset": offset},
        )
        return _parse_model(body, DurableTracePage)

    async def get_workflow_metrics(
        self, workflow_id: UUID | str
    ) -> DurableWorkflowMetricsResponse:
        body = await self._request(
            "GET", f"/v1/workflows/{_uuid_path(workflow_id)}/metrics"
        )
        return _parse_model(body, DurableWorkflowMetricsResponse)

    async def explain_workflow(
        self, workflow_id: UUID | str
    ) -> DurableWorkflowExplanation:
        body = await self._request(
            "GET", f"/v1/workflows/{_uuid_path(workflow_id)}/explain"
        )
        return _parse_model(body, DurableWorkflowExplanation)

    async def list_workers(
        self, *, limit: int = 50, offset: int = 0
    ) -> DurableWorkerPage:
        _validate_page(limit)
        if not 0 <= offset <= MAX_OFFSET:
            raise ValueError(f"offset must be between 0 and {MAX_OFFSET}")
        body = await self._request(
            "GET",
            "/v1/workers",
            params={"limit": limit, "offset": offset},
            worker_auth=True,
        )
        return _parse_model(body, DurableWorkerPage)

    async def get_worker(self, worker_id: UUID | str) -> DurableWorker:
        body = await self._request(
            "GET",
            f"/v1/workers/{_uuid_path(worker_id)}",
            worker_auth=True,
        )
        return _parse_model(body, DurableWorker)

    async def list_attempts(
        self,
        workflow_id: UUID | str,
        step_id: UUID | str,
        *,
        limit: int = 50,
    ) -> list[DurableAttempt]:
        _validate_page(limit)
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/steps/{_uuid_path(step_id)}/attempts",
            params={"limit": limit},
        )
        return _parse_list(body, DurableAttempt)

    async def get_external_operation(
        self, workflow_id: UUID | str, step_id: UUID | str
    ) -> DurableExternalOperation:
        body = await self._request(
            "GET",
            f"/v1/workflows/{_uuid_path(workflow_id)}/steps/{_uuid_path(step_id)}/external-operation",
        )
        return _parse_model(body, DurableExternalOperation)

    async def cancel_workflow(self, workflow_id: UUID | str) -> DurableWorkflow:
        body = await self._request(
            "POST",
            f"/v1/workflows/{_uuid_path(workflow_id)}/cancel",
            payload={},
            mutation="cancel",
        )
        return _parse_model(body, DurableWorkflow)

    async def resolve_external_operation(
        self,
        workflow_id: UUID | str,
        step_id: UUID | str,
        resolution: DurableStepResolution,
    ) -> DurableStep:
        body = await self._request(
            "POST",
            f"/v1/workflows/{_uuid_path(workflow_id)}/steps/{_uuid_path(step_id)}/resolve",
            payload=resolution.model_dump(mode="json", exclude_none=True),
            mutation="resolve",
        )
        return _parse_model(body, DurableStep)

    async def wait_for_workflow(
        self,
        workflow_id: UUID | str,
        *,
        timeout: float,
        poll_interval: float = 0.5,
    ) -> DurableWorkflow:
        """Poll explicitly until terminal/attention or a client-side deadline."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive")
        if (
            not math.isfinite(poll_interval)
            or poll_interval < MIN_POLL_INTERVAL
            or poll_interval > MAX_POLL_INTERVAL
        ):
            raise ValueError(
                "poll_interval must be between "
                f"{MIN_POLL_INTERVAL:g}s and {MAX_POLL_INTERVAL:g}s"
            )

        deadline = monotonic() + timeout
        try:
            async with asyncio.timeout(timeout):
                workflow = await self.get_workflow(workflow_id)
        except TimeoutError:
            raise WorkflowWaitTimeoutError(timeout, None) from None
        if monotonic() >= deadline:
            raise WorkflowWaitTimeoutError(timeout, workflow)
        while not workflow.status.is_terminal and (
            workflow.status is not WorkflowStatus.NEEDS_ATTENTION
        ):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise WorkflowWaitTimeoutError(timeout, workflow)
            await asyncio.sleep(min(poll_interval, remaining))
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise WorkflowWaitTimeoutError(timeout, workflow)
            try:
                async with asyncio.timeout(remaining):
                    workflow = await self.get_workflow(workflow_id)
            except TimeoutError:
                raise WorkflowWaitTimeoutError(timeout, workflow) from None
            if monotonic() >= deadline:
                raise WorkflowWaitTimeoutError(timeout, workflow)
        return workflow

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        payload: dict[str, object] | None = None,
        mutation: str | None = None,
        worker_auth: bool = False,
        operator_auth: bool = False,
    ) -> bytes:
        headers: dict[str, str] = {}
        if worker_auth and operator_auth:
            raise ValueError("worker and operator authorization are separate")
        if worker_auth:
            if self._worker_auth_token is None:
                raise WorkerInspectionAuthError()
            headers["authorization"] = f"Bearer {self._worker_auth_token}"
        if operator_auth:
            if self._operator_credential is None:
                raise ValueError(
                    "operator_credential is required for policy workflow submission"
                )
            headers["authorization"] = f"Bearer {self._operator_credential}"
        content: bytes | None = None
        if payload is not None:
            try:
                content = json.dumps(
                    payload,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                raise ValueError(
                    "request must contain finite JSON-compatible values"
                ) from None
            if len(content) > MAX_REQUEST_BYTES:
                raise ValueError("request exceeds the 2 MiB coordinator limit")
            headers["content-type"] = "application/json"

        try:
            async with asyncio.timeout(self._total_timeout):
                if operator_auth:
                    _require_loopback_operator_origin(self._client.base_url)
                async with self._client.stream(
                    method,
                    path,
                    params=params,
                    content=content,
                    headers=headers,
                ) as response:
                    body = await _read_bounded(response, self._max_response_bytes)
                    if response.is_error:
                        raise _api_error(response.status_code, body)
                    return body
        except asyncio.CancelledError:
            if mutation == "create":
                raise AmbiguousWorkflowSubmissionCancelledError() from None
            if mutation is not None:
                raise AmbiguousMutationCancelledError() from None
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise CoordinatorUnavailableError() from None
        except (TimeoutError, httpx.TimeoutException):
            if mutation == "create":
                raise AmbiguousWorkflowSubmissionError() from None
            if mutation is not None:
                raise AmbiguousMutationError() from None
            raise CoordinatorTimeoutError() from None
        except httpx.RequestError:
            if mutation == "create":
                raise AmbiguousWorkflowSubmissionError() from None
            if mutation is not None:
                raise AmbiguousMutationError() from None
            raise CoordinatorUnavailableError() from None


def _require_loopback_operator_origin(url: httpx.URL) -> None:
    """Prevent the local approval credential from being sent to remote hosts."""
    if (
        url.scheme not in {"http", "https"}
        or url.host is None
        or url.username
        or url.password
    ):
        raise ValueError(
            "operator_credential may only be sent to a loopback coordinator"
        )
    if url.host.casefold() == "localhost":
        return
    try:
        is_loopback = ipaddress.ip_address(url.host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise ValueError(
            "operator_credential may only be sent to a loopback coordinator"
        )


async def _read_bounded(response: httpx.Response, maximum: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > maximum:
            raise CoordinatorProtocolError()
        chunks.append(chunk)
    return b"".join(chunks)


def _api_error(status_code: int, body: bytes) -> CoordinatorApiError:
    try:
        payload = json.loads(body)
        code = payload["error"]["code"]
    except (ValueError, KeyError, TypeError):
        code = "http_error"
    if not isinstance(code, str) or not _SAFE_ERROR_CODE.fullmatch(code):
        code = "http_error"
    return CoordinatorApiError(status_code, code)


def _parse_model[ModelT: BaseModel](body: bytes, model: type[ModelT]) -> ModelT:
    try:
        return model.model_validate_json(body)
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise CoordinatorProtocolError() from None


def _parse_list[ModelT: BaseModel](
    body: bytes,
    item_model: type[ModelT],
) -> list[ModelT]:
    try:
        values = json.loads(body)
        if not isinstance(values, list):
            raise ValueError("expected a JSON array")
        return [
            _parse_model(
                json.dumps(value, allow_nan=False, separators=(",", ":")).encode(),
                item_model,
            )
            for value in values
        ]
    except (
        json.JSONDecodeError,
        ValidationError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        raise CoordinatorProtocolError() from None


def _validate_page(limit: int) -> None:
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")


def _uuid_path(value: UUID | str) -> str:
    try:
        parsed = value if isinstance(value, UUID) else UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("workflow and step identifiers must be UUIDs") from None
    if isinstance(value, str) and str(parsed) != value:
        raise ValueError(
            "workflow and step identifiers must be lowercase hyphenated UUIDs"
        )
    return str(parsed)
