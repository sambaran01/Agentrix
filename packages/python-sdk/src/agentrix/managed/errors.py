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
