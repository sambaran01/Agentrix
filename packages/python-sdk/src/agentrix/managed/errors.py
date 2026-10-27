"""Safe, structured errors from managed provider boundaries."""


class ManagedCallError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        exception_type: str | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.exception_type = exception_type
        self.provider_request_id = provider_request_id


class ManagedCallLimitError(ManagedCallError):
    def __init__(
        self, *, boundary_type: str, limit: int, invocation_number: int
    ) -> None:
        super().__init__(
            "managed_call_limit_exceeded",
            f"The {boundary_type} invocation limit of {limit} was exceeded.",
        )
        self.boundary_type = boundary_type
        self.limit = limit
        self.invocation_number = invocation_number


class ProviderConfigurationError(ManagedCallError):
    def __init__(self, message: str) -> None:
        super().__init__("provider_configuration", message)


class ProviderEndpointProbeError(RuntimeError):
    """Sanitized endpoint-check failure with a separate reachability signal."""

    def __init__(self, endpoint_reachable: bool | None) -> None:
        if endpoint_reachable not in (True, False, None):
            raise ValueError("endpoint_reachable must be true, false, or null")
        super().__init__("Provider endpoint check failed; details are omitted.")
        self.endpoint_reachable = endpoint_reachable


def endpoint_reachability_from_error(error: BaseException) -> bool | None:
    """Classify transport evidence without treating credentials/errors as data."""
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        return True
    for attribute in ("status_code", "code"):
        status = getattr(error, attribute, None)
        if type(status) is int and 100 <= status <= 599:
            return True

    if isinstance(error, ManagedCallError):
        if error.code in {
            "provider_timeout",
            "provider_connection",
            "provider_unavailable",
        }:
            return False
        if error.code in {
            "provider_authentication",
            "provider_rate_limit",
            "provider_model_not_found",
            "malformed_model_response",
        }:
            return True
        return None

    error_name = type(error).__name__.casefold()
    if isinstance(error, (TimeoutError, ConnectionError)) or any(
        token in error_name for token in ("timeout", "connection", "connecterror")
    ):
        return False
    return None


class ProviderCapabilityError(ProviderConfigurationError):
    def __init__(self, capability: str, *, model_specific: bool = False) -> None:
        if model_specific:
            message = (
                f"Explicit model-specific capability configuration is required "
                f"for {capability}."
            )
        else:
            message = f"This provider does not support {capability}."
        super().__init__(message)
        self.code = "provider_capability_unsupported"
        self.capability = capability
        self.model_specific = model_specific


class ProviderAuthenticationError(ManagedCallError):
    def __init__(self, *, provider_request_id: str | None = None) -> None:
        super().__init__(
            "provider_authentication",
            "The model provider rejected authentication; credentials are omitted.",
            provider_request_id=provider_request_id,
        )


class ProviderSafetyBlockedError(ManagedCallError):
    def __init__(self, *, provider_request_id: str | None = None) -> None:
        super().__init__(
            "provider_safety_blocked",
            "The provider blocked the response under its safety policy.",
            provider_request_id=provider_request_id,
        )


class RetrieverConfigurationError(ManagedCallError):
    def __init__(self, message: str) -> None:
        super().__init__("retriever_configuration", message)


class OptionalProviderDependencyError(ManagedCallError):
    def __init__(self, *, provider: str = "openai") -> None:
        label = "OpenAI" if provider == "openai" else provider.title()
        super().__init__(
            "optional_dependency_missing",
            f"{label} support requires the optional extra: "
            f"pip install 'agentrix[{provider}]'.",
        )


class ProviderTimeoutError(ManagedCallError):
    def __init__(self, *, provider_request_id: str | None = None) -> None:
        super().__init__(
            "provider_timeout",
            "The model provider request timed out.",
            provider_request_id=provider_request_id,
        )


class ProviderRateLimitError(ManagedCallError):
    def __init__(self, *, provider_request_id: str | None = None) -> None:
        super().__init__(
            "provider_rate_limit",
            "The model provider rate limit was reached.",
            provider_request_id=provider_request_id,
        )


class ProviderConnectionError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__("provider_connection", "The model provider is unavailable.")


class ProviderUnavailableError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__("provider_unavailable", "The model provider is unavailable.")


class PartialProviderResponseError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__(
            "partial_provider_response",
            "The model provider response was incomplete and was discarded.",
        )


class ProviderRetryExhaustedError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__(
            "provider_retry_exhausted",
            "The model provider retry budget was exhausted.",
        )


class ProviderContextOverflowError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__(
            "context_overflow",
            "The model request exceeds the provider context limit.",
        )


class ProviderModelNotFoundError(ManagedCallError):
    def __init__(self) -> None:
        super().__init__(
            "provider_model_not_found",
            "The requested model is not installed on the configured provider.",
        )


class ModelProviderError(ManagedCallError):
    def __init__(
        self,
        *,
        exception_type: str | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        super().__init__(
            "provider_error",
            "The model provider request failed; provider details are omitted.",
            exception_type=exception_type,
            provider_request_id=provider_request_id,
        )


class MalformedModelResponseError(ManagedCallError):
    def __init__(self, *, provider_request_id: str | None = None) -> None:
        super().__init__(
            "malformed_model_response",
            "The model returned malformed structured output.",
            provider_request_id=provider_request_id,
        )


class RetrievalError(ManagedCallError):
    def __init__(
        self,
        code: str = "retrieval_error",
        message: str = "Retrieval failed; backend details are omitted.",
        *,
        exception_type: str | None = None,
    ) -> None:
        super().__init__(code, message, exception_type=exception_type)


class RetrievalTimeoutError(RetrievalError):
    def __init__(self) -> None:
        super().__init__("retrieval_timeout", "The retrieval backend timed out.")


class MalformedRetrievalResponseError(RetrievalError):
    def __init__(self) -> None:
        super().__init__(
            "malformed_retrieval_response",
            "The retrieval backend returned malformed data.",
        )
