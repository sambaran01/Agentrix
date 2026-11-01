"""Authenticated async worker loop over the coordinator's existing v1 API."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import signal
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from time import monotonic_ns
from typing import Any
from uuid import UUID, uuid4

try:
    import httpx
except ImportError:
    from .errors import WorkerConfigurationError

    raise WorkerConfigurationError(
        "Python worker requires httpx; install `agentrix[worker]`."
    ) from None

from agentrix.durable.models import ErrorCategory
from agentrix.telemetry import Telemetry, configure_telemetry

from .config import WorkerConfig
from .credentials import decrypt_credential_envelope
from .diagnostics import DiagnosticRecorder, elapsed_milliseconds
from .errors import (
    UnknownWorkerHandlerError,
    WorkerAuthenticationError,
    WorkerError,
    WorkerHandlerError,
    WorkerLeaseLostError,
    WorkerProtocolError,
)
from .protocol import (
    MAX_REMOTE_RESULT_BYTES,
    AssignedTask,
    CoordinatorErrorEnvelope,
    DiagnosticSpanBatch,
    FailedOutcome,
    InferenceCompletionRequest,
    InferenceLifecycleRequest,
    LostLease,
    NoWorkAvailable,
    PythonRuntime,
    RenewedLease,
    StepLeaseHeartbeatRequest,
    StepLeaseHeartbeatResponse,
    SucceededOutcome,
    TaskAssignment,
    TaskClaimRequest,
    TaskClaimResponse,
    TaskResultAcknowledgement,
    TaskResultSubmission,
    WorkerCapabilities,
    WorkerCredentialRequest,
    WorkerCredentialResponse,
    WorkerFeature,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerHeartbeatStatus,
    WorkerRegisterRequest,
    WorkerRegistrationResponse,
)
from .registry import (
    HandlerSafety,
    InferenceLifecycle,
    WorkerExecutionContext,
    WorkerRegistry,
)

_FEATURES = (
    WorkerFeature.REGISTRATION_V1,
    WorkerFeature.HEARTBEATS_V1,
    WorkerFeature.GRACEFUL_STOP_V1,
    WorkerFeature.TASK_EXECUTION_V1,
    WorkerFeature.PYTHON_EXECUTION_V1,
)
_LOGGER = logging.getLogger("agentrix.worker")


def validate_handler_execution_contract(
    safety: HandlerSafety, assignment: TaskAssignment
) -> str | None:
    """Reject ambiguous retry/effect contracts before invoking a handler."""

    policy = assignment.retry_policy.handler_safety
    if safety is HandlerSafety.PURE:
        if policy != "PURE":
            return "handler_safety_mismatch"
        return None
    if policy != "NON_REPEATABLE":
        return "handler_safety_mismatch"
    return None


class _WorkerHttpError(WorkerError):
    def __init__(self, status_code: int, code: str) -> None:
        self.status_code = status_code
        self.code = code
        super().__init__("coordinator rejected the worker request")


class Worker:
    """Run trusted registered Python handlers as an independent worker process."""

    def __init__(
        self,
        *,
        registry: WorkerRegistry,
        config: WorkerConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.registry = registry
        self.config = config or WorkerConfig.from_env()
        self.config.validate()
        if not set(registry.identifiers()).issubset(
            set(registry.pure_identifiers()) | set(registry.effectful_identifiers())
        ):
            raise WorkerConfigurationError(
                "worker registry contains unsupported handlers"
            )
        self._transport = transport
        self._stop = asyncio.Event()
        self._instance_id = uuid4()
        self._registration: WorkerRegistrationResponse | None = None
        self._sequence = 0
        self._heartbeat_failure: WorkerError | None = None
        self._telemetry: Telemetry | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        """Synchronous process entry point; call ``run_async`` in async apps."""

        async def run_with_signal_handlers() -> None:
            loop = asyncio.get_running_loop()
            previous_handler: Any = None
            using_loop_handler = False
            try:
                loop.add_signal_handler(signal.SIGTERM, self.stop)
                using_loop_handler = True
            except (NotImplementedError, RuntimeError):
                previous_handler = signal.getsignal(signal.SIGTERM)
                signal.signal(
                    signal.SIGTERM,
                    lambda _signal_number, _frame: loop.call_soon_threadsafe(self.stop),
                )
            try:
                await self.run_async()
            finally:
                if using_loop_handler:
                    loop.remove_signal_handler(signal.SIGTERM)
                elif previous_handler is not None:
                    signal.signal(signal.SIGTERM, previous_handler)

        asyncio.run(run_with_signal_handlers())

    async def run_async(self) -> None:
        try:
            self._telemetry = configure_telemetry()
        except (RuntimeError, ValueError) as error:
            raise WorkerProtocolError(
                "OpenTelemetry configuration is invalid"
            ) from error
        try:
            await self._run_loop()
        finally:
            self.registry.close()
            if self._telemetry is not None:
                await self._telemetry.shutdown(self.config.shutdown_timeout)
                self._telemetry = None

    async def _run_loop(self) -> None:
        limits = httpx.Limits(
            max_connections=max(4, self.config.concurrency + 2),
            max_keepalive_connections=max(2, self.config.concurrency),
        )
        timeout = httpx.Timeout(self.config.request_timeout)
        async with httpx.AsyncClient(
            base_url=self.config.coordinator_url.rstrip("/"),
            headers={"accept": "application/json"},
            timeout=timeout,
            limits=limits,
            trust_env=False,
            transport=self._transport,
        ) as client:
            await self._register_with_retry(client)
            heartbeat_task = asyncio.create_task(self._heartbeat_loop(client))
            active: set[asyncio.Task[None]] = set()
            retry_round = 0
            try:
                while not self._stop.is_set():
                    if self._heartbeat_failure is not None:
                        raise self._heartbeat_failure
                    completed = {task for task in active if task.done()}
                    active.difference_update(completed)
                    for task in completed:
                        try:
                            task.result()
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            _LOGGER.exception("worker assignment failed")
                    if len(active) >= self.config.concurrency:
                        done, _ = await asyncio.wait(
                            active, return_when=asyncio.FIRST_COMPLETED
                        )
                        for task in done:
                            try:
                                task.result()
                            except asyncio.CancelledError:
                                pass
                            except Exception:
                                _LOGGER.exception("worker assignment failed")
                        continue
                    try:
                        response = await self._claim(client)
                        retry_round = 0
                    except WorkerAuthenticationError:
                        raise
                    except _WorkerHttpError as error:
                        if error.code == "worker_generation_stale":
                            self._registration = None
                            self._sequence = 0
                            await self._register_with_retry(client)
                            continue
                        if error.status_code < 500:
                            code = error.code
                            if (
                                not code
                                or len(code) > 64
                                or any(
                                    not (
                                        char.isascii()
                                        and (
                                            char.islower()
                                            or char.isdigit()
                                            or char == "_"
                                        )
                                    )
                                    for char in code
                                )
                            ):
                                code = "coordinator_error"
                            raise WorkerProtocolError(
                                "coordinator rejected worker claim "
                                f"(HTTP {error.status_code}, code={code})"
                            ) from None
                        await self._wait_or_stop(self._backoff(retry_round))
                        retry_round += 1
                        continue
                    except (httpx.HTTPError, TimeoutError):
                        await self._wait_or_stop(self._backoff(retry_round))
                        retry_round += 1
                        continue
                    if isinstance(response, NoWorkAvailable):
                        delay = response.retry_after_ms / 1000
                        await self._wait_or_stop(max(delay, self.config.poll_interval))
                        continue
                    task = asyncio.create_task(self._execute(client, response.task))
                    active.add(task)
                if active:
                    for task in active:
                        task.cancel()
                    await asyncio.gather(*active, return_exceptions=True)
                if self._heartbeat_failure is not None:
                    raise self._heartbeat_failure
            finally:
                self._stop.set()
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
                await self._notify_stopped(client)

    async def _register(self, client: httpx.AsyncClient) -> None:
        try:
            runtime_version = version("agentrix")
        except PackageNotFoundError:
            runtime_version = self.config.runtime_version
        request = WorkerRegisterRequest(
            worker_id=self.config.worker_id,
            instance_id=self._instance_id,
            runtime_version=runtime_version,
            capabilities=WorkerCapabilities(
                runtime=PythonRuntime.PYTHON,
                handler_ids=self.registry.identifiers(),
                protocol_features=_FEATURES,
                max_concurrency=self.config.concurrency,
            ),
        )
        body = await self._request(
            client, "POST", "/v1/workers/register", request.model_dump(mode="json")
        )
        try:
            self._registration = WorkerRegistrationResponse.model_validate(body)
        except Exception:
            raise WorkerProtocolError(
                "coordinator registration response is invalid"
            ) from None

    async def _register_with_retry(self, client: httpx.AsyncClient) -> None:
        retry = 0
        while not self._stop.is_set():
            try:
                await self._register(client)
                return
            except WorkerAuthenticationError:
                raise
            except _WorkerHttpError as error:
                if error.status_code < 500:
                    raise WorkerProtocolError(
                        "coordinator rejected worker registration"
                    ) from None
            except (httpx.HTTPError, TimeoutError):
                pass
            await self._wait_or_stop(self._backoff(retry))
            retry += 1
        raise WorkerError("worker stopped before registration completed")

    async def _heartbeat_loop(self, client: httpx.AsyncClient) -> None:
        registration = self._required_registration()
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=registration.heartbeat_interval_ms / 1000
                )
                return
            except TimeoutError:
                pass
            sequence = self._sequence + 1
            request = WorkerHeartbeatRequest(
                instance_id=self._instance_id,
                registration_generation=registration.registration_generation,
                sequence=sequence,
                status=WorkerHeartbeatStatus.ACTIVE,
            )
            try:
                body = await self._request(
                    client,
                    "POST",
                    f"/v1/workers/{registration.worker_id}/heartbeat",
                    request.model_dump(mode="json", exclude_none=True),
                )
                WorkerHeartbeatResponse.model_validate(body)
                self._sequence = sequence
            except WorkerAuthenticationError as error:
                self._heartbeat_failure = error
                self._stop.set()
                return
            except _WorkerHttpError as error:
                if error.code == "worker_generation_stale":
                    self._registration = None
                    self._sequence = 0
                    try:
                        await self._register_with_retry(client)
                    except WorkerError as registration_error:
                        self._heartbeat_failure = registration_error
                        self._stop.set()
                        return
                    registration = self._required_registration()
                    continue
                if error.status_code in {400, 401, 403, 409}:
                    self._heartbeat_failure = WorkerLeaseLostError(
                        "worker registration is no longer current"
                    )
                    self._stop.set()
                    return
            except (httpx.HTTPError, TimeoutError, WorkerProtocolError):
                continue

    async def _claim(self, client: httpx.AsyncClient) -> AssignedTask | NoWorkAvailable:
        registration = self._required_registration()
        request = TaskClaimRequest(
            registration_generation=registration.registration_generation,
            max_tasks=1,
        )
        body = await self._request(
            client,
            "POST",
            f"/v1/workers/{registration.worker_id}/tasks/claim",
            request.model_dump(mode="json"),
        )
        try:
            return TaskClaimResponse.model_validate(body).root
        except Exception:
            raise WorkerProtocolError("coordinator claim response is invalid") from None

    async def _execute(
        self, client: httpx.AsyncClient, assignment: TaskAssignment
    ) -> None:
        registration = self._required_registration()
        if (
            assignment.worker_id != registration.worker_id
            or assignment.registration_generation
            != registration.registration_generation
        ):
            raise WorkerProtocolError("task assignment registration does not match")
        request = StepLeaseHeartbeatRequest(
            registration_generation=registration.registration_generation,
            attempt_id=assignment.attempt_id,
            fencing_token=assignment.fencing_token,
        )
        try:
            await self._request(
                client,
                "POST",
                f"/v1/workers/{registration.worker_id}/tasks/{assignment.attempt_id}/start",
                request.model_dump(mode="json"),
                expected_status={204},
            )
        except WorkerError:
            return

        diagnostics = DiagnosticRecorder(
            assignment,
            registration_generation=registration.registration_generation,
            telemetry=self._telemetry,
            enabled=self.config.diagnostics_enabled,
        )
        handler_safety = self.registry.safety_for(assignment.handler_id)
        contract_error = validate_handler_execution_contract(handler_safety, assignment)
        if contract_error is not None:
            diagnostics.add_attempt(
                success=False,
                duration_ms=0,
                error_category=contract_error,
            )
            try:
                await self._submit_result(
                    client,
                    assignment,
                    FailedOutcome(
                        outcome="failed",
                        error_code=contract_error,
                        category=ErrorCategory.VALIDATION,
                    ),
                )
            finally:
                await self._submit_diagnostics(client, diagnostics)
            return

        cancellation = asyncio.Event()
        provider_credential = None
        inference_attempt_id = None
        if handler_safety is HandlerSafety.EFFECTFUL:
            try:
                step_input = assignment.input
                if not isinstance(step_input, dict):
                    raise ValueError
                credential_id_value = step_input.get("credential_id")
                provider_id_value = step_input.get("provider_id")
                model_id_value = step_input.get("model_id")
                if (
                    not isinstance(credential_id_value, str)
                    or not isinstance(provider_id_value, str)
                    or not isinstance(model_id_value, str)
                ):
                    raise ValueError
                credential_id = UUID(credential_id_value)
                if str(credential_id) != credential_id_value:
                    raise ValueError
                credential_request = WorkerCredentialRequest(
                    registration_generation=assignment.registration_generation,
                    workflow_id=assignment.workflow_id,
                    step_id=assignment.step_id,
                    attempt_id=assignment.attempt_id,
                    fencing_token=assignment.fencing_token,
                    credential_id=credential_id,
                    provider_id=provider_id_value,
                    model_id=model_id_value,
                )
                credential_response = await self._request(
                    client,
                    "POST",
                    f"/v1/workers/{registration.worker_id}/tasks/{assignment.attempt_id}/credential",
                    credential_request.model_dump(mode="json"),
                )
                credential_dto = WorkerCredentialResponse.model_validate(
                    credential_response
                )
                inference_attempt_id = credential_dto.inference_attempt_id
                provider_credential = decrypt_credential_envelope(
                    credential_dto.envelope(),
                    assignment=assignment,
                    worker_token=self.config.auth_token,
                )
            except Exception:
                diagnostics.add_attempt(
                    success=False, duration_ms=0, error_category="credential_resolution"
                )
                try:
                    await self._submit_result(
                        client,
                        assignment,
                        FailedOutcome(
                            outcome="failed",
                            error_code="credential_resolution_failed",
                            category=ErrorCategory.PERMANENT,
                        ),
                    )
                finally:
                    await self._submit_diagnostics(client, diagnostics)
                return
        context = WorkerExecutionContext(
            workflow_id=assignment.workflow_id,
            step_id=assignment.step_id,
            attempt_id=assignment.attempt_id,
            attempt_number=assignment.attempt_number,
            fencing_token=assignment.fencing_token,
            operation_id=assignment.operation_id,
            lease_expires_at=assignment.lease_expires_at,
            execution_deadline_at=assignment.execution_deadline_at,
            worker_id=assignment.worker_id,
            has_input=assignment.has_input,
            cancellation=cancellation,
            diagnostics=diagnostics,
            provider_credential=provider_credential,
            inference_attempt_id=inference_attempt_id,
            inference_lifecycle=(
                None
                if inference_attempt_id is None
                else self._inference_lifecycle(client, assignment, inference_attempt_id)
            ),
        )
        heartbeat = asyncio.create_task(
            self._step_heartbeat_loop(client, assignment, cancellation)
        )
        outcome: SucceededOutcome | FailedOutcome | None = None
        started_ns = monotonic_ns()
        try:
            remaining = max(
                0.0,
                min(
                    self.config.execution_timeout,
                    assignment.execution_timeout_ms / 1000,
                    (
                        assignment.execution_deadline_at - datetime.now(UTC)
                    ).total_seconds(),
                ),
            )
            output = await asyncio.wait_for(
                self.registry.execute(
                    assignment.handler_id,
                    assignment.input,
                    context,
                ),
                timeout=remaining,
            )
            if cancellation.is_set():
                outcome = None
            else:
                outcome = SucceededOutcome(outcome="succeeded", output=output)
        except asyncio.CancelledError:
            cancellation.set()
            raise
        except TimeoutError:
            cancellation.set()
            outcome = FailedOutcome(
                outcome="failed",
                error_code="execution_timeout",
                category=ErrorCategory.TIMEOUT,
            )
        except WorkerHandlerError as error:
            outcome = FailedOutcome(
                outcome="failed",
                error_code=error.error_code,
                category=ErrorCategory.PERMANENT,
            )
        except UnknownWorkerHandlerError:
            outcome = FailedOutcome(
                outcome="failed",
                error_code="handler_not_registered",
                category=ErrorCategory.PERMANENT,
            )
        except WorkerError:
            cancellation.set()
        except Exception:
            outcome = FailedOutcome(
                outcome="failed",
                error_code="handler_error",
                category=ErrorCategory.PERMANENT,
            )
        finally:
            if provider_credential is not None:
                provider_credential.clear()
            cancellation.set()
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            error_category = None
            if isinstance(outcome, FailedOutcome):
                error_category = outcome.error_code
            diagnostics.add_attempt(
                success=isinstance(outcome, SucceededOutcome),
                duration_ms=elapsed_milliseconds(started_ns),
                error_category=error_category
                or ("cancelled" if outcome is None else None),
                cancelled=outcome is None,
            )
            if outcome is None:
                await self._submit_diagnostics(client, diagnostics)
        if outcome is not None:
            try:
                await self._submit_result(client, assignment, outcome)
            finally:
                await self._submit_diagnostics(client, diagnostics)

    async def _submit_diagnostics(
        self, client: httpx.AsyncClient, diagnostics: DiagnosticRecorder
    ) -> None:
        batch: DiagnosticSpanBatch | None = diagnostics.batch()
        if batch is None:
            return
        registration = self._registration
        if registration is None:
            return
        try:
            await self._request(
                client,
                "POST",
                f"/v1/workers/{registration.worker_id}/diagnostics",
                batch.model_dump(mode="json"),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.warning(
                "diagnostic spans were not persisted; workflow execution is unaffected"
            )

    def _inference_lifecycle(
        self,
        client: httpx.AsyncClient,
        assignment: TaskAssignment,
        inference_attempt_id: UUID,
    ) -> InferenceLifecycle:
        registration = self._required_registration()
        path = (
            f"/v1/workers/{registration.worker_id}/tasks/"
            f"{assignment.attempt_id}/inference"
        )

        def body() -> InferenceLifecycleRequest:
            return InferenceLifecycleRequest(
                registration_generation=assignment.registration_generation,
                workflow_id=assignment.workflow_id,
                step_id=assignment.step_id,
                attempt_id=assignment.attempt_id,
                fencing_token=assignment.fencing_token,
                inference_attempt_id=inference_attempt_id,
            )

        async def reserve() -> None:
            try:
                await self._request(
                    client,
                    "POST",
                    f"{path}/reserve",
                    body().model_dump(mode="json"),
                    expected_status={204},
                )
            except WorkerError:
                raise WorkerHandlerError("inference_admission_rejected") from None

        async def mark_dispatched() -> None:
            try:
                await self._request(
                    client,
                    "POST",
                    f"{path}/dispatched",
                    body().model_dump(mode="json"),
                    expected_status={204},
                )
            except WorkerError:
                raise WorkerHandlerError("inference_dispatch_rejected") from None

        async def complete(
            *,
            request_id: str | None,
            input_tokens: int | None,
            output_tokens: int | None,
            reasoning_tokens: int | None,
            latency_ms: int,
            finish_reason: str | None,
            result: Any,
        ) -> None:
            completion = InferenceCompletionRequest(
                **body().model_dump(),
                request_id=request_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                latency_ms=latency_ms,
                finish_reason=finish_reason,
                result=result,
            )
            await self._request(
                client,
                "POST",
                f"{path}/complete",
                completion.model_dump(mode="json"),
                expected_status={204},
            )

        return InferenceLifecycle(
            reserve=reserve,
            mark_dispatched=mark_dispatched,
            complete=complete,
        )

    async def _step_heartbeat_loop(
        self,
        client: httpx.AsyncClient,
        assignment: TaskAssignment,
        cancellation: asyncio.Event,
    ) -> None:
        registration = self._required_registration()
        interval = assignment.lease_heartbeat_interval_ms / 1000
        while not cancellation.is_set() and not self._stop.is_set():
            try:
                await asyncio.wait_for(cancellation.wait(), timeout=interval)
                return
            except TimeoutError:
                pass
            request = StepLeaseHeartbeatRequest(
                registration_generation=registration.registration_generation,
                attempt_id=assignment.attempt_id,
                fencing_token=assignment.fencing_token,
            )
            try:
                body = await self._request(
                    client,
                    "POST",
                    f"/v1/workers/{registration.worker_id}/tasks/{assignment.attempt_id}/heartbeat",
                    request.model_dump(mode="json"),
                )
                response = StepLeaseHeartbeatResponse.model_validate(body).root
                if isinstance(response, LostLease):
                    cancellation.set()
                    return
                if isinstance(response, RenewedLease):
                    interval = assignment.lease_heartbeat_interval_ms / 1000
            except WorkerAuthenticationError:
                cancellation.set()
                return
            except _WorkerHttpError as error:
                if error.status_code < 500:
                    cancellation.set()
                    return
            except (httpx.HTTPError, TimeoutError, WorkerProtocolError):
                continue

    async def _submit_result(
        self,
        client: httpx.AsyncClient,
        assignment: TaskAssignment,
        outcome: SucceededOutcome | FailedOutcome,
    ) -> None:
        registration = self._required_registration()
        request = TaskResultSubmission(
            registration_generation=registration.registration_generation,
            attempt_id=assignment.attempt_id,
            fencing_token=assignment.fencing_token,
            outcome=outcome,
        )
        payload = request.model_dump(mode="json")
        for retry in range(3):
            try:
                body = await self._request(
                    client,
                    "POST",
                    f"/v1/workers/{registration.worker_id}/tasks/{assignment.attempt_id}/result",
                    payload,
                )
                acknowledgement = TaskResultAcknowledgement.model_validate(body)
                if not acknowledgement.accepted:
                    _LOGGER.error(
                        "coordinator rejected worker result: attempt_id=%s",
                        assignment.attempt_id,
                    )
                return
            except WorkerAuthenticationError:
                _LOGGER.error(
                    "coordinator rejected worker result authentication: attempt_id=%s",
                    assignment.attempt_id,
                )
                return
            except _WorkerHttpError as error:
                if error.status_code < 500:
                    _LOGGER.warning(
                        "worker result rejected: status=%s code=%s attempt_id=%s",
                        error.status_code,
                        error.code,
                        assignment.attempt_id,
                    )
                    return
            except (httpx.HTTPError, TimeoutError, WorkerProtocolError):
                pass
            if retry < 2:
                await self._wait_or_stop(self._backoff(retry))
        _LOGGER.error(
            "worker result acknowledgment remains uncertain: attempt_id=%s",
            assignment.attempt_id,
        )

    async def _notify_stopped(self, client: httpx.AsyncClient) -> None:
        registration = self._registration
        if registration is None:
            return
        self._sequence += 1
        request = WorkerHeartbeatRequest(
            instance_id=self._instance_id,
            registration_generation=registration.registration_generation,
            sequence=self._sequence,
            status=WorkerHeartbeatStatus.STOPPED,
        )
        try:
            await asyncio.wait_for(
                self._request(
                    client,
                    "POST",
                    f"/v1/workers/{registration.worker_id}/heartbeat",
                    request.model_dump(mode="json", exclude_none=True),
                ),
                timeout=self.config.shutdown_timeout,
            )
        except (WorkerError, httpx.HTTPError, TimeoutError):
            return

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        expected_status: set[int] | None = None,
    ) -> dict[str, Any]:
        response = await client.request(
            method,
            path,
            json=payload,
            headers={"authorization": f"Bearer {self.config.auth_token}"},
        )
        if len(response.content) > MAX_REMOTE_RESULT_BYTES:
            raise WorkerProtocolError("coordinator response exceeds the size limit")
        allowed = expected_status or {200}
        if response.status_code not in allowed:
            if response.status_code == 401:
                raise WorkerAuthenticationError("worker credential was rejected")
            try:
                error = CoordinatorErrorEnvelope.model_validate_json(response.content)
                code = error.error.code
            except Exception:
                code = "coordinator_error"
            raise _WorkerHttpError(response.status_code, code)
        if response.status_code in {204, 205} or not response.content:
            return {}
        try:
            value = json.loads(response.content)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise WorkerProtocolError(
                "coordinator response is not valid JSON"
            ) from None
        if not isinstance(value, dict):
            raise WorkerProtocolError("coordinator response has an invalid shape")
        return value

    def _required_registration(self) -> WorkerRegistrationResponse:
        if self._registration is None:
            raise WorkerProtocolError("worker registration is not established")
        return self._registration

    def _backoff(self, attempt: int) -> float:
        ceiling = min(
            self.config.retry_max_delay,
            self.config.retry_base_delay * 2 ** min(attempt, 8),
        )
        return random.uniform(ceiling * 0.75, ceiling)

    async def _wait_or_stop(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=delay)
        except TimeoutError:
            pass
