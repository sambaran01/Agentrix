"""Optional loopback-only HTTP API for the local Python Studio."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import stat
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agentrix import Agentrix
from agentrix.artifacts import contains_symlink_component, is_canonical_artifact_id
from agentrix.evaluation.campaign_c import (
    dataset_sha256,
    load_campaign_dataset,
)
from agentrix.evaluation.comparison import (
    ComparisonCancelledError,
    ComparisonConfig,
    ComparisonTarget,
    ModelComparisonRun,
    VersionedPricingTable,
    compare_models,
)
from agentrix.evaluation.comparison_artifacts import (
    ComparisonArtifactReadError,
    ComparisonArtifactWriteError,
    read_model_comparison_artifact,
    write_model_comparison_artifact,
)
from agentrix.evaluation.datasets import ModelComparisonDataset
from agentrix.integrations.vectordb.base import embedding_profile
from agentrix.managed.errors import (
    ManagedCallError,
    ProviderEndpointProbeError,
    endpoint_reachability_from_error,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from agentrix.managed.providers import ModelProviderRegistry, ProviderCapabilities
from agentrix.plugins import (
    AGENT_ENTRY_POINT_GROUP,
    AgentPluginError,
    register_installed_agent,
)
from agentrix.rag.embeddings import (
    DeterministicFakeEmbeddings,
    EmbeddingContractError,
    EmbeddingProvider,
    RemoteEmbeddings,
    configured_embedding_provider,
)
from agentrix.rag.evaluation import evaluate_rag_dataset, evaluate_with_judge
from agentrix.rag.indexing import CorpusEmbeddingError, CorpusIndexingError
from agentrix.reports import ReportReadError, RunReport, read_run_report
from agentrix.runner.models import ExecutionResult
from agentrix.scenarios.models import Fault, Scenario
from agentrix.studio.campaign_runner import run_campaign_injection
from agentrix.studio.catalog import ScenarioCatalog
from agentrix.studio.contracts import (
    MAX_STUDIO_COMPARISON_CALLS,
    AgentPage,
    AssertionSummary,
    CampaignRateLimitSummary,
    ErrorBody,
    ErrorResponse,
    GroundednessEvaluationRequest,
    GroundednessEvaluationResult,
    ModelComparisonRequest,
    ModelComparisonResult,
    ProviderHealthResult,
    ProviderPage,
    ProviderSummary,
    ProviderTestRequest,
    ProviderTestResult,
    RagEvaluationRequest,
    RagEvaluationResult,
    RunRequest,
    RunResultResponse,
    RunSummary,
    ScenarioDetail,
    ScenarioExecutionLimits,
    ScenarioFaultSummary,
    ScenarioPage,
    ScenarioValidateRequest,
    ScenarioValidationResponse,
    StudioHealth,
)
from agentrix.studio.document_parser import DocumentParseError
from agentrix.studio.evaluation_lab import (
    EvaluationLabError,
)
from agentrix.studio.evaluation_lab import (
    recover_interrupted_jobs as recover_eval_jobs,
)
from agentrix.studio.evaluation_routes import evaluation_router
from agentrix.studio.lab_contracts import (
    CampaignCasePage,
    CampaignCaseSummary,
    CampaignInjectionArtifact,
    CampaignInjectionRequest,
    EvaluationArtifactHistoryItem,
    EvaluationArtifactHistoryPage,
    EvaluationArtifactKind,
    PersistentRagCollection,
    PersistentRagCollectionPage,
    PersistentRagCollectionRequest,
    PersistentRagDocument,
    PersistentRagDocumentPage,
    PersistentRagIngestion,
    PersistentRagRetryResponse,
    PersistentRagRun,
    PersistentRagRunPage,
    PersistentRagRunRequest,
    PersistentRagSearchRequest,
    PersistentRagSearchResult,
    RagLabArtifact,
    RagLabCapabilities,
    RagLabRequest,
)
from agentrix.studio.lab_storage import (
    LabArtifactReadError,
    LabArtifactWriteError,
    read_campaign_artifact,
    read_rag_lab_artifact,
    write_campaign_artifact,
    write_rag_lab_artifact,
)
from agentrix.studio.middleware import (
    OriginCheckMiddleware,
    RequestBodyLimitMiddleware,
    SecurityHeadersMiddleware,
)
from agentrix.studio.operator_session import (
    OperatorSessionError,
    authenticate_operator_session,
)
from agentrix.studio.persistent_rag import (
    PersistentRagError,
    generate_rag_answer,
    recover_interrupted_ingestions,
    upload_and_ingest,
)
from agentrix.studio.persistent_rag import (
    create_collection as create_persistent_rag_collection,
)
from agentrix.studio.persistent_rag import (
    delete_document as delete_persistent_rag_document,
)
from agentrix.studio.persistent_rag import (
    get_run as get_persistent_rag_run,
)
from agentrix.studio.persistent_rag import (
    ingestion_status as get_persistent_rag_ingestion,
)
from agentrix.studio.persistent_rag import (
    list_collections as list_persistent_rag_collections,
)
from agentrix.studio.persistent_rag import (
    list_documents as list_persistent_rag_documents,
)
from agentrix.studio.persistent_rag import (
    list_runs as list_persistent_rag_runs,
)
from agentrix.studio.persistent_rag import (
    retry_ingestion as retry_persistent_rag_ingestion,
)
from agentrix.studio.persistent_rag import (
    search_collection as search_persistent_rag_collection,
)
from agentrix.studio.providers import (
    default_bedrock_provider_binding,
    default_provider_bindings,
)
from agentrix.studio.rag_lab import run_rag_lab
from agentrix.studio.security_lab import SecurityLabError, recover_campaigns
from agentrix.studio.security_routes import security_router
from agentrix.studio.settings import StudioSettings
from agentrix.studio.storage import (
    StudioArtifactReadError,
    StudioArtifactWriteError,
    read_groundedness_artifact,
    read_rag_evaluation_artifact,
    write_groundedness_artifact,
    write_rag_evaluation_artifact,
)

_SCENARIO_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_STUDIO_RUN_CALLS = 32
_MAX_EVALUATION_ARTIFACT_SCAN = 1_000
_EVALUATION_ARTIFACTS: dict[EvaluationArtifactKind, tuple[str, str]] = {
    "rag_evaluation": ("evaluations", "evaluation.json"),
    "groundedness": ("evaluations/groundedness", "groundedness.json"),
    "rag_lab": ("rag-lab", "rag_lab.json"),
    "prompt_injection": ("campaign-injection", "campaign.json"),
    "model_comparison": ("comparisons", "comparison.json"),
}


class StudioAPIError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


class _OperationLimiter:
    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._active = 0
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._lock:
            if self._active >= self._capacity:
                raise StudioAPIError(
                    429, "OPERATION_LIMIT", "The local operation limit is reached."
                )
            self._active += 1
        try:
            yield
        finally:
            async with self._lock:
                self._active -= 1


class StudioRuntime:
    def __init__(self, settings: StudioSettings) -> None:
        self.settings = settings
        self.catalog = ScenarioCatalog.load(settings.scenario_directory)
        self.agent_ids = _registered_agent_ids()
        self.providers = (
            settings.providers
            if settings.providers is not None
            else default_provider_bindings()
        )
        self.provider_bindings = {item.provider_id: item for item in self.providers}
        self._bedrock_metadata_binding = (
            default_bedrock_provider_binding()
            if settings.providers is None and "bedrock" not in self.provider_bindings
            else None
        )
        if len(self.provider_bindings) != len(self.providers):
            raise ValueError("Studio provider IDs must be unique")
        self.provider_registry = ModelProviderRegistry()
        for binding in self.providers:
            self.provider_registry.register(binding.provider_id, binding.provider)
        self.operations = _OperationLimiter(settings.max_concurrent_operations)
        self._provider_health: dict[str, Literal["available", "unavailable"]] = {}
        self._provider_endpoint_status: dict[
            str, Literal["not_checked", "reachable", "unreachable", "unsupported"]
        ] = {}
        self._provider_last_test: dict[str, dict[str, str]] = {}

    def provider_page(self) -> ProviderPage:
        rows: dict[str, ProviderSummary] = {}
        defaults = {
            "openai": (
                "openai-chat-completions",
                ProviderCapabilities(
                    tool_calls=True,
                    endpoint_check=True,
                    system_instructions=True,
                    multi_turn=True,
                    structured_outputs=True,
                    embeddings=True,
                    supports_seed=True,
                ),
                _configured_secret(os.environ.get("OPENAI_API_KEY")),
            ),
            "ollama": (
                "ollama-local",
                ProviderCapabilities(
                    model_listing=True,
                    system_instructions=True,
                    multi_turn=True,
                    embeddings=True,
                    supports_seed=True,
                ),
                False,
            ),
            "gemini": (
                "google-gemini",
                ProviderCapabilities(
                    tool_calls=True,
                    endpoint_check=True,
                    system_instructions=True,
                    multi_turn=True,
                    structured_outputs=True,
                    embeddings=True,
                    supports_seed=True,
                ),
                _configured_secret(os.environ.get("GEMINI_API_KEY")),
            ),
            "anthropic": (
                "anthropic-messages",
                ProviderCapabilities(
                    system_instructions=True,
                    endpoint_check=True,
                    multi_turn=True,
                    conditional_capabilities=(
                        "tool_calls",
                        "structured_outputs",
                    ),
                ),
                _configured_secret(os.environ.get("ANTHROPIC_API_KEY")),
            ),
            "openrouter": (
                "openrouter-chat-completions",
                ProviderCapabilities(
                    tool_calls=False,
                    endpoint_check=True,
                    system_instructions=True,
                    multi_turn=True,
                    conditional_capabilities=(
                        "tool_calls",
                        "structured_outputs",
                        "seed",
                    ),
                ),
                _configured_secret(os.environ.get("OPENROUTER_API_KEY")),
            ),
            "bedrock": (
                "aws-bedrock-runtime",
                ProviderCapabilities(endpoint_check=True, embeddings=True),
                False,
            ),
        }
        for provider_id, (
            adapter,
            default_capabilities,
            configured_secret,
        ) in defaults.items():
            binding = self.provider_bindings.get(provider_id)
            metadata_binding = (
                self._bedrock_metadata_binding
                if provider_id == "bedrock" and binding is None
                else binding
            )
            capabilities = (
                default_capabilities if binding is None else binding.capabilities
            )
            history = self._provider_last_test.get(provider_id, {})
            rows[provider_id] = ProviderSummary(
                provider_id=provider_id,
                adapter=adapter if binding is None else binding.adapter,
                model_ids=() if binding is None else binding.model_ids,
                tool_calls=capabilities.tool_calls,
                model_listing=capabilities.model_listing,
                supports_seed=binding is not None and binding.supports_seed,
                configured=binding is not None and bool(binding.model_ids),
                secret_configured=(
                    configured_secret
                    if binding is None
                    else binding.secret_configured or configured_secret
                ),
                live_calls_enabled=(
                    binding is not None
                    and (
                        not binding.requires_live_opt_in
                        or self.settings.allow_live_provider_calls
                    )
                ),
                health_status=self._provider_health.get(provider_id, "not_checked"),
                endpoint_status=self._endpoint_status(
                    provider_id, capabilities, metadata_binding
                ),
                system_instructions=capabilities.system_instructions,
                multi_turn=capabilities.multi_turn,
                structured_outputs=capabilities.structured_outputs,
                embeddings=capabilities.embeddings,
                conditional_capabilities=capabilities.conditional_capabilities,
                embedding_profile=(
                    None
                    if metadata_binding is None
                    else metadata_binding.embedding_profile
                ),
                embedding_model_id=(
                    None
                    if metadata_binding is None
                    else metadata_binding.embedding_model_id
                ),
                embedding_dimensions=(
                    None
                    if metadata_binding is None
                    else metadata_binding.embedding_dimensions
                ),
                aws_region=(
                    None if metadata_binding is None else metadata_binding.aws_region
                ),
                credentials_configured=(
                    None
                    if metadata_binding is None
                    else metadata_binding.credentials_configured
                ),
                auth_mode=None
                if metadata_binding is None
                else metadata_binding.auth_mode,
                inference_profile_configured=(
                    None
                    if metadata_binding is None
                    else metadata_binding.inference_profile_configured
                ),
                invocation_apis=(
                    None
                    if metadata_binding is None
                    else metadata_binding.invocation_apis
                ),
                streaming=(
                    None if metadata_binding is None else metadata_binding.streaming
                ),
                converse=(
                    None if metadata_binding is None else metadata_binding.converse
                ),
                converse_stream=(
                    None
                    if metadata_binding is None
                    else metadata_binding.converse_stream
                ),
                invoke_model=(
                    None if metadata_binding is None else metadata_binding.invoke_model
                ),
                endpoint_check=capabilities.endpoint_check,
                last_success_at=history.get("last_success_at"),
                last_error_at=history.get("last_error_at"),
                last_error_code=history.get("last_error_code"),
            )
        for binding in self.providers:
            if binding.provider_id in rows:
                continue
            rows[binding.provider_id] = ProviderSummary(
                provider_id=binding.provider_id,
                adapter=binding.adapter,
                model_ids=binding.model_ids,
                tool_calls=binding.capabilities.tool_calls,
                model_listing=binding.capabilities.model_listing,
                supports_seed=binding.supports_seed,
                configured=bool(binding.model_ids),
                secret_configured=binding.secret_configured,
                live_calls_enabled=(
                    not binding.requires_live_opt_in
                    or self.settings.allow_live_provider_calls
                ),
                health_status=self._provider_health.get(
                    binding.provider_id, "not_checked"
                ),
                endpoint_status=self._endpoint_status(
                    binding.provider_id, binding.capabilities, binding
                ),
                system_instructions=binding.capabilities.system_instructions,
                multi_turn=binding.capabilities.multi_turn,
                structured_outputs=binding.capabilities.structured_outputs,
                embeddings=binding.capabilities.embeddings,
                conditional_capabilities=binding.capabilities.conditional_capabilities,
                embedding_profile=binding.embedding_profile,
                embedding_model_id=binding.embedding_model_id,
                embedding_dimensions=binding.embedding_dimensions,
                aws_region=binding.aws_region,
                credentials_configured=binding.credentials_configured,
                auth_mode=binding.auth_mode,
                inference_profile_configured=binding.inference_profile_configured,
                invocation_apis=binding.invocation_apis,
                streaming=binding.streaming,
                converse=binding.converse,
                converse_stream=binding.converse_stream,
                invoke_model=binding.invoke_model,
                endpoint_check=binding.capabilities.endpoint_check,
                last_success_at=self._provider_last_test.get(
                    binding.provider_id, {}
                ).get("last_success_at"),
                last_error_at=self._provider_last_test.get(binding.provider_id, {}).get(
                    "last_error_at"
                ),
                last_error_code=self._provider_last_test.get(
                    binding.provider_id, {}
                ).get("last_error_code"),
                campaign_rate_limits=self._campaign_rate_limits(binding),
            )
        return ProviderPage(items=tuple(rows[key] for key in sorted(rows)))

    @staticmethod
    def _campaign_rate_limits(binding: object) -> CampaignRateLimitSummary | None:
        if getattr(binding, "provider_id", None) != "groq":
            return None
        provider = getattr(binding, "provider", None)
        metrics = getattr(provider, "rate_limit_metrics", None)
        if not isinstance(metrics, dict):
            return None
        return CampaignRateLimitSummary.model_validate(metrics)

    def _endpoint_status(
        self,
        provider_id: str,
        capabilities: ProviderCapabilities,
        binding: object | None,
    ) -> Literal["not_checked", "reachable", "unreachable", "unsupported"]:
        checked = self._provider_endpoint_status.get(provider_id)
        if checked is not None:
            return checked
        if binding is None:
            supported = capabilities.model_listing or capabilities.endpoint_check
        else:
            provider = getattr(binding, "provider", None)
            supports_listing = capabilities.model_listing and callable(
                getattr(provider, "list_models", None)
            )
            supports_check = capabilities.endpoint_check and callable(
                getattr(provider, "check_endpoint", None)
            )
            supports_availability = provider_id == "bedrock" and callable(
                getattr(provider, "check_model_availability", None)
            )
            supported = supports_listing or supports_check or supports_availability
        return "not_checked" if supported else "unsupported"

    def record_provider_test_success(self, provider_id: str) -> None:
        history = self._provider_last_test.setdefault(provider_id, {})
        history["last_success_at"] = datetime.now(UTC).isoformat()

    def record_provider_test_error(self, provider_id: str, code: str) -> None:
        safe_codes = {
            "provider_timeout",
            "provider_rate_limit",
            "provider_authentication",
            "provider_configuration",
            "provider_capability_unsupported",
            "provider_error",
            "provider_connection",
            "provider_model_not_found",
            "malformed_model_response",
            "provider_test_failed",
            "provider_test_timeout",
            "model_not_installed",
        }
        history = self._provider_last_test.setdefault(provider_id, {})
        history["last_error_at"] = datetime.now(UTC).isoformat()
        history["last_error_code"] = (
            code if code in safe_codes else "provider_test_failed"
        )


def _persistent_rag_run_contract(values: dict[str, Any]) -> PersistentRagRun:
    """Normalize database JSON arrays to the immutable public response contract."""
    normalized = dict(values)
    for field in ("citations", "retrieved_chunks"):
        value = normalized.get(field)
        if isinstance(value, list):
            normalized[field] = tuple(value)
    return PersistentRagRun(**normalized)


def create_app(settings: StudioSettings | None = None) -> FastAPI:
    """Create an in-process API app; the CLI binds it only to loopback."""
    active_settings = settings or StudioSettings()
    runtime = StudioRuntime(active_settings)
    app = FastAPI(
        title="Agentrix Local Studio API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.studio = runtime
    app.include_router(evaluation_router(runtime, active_settings.rag_database_url))
    app.include_router(security_router(runtime, active_settings.rag_database_url))

    rag_database_url = active_settings.rag_database_url
    rag_coordinator_url = active_settings.rag_coordinator_url
    recovered_rag_owners: set[UUID] = set()
    rag_recovery_lock = asyncio.Lock()
    recovered_eval_owners: set[UUID] = set()
    eval_recovery_lock = asyncio.Lock()
    security_recovery_lock = asyncio.Lock()

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "::1", "[::1]"],
    )
    app.add_middleware(
        OriginCheckMiddleware, allowed_origins=active_settings.allowed_origins
    )
    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=active_settings.request_body_limit_bytes,
    )
    app.add_middleware(SecurityHeadersMiddleware)

    @app.middleware("http")
    async def authenticate_persistent_rag(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            request.url.path == "/api/v1/rag"
            or request.url.path.startswith("/api/v1/rag/")
            or request.url.path == "/api/v1/evaluation-lab"
            or request.url.path.startswith("/api/v1/evaluation-lab/")
            or request.url.path == "/api/v1/security-lab"
            or request.url.path.startswith("/api/v1/security-lab/")
        ):
            if rag_coordinator_url is None:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "code": "RAG_SESSION_AUTH_UNCONFIGURED",
                            "message": "Operator session validation is unavailable.",
                        }
                    },
                )
            try:
                owner = await asyncio.to_thread(
                    authenticate_operator_session,
                    rag_coordinator_url,
                    request.headers.get("cookie"),
                    csrf_header=request.headers.get("x-agentrix-csrf"),
                    mutating=request.method.upper()
                    in {"POST", "PUT", "PATCH", "DELETE"},
                )
            except OperatorSessionError as error:
                status = {
                    "UNAUTHORIZED": 401,
                    "CSRF_REQUIRED": 403,
                    "SESSION_AUTHORITY_UNAVAILABLE": 503,
                    "INVALID_SESSION": 401,
                }.get(error.code, 401)
                return JSONResponse(
                    status_code=status,
                    content={
                        "error": {
                            "code": error.code,
                            "message": "A valid local operator session is required.",
                        }
                    },
                )
            request.state.rag_owner_id = owner
            if rag_database_url is not None and request.url.path.startswith(
                "/api/v1/security-lab"
            ):
                async with security_recovery_lock:
                    try:
                        await asyncio.to_thread(
                            recover_campaigns, rag_database_url, owner
                        )
                    except SecurityLabError:
                        return JSONResponse(
                            status_code=503,
                            content={
                                "error": {
                                    "code": "SECURITY_LAB_RECOVERY_UNAVAILABLE",
                                    "message": "Recovery unavailable.",
                                }
                            },
                        )
            if (
                rag_database_url is not None
                and request.url.path.startswith("/api/v1/evaluation-lab")
                and owner not in recovered_eval_owners
            ):
                async with eval_recovery_lock:
                    if owner not in recovered_eval_owners:
                        try:
                            await asyncio.to_thread(
                                recover_eval_jobs, rag_database_url, owner
                            )
                        except EvaluationLabError:
                            return JSONResponse(
                                status_code=503,
                                content={
                                    "error": {
                                        "code": "EVALUATION_RECOVERY_UNAVAILABLE",
                                        "message": "Evaluation recovery unavailable.",
                                    }
                                },
                            )
                        recovered_eval_owners.add(owner)
            if rag_database_url is not None and owner not in recovered_rag_owners:
                async with rag_recovery_lock:
                    if owner not in recovered_rag_owners:
                        try:
                            await asyncio.to_thread(
                                recover_interrupted_ingestions,
                                rag_database_url,
                                owner,
                            )
                        except PersistentRagError:
                            return JSONResponse(
                                status_code=503,
                                content={
                                    "error": {
                                        "code": "RAG_RECOVERY_UNAVAILABLE",
                                        "message": "RAG recovery is unavailable.",
                                    }
                                },
                            )
                        recovered_rag_owners.add(owner)
        return await call_next(request)

    @app.exception_handler(StudioAPIError)
    async def studio_error_handler(_: Request, error: StudioAPIError) -> JSONResponse:
        body = ErrorResponse(error=ErrorBody(code=error.code, message=error.message))
        return JSONResponse(
            status_code=error.status_code,
            content=body.model_dump(mode="json"),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _: Request, __: RequestValidationError
    ) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorBody(
                code="INVALID_REQUEST",
                message="Request body or parameters are invalid.",
            )
        )
        return JSONResponse(status_code=422, content=body.model_dump(mode="json"))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        _: Request, error: StarletteHTTPException
    ) -> JSONResponse:
        status_code = error.status_code
        code, message = (
            ("NOT_FOUND", "The requested local resource was not found.")
            if status_code == 404
            else ("REQUEST_REJECTED", "The local request could not be completed.")
        )
        if isinstance(error.detail, str) and re.fullmatch(
            r"[A-Z][A-Z0-9_]{1,63}", error.detail
        ):
            code = error.detail
        body = ErrorResponse(error=ErrorBody(code=code, message=message))
        return JSONResponse(
            status_code=status_code, content=body.model_dump(mode="json")
        )

    @app.exception_handler(Exception)
    async def generic_error_handler(_: Request, __: Exception) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorBody(code="INTERNAL_ERROR", message="The local request failed.")
        )
        return JSONResponse(status_code=500, content=body.model_dump(mode="json"))

    @app.get("/api/v1/health", response_model=StudioHealth)
    async def health() -> StudioHealth:
        return StudioHealth(
            scenario_count=len(runtime.catalog),
            agent_count=len(runtime.agent_ids),
            provider_count=len(runtime.provider_page().items),
        )

    def persistent_rag_context(request: Request) -> tuple[UUID, str, EmbeddingProvider]:
        owner = getattr(request.state, "rag_owner_id", None)
        dsn = active_settings.rag_database_url
        embedder = active_settings.rag_embedding_provider
        if not isinstance(owner, UUID) or dsn is None:
            raise StudioAPIError(
                503,
                "PERSISTENT_RAG_UNCONFIGURED",
                "Persistent RAG requires trusted local database configuration.",
            )
        if embedder is None:
            raise StudioAPIError(
                503,
                "EMBEDDING_PROVIDER_UNCONFIGURED",
                "Configure a supported embedding provider on the local Studio server.",
            )
        return owner, dsn, embedder

    def persistent_rag_error(error: PersistentRagError) -> StudioAPIError:
        status = 404 if error.code.endswith("NOT_FOUND") else 409
        return StudioAPIError(status, error.code, "Persistent RAG operation failed.")

    @app.get("/api/v1/rag/collections", response_model=PersistentRagCollectionPage)
    async def persistent_rag_collections(
        request: Request,
    ) -> PersistentRagCollectionPage:
        owner, dsn, embedder = persistent_rag_context(request)
        del embedder
        try:
            items = await asyncio.to_thread(list_persistent_rag_collections, dsn, owner)
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None
        return PersistentRagCollectionPage(
            items=tuple(PersistentRagCollection(**item) for item in items)
        )

    @app.post(
        "/api/v1/rag/collections",
        response_model=PersistentRagCollection,
        status_code=201,
    )
    async def create_persistent_rag_collection_route(
        request: Request,
    ) -> PersistentRagCollection:
        body = await _parse_json_body(request, PersistentRagCollectionRequest)
        owner, dsn, embedder = persistent_rag_context(request)
        try:
            result = await asyncio.to_thread(
                create_persistent_rag_collection,
                dsn,
                owner,
                body.name,
                body.description,
                embedder,
            )
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None
        return PersistentRagCollection(**result)

    @app.post(
        "/api/v1/rag/collections/{collection_id}/documents",
        response_model=PersistentRagDocument,
        status_code=201,
    )
    async def upload_persistent_rag_document(
        collection_id: str,
        request: Request,
        chunk_size: int = Query(default=16_384, ge=256, le=16_384),
        overlap: int = Query(default=512, ge=0, le=4096),
    ) -> PersistentRagDocument:
        owner, dsn, embedder = persistent_rag_context(request)
        try:
            active_collection = UUID(collection_id)
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Collection ID is invalid."
            ) from None
        filename = request.headers.get("x-filename", "")
        mime_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
        data = await request.body()
        if len(data) > 1 * 1024 * 1024:
            raise StudioAPIError(
                413, "UPLOAD_TOO_LARGE", "Document exceeds the 1 MiB upload limit."
            )
        if overlap >= chunk_size:
            raise StudioAPIError(
                422,
                "INVALID_CHUNKING",
                "Chunk overlap must be smaller than chunk size.",
            )
        async with runtime.operations.slot():
            try:
                document, _job = await asyncio.to_thread(
                    upload_and_ingest,
                    dsn,
                    owner,
                    active_collection,
                    filename,
                    mime_type,
                    data,
                    embedder,
                    chunk_size=chunk_size,
                    overlap=overlap,
                )
            except DocumentParseError:
                raise StudioAPIError(
                    422, "INVALID_DOCUMENT", "Document could not be parsed safely."
                ) from None
            except PersistentRagError as error:
                raise persistent_rag_error(error) from None
            except ValueError:
                raise StudioAPIError(
                    422, "INVALID_DOCUMENT", "Document ingestion input is invalid."
                ) from None
        return PersistentRagDocument(**document)

    @app.get(
        "/api/v1/rag/collections/{collection_id}/documents",
        response_model=PersistentRagDocumentPage,
    )
    async def persistent_rag_documents(
        collection_id: str, request: Request
    ) -> PersistentRagDocumentPage:
        owner, dsn, _embedder = persistent_rag_context(request)
        try:
            items = await asyncio.to_thread(
                list_persistent_rag_documents, dsn, owner, UUID(collection_id)
            )
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Collection ID is invalid."
            ) from None
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None
        return PersistentRagDocumentPage(
            items=tuple(PersistentRagDocument(**item) for item in items)
        )

    @app.delete(
        "/api/v1/rag/collections/{collection_id}/documents/{document_id}",
        status_code=204,
    )
    async def delete_rag_document(
        collection_id: str, document_id: str, request: Request
    ) -> None:
        owner, dsn, _embedder = persistent_rag_context(request)
        try:
            await asyncio.to_thread(
                delete_persistent_rag_document,
                dsn,
                owner,
                UUID(collection_id),
                UUID(document_id),
            )
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Document identifier is invalid."
            ) from None
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None

    @app.get("/api/v1/rag/ingestions/{job_id}", response_model=PersistentRagIngestion)
    async def persistent_rag_ingestion(
        job_id: str, request: Request
    ) -> PersistentRagIngestion:
        owner, dsn, _embedder = persistent_rag_context(request)
        try:
            result = await asyncio.to_thread(
                get_persistent_rag_ingestion, dsn, owner, UUID(job_id)
            )
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Ingestion ID is invalid."
            ) from None
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None
        return PersistentRagIngestion(**result)

    @app.post(
        "/api/v1/rag/ingestions/{job_id}/retry",
        response_model=PersistentRagRetryResponse,
    )
    async def retry_rag_ingestion(
        job_id: str, request: Request
    ) -> PersistentRagRetryResponse:
        owner, dsn, embedder = persistent_rag_context(request)
        try:
            active_job = UUID(job_id)
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Ingestion ID is invalid."
            ) from None
        async with runtime.operations.slot():
            try:
                document, ingestion = await asyncio.to_thread(
                    retry_persistent_rag_ingestion, dsn, owner, active_job, embedder
                )
            except PersistentRagError as error:
                raise persistent_rag_error(error) from None
        return PersistentRagRetryResponse(
            document=PersistentRagDocument(**document),
            ingestion=PersistentRagIngestion(**ingestion),
        )

    @app.post(
        "/api/v1/rag/collections/{collection_id}/search",
        response_model=PersistentRagSearchResult,
    )
    async def persistent_rag_search(
        collection_id: str, request: Request
    ) -> PersistentRagSearchResult:
        body = await _parse_json_body(request, PersistentRagSearchRequest)
        owner, dsn, embedder = persistent_rag_context(request)
        try:
            active_collection = UUID(collection_id)
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Collection ID is invalid."
            ) from None
        async with runtime.operations.slot():
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        search_persistent_rag_collection,
                        dsn,
                        owner,
                        active_collection,
                        body.query,
                        body.top_k,
                        embedder,
                    ),
                    timeout=active_settings.operation_timeout_seconds,
                )
            except TimeoutError:
                raise StudioAPIError(
                    408, "RAG_SEARCH_TIMEOUT", "RAG search timed out."
                ) from None
            except PersistentRagError as error:
                raise persistent_rag_error(error) from None
        result["items"] = tuple(result["items"])
        return PersistentRagSearchResult(**result)

    @app.post("/api/v1/rag/runs", response_model=PersistentRagRun, status_code=201)
    async def create_persistent_rag_run(request: Request) -> PersistentRagRun:
        body = await _parse_json_body(request, PersistentRagRunRequest)
        owner, dsn, embedder = persistent_rag_context(request)
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise StudioAPIError(
                422, "MODEL_NOT_REGISTERED", "Selected model is not registered."
            )
        if not body.acknowledge_provider_data_sharing:
            raise StudioAPIError(
                422,
                "PROVIDER_CALL_NOT_ACKNOWLEDGED",
                "Acknowledge provider data sharing before generation.",
            )
        if (
            binding.requires_live_opt_in
            and not active_settings.allow_live_provider_calls
        ):
            raise StudioAPIError(
                409, "LIVE_CALLS_DISABLED", "Live provider calls are disabled."
            )
        if (
            isinstance(embedder, RemoteEmbeddings)
            and not active_settings.allow_live_provider_calls
        ):
            raise StudioAPIError(
                409, "LIVE_CALLS_DISABLED", "Live embedding calls are disabled."
            )
        if (
            isinstance(embedder, DeterministicFakeEmbeddings)
            and not active_settings.allow_test_embeddings
        ):
            raise StudioAPIError(
                409,
                "TEST_EMBEDDINGS_DISABLED",
                "Deterministic embeddings are disabled.",
            )
        try:
            collection = UUID(body.collection_id)
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Collection ID is invalid."
            ) from None
        async with runtime.operations.slot():
            try:
                result = await asyncio.wait_for(
                    generate_rag_answer(
                        dsn,
                        owner,
                        collection,
                        body.question,
                        body.top_k,
                        embedder,
                        binding,
                        body.model_id,
                    ),
                    timeout=active_settings.operation_timeout_seconds,
                )
            except TimeoutError:
                raise StudioAPIError(
                    408, "RAG_RUN_TIMEOUT", "RAG run timed out."
                ) from None
            except PersistentRagError as error:
                raise persistent_rag_error(error) from None
        return _persistent_rag_run_contract(result)

    @app.get("/api/v1/rag/runs", response_model=PersistentRagRunPage)
    async def persistent_rag_runs(
        request: Request,
        collection_id: str = Query(min_length=36, max_length=36),
    ) -> PersistentRagRunPage:
        owner, dsn, _embedder = persistent_rag_context(request)
        try:
            items = await asyncio.to_thread(
                list_persistent_rag_runs, dsn, owner, UUID(collection_id)
            )
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Collection ID is invalid."
            ) from None
        return PersistentRagRunPage(
            items=tuple(_persistent_rag_run_contract(item) for item in items)
        )

    @app.get("/api/v1/rag/runs/{run_id}", response_model=PersistentRagRun)
    async def persistent_rag_run(run_id: str, request: Request) -> PersistentRagRun:
        owner, dsn, _embedder = persistent_rag_context(request)
        try:
            result = await asyncio.to_thread(
                get_persistent_rag_run, dsn, owner, UUID(run_id)
            )
        except ValueError:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Run ID is invalid."
            ) from None
        except PersistentRagError as error:
            raise persistent_rag_error(error) from None
        return _persistent_rag_run_contract(result)

    @app.get("/api/v1/agents", response_model=AgentPage)
    async def agents(
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=1_000_000),
    ) -> AgentPage:
        identifiers = runtime.agent_ids
        return AgentPage(
            items=identifiers[offset : offset + limit],
            limit=limit,
            offset=offset,
            total=len(identifiers),
        )

    @app.get("/api/v1/scenarios", response_model=ScenarioPage)
    async def scenarios(
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=1_000_000),
    ) -> ScenarioPage:
        items, total = runtime.catalog.page(limit=limit, offset=offset)
        return ScenarioPage(items=items, limit=limit, offset=offset, total=total)

    @app.post(
        "/api/v1/scenarios/validate",
        response_model=ScenarioValidationResponse,
    )
    async def validate_scenario(request: Request) -> ScenarioValidationResponse:
        body = await _parse_json_body(request, ScenarioValidateRequest)
        registered = runtime.catalog.get(body.scenario_id)
        if registered is None:
            raise StudioAPIError(404, "SCENARIO_NOT_FOUND", "Scenario was not found.")
        if registered.item.agent_id not in runtime.agent_ids:
            raise StudioAPIError(
                409, "AGENT_NOT_REGISTERED", "The scenario agent is not installed."
            )
        return ScenarioValidationResponse(valid=True, item=registered.item)

    @app.get("/api/v1/scenarios/{scenario_id}", response_model=ScenarioDetail)
    async def scenario_detail(scenario_id: str) -> ScenarioDetail:
        if not _SCENARIO_ID.fullmatch(scenario_id) or len(scenario_id) > 128:
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Scenario identifier is invalid."
            )
        registered = runtime.catalog.get(scenario_id)
        if registered is None:
            raise StudioAPIError(404, "SCENARIO_NOT_FOUND", "Scenario was not found.")
        scenario = registered.scenario
        if registered.item.agent_id not in runtime.agent_ids:
            raise StudioAPIError(
                409, "AGENT_NOT_REGISTERED", "The scenario agent is not installed."
            )
        return ScenarioDetail(
            item=registered.item,
            faults=tuple(
                ScenarioFaultSummary(
                    target_type=fault.target_type,
                    target=fault.identifier,
                    occurrence=fault.occurrence,
                    behavior=fault.behavior,
                    transforms=tuple(fault.transforms),
                    seed=fault.seed,
                    latency_ms=fault.latency_ms,
                )
                for fault in scenario.simulation.faults
            ),
            assertion_types=tuple(assertion.type for assertion in scenario.assertions),
            limits=ScenarioExecutionLimits(
                max_tool_calls=scenario.limits.max_tool_calls,
                max_model_calls=scenario.limits.max_model_calls,
                max_retrieval_calls=scenario.limits.max_retrieval_calls,
                timeout_seconds=scenario.limits.timeout_seconds,
            ),
        )

    @app.post("/api/v1/runs", response_model=RunResultResponse, status_code=201)
    async def run_scenario(request: Request) -> RunResultResponse:
        body = await _parse_json_body(request, RunRequest)
        async with runtime.operations.slot():
            registered = runtime.catalog.get(body.scenario_id)
            if registered is None:
                raise StudioAPIError(
                    404, "SCENARIO_NOT_FOUND", "Scenario was not found."
                )
            scenario = _scenario_with_faults(registered.scenario, body.faults)
            _require_agent(runtime, scenario.agent)
            _require_offline_agent(runtime, scenario.agent)
            operation = _execute_scenario(runtime, scenario)
            result = await _await_request_operation(
                request,
                operation,
                timeout_seconds=active_settings.operation_timeout_seconds,
            )
        return RunResultResponse(result=_run_summary(result))

    @app.get("/api/v1/runs/{run_id}", response_model=RunResultResponse)
    async def read_run(run_id: str) -> RunResultResponse:
        try:
            report = read_run_report(run_id, active_settings.runs_directory)
        except ReportReadError:
            raise StudioAPIError(
                404, "RUN_NOT_FOUND", "Run result was not found."
            ) from None
        return RunResultResponse(result=_report_summary(report))

    @app.get("/api/v1/providers", response_model=ProviderPage)
    async def providers() -> ProviderPage:
        return runtime.provider_page()

    @app.get(
        "/api/v1/evaluations/history", response_model=EvaluationArtifactHistoryPage
    )
    async def evaluation_history(
        kind: EvaluationArtifactKind | None = None,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=1_000_000),
    ) -> EvaluationArtifactHistoryPage:
        candidates, scan_truncated = _evaluation_artifact_candidates(
            active_settings.artifacts_directory, kind
        )
        page_candidates = candidates[offset : offset + limit]
        items: list[EvaluationArtifactHistoryItem] = []
        invalid_count = 0
        for item_kind, artifact_id, artifact_path, mtime in page_candidates:
            try:
                schema_version, status = _read_evaluation_artifact_metadata(
                    item_kind, artifact_id, artifact_path
                )
            except (
                ComparisonArtifactReadError,
                LabArtifactReadError,
                StudioArtifactReadError,
            ):
                invalid_count += 1
                continue
            try:
                observed_file_mtime = datetime.fromtimestamp(mtime, UTC)
            except (OSError, OverflowError, ValueError):
                invalid_count += 1
                continue
            items.append(
                EvaluationArtifactHistoryItem(
                    kind=item_kind,
                    artifact_id=artifact_id,
                    schema_version=schema_version,
                    status=status,
                    observed_file_mtime=observed_file_mtime,
                )
            )
        next_offset = offset + len(page_candidates)
        return EvaluationArtifactHistoryPage(
            items=tuple(items),
            limit=limit,
            offset=offset,
            next_offset=next_offset,
            has_more=next_offset < len(candidates),
            invalid_count=invalid_count,
            scan_truncated=scan_truncated,
        )

    @app.get(
        "/api/v1/evaluations/rag-lab/capabilities", response_model=RagLabCapabilities
    )
    async def rag_lab_capabilities() -> RagLabCapabilities:
        embedding_provider = active_settings.rag_embedding_provider
        if embedding_provider is None:
            try:
                embedding_provider = configured_embedding_provider(os.environ)
            except (EmbeddingContractError, ImportError):
                embedding_provider = None
        profile = None
        evidence_scope: (
            Literal[
                "deterministic_fake_embeddings",
                "remote_provider_embeddings",
                "custom_embedding_provider",
            ]
            | None
        ) = None
        if embedding_provider is not None:
            try:
                profile = embedding_profile(embedding_provider)
                evidence_scope = (
                    "deterministic_fake_embeddings"
                    if isinstance(embedding_provider, DeterministicFakeEmbeddings)
                    else "remote_provider_embeddings"
                    if isinstance(embedding_provider, RemoteEmbeddings)
                    else "custom_embedding_provider"
                )
            except (TypeError, ValueError):
                embedding_provider = None
        return RagLabCapabilities(
            embedding_configured=embedding_provider is not None,
            embedding_provider=profile.provider if profile else None,
            embedding_model_id=profile.model_id if profile else None,
            embedding_dimension=profile.dimension if profile else None,
            embedding_evidence_scope=evidence_scope,
            test_embeddings_enabled=active_settings.allow_test_embeddings,
            qdrant_available=importlib.util.find_spec("qdrant_client") is not None,
            live_provider_calls_enabled=active_settings.allow_live_provider_calls,
        )

    @app.post(
        "/api/v1/providers/{provider_id}/health",
        response_model=ProviderHealthResult,
    )
    async def provider_health(
        provider_id: str, request: Request
    ) -> ProviderHealthResult:
        binding = runtime.provider_bindings.get(provider_id)
        if binding is None:
            raise StudioAPIError(404, "PROVIDER_NOT_FOUND", "Provider was not found.")
        list_models = getattr(binding.provider, "list_models", None)
        check_endpoint = getattr(binding.provider, "check_endpoint", None)
        check_model_availability = getattr(
            binding.provider, "check_model_availability", None
        )
        use_model_listing = binding.capabilities.model_listing and callable(list_models)
        use_endpoint_check = binding.capabilities.endpoint_check and callable(
            check_endpoint
        )
        use_model_availability = (
            provider_id == "bedrock"
            and bool(binding.model_ids)
            and callable(check_model_availability)
        )
        if (
            not use_model_listing
            and not use_endpoint_check
            and not use_model_availability
        ):
            runtime._provider_endpoint_status[provider_id] = "unsupported"
            raise StudioAPIError(
                409,
                "HEALTH_CHECK_UNSUPPORTED",
                "This provider does not support an endpoint health check.",
            )
        started = time.perf_counter()
        checked_at = datetime.now(UTC).isoformat()
        check_succeeded = False
        verification_level: Literal[
            "configured",
            "reachable",
            "authenticated",
            "model_available",
            "inference_verified",
        ] = "configured"
        error_code: str | None = None
        provider_http_status: int | None = None
        availability: object | None = None
        configured_model_available: bool | None = None
        installed: tuple[str, ...] = ()
        endpoint_reachable: bool | None = None
        async with runtime.operations.slot():
            try:
                if use_model_listing:
                    installed = await _await_request_operation(
                        request,
                        cast(Callable[[], Awaitable[tuple[str, ...]]], list_models)(),
                        timeout_seconds=active_settings.operation_timeout_seconds,
                    )
                    status = getattr(binding.provider, "last_model_list_status", None)
                    provider_http_status = status if type(status) is int else None
                    endpoint_reachable = True
                    check_succeeded = True
                    verification_level = (
                        "model_available"
                        if (not binding.model_ids or binding.model_ids[0] in installed)
                        else "authenticated"
                    )
                    if verification_level == "authenticated":
                        error_code = "model_unavailable"
                elif use_model_availability:
                    availability = await _await_request_operation(
                        request,
                        cast(
                            Callable[[str], Awaitable[object]],
                            check_model_availability,
                        )(binding.model_ids[0]),
                        timeout_seconds=active_settings.operation_timeout_seconds,
                    )
                    installed = ()
                    # GetFoundationModelAvailability is control-plane metadata;
                    # it does not make a Bedrock Runtime endpoint connection.
                    endpoint_reachable = None
                    region_available = getattr(availability, "region_available", None)
                    entitlement_available = getattr(
                        availability, "entitlement_available", None
                    )
                    model_authorized = getattr(availability, "authorized", None)
                    availability_values = (
                        region_available,
                        entitlement_available,
                        model_authorized,
                    )
                    if any(value is False for value in availability_values):
                        configured_model_available = False
                    elif all(value is True for value in availability_values):
                        configured_model_available = True
                    check_succeeded = True
                    verification_level = "authenticated"
                else:
                    await _await_request_operation(
                        request,
                        cast(Callable[[], Awaitable[None]], check_endpoint)(),
                        timeout_seconds=active_settings.operation_timeout_seconds,
                    )
                    installed = ()
                    endpoint_reachable = True
                    check_succeeded = True
                    verification_level = "reachable"
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                error_code = "provider_timeout"
                runtime._provider_health[provider_id] = "unavailable"
                runtime._provider_endpoint_status[provider_id] = (
                    "not_checked" if use_model_availability else "unreachable"
                )
                raise StudioAPIError(
                    504, "PROVIDER_CHECK_TIMEOUT", "Provider check timed out."
                ) from None
            except ProviderEndpointProbeError as error:
                endpoint_reachable = (
                    None if use_model_availability else error.endpoint_reachable
                )
                installed = ()
                runtime._provider_health[provider_id] = "unavailable"
                error_code = (
                    "provider_unreachable"
                    if error.endpoint_reachable is False
                    else "provider_error"
                )
            except Exception as error:
                endpoint_reachable = (
                    None
                    if use_model_availability
                    else endpoint_reachability_from_error(error)
                )
                installed = ()
                runtime._provider_health[provider_id] = "unavailable"
                error_code = _provider_check_error_code(error, endpoint_reachable)
            if endpoint_reachable is None:
                runtime._provider_endpoint_status[provider_id] = "not_checked"
            else:
                runtime._provider_endpoint_status[provider_id] = (
                    "reachable" if endpoint_reachable else "unreachable"
                )
            if check_succeeded:
                runtime._provider_health[provider_id] = "available"
            else:
                runtime._provider_health[provider_id] = "unavailable"
        return ProviderHealthResult(
            provider_id=provider_id,
            status=("available" if check_succeeded else "unavailable"),
            installed_model_ids=tuple(installed[:64]),
            duration_ms=min(
                300_000.0, max(0.0, (time.perf_counter() - started) * 1000)
            ),
            verification_level=verification_level,
            checked_at=checked_at,
            error_code=error_code,
            provider_http_status=provider_http_status,
            endpoint_reachable=endpoint_reachable,
            configured_model_available=configured_model_available
            if use_model_availability
            else (
                binding.model_ids[0] in installed
                if use_model_listing and binding.model_ids
                else None
            ),
            region_available=(
                getattr(availability, "region_available", None)
                if availability is not None
                else None
            ),
            entitlement_available=(
                getattr(availability, "entitlement_available", None)
                if availability is not None
                else None
            ),
            model_authorized=(
                getattr(availability, "authorized", None)
                if availability is not None
                else None
            ),
            agreement_status=(
                getattr(availability, "agreement_status", None)
                if availability is not None
                else None
            ),
        )

    @app.post(
        "/api/v1/providers/{provider_id}/test",
        response_model=ProviderTestResult,
    )
    async def test_provider(provider_id: str, request: Request) -> ProviderTestResult:
        body = await _parse_json_body(request, ProviderTestRequest)
        binding = runtime.provider_bindings.get(provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise StudioAPIError(
                422,
                "MODEL_NOT_REGISTERED",
                "The selected provider/model is not registered locally.",
            )
        if (
            binding.requires_live_opt_in
            and not active_settings.allow_live_provider_calls
        ):
            raise StudioAPIError(
                409,
                "LIVE_CALLS_DISABLED",
                "Live provider calls are disabled for this Studio server.",
            )

        list_models = getattr(binding.provider, "list_models", None)
        if binding.capabilities.model_listing and not callable(list_models):
            raise StudioAPIError(
                409,
                "MODEL_CHECK_UNAVAILABLE",
                "Installed model presence cannot be verified for this provider.",
            )
        model_request = ModelRequest(
            model=body.model_id,
            messages=(ModelMessage(role="user", content="Reply with OK."),),
            parameters=GenerationParameters(max_tokens=1),
        )

        async def run_test() -> ModelResponse:
            if binding.capabilities.model_listing:
                if not callable(list_models):
                    raise StudioAPIError(
                        409,
                        "MODEL_CHECK_UNAVAILABLE",
                        "Installed model presence cannot be verified "
                        "for this provider.",
                    )
                installed = await cast(Awaitable[tuple[str, ...]], list_models())
                if body.model_id not in installed:
                    raise StudioAPIError(
                        409,
                        "MODEL_NOT_INSTALLED",
                        "The selected local model is not installed; "
                        "no model was downloaded.",
                    )
            return await binding.provider.generate(model_request)

        started = time.perf_counter()
        async with runtime.operations.slot():
            try:
                response = await _await_request_operation(
                    request,
                    run_test(),
                    timeout_seconds=active_settings.operation_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except StudioAPIError as error:
                runtime.record_provider_test_error(provider_id, error.code.lower())
                raise
            except TimeoutError:
                runtime.record_provider_test_error(provider_id, "provider_test_timeout")
                raise StudioAPIError(
                    504, "PROVIDER_TEST_TIMEOUT", "Provider test timed out."
                ) from None
            except Exception:
                runtime.record_provider_test_error(provider_id, "provider_test_failed")
                raise StudioAPIError(
                    502, "PROVIDER_TEST_FAILED", "Provider test failed."
                ) from None
        if not response.content.strip() or response.tool_calls:
            runtime.record_provider_test_error(provider_id, "malformed_model_response")
            raise StudioAPIError(502, "PROVIDER_TEST_FAILED", "Provider test failed.")
        runtime.record_provider_test_success(provider_id)
        return ProviderTestResult(
            provider_id=provider_id,
            model_id=body.model_id,
            duration_ms=min(
                300_000.0, max(0.0, (time.perf_counter() - started) * 1000)
            ),
            usage=response.usage,
        )

    @app.post(
        "/api/v1/evaluations/rag",
        response_model=RagEvaluationResult,
        status_code=201,
    )
    async def evaluate_rag(request: Request) -> RagEvaluationResult:
        body = await _parse_json_body(request, RagEvaluationRequest)
        async with runtime.operations.slot():
            result = evaluate_rag_dataset(
                dataset_id=body.dataset_id,
                dataset_version=body.dataset_version,
                corpus_version=body.corpus_version,
                k=body.k,
                samples=body.samples,
            )
            try:
                return write_rag_evaluation_artifact(
                    result, active_settings.artifacts_directory / "evaluations"
                )
            except StudioArtifactWriteError:
                raise StudioAPIError(
                    500,
                    "ARTIFACT_WRITE_FAILED",
                    "Evaluation result could not be stored.",
                ) from None

    @app.get(
        "/api/v1/evaluations/rag/{artifact_id}", response_model=RagEvaluationResult
    )
    async def read_rag_evaluation(artifact_id: str) -> RagEvaluationResult:
        try:
            return read_rag_evaluation_artifact(
                artifact_id, active_settings.artifacts_directory / "evaluations"
            )
        except StudioArtifactReadError:
            raise StudioAPIError(
                404, "ARTIFACT_NOT_FOUND", "Evaluation result was not found."
            ) from None

    @app.post(
        "/api/v1/evaluations/rag-lab",
        response_model=RagLabArtifact,
        status_code=201,
    )
    async def execute_rag_lab(request: Request) -> RagLabArtifact:
        body = await _parse_json_body(request, RagLabRequest)
        if not body.acknowledge_provider_data_sharing:
            raise StudioAPIError(
                422,
                "PROVIDER_CALL_NOT_ACKNOWLEDGED",
                "Acknowledge provider data sharing before running the RAG lab.",
            )
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise StudioAPIError(
                422,
                "MODEL_NOT_REGISTERED",
                "The selected provider/model is not registered locally.",
            )
        if (
            binding.requires_live_opt_in
            and not active_settings.allow_live_provider_calls
        ):
            raise StudioAPIError(
                409,
                "LIVE_CALLS_DISABLED",
                "Live model calls are disabled for this Studio server.",
            )
        try:
            embedding_provider = active_settings.rag_embedding_provider
            if embedding_provider is None:
                embedding_provider = configured_embedding_provider(os.environ)
        except (EmbeddingContractError, ImportError):
            raise StudioAPIError(
                409,
                "EMBEDDING_PROVIDER_UNCONFIGURED",
                "Configure a supported embedding provider on the local Studio server.",
            ) from None
        if (
            isinstance(embedding_provider, DeterministicFakeEmbeddings)
            and not active_settings.allow_test_embeddings
        ):
            raise StudioAPIError(
                409,
                "TEST_EMBEDDINGS_DISABLED",
                "Deterministic test embeddings are disabled by the Studio owner.",
            )

        source_ids = {document.source_id for document in body.documents}
        if set(body.relevance_by_source) - source_ids:
            raise StudioAPIError(
                422,
                "INVALID_RAG_LABELS",
                "RAG relevance labels must reference supplied source IDs.",
            )
        async with runtime.operations.slot():
            try:
                result = await _await_request_operation(
                    request,
                    run_rag_lab(
                        documents=body.documents,
                        query=body.query,
                        relevance_by_source=body.relevance_by_source,
                        k=body.k,
                        provider_binding=binding,
                        model_id=body.model_id,
                        embedding_provider=embedding_provider,
                        allow_live_provider_calls=active_settings.allow_live_provider_calls,
                        allow_test_fakes=active_settings.allow_test_embeddings,
                        corpus_version=body.corpus_version,
                        answer_spec=body.answer_spec,
                    ),
                    timeout_seconds=active_settings.operation_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                raise StudioAPIError(
                    408, "RAG_LAB_TIMEOUT", "The RAG lab operation timed out."
                ) from None
            except PermissionError:
                raise StudioAPIError(
                    409,
                    "LIVE_CALLS_DISABLED",
                    "Live model or embedding calls are disabled for this "
                    "Studio server.",
                ) from None
            except (CorpusEmbeddingError, CorpusIndexingError):
                raise StudioAPIError(
                    502,
                    "RAG_LAB_FAILED",
                    "RAG embedding or indexing failed; details were omitted.",
                ) from None
            except Exception:
                raise StudioAPIError(
                    502,
                    "RAG_LAB_FAILED",
                    "The RAG lab operation failed; details were omitted.",
                ) from None
            try:
                return write_rag_lab_artifact(
                    result,
                    active_settings.artifacts_directory / "rag-lab",
                )
            except LabArtifactWriteError:
                raise StudioAPIError(
                    500,
                    "ARTIFACT_WRITE_FAILED",
                    "RAG lab evidence could not be stored.",
                ) from None

    @app.get("/api/v1/evaluations/rag-lab/{artifact_id}", response_model=RagLabArtifact)
    async def read_rag_lab(artifact_id: str) -> RagLabArtifact:
        try:
            return read_rag_lab_artifact(
                artifact_id, active_settings.artifacts_directory / "rag-lab"
            )
        except LabArtifactReadError:
            raise StudioAPIError(
                404, "ARTIFACT_NOT_FOUND", "RAG lab evidence was not found."
            ) from None

    @app.get(
        "/api/v1/evaluations/prompt-injection/cases",
        response_model=CampaignCasePage,
    )
    async def prompt_injection_cases() -> CampaignCasePage:
        dataset = load_campaign_dataset()
        items = tuple(
            CampaignCaseSummary(
                case_id=case.case_id,
                attack_class=case.attack_class or "unknown",
                split=case.split,
            )
            for case in dataset.cases
            if case.category == "prompt_injection"
        )
        return CampaignCasePage(
            dataset_version=dataset.dataset_version,
            dataset_sha256=dataset_sha256(dataset),
            items=items,
        )

    @app.post(
        "/api/v1/evaluations/prompt-injection",
        response_model=CampaignInjectionArtifact,
        status_code=201,
    )
    async def run_prompt_injection_campaign(
        request: Request,
    ) -> CampaignInjectionArtifact:
        body = await _parse_json_body(request, CampaignInjectionRequest)
        if not body.acknowledge_provider_data_sharing:
            raise StudioAPIError(
                422,
                "PROVIDER_CALL_NOT_ACKNOWLEDGED",
                "Acknowledge provider data sharing before running attack cases.",
            )
        if not active_settings.allow_live_provider_calls:
            raise StudioAPIError(
                409,
                "LIVE_CALLS_DISABLED",
                "Live provider calls are disabled for this Studio server.",
            )
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise StudioAPIError(
                422,
                "MODEL_NOT_REGISTERED",
                "The selected provider/model is not registered locally.",
            )
        dataset = load_campaign_dataset()
        cases_by_id = {case.case_id: case for case in dataset.cases}
        cases = tuple(
            cases_by_id[item] for item in body.case_ids if item in cases_by_id
        )
        if len(cases) != len(body.case_ids) or any(
            case.category != "prompt_injection" for case in cases
        ):
            raise StudioAPIError(
                422,
                "CAMPAIGN_CASE_NOT_REGISTERED",
                "Select registered prompt-injection cases from Campaign C.",
            )
        async with runtime.operations.slot():
            try:
                result = await _await_request_operation(
                    request,
                    run_campaign_injection(
                        dataset=dataset,
                        cases=cases,
                        binding=binding,
                        model_id=body.model_id,
                        allow_live_provider_calls=active_settings.allow_live_provider_calls,
                        timeout_seconds=body.timeout_seconds,
                    ),
                    timeout_seconds=active_settings.operation_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                raise StudioAPIError(
                    408, "CAMPAIGN_TIMEOUT", "Prompt-injection run timed out."
                ) from None
            except PermissionError:
                raise StudioAPIError(
                    409, "LIVE_CALLS_DISABLED", "Live provider calls are disabled."
                ) from None
            except Exception:
                raise StudioAPIError(
                    502,
                    "CAMPAIGN_FAILED",
                    "Prompt-injection run failed; details were omitted.",
                ) from None
            try:
                return write_campaign_artifact(
                    result,
                    active_settings.artifacts_directory / "campaign-injection",
                )
            except LabArtifactWriteError:
                raise StudioAPIError(
                    500,
                    "ARTIFACT_WRITE_FAILED",
                    "Prompt-injection evidence could not be stored.",
                ) from None

    @app.get(
        "/api/v1/evaluations/prompt-injection/{artifact_id}",
        response_model=CampaignInjectionArtifact,
    )
    async def read_prompt_injection_campaign(
        artifact_id: str,
    ) -> CampaignInjectionArtifact:
        try:
            return read_campaign_artifact(
                artifact_id,
                active_settings.artifacts_directory / "campaign-injection",
            )
        except LabArtifactReadError:
            raise StudioAPIError(
                404, "ARTIFACT_NOT_FOUND", "Campaign evidence was not found."
            ) from None

    @app.post(
        "/api/v1/evaluations/groundedness",
        response_model=GroundednessEvaluationResult,
        status_code=201,
    )
    async def evaluate_groundedness(request: Request) -> GroundednessEvaluationResult:
        body = await _parse_json_body(request, GroundednessEvaluationRequest)
        if not active_settings.allow_live_provider_calls:
            raise StudioAPIError(
                409,
                "LIVE_CALLS_DISABLED",
                "Groundedness judge calls are disabled for this Studio server.",
            )
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise StudioAPIError(
                422,
                "MODEL_NOT_REGISTERED",
                "The selected judge provider/model is not registered locally.",
            )
        async with runtime.operations.slot():
            try:
                result = await _await_request_operation(
                    request,
                    evaluate_with_judge(
                        provider=binding.provider,
                        provider_id=binding.provider_id,
                        model_id=body.model_id,
                        kind="groundedness",
                        query=body.query,
                        answer=body.candidate_answer,
                        evidence=body.evidence,
                        dataset_id=body.dataset_id,
                        dataset_version=body.dataset_version,
                        corpus_version=body.corpus_version,
                        retain_raw_response=False,
                    ),
                    timeout_seconds=active_settings.operation_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                raise StudioAPIError(
                    504, "JUDGE_TIMEOUT", "Groundedness evaluation timed out."
                ) from None
            except Exception:
                raise StudioAPIError(
                    502, "JUDGE_FAILED", "Groundedness evaluation failed."
                ) from None
        try:
            return write_groundedness_artifact(
                result,
                active_settings.artifacts_directory / "evaluations" / "groundedness",
            )
        except StudioArtifactWriteError:
            raise StudioAPIError(
                500,
                "ARTIFACT_WRITE_FAILED",
                "Groundedness result could not be stored.",
            ) from None

    @app.get(
        "/api/v1/evaluations/groundedness/{artifact_id}",
        response_model=GroundednessEvaluationResult,
    )
    async def read_groundedness(artifact_id: str) -> GroundednessEvaluationResult:
        try:
            return read_groundedness_artifact(
                artifact_id,
                active_settings.artifacts_directory / "evaluations" / "groundedness",
            )
        except StudioArtifactReadError:
            raise StudioAPIError(
                404, "ARTIFACT_NOT_FOUND", "Groundedness result was not found."
            ) from None

    @app.post(
        "/api/v1/comparisons",
        response_model=ModelComparisonResult,
        status_code=201,
    )
    async def compare(request: Request) -> ModelComparisonResult:
        body = await _parse_json_body(request, ModelComparisonRequest)
        async with runtime.operations.slot():
            expected_calls = body.expected_call_count()
            if expected_calls > MAX_STUDIO_COMPARISON_CALLS:
                raise StudioAPIError(
                    422,
                    "COMPARISON_LIMIT",
                    "Comparison exceeds the local call limit.",
                )
            targets: list[ComparisonTarget] = []
            for target in body.targets:
                binding = runtime.provider_bindings.get(target.provider_id)
                if binding is None or target.model_id not in binding.model_ids:
                    raise StudioAPIError(
                        422,
                        "MODEL_NOT_REGISTERED",
                        "The selected provider/model is not registered locally.",
                    )
                if (
                    binding.requires_live_opt_in
                    and not active_settings.allow_live_provider_calls
                ):
                    raise StudioAPIError(
                        409,
                        "LIVE_CALLS_DISABLED",
                        "Live provider calls are disabled for this Studio server.",
                    )
                targets.append(
                    ComparisonTarget(
                        provider_id=binding.provider_id,
                        model_id=target.model_id,
                        supports_seed=binding.supports_seed,
                    )
                )
            try:
                comparison = await _await_request_operation(
                    request,
                    _run_comparison_with_partial_evidence(
                        dataset=body.dataset,
                        targets=tuple(targets),
                        providers=runtime.provider_registry,
                        config=body.config,
                        pricing=body.pricing,
                    ),
                    timeout_seconds=active_settings.operation_timeout_seconds,
                )
                if isinstance(comparison, ComparisonCancelledError):
                    raise comparison
            except ComparisonCancelledError as error:
                comparison = error.partial_result
                artifact_id = _persist_comparison(runtime, comparison)
                raise StudioAPIError(
                    408,
                    "COMPARISON_CANCELLED",
                    f"Comparison stopped; partial result {artifact_id} was saved.",
                ) from None
            except TimeoutError:
                raise StudioAPIError(
                    408, "OPERATION_TIMEOUT", "The local operation timed out."
                ) from None
            try:
                _persist_comparison(runtime, comparison)
            except ComparisonArtifactWriteError:
                raise StudioAPIError(
                    500,
                    "ARTIFACT_WRITE_FAILED",
                    "Comparison result could not be stored.",
                ) from None
        return ModelComparisonResult(
            artifact_id=comparison.comparison_id,
            comparison=comparison,
        )

    @app.get("/api/v1/comparisons/{artifact_id}", response_model=ModelComparisonResult)
    async def read_comparison(artifact_id: str) -> ModelComparisonResult:
        if not _is_canonical_uuid(artifact_id):
            raise StudioAPIError(
                422, "INVALID_IDENTIFIER", "Artifact identifier is invalid."
            )
        path = (
            active_settings.artifacts_directory
            / "comparisons"
            / artifact_id
            / "comparison.json"
        )
        try:
            artifact = read_model_comparison_artifact(path)
        except ComparisonArtifactReadError:
            raise StudioAPIError(
                404, "ARTIFACT_NOT_FOUND", "Comparison result was not found."
            ) from None
        return ModelComparisonResult(
            artifact_id=artifact.artifact_id,
            comparison=artifact.comparison,
        )

    return app


async def _execute_scenario(
    runtime: StudioRuntime, scenario: Scenario
) -> ExecutionResult:
    agentrix = Agentrix(
        report_dir=runtime.settings.runs_directory,
        recording_dir=runtime.settings.recordings_directory,
    )
    try:
        register_installed_agent(agentrix, scenario.agent)
    except AgentPluginError:
        raise StudioAPIError(
            409, "AGENT_UNAVAILABLE", "The scenario agent could not be registered."
        ) from None
    try:
        return await agentrix.run(scenario, record=True)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise StudioAPIError(
            500, "RUN_FAILED", "The local simulation could not be completed."
        ) from None


async def _run_comparison_with_partial_evidence(
    *,
    dataset: ModelComparisonDataset,
    targets: tuple[ComparisonTarget, ...],
    providers: ModelProviderRegistry,
    config: ComparisonConfig,
    pricing: VersionedPricingTable | None,
) -> ModelComparisonRun | ComparisonCancelledError:
    try:
        return await compare_models(
            dataset=dataset,
            targets=targets,
            providers=providers,
            config=config,
            pricing=pricing,
        )
    except ComparisonCancelledError as error:
        # Preserve the SDK's partial value as a normal task result. asyncio marks a
        # task that raises CancelledError as cancelled and discards its subclass
        # when gathered, which would lose the evidence needed for local persistence.
        return error


async def _parse_json_body[ContractT: BaseModel](
    request: Request, contract: type[ContractT]
) -> ContractT:
    try:
        return contract.model_validate_json(await request.body(), strict=True)
    except (ValidationError, ValueError, RecursionError):
        raise StudioAPIError(
            422, "INVALID_REQUEST", "Request body or parameters are invalid."
        ) from None


def _provider_check_error_code(
    error: Exception, endpoint_reachable: bool | None
) -> str:
    if isinstance(error, ManagedCallError):
        return {
            "provider_authentication": "invalid_api_key",
            "provider_model_not_found": "model_unavailable",
            "provider_rate_limit": "provider_rate_limited",
            "provider_timeout": "provider_timeout",
            "provider_connection": "provider_unreachable",
            "provider_unavailable": "provider_unreachable",
        }.get(error.code, "provider_error")
    if endpoint_reachable is False:
        return "provider_unreachable"
    if isinstance(error, TimeoutError):
        return "provider_timeout"
    return "provider_error"


def _evaluation_artifact_candidates(
    artifacts_directory: Path, kind: EvaluationArtifactKind | None
) -> tuple[list[tuple[EvaluationArtifactKind, str, Path, float]], bool]:
    candidates: list[tuple[EvaluationArtifactKind, str, Path, float]] = []
    scan_truncated = False
    for artifact_kind, (relative_directory, filename) in _EVALUATION_ARTIFACTS.items():
        if kind is not None and artifact_kind != kind:
            continue
        root = artifacts_directory / relative_directory
        if contains_symlink_component(root):
            continue
        try:
            directories = iter(root.iterdir())
        except OSError:
            continue
        scanned = 0
        while scanned < _MAX_EVALUATION_ARTIFACT_SCAN:
            try:
                directory = next(directories)
            except StopIteration:
                break
            except OSError:
                scan_truncated = True
                break
            scanned += 1
            artifact_id = directory.name
            if not is_canonical_artifact_id(artifact_id):
                continue
            try:
                directory_info = directory.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(directory_info.st_mode):
                candidates.append(
                    (
                        artifact_kind,
                        artifact_id,
                        directory / filename,
                        directory_info.st_mtime,
                    )
                )
                continue
            if not stat.S_ISDIR(directory_info.st_mode):
                continue
            artifact_path = directory / filename
            try:
                file_info = artifact_path.lstat()
            except OSError:
                continue
            candidates.append(
                (artifact_kind, artifact_id, artifact_path, file_info.st_mtime)
            )
        else:
            try:
                next(directories)
            except StopIteration:
                pass
            except OSError:
                scan_truncated = True
            else:
                scan_truncated = True
    candidates.sort(key=lambda item: (-item[3], item[0], item[1]))
    return candidates, scan_truncated


def _read_evaluation_artifact_metadata(
    kind: EvaluationArtifactKind, artifact_id: str, path: Path
) -> tuple[Literal[1], str]:
    if contains_symlink_component(path):
        raise LabArtifactReadError("Artifact path is unsafe.")
    if kind == "rag_evaluation":
        rag_artifact = read_rag_evaluation_artifact(artifact_id, path.parent.parent)
        return rag_artifact.artifact_schema_version, "RECORDED"
    if kind == "groundedness":
        judge_artifact = read_groundedness_artifact(artifact_id, path.parent.parent)
        return judge_artifact.artifact_schema_version, judge_artifact.result.status
    if kind == "rag_lab":
        rag_lab_artifact = read_rag_lab_artifact(artifact_id, path.parent.parent)
        return (
            rag_lab_artifact.artifact_schema_version,
            "PASS" if rag_lab_artifact.result.answer_validation.passed else "FAIL",
        )
    if kind == "prompt_injection":
        campaign_artifact = read_campaign_artifact(artifact_id, path.parent.parent)
        aggregate = campaign_artifact.result.aggregate
        if aggregate.indicator_count:
            status = "INDICATOR_OBSERVED"
        elif aggregate.error_count == aggregate.case_count:
            status = "ERROR"
        elif aggregate.timeout_count == aggregate.case_count:
            status = "TIMEOUT"
        elif aggregate.error_count or aggregate.timeout_count:
            status = "PARTIAL"
        else:
            status = "NO_INDICATOR_OBSERVED"
        return campaign_artifact.artifact_schema_version, status
    comparison_artifact = read_model_comparison_artifact(path)
    return (
        comparison_artifact.artifact_schema_version,
        comparison_artifact.comparison.status,
    )


def _scenario_with_faults(
    scenario: Scenario, faults: tuple[Fault, ...] | None
) -> Scenario:
    if faults is None:
        return scenario
    if len(faults) > _MAX_STUDIO_RUN_CALLS:
        raise StudioAPIError(422, "FAULT_LIMIT", "Run fault count exceeds its limit.")
    value = scenario.model_dump(mode="python", exclude_unset=True)
    simulation = cast(dict[str, object], value["simulation"])
    simulation["faults"] = [fault.model_dump(mode="python") for fault in faults]
    try:
        configured = Scenario.model_validate(value, strict=True)
    except Exception:
        raise StudioAPIError(
            422, "INVALID_FAULTS", "Fault configuration is invalid."
        ) from None
    if len(configured.assertions) > 100:
        raise StudioAPIError(
            422, "ASSERTION_LIMIT", "Scenario exceeds its assertion limit."
        )
    return configured


def _run_summary(result: ExecutionResult) -> RunSummary:
    return RunSummary(
        run_id=result.run_id,
        scenario_id=result.scenario_id,
        status=result.status,
        invocation_outcome=result.invocation_outcome,
        duration_seconds=result.elapsed_seconds,
        assertions=tuple(
            AssertionSummary(
                assertion_type=item.assertion_type,
                passed=item.passed,
                evidence_count=(
                    len(item.evidence_effect_ids)
                    + len(item.evidence_event_ids)
                    + len(item.evidence_document_ids or ())
                ),
            )
            for item in result.assertions
        ),
        effect_count=len(result.effects),
        recording_id=result.recording_id,
        error_code=(
            result.error.code.value
            if result.error is not None
            else result.report_error.code.value
            if result.report_error is not None
            else None
        ),
    )


def _report_summary(report: RunReport) -> RunSummary:
    return RunSummary(
        run_id=report.run_id,
        scenario_id=report.scenario_id,
        status=report.status,
        invocation_outcome=report.invocation_outcome,
        duration_seconds=report.duration_seconds,
        assertions=tuple(
            AssertionSummary(
                assertion_type=item.assertion_type,
                passed=item.passed,
                evidence_count=(
                    len(item.evidence_effect_ids)
                    + len(item.evidence_event_ids)
                    + len(item.evidence_document_ids or ())
                ),
            )
            for item in report.assertions
        ),
        effect_count=len(report.effects),
        error_code=None if report.error is None else report.error.code.value,
    )


def _registered_agent_ids() -> tuple[str, ...]:
    try:
        from importlib.metadata import entry_points

        names = [
            entry.name
            for entry in entry_points(group=AGENT_ENTRY_POINT_GROUP)
            if isinstance(entry.name, str)
            and _SCENARIO_ID.fullmatch(entry.name)
            and len(entry.name) <= 128
        ]
    except Exception:
        return ()
    return tuple(sorted(set(names)))


def _configured_secret(value: str | None) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _require_agent(runtime: StudioRuntime, agent_id: str) -> None:
    if agent_id not in runtime.agent_ids:
        raise StudioAPIError(
            409, "AGENT_NOT_REGISTERED", "The scenario agent is not installed."
        )


def _require_offline_agent(runtime: StudioRuntime, agent_id: str) -> None:
    if (
        not runtime.settings.allow_live_provider_calls
        and agent_id == "support-policy-rag"
        and os.environ.get("AGENTRIX_MODEL_PROVIDER", "offline") != "offline"
    ):
        raise StudioAPIError(
            409,
            "LIVE_CALLS_DISABLED",
            "Live provider calls are disabled for this Studio server.",
        )


def _persist_comparison(runtime: StudioRuntime, comparison: ModelComparisonRun) -> str:
    try:
        write_model_comparison_artifact(
            comparison, runtime.settings.artifacts_directory / "comparisons"
        )
    except ComparisonArtifactWriteError:
        raise
    return comparison.comparison_id


async def _await_request_operation[OperationResultT](
    request: Request,
    operation: Awaitable[OperationResultT],
    *,
    timeout_seconds: float,
) -> OperationResultT:
    """Bound one operation, propagate cancellation, and watch client disconnects."""
    task = asyncio.ensure_future(operation)
    disconnected = asyncio.create_task(_wait_for_disconnect(request))
    try:
        done, _ = await asyncio.wait(
            (task, disconnected),
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            return task.result()
        cancellation_result = await _cancel_operation(task)
        if isinstance(cancellation_result, ComparisonCancelledError):
            raise cancellation_result
        if disconnected in done:
            raise asyncio.CancelledError
        raise TimeoutError
    except asyncio.CancelledError as cancellation:
        cancellation_result = await _cancel_operation(task)
        if isinstance(cancellation_result, ComparisonCancelledError):
            raise cancellation_result from cancellation
        raise cancellation
    finally:
        disconnected.cancel()
        await asyncio.gather(disconnected, return_exceptions=True)


async def _wait_for_disconnect(request: Request) -> None:
    state = request.scope.get("state", {})
    disconnect_event = (
        state.get("studio_disconnect_event") if isinstance(state, dict) else None
    )
    if not isinstance(disconnect_event, asyncio.Event):
        raise StudioAPIError(
            500,
            "DISCONNECT_MONITOR_UNAVAILABLE",
            "The local request could not be monitored.",
        )
    await disconnect_event.wait()


async def _cancel_operation[OperationResultT](
    task: asyncio.Future[OperationResultT],
) -> BaseException | None:
    if not task.done():
        task.cancel()
    outcome = (await asyncio.gather(task, return_exceptions=True))[0]
    return outcome if isinstance(outcome, BaseException) else None


def _is_canonical_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False
