"""HTTP routes for persisted, owner-scoped evaluation datasets and generation."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Literal, TypeVar, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, field_validator

from agentrix.studio.contracts import StudioContract
from agentrix.studio.evaluation_contracts import (
    DatasetCreate,
    DatasetVersionCreate,
    EvaluationJobCreate,
    JudgeCreate,
    PairwiseCreate,
    RagJudgeCreate,
    RubricCreate,
)
from agentrix.studio.evaluation_import import (
    MAX_IMPORT_BYTES,
    EvaluationImportError,
    parse_evaluation_dataset,
)
from agentrix.studio.evaluation_lab import (
    EvaluationLabError,
    cancel_job,
    claim_replacement,
    compare_jobs,
    create_dataset,
    create_dataset_version,
    create_job,
    create_judge_record,
    create_pairwise_record,
    create_rag_judge,
    create_rubric,
    create_rubric_version,
    dataset_action,
    dataset_versions,
    execute_job,
    export_job,
    fail_job_task,
    get_comparison,
    get_dataset,
    get_dataset_version,
    get_job,
    get_judge,
    get_pairwise,
    get_rag_judge,
    list_comparisons,
    list_datasets,
    list_jobs,
    list_judges,
    list_pairwise,
    list_rag_judges,
    list_rubrics,
    rubric_versions,
    run_judge,
    run_pairwise,
    run_rag_judge,
)

T = TypeVar("T")


class DatasetImportRequest(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)
    format: Literal["csv", "jsonl"]
    content: str

    @field_validator("content")
    @classmethod
    def content_is_bounded(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_IMPORT_BYTES:
            raise ValueError("content exceeds import limit")
        return value


def evaluation_router(runtime: Any, database_url: str | None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/evaluation-lab")
    dsn = cast(str, database_url)
    active: dict[str, asyncio.Task[Any]] = {}
    tasks: set[asyncio.Task[Any]] = set()
    concurrency = asyncio.Semaphore(4)
    provider_call_semaphore = asyncio.Semaphore(4)

    def ensure_capacity() -> None:
        if len(tasks) >= 4:
            raise HTTPException(429, "EVALUATION_CAPACITY_REACHED")

    def dispatch(key: str, work: Any, *, on_error: Any = None) -> None:
        if key in active:
            work.close()
            raise HTTPException(409, "EVALUATION_TASK_ALREADY_ACTIVE")
        try:
            ensure_capacity()
        except HTTPException:
            work.close()
            raise

        async def bounded() -> None:
            async with concurrency:
                try:
                    await work
                except Exception:
                    if on_error is not None:
                        await on_error()
                    else:
                        raise

        task = asyncio.create_task(bounded())
        active[key] = task
        tasks.add(task)

        def done(completed: asyncio.Task[Any]) -> None:
            tasks.discard(completed)
            active.pop(key, None)
            if completed.cancelled():
                close = getattr(work, "close", None)
                if close is not None:
                    close()
            elif completed.exception() is not None:
                logging.getLogger(__name__).error("evaluation_task_failed key=%s", key)

        task.add_done_callback(done)

    async def shutdown() -> None:
        pending = tuple(tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    router.add_event_handler("shutdown", shutdown)

    def owner(request: Request) -> UUID:
        value = getattr(request.state, "rag_owner_id", None)
        if not isinstance(value, UUID) or database_url is None:
            raise HTTPException(503, "EVALUATION_LAB_UNCONFIGURED")
        return value

    async def call(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        try:
            return cast(T, await asyncio.to_thread(fn, *args, **kwargs))
        except EvaluationLabError as error:
            status = 404 if error.code.endswith("NOT_FOUND") else 409
            if error.code.endswith("UNAVAILABLE") or error.code == "RECOVERY_FAILED":
                status = 503
            raise HTTPException(status, error.code) from None

    @router.get("/datasets")
    async def datasets(request: Request) -> dict[str, Any]:
        return {"items": await call(list_datasets, dsn, owner(request))}

    @router.post("/datasets", status_code=201)
    async def dataset_create(body: DatasetCreate, request: Request) -> dict[str, Any]:
        return await call(
            create_dataset,
            dsn,
            owner(request),
            body.name,
            body.description,
            [item.model_dump(mode="json") for item in body.cases],
        )

    @router.post("/datasets/import", status_code=201)
    async def dataset_import(
        body: DatasetImportRequest, request: Request
    ) -> dict[str, Any]:
        try:
            cases = parse_evaluation_dataset(body.content, body.format)
        except EvaluationImportError as error:
            raise HTTPException(422, str(error)) from None
        return await call(
            create_dataset,
            dsn,
            owner(request),
            body.name,
            body.description,
            cases,
        )

    @router.get("/datasets/{dataset_id}")
    async def dataset_detail(dataset_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_dataset, dsn, owner(request), dataset_id)

    @router.get("/datasets/{dataset_id}/versions")
    async def dataset_history(dataset_id: UUID, request: Request) -> dict[str, Any]:
        return {"items": await call(dataset_versions, dsn, owner(request), dataset_id)}

    @router.get("/datasets/{dataset_id}/versions/{version}")
    async def dataset_version_detail(
        dataset_id: UUID, version: int, request: Request
    ) -> dict[str, Any]:
        return await call(get_dataset_version, dsn, owner(request), dataset_id, version)

    @router.post("/datasets/{dataset_id}/versions", status_code=201)
    async def dataset_version(
        dataset_id: UUID, body: DatasetVersionCreate, request: Request
    ) -> dict[str, Any]:
        return await call(
            create_dataset_version,
            dsn,
            owner(request),
            dataset_id,
            [item.model_dump(mode="json") for item in body.cases],
        )

    @router.post("/datasets/{dataset_id}/archive", status_code=204)
    async def dataset_archive(dataset_id: UUID, request: Request) -> Response:
        await call(dataset_action, dsn, owner(request), dataset_id, archive=True)
        return Response(status_code=204)

    @router.delete("/datasets/{dataset_id}", status_code=204)
    async def dataset_delete(dataset_id: UUID, request: Request) -> Response:
        await call(dataset_action, dsn, owner(request), dataset_id, archive=False)
        return Response(status_code=204)

    @router.get("/jobs")
    async def jobs(request: Request) -> dict[str, Any]:
        return {"items": await call(list_jobs, dsn, owner(request))}

    @router.get("/rubrics")
    async def rubrics(request: Request) -> dict[str, Any]:
        return {"items": await call(list_rubrics, dsn, owner(request))}

    @router.post("/rubrics", status_code=201)
    async def rubric_create(body: RubricCreate, request: Request) -> dict[str, Any]:
        return await call(
            create_rubric,
            dsn,
            owner(request),
            body.name,
            body.model_dump(mode="json", exclude={"name"}),
        )

    @router.post("/rubrics/{rubric_id}/versions", status_code=201)
    async def rubric_version_create(
        rubric_id: UUID, body: RubricCreate, request: Request
    ) -> dict[str, Any]:
        return await call(
            create_rubric_version,
            dsn,
            owner(request),
            rubric_id,
            body.name,
            body.model_dump(mode="json", exclude={"name"}),
        )

    @router.get("/rubrics/{rubric_id}/versions")
    async def rubric_versions_list(rubric_id: UUID, request: Request) -> dict[str, Any]:
        return {"items": await call(rubric_versions, dsn, owner(request), rubric_id)}

    @router.post("/judges", status_code=201)
    async def judge_create(body: JudgeCreate, request: Request) -> dict[str, Any]:
        if body.acknowledge_provider_data_sharing is not True:
            raise HTTPException(400, "PROVIDER_SHARING_ACKNOWLEDGEMENT_REQUIRED")
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        who = owner(request)
        ensure_capacity()
        judge_id: UUID = await call(
            create_judge_record,
            dsn,
            who,
            UUID(body.job_id),
            UUID(body.rubric_id),
            body.rubric_version,
            body.model_dump(mode="json", exclude={"acknowledge_provider_data_sharing"}),
        )
        dispatch(str(judge_id), run_judge(dsn, who, judge_id, binding.provider))
        return await call(get_judge, dsn, who, judge_id)

    @router.get("/judges/rag")
    async def rag_judge_history(request: Request) -> dict[str, Any]:
        return {"items": await call(list_rag_judges, dsn, owner(request))}

    @router.post("/judges/rag", status_code=201)
    async def rag_judge_create(
        body: RagJudgeCreate, request: Request
    ) -> dict[str, Any]:
        if body.acknowledge_provider_data_sharing is not True:
            raise HTTPException(400, "PROVIDER_SHARING_ACKNOWLEDGEMENT_REQUIRED")
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        who = owner(request)
        ensure_capacity()
        judge_id: UUID = await call(
            create_rag_judge,
            dsn,
            who,
            UUID(body.run_id),
            UUID(body.rubric_id),
            body.rubric_version,
            body.model_dump(
                mode="json",
                exclude={"acknowledge_provider_data_sharing"},
            ),
        )
        record: dict[str, Any] = await call(get_rag_judge, dsn, who, judge_id)
        dispatch(
            str(judge_id),
            run_rag_judge(dsn, who, judge_id, record["rag_run"], binding.provider),
        )
        return record

    @router.get("/judges/rag/{judge_id}")
    async def rag_judge_detail(judge_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_rag_judge, dsn, owner(request), judge_id)

    @router.get("/judges/{judge_id}")
    async def judge_detail(judge_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_judge, dsn, owner(request), judge_id)

    @router.get("/judges")
    async def judges(request: Request) -> dict[str, Any]:
        return {"items": await call(list_judges, dsn, owner(request))}

    @router.get("/pairwise")
    async def pairwise_history(request: Request) -> dict[str, Any]:
        return {"items": await call(list_pairwise, dsn, owner(request))}

    @router.post("/pairwise", status_code=201)
    async def pairwise_create(body: PairwiseCreate, request: Request) -> dict[str, Any]:
        if body.acknowledge_provider_data_sharing is not True:
            raise HTTPException(400, "PROVIDER_SHARING_ACKNOWLEDGEMENT_REQUIRED")
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        config = body.model_dump(
            mode="json",
            exclude={
                "acknowledge_provider_data_sharing",
            },
        )
        ensure_capacity()
        pairwise_id: UUID = await call(
            create_pairwise_record,
            dsn,
            owner(request),
            UUID(body.job_a_id),
            UUID(body.job_b_id),
            UUID(body.rubric_id),
            body.rubric_version,
            config,
        )
        dispatch(
            str(pairwise_id),
            run_pairwise(
                dsn,
                owner(request),
                pairwise_id,
                UUID(body.rubric_id),
                body.rubric_version,
                binding.provider,
            ),
        )
        return await call(get_pairwise, dsn, owner(request), pairwise_id)

    @router.get("/pairwise/{pairwise_id}")
    async def pairwise_detail(pairwise_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_pairwise, dsn, owner(request), pairwise_id)

    @router.post("/jobs", status_code=201)
    async def job_create(body: EvaluationJobCreate, request: Request) -> dict[str, Any]:
        if body.acknowledge_provider_data_sharing is not True:
            raise HTTPException(400, "PROVIDER_SHARING_ACKNOWLEDGEMENT_REQUIRED")
        binding = runtime.provider_bindings.get(body.provider_id)
        if binding is None or body.model_id not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        who = owner(request)
        ensure_capacity()
        config = body.model_dump(
            mode="json",
            exclude={
                "dataset_id",
                "dataset_version",
                "acknowledge_provider_data_sharing",
            },
        )
        initial: dict[str, Any] = await call(
            create_job, dsn, who, UUID(body.dataset_id), body.dataset_version, config
        )
        dispatch(
            initial["job_id"],
            execute_job(
                dsn,
                who,
                UUID(initial["job_id"]),
                binding.provider,
                provider_call_semaphore=provider_call_semaphore,
            ),
            on_error=lambda: call(fail_job_task, dsn, who, UUID(initial["job_id"])),
        )
        return initial

    @router.get("/jobs/{job_id}")
    async def job_detail(job_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_job, dsn, owner(request), job_id)

    @router.get("/jobs/{job_id}/export")
    async def job_export(job_id: UUID, request: Request) -> dict[str, Any]:
        return await call(export_job, dsn, owner(request), job_id)

    @router.post("/compare")
    async def compare(body: dict[str, list[UUID]], request: Request) -> dict[str, Any]:
        ids = body.get("job_ids", [])
        if len(ids) < 2 or len(ids) > 8 or len(set(ids)) != len(ids):
            raise HTTPException(422, "INVALID_REQUEST")
        return await call(compare_jobs, dsn, owner(request), ids)

    @router.get("/compare")
    async def compare_history(request: Request) -> dict[str, Any]:
        return {"items": await call(list_comparisons, dsn, owner(request))}

    @router.get("/compare/{comparison_id}")
    async def compare_detail(comparison_id: UUID, request: Request) -> dict[str, Any]:
        return await call(get_comparison, dsn, owner(request), comparison_id)

    @router.post("/jobs/{job_id}/cancel")
    async def job_cancel(job_id: UUID, request: Request) -> dict[str, Any]:
        # Persist cancellation before stopping tasks so no later case can be claimed.
        job: dict[str, Any] = await call(get_job, dsn, owner(request), job_id)
        running = active.get(str(job_id))
        if running is not None:
            await call(cancel_job, dsn, owner(request), job_id)
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            job = await call(get_job, dsn, owner(request), job_id)
            return job
        if job["status"] != "QUEUED":
            raise HTTPException(409, "JOB_NOT_QUEUED")
        await call(cancel_job, dsn, owner(request), job_id)
        return await call(get_job, dsn, owner(request), job_id)

    @router.post("/jobs/{job_id}/resume")
    async def job_resume(job_id: UUID, request: Request) -> dict[str, Any]:
        job: dict[str, Any] = await call(get_job, dsn, owner(request), job_id)
        if job["status"] not in {"QUEUED", "OUTCOME_UNKNOWN", "CANCELLED"} or not any(
            item["status"] == "QUEUED" for item in job["cases"]
        ):
            raise HTTPException(409, "JOB_NOT_RESUMABLE")
        config = job["config"]
        binding = runtime.provider_bindings.get(config["provider_id"])
        if binding is None or config["model_id"] not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        if str(job_id) in active:
            raise HTTPException(409, "EVALUATION_TASK_ALREADY_ACTIVE")
        dispatch(
            str(job_id),
            execute_job(
                dsn,
                owner(request),
                job_id,
                binding.provider,
                provider_call_semaphore=provider_call_semaphore,
            ),
            on_error=lambda: call(fail_job_task, dsn, owner(request), job_id),
        )
        return await call(get_job, dsn, owner(request), job_id)

    @router.post("/jobs/{job_id}/replace")
    async def job_replace(
        job_id: UUID, body: dict[str, str], request: Request
    ) -> dict[str, Any]:
        case_id = body.get("case_id", "")
        if len(case_id) > 128:
            raise HTTPException(422, "INVALID_REQUEST")
        job: dict[str, Any] = await call(get_job, dsn, owner(request), job_id)
        if job["status"] not in {"OUTCOME_UNKNOWN", "CANCELLED"}:
            raise HTTPException(409, "JOB_NOT_REPLACEABLE")
        config = job["config"]
        binding = runtime.provider_bindings.get(config["provider_id"])
        if binding is None or config["model_id"] not in binding.model_ids:
            raise HTTPException(409, "PROVIDER_MODEL_UNAVAILABLE")
        if (
            not runtime.settings.allow_live_provider_calls
            and binding.requires_live_opt_in
        ):
            raise HTTPException(409, "LIVE_PROVIDER_CALLS_DISABLED")
        if str(job_id) in active:
            raise HTTPException(409, "EVALUATION_TASK_ALREADY_ACTIVE")
        ensure_capacity()
        await call(claim_replacement, dsn, owner(request), job_id, case_id)
        job = await call(get_job, dsn, owner(request), job_id)
        dispatch(
            str(job_id),
            execute_job(
                dsn,
                owner(request),
                job_id,
                binding.provider,
                provider_call_semaphore=provider_call_semaphore,
            ),
            on_error=lambda: call(fail_job_task, dsn, owner(request), job_id),
        )
        return job

    return router
