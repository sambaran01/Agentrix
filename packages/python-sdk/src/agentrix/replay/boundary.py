"""Replay-only managed tool boundary with ordered, fail-closed matching."""

import threading
from typing import cast

from pydantic import ValidationError

from agentrix.managed.errors import (
    MalformedModelResponseError,
    MalformedRetrievalResponseError,
    ManagedCallLimitError,
    ModelProviderError,
    PartialProviderResponseError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConnectionError,
    ProviderContextOverflowError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderRetryExhaustedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RetrievalError,
    RetrievalTimeoutError,
)
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalRequest,
    RetrievalResponse,
    managed_model_request_payload,
)
from agentrix.recording.canonical import canonicalize_json_value, parse_canonical_json
from agentrix.recording.models import Recording, RecordingInteraction, RecordingOutcome
from agentrix.replay.errors import (
    ReplayMismatchError,
    ReplayRecordedServiceError,
    ReplayRecordedTimeoutError,
    ReplayRecordedToolError,
    ReplayUnavailableError,
)
from agentrix.replay.models import ReplayMismatch
from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.simulation.errors import ToolErrorCode


class ReplayToolBoundary:
    """Return captured values without holding or calling live tool handlers."""

    def __init__(self, recording: Recording) -> None:
        self._interactions = recording.interactions
        self._cursor = 0
        self._mismatch: ReplayMismatch | None = None
        self._lock = threading.Lock()
        self.models = self
        self.retrievers = self

    @property
    def consumed_count(self) -> int:
        with self._lock:
            return self._cursor

    @property
    def expected_count(self) -> int:
        return len(self._interactions)

    @property
    def mismatch(self) -> ReplayMismatch | None:
        with self._lock:
            return self._mismatch

    async def call(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._consume("tool", "call", name, arguments, idempotency_key),
        )

    def call_sync(
        self,
        name: str,
        /,
        *,
        idempotency_key: str | None = None,
        **arguments: JsonValue,
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._consume("tool", "call", name, arguments, idempotency_key),
        )

    async def generate(
        self, provider_name: str, request: ModelRequest, /
    ) -> ModelResponse:
        value = self._consume(
            "model",
            "generate",
            provider_name,
            managed_model_request_payload(request),
            None,
        )
        try:
            return ModelResponse.model_validate_json(
                canonicalize_json_value(value), strict=True
            )
        except ValidationError:
            raise ReplayUnavailableError(
                "Recorded model response does not satisfy the model response contract."
            ) from None

    async def search(
        self, retriever_name: str, request: RetrievalRequest, /
    ) -> RetrievalResponse:
        value = self._consume(
            "retriever",
            "search",
            retriever_name,
            request.model_dump(mode="json", exclude_none=True),
            None,
        )
        try:
            return RetrievalResponse.model_validate_json(
                canonicalize_json_value(value), strict=True
            )
        except ValidationError:
            raise ReplayUnavailableError(
                "Recorded retrieval response does not satisfy the retrieval contract."
            ) from None

    def finish(self) -> ReplayMismatch | None:
        with self._lock:
            if self._mismatch is not None:
                return self._mismatch
            if self._cursor < len(self._interactions):
                expected = self._interactions[self._cursor]
                self._mismatch = ReplayMismatch(
                    code="missing_interaction",
                    sequence=expected.sequence,
                    message=(
                        f"Replay ended before recorded interaction {expected.sequence} "
                        "was requested."
                    ),
                )
            return self._mismatch

    def _consume(
        self,
        boundary_type: str,
        operation: str,
        name: str,
        arguments: object,
        idempotency_key: str | None,
    ) -> object:
        with self._lock:
            if self._mismatch is not None:
                raise ReplayMismatchError(self._mismatch)
            if self._cursor >= len(self._interactions):
                extra_mismatch = ReplayMismatch(
                    code="extra_interaction",
                    sequence=self._cursor + 1,
                    message=(
                        f"Replay requested unexpected interaction {self._cursor + 1}; "
                        "the recording has no remaining calls."
                    ),
                )
                self._mismatch = extra_mismatch
                raise ReplayMismatchError(extra_mismatch)

            expected = self._interactions[self._cursor]
            argument_mismatch = self._match(
                expected,
                boundary_type,
                operation,
                name,
                idempotency_key,
                arguments,
            )
            if argument_mismatch is not None:
                self._mismatch = argument_mismatch
                raise ReplayMismatchError(argument_mismatch)

            self._cursor += 1
            return self._return_recorded_interaction(expected)

    @staticmethod
    def _match(
        expected: RecordingInteraction,
        boundary_type: str,
        operation: str,
        name: str,
        idempotency_key: str | None,
        arguments: object,
    ) -> ReplayMismatch | None:
        expected_boundary = expected.boundary_type or "tool"
        expected_operation = expected.operation or "call"
        if boundary_type != expected_boundary or operation != expected_operation:
            return ReplayMismatch(
                code="boundary_mismatch",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} used a different managed "
                    "boundary or operation; request details are omitted."
                ),
            )
        if name != expected.tool_identifier:
            return ReplayMismatch(
                code="tool_mismatch"
                if boundary_type == "tool"
                else "provider_mismatch",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} used a different tool "
                    "identifier; identifiers are omitted."
                ),
            )
        try:
            request = canonicalize_json_value(arguments)
        except ValueError:
            return ReplayMismatch(
                code="invalid_request_arguments",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} request arguments are not "
                    "strict JSON values; payloads are omitted."
                ),
            )
        if request != expected.request_arguments.canonical_json:
            return ReplayMismatch(
                code="argument_mismatch",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} request arguments differ; "
                    "payload values are omitted."
                ),
            )

        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
        ):
            return ReplayMismatch(
                code="invalid_idempotency_key",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} requires a non-empty string "
                    "idempotency key when provided."
                ),
            )
        recorded_key = expected.idempotency_key
        try:
            requested_key = (
                None
                if idempotency_key is None
                else canonicalize_json_value(idempotency_key)
            )
        except ValueError:
            requested_key = "<invalid>"
        recorded_key_json = (
            None if recorded_key is None else recorded_key.canonical_json
        )
        if requested_key != recorded_key_json:
            return ReplayMismatch(
                code="idempotency_key_mismatch",
                sequence=expected.sequence,
                message=(
                    f"Interaction {expected.sequence} idempotency key differs; "
                    "key values are omitted."
                ),
            )
        return None

    @staticmethod
    def _return_recorded_interaction(
        interaction: RecordingInteraction,
    ) -> object:
        outcome = interaction.outcome
        if outcome in (
            RecordingOutcome.SUCCESS_RESPONSE,
            RecordingOutcome.IDEMPOTENT_REPLAY,
        ):
            assert interaction.response is not None
            value = parse_canonical_json(interaction.response.canonical_json or "")
            if not isinstance(value, dict):
                raise ReplayUnavailableError(
                    "Recorded managed response is not a JSON object."
                )
            return value

        assert interaction.error is not None
        if outcome in (
            RecordingOutcome.TIMEOUT_BEFORE_EXECUTION,
            RecordingOutcome.TIMEOUT_AFTER_COMMIT,
        ):
            raise ReplayRecordedTimeoutError(outcome)
        if outcome is RecordingOutcome.SERVICE_ERROR:
            raise ReplayRecordedServiceError(outcome)

        if outcome in (
            RecordingOutcome.PROVIDER_TIMEOUT,
            RecordingOutcome.RETRIEVAL_TIMEOUT,
        ):
            if outcome is RecordingOutcome.PROVIDER_TIMEOUT:
                raise ProviderTimeoutError(
                    provider_request_id=interaction.error.provider_request_id
                )
            raise RetrievalTimeoutError()
        if outcome is RecordingOutcome.RATE_LIMIT:
            raise ProviderRateLimitError(
                provider_request_id=interaction.error.provider_request_id
            )
        if outcome is RecordingOutcome.MALFORMED_MODEL_RESPONSE:
            raise MalformedModelResponseError(
                provider_request_id=interaction.error.provider_request_id
            )
        if outcome is RecordingOutcome.MALFORMED_RETRIEVAL_RESPONSE:
            raise MalformedRetrievalResponseError()
        if interaction.boundary_type == "model":
            if outcome is RecordingOutcome.MANAGED_CALL_LIMIT:
                _raise_recorded_limit_error(interaction)
            if interaction.error.code == "provider_connection":
                raise ProviderConnectionError()
            if interaction.error.code == "provider_model_not_found":
                raise ProviderModelNotFoundError()
            if interaction.error.code == "provider_authentication":
                raise ProviderAuthenticationError(
                    provider_request_id=interaction.error.provider_request_id
                )
            if interaction.error.code == "provider_capability_unsupported":
                raise ProviderCapabilityError("the recorded request feature")
            if interaction.error.code == "provider_unavailable":
                raise ProviderUnavailableError()
            if interaction.error.code == "partial_provider_response":
                raise PartialProviderResponseError()
            if interaction.error.code == "provider_retry_exhausted":
                raise ProviderRetryExhaustedError()
            if interaction.error.code == "context_overflow":
                raise ProviderContextOverflowError()
            error = ModelProviderError(
                exception_type=interaction.error.exception_type,
                provider_request_id=interaction.error.provider_request_id,
            )
            error.code = interaction.error.code
            raise error
        if interaction.boundary_type == "retriever":
            if outcome is RecordingOutcome.MANAGED_CALL_LIMIT:
                _raise_recorded_limit_error(interaction)
            raise RetrievalError(
                interaction.error.code,
                exception_type=interaction.error.exception_type,
            )

        recorded_code = interaction.error.code
        try:
            error_code = ToolErrorCode(recorded_code)
        except ValueError:
            error_code = ToolErrorCode.TOOL_REJECTED
        raise ReplayRecordedToolError(
            outcome=outcome,
            recorded_code=recorded_code,
            error_code=error_code,
            exception_type=interaction.error.exception_type,
        )


def _raise_recorded_limit_error(interaction: RecordingInteraction) -> None:
    assert interaction.error is not None
    if interaction.error.limit is None or interaction.error.invocation_number is None:
        raise ReplayUnavailableError(
            f"Interaction {interaction.sequence} is missing managed limit metadata."
        )
    raise ManagedCallLimitError(
        boundary_type=interaction.boundary_type or "managed",
        limit=interaction.error.limit,
        invocation_number=interaction.error.invocation_number,
    )
