"""Owner-scoped PostgreSQL storage and fail-closed execution for Evaluation Lab."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import math
import time
from statistics import mean, pstdev
from typing import Any, cast
from uuid import UUID, uuid4

from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from agentrix.studio.evaluation_schema import (
    SchemaDefinitionError,
    SchemaViolation,
    validate_instance,
)
from agentrix.studio.persistent_rag import (
    PersistentRagError,
)
from agentrix.studio.persistent_rag import (
    get_run as get_persistent_rag_run,
)


class EvaluationLabError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


MAX_JUDGE_OBSERVATIONS = 20
MAX_JUDGE_RESULT_BYTES = 1_048_576
MAX_JUDGE_RESPONSE_BYTES = 16_384
MAX_PAIRWISE_OBSERVATIONS = 20
_STABLE_JUDGE_SOURCE_STATUSES = {"COMPLETED", "FAILED"}
_UNSTABLE_JUDGE_CASE_STATUSES = {"QUEUED", "RUNNING", "OUTCOME_UNKNOWN"}


def _connect(dsn: str) -> Any:
    try:
        psycopg = importlib.import_module("psycopg")
    except ImportError:
        raise EvaluationLabError("DATABASE_UNAVAILABLE") from None
    connection = psycopg.connect(dsn, connect_timeout=5)
    connection.execute("SELECT set_config('statement_timeout','10000ms',true)")
    connection.execute("SELECT set_config('lock_timeout','2000ms',true)")
    return connection


def _json(value: Any) -> Any:
    psycopg = importlib.import_module("psycopg")
    return psycopg.types.json.Jsonb(value)


def _bounded_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        payload = json.dumps(
            cases, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    except (ValueError, TypeError):
        raise EvaluationLabError("INVALID_DATASET_JSON") from None
    if len(payload.encode("utf-8")) > 900_000:
        raise EvaluationLabError("DATASET_TOO_LARGE")
    return cast(list[dict[str, Any]], json.loads(payload))


def _fingerprint(cases: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(
            cases,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def create_dataset(
    dsn: str, owner: UUID, name: str, description: str, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    cases = _bounded_cases(cases)
    dataset_id = uuid4()
    fingerprint = _fingerprint(cases)
    try:
        with _connect(dsn) as db:
            db.execute(
                "INSERT INTO "
                "agentrix_eval_datasets(owner_id,dataset_id,name,description) "
                "VALUES(%s,%s,%s,%s)",
                (owner, dataset_id, name.strip(), description),
            )
            row = db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_dataset_versions(owner_id,dataset_id,version,fin",
                        "gerprint,cases) VALUES(%s,%s,1,%s,%s) RETURNING created_at",
                    )
                ),
                (owner, dataset_id, fingerprint, _json(cases)),
            ).fetchone()
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("DATASET_CREATE_FAILED") from None
    return {
        "dataset_id": str(dataset_id),
        "name": name.strip(),
        "description": description,
        "version": 1,
        "fingerprint": fingerprint,
        "archived": False,
        "cases": cases,
        "created_at": row[0],
    }


def list_datasets(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "".join(
                    (
                        "SELECT ",
                        "d.dataset_id,d.name,d.description,d.current_version,v.fingerpr",
                        "int,d.archived,d.created_at,d.updated_at,jsonb_array_length(v.",
                        "cases) FROM agentrix_eval_datasets d JOIN",
                        " agentrix_eval_dataset_versions v USING(owner_id,dataset_id)",
                        " WHERE d.owner_id=%s AND v.version=d.current_version ORDER BY",
                        " d.updated_at DESC LIMIT 100",
                    )
                ),
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("DATASET_LIST_FAILED") from None
    return [
        {
            "dataset_id": str(r[0]),
            "name": r[1],
            "description": r[2],
            "version": r[3],
            "fingerprint": r[4],
            "archived": r[5],
            "created_at": r[6],
            "updated_at": r[7],
            "case_count": r[8],
        }
        for r in rows
    ]


def get_dataset(dsn: str, owner: UUID, dataset_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "".join(
                    (
                        "SELECT ",
                        "d.dataset_id,d.name,d.description,d.current_version,v.fingerpr",
                        "int,d.archived,d.created_at,d.updated_at,v.cases FROM",
                        " agentrix_eval_datasets d JOIN agentrix_eval_dataset_versions",
                        " v USING(owner_id,dataset_id) WHERE d.owner_id=%s AND",
                        " d.dataset_id=%s AND v.version=d.current_version",
                    )
                ),
                (owner, dataset_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("DATASET_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("DATASET_NOT_FOUND")
    return {
        "dataset_id": str(row[0]),
        "name": row[1],
        "description": row[2],
        "version": row[3],
        "fingerprint": row[4],
        "archived": row[5],
        "created_at": row[6],
        "updated_at": row[7],
        "cases": row[8],
    }


def get_dataset_version(
    dsn: str, owner: UUID, dataset_id: UUID, version: int
) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT fingerprint,cases,created_at FROM "
                "agentrix_eval_dataset_versions WHERE owner_id=%s AND dataset_id=%s "
                "AND version=%s",
                (owner, dataset_id, version),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("DATASET_VERSION_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("DATASET_VERSION_NOT_FOUND")
    return {
        "dataset_id": str(dataset_id),
        "version": version,
        "fingerprint": row[0],
        "cases": row[1],
        "created_at": row[2],
    }


def create_dataset_version(
    dsn: str, owner: UUID, dataset_id: UUID, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    cases = _bounded_cases(cases)
    fingerprint = _fingerprint(cases)
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT current_version,archived FROM agentrix_eval_datasets WHERE "
                "owner_id=%s AND dataset_id=%s FOR UPDATE",
                (owner, dataset_id),
            ).fetchone()
            if row is None:
                raise EvaluationLabError("DATASET_NOT_FOUND")
            if row[1]:
                raise EvaluationLabError("DATASET_ARCHIVED")
            version = row[0] + 1
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_dataset_versions(owner_id,dataset_id,version,fin",
                        "gerprint,cases) VALUES(%s,%s,%s,%s,%s)",
                    )
                ),
                (owner, dataset_id, version, fingerprint, _json(cases)),
            )
            db.execute(
                "UPDATE agentrix_eval_datasets SET "
                "current_version=%s,updated_at=clock_timestamp() WHERE owner_id=%s AND "
                "dataset_id=%s",
                (version, owner, dataset_id),
            )
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("DATASET_VERSION_CREATE_FAILED") from None
    return {
        "dataset_id": str(dataset_id),
        "version": version,
        "fingerprint": fingerprint,
        "cases": cases,
    }


def dataset_action(dsn: str, owner: UUID, dataset_id: UUID, *, archive: bool) -> None:
    try:
        with _connect(dsn) as db:
            if archive:
                row = db.execute(
                    "UPDATE agentrix_eval_datasets SET "
                    "archived=TRUE,updated_at=clock_timestamp() WHERE owner_id=%s AND "
                    "dataset_id=%s RETURNING dataset_id",
                    (owner, dataset_id),
                ).fetchone()
            else:
                row = db.execute(
                    "DELETE FROM agentrix_eval_datasets WHERE owner_id=%s AND "
                    "dataset_id=%s RETURNING dataset_id",
                    (owner, dataset_id),
                ).fetchone()
    except Exception:
        raise EvaluationLabError("DATASET_UPDATE_FAILED") from None
    if row is None:
        raise EvaluationLabError("DATASET_NOT_FOUND")


def cancel_job(dsn: str, owner: UUID, job_id: UUID) -> None:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "UPDATE agentrix_eval_jobs SET "
                "status='CANCELLED',updated_at=clock_timestamp() WHERE owner_id=%s AND "
                "job_id=%s AND status IN ('QUEUED','RUNNING') RETURNING job_id",
                (owner, job_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("JOB_CANCEL_FAILED") from None
    if row is None:
        raise EvaluationLabError("JOB_NOT_QUEUED")


def fail_job_task(dsn: str, owner: UUID, job_id: UUID) -> None:
    """Persist a sanitized task failure without retrying any claimed invocation."""
    try:
        with _connect(dsn) as db:
            db.execute(
                "".join(
                    (
                        "UPDATE agentrix_eval_job_cases SET ",
                        "status='OUTCOME_UNKNOWN',result=jsonb_build_object('error_code",
                        "','TASK_INTERRUPTED'),completed_at=clock_timestamp() WHERE",
                        " owner_id=%s AND job_id=%s AND status='RUNNING'",
                    )
                ),
                (owner, job_id),
            )
            db.execute(
                "".join(
                    (
                        "UPDATE agentrix_eval_case_attempts SET ",
                        "status='OUTCOME_UNKNOWN',result=jsonb_build_object('error_code",
                        "','TASK_INTERRUPTED'),completed_at=clock_timestamp() WHERE",
                        " owner_id=%s AND job_id=%s AND status='RUNNING'",
                    )
                ),
                (owner, job_id),
            )
            db.execute(
                "UPDATE agentrix_eval_jobs SET status=CASE WHEN status='CANCELLED' "
                "THEN 'CANCELLED' WHEN EXISTS(SELECT 1 FROM agentrix_eval_job_cases "
                "WHERE owner_id=%s AND job_id=%s AND status='OUTCOME_UNKNOWN') THEN "
                "'OUTCOME_UNKNOWN' ELSE 'QUEUED' "
                "".join(
                    (
                        "",
                        "END,summary=jsonb_build_object('error_code','TASK_INTERRUPTED'",
                        "),updated_at=clock_timestamp() WHERE owner_id=%s "
                        "AND job_id=%s",
                        " AND status IN ('RUNNING','CANCELLED','QUEUED')",
                    )
                ),
                (owner, job_id, owner, job_id),
            )
    except Exception:
        raise EvaluationLabError("JOB_TASK_FAILURE_PERSIST_FAILED") from None


def create_job(
    dsn: str, owner: UUID, dataset_id: UUID, version: int, config: dict[str, Any]
) -> dict[str, Any]:
    job_id = uuid4()
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT cases FROM agentrix_eval_dataset_versions WHERE owner_id=%s "
                "AND dataset_id=%s AND version=%s",
                (owner, dataset_id, version),
            ).fetchone()
            if row is None:
                raise EvaluationLabError("DATASET_VERSION_NOT_FOUND")
            cases = row[0]
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_jobs(owner_id,job_id,dataset_id,dataset_version,",
                        "status,config) VALUES(%s,%s,%s,%s,'QUEUED',%s)",
                    )
                ),
                (owner, job_id, dataset_id, version, _json(config)),
            )
            for case in cases:
                db.execute(
                    "INSERT INTO "
                    "agentrix_eval_job_cases(owner_id,job_id,case_id,status) "
                    "VALUES(%s,%s,%s,'QUEUED')",
                    (owner, job_id, case["case_id"]),
                )
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("JOB_CREATE_FAILED") from None
    return get_job(dsn, owner, job_id)


def get_job(dsn: str, owner: UUID, job_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            job = db.execute(
                "".join(
                    (
                        "SELECT ",
                        "job_id,dataset_id,dataset_version,status,config,summary,create",
                        "d_at,updated_at FROM agentrix_eval_jobs WHERE owner_id=%s AND",
                        " job_id=%s",
                    )
                ),
                (owner, job_id),
            ).fetchone()
            cases = db.execute(
                "SELECT case_id,status,result,started_at,completed_at FROM "
                "agentrix_eval_job_cases WHERE owner_id=%s AND job_id=%s ORDER BY "
                "case_id",
                (owner, job_id),
            ).fetchall()
            attempts = db.execute(
                "SELECT attempt_id,case_id,status,result,started_at,completed_at FROM "
                "agentrix_eval_case_attempts WHERE owner_id=%s AND job_id=%s ORDER BY "
                "started_at",
                (owner, job_id),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("JOB_READ_FAILED") from None
    if job is None:
        raise EvaluationLabError("JOB_NOT_FOUND")
    return {
        "job_id": str(job[0]),
        "dataset_id": str(job[1]),
        "dataset_version": job[2],
        "status": job[3],
        "config": job[4],
        "summary": job[5],
        "created_at": job[6],
        "updated_at": job[7],
        "cases": [
            {
                "case_id": c[0],
                "status": c[1],
                **c[2],
                "started_at": c[3],
                "completed_at": c[4],
            }
            for c in cases
        ],
        "attempts": [
            {
                "attempt_id": str(a[0]),
                "case_id": a[1],
                "status": a[2],
                **a[3],
                "started_at": a[4],
                "completed_at": a[5],
            }
            for a in attempts
        ],
    }


async def execute_job(
    dsn: str,
    owner: UUID,
    job_id: UUID,
    provider: Any,
    *,
    provider_call_semaphore: asyncio.Semaphore | None = None,
) -> dict[str, Any]:
    """Claim cases durably, then execute with bounded per-job/global concurrency."""
    with _connect(dsn) as db:
        existing = db.execute(
            "SELECT config FROM agentrix_eval_jobs WHERE owner_id=%s AND job_id=%s",
            (owner, job_id),
        ).fetchone()
    if existing is None:
        raise EvaluationLabError("JOB_NOT_FOUND")
    config = existing[0]
    try:
        parameters = GenerationParameters.model_validate(
            config.get("parameters", {}), strict=True
        )
        concurrency = config.get("concurrency", 1)
        timeout_seconds = config["timeout_seconds"]
        if type(concurrency) is not int or not 1 <= concurrency <= 8:
            raise ValueError
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 300
        ):
            raise ValueError
        model_id = config["model_id"]
        prompt_template = config["prompt_template"]
        if (
            not isinstance(model_id, str)
            or not model_id
            or not isinstance(prompt_template, str)
            or "{{input}}" not in prompt_template
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        try:
            with _connect(dsn) as db:
                db.execute(
                    "UPDATE agentrix_eval_job_cases SET "
                    + "status='FAILED',result=jsonb_build_object('error_code',"
                    + "'INVALID_JOB_CONFIG'),completed_at=clock_timestamp() "
                    + "WHERE owner_id=%s AND job_id=%s AND status='QUEUED'",
                    (owner, job_id),
                )
                db.execute(
                    "UPDATE agentrix_eval_jobs SET status=CASE WHEN EXISTS(SELECT 1 "
                    + "FROM agentrix_eval_job_cases WHERE owner_id=%s AND job_id=%s "
                    + "AND status='OUTCOME_UNKNOWN') THEN 'OUTCOME_UNKNOWN' ELSE "
                    + "'FAILED' "
                    + "END,summary=jsonb_build_object('error_code',"
                    + "'INVALID_JOB_CONFIG'),updated_at=clock_timestamp() "
                    + "WHERE owner_id=%s AND job_id=%s "
                    + "AND status IN ('QUEUED','CANCELLED','OUTCOME_UNKNOWN')",
                    (owner, job_id, owner, job_id),
                )
        except Exception:
            raise EvaluationLabError("JOB_CONFIG_FAILURE_PERSIST_FAILED") from None
        raise EvaluationLabError("INVALID_JOB_CONFIG") from None

    with _connect(dsn) as db:
        row = db.execute(
            "UPDATE agentrix_eval_jobs SET "
            "status='RUNNING',updated_at=clock_timestamp() WHERE owner_id=%s AND "
            "job_id=%s AND status IN ('QUEUED','OUTCOME_UNKNOWN','CANCELLED') AND "
            "EXISTS(SELECT 1 FROM agentrix_eval_job_cases c WHERE c.owner_id=%s AND "
            "c.job_id=%s AND c.status='QUEUED') RETURNING dataset_id,dataset_version",
            (owner, job_id, owner, job_id),
        ).fetchone()
        if row is None:
            raise EvaluationLabError("JOB_NOT_QUEUED")
        cases = db.execute(
            "SELECT cases FROM agentrix_eval_dataset_versions WHERE owner_id=%s AND "
            "dataset_id=%s AND version=%s",
            (owner, row[0], row[1]),
        ).fetchone()[0]
        case_map = {case["case_id"]: case for case in cases}

        def claim_next(db: Any) -> tuple[str, UUID] | None:
            active_job = db.execute(
                "SELECT job_id FROM agentrix_eval_jobs WHERE owner_id=%s AND job_id=%s "
                "AND status='RUNNING' FOR UPDATE",
                (owner, job_id),
            ).fetchone()
            if active_job is None:
                return None
            claimed = db.execute(
                "SELECT case_id FROM agentrix_eval_job_cases WHERE owner_id=%s AND "
                "job_id=%s AND status='QUEUED' ORDER BY case_id FOR UPDATE SKIP LOCKED "
                "LIMIT 1",
                (owner, job_id),
            ).fetchone()
            if claimed is None:
                return None
            case_id, attempt_id = claimed[0], uuid4()
            db.execute(
                "UPDATE agentrix_eval_job_cases SET "
                "status='RUNNING',started_at=clock_timestamp() WHERE owner_id=%s AND "
                "job_id=%s AND case_id=%s AND status='QUEUED'",
                (owner, job_id, case_id),
            )
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_case_attempts(owner_id,attempt_id,job_id,case_id",
                        ",status) VALUES(%s,%s,%s,%s,'RUNNING')",
                    )
                ),
                (owner, attempt_id, job_id, case_id),
            )
            return case_id, attempt_id

        # Persist the first claim in the same transaction as the job claim.
        first_claim = claim_next(db)

    async def process_claim(claim: tuple[str, UUID]) -> None:
        case_id, attempt_id = claim
        case = case_map[case_id]
        started = time.monotonic()
        result: dict[str, Any]
        try:
            prompt = prompt_template.replace(
                "{{input}}", json.dumps(case["input"], ensure_ascii=False)
            )
            request = ModelRequest(
                model=model_id,
                messages=(ModelMessage(role="user", content=prompt),),
                parameters=parameters,
            )
        except Exception:
            result = {
                "error_code": "REQUEST_INVALID",
                "latency_ms": round((time.monotonic() - started) * 1000, 3),
            }
            with _connect(dsn) as db:
                db.execute(
                    "UPDATE agentrix_eval_job_cases SET "
                    "status='FAILED',result=%s,completed_at=clock_timestamp() WHERE "
                    "owner_id=%s AND job_id=%s AND case_id=%s AND status='RUNNING'",
                    (_json(result), owner, job_id, case_id),
                )
                db.execute(
                    "UPDATE agentrix_eval_case_attempts SET "
                    "status='FAILED',result=%s,completed_at=clock_timestamp() WHERE "
                    "owner_id=%s AND attempt_id=%s",
                    (_json(result), owner, attempt_id),
                )
            return
        state = "FAILED"
        cancelled = False
        invocation_started = False
        try:
            if provider_call_semaphore is None:
                invocation_started = True
                response = await asyncio.wait_for(
                    provider.generate(request), timeout=timeout_seconds
                )
            else:
                async with provider_call_semaphore:
                    invocation_started = True
                    response = await asyncio.wait_for(
                        provider.generate(request), timeout=timeout_seconds
                    )
        except asyncio.CancelledError:
            result = {
                "error_code": "PROVIDER_CALL_INTERRUPTED"
                if invocation_started
                else "CANCELLED_BEFORE_INVOCATION",
                "latency_ms": round((time.monotonic() - started) * 1000, 3),
            }
            state = "OUTCOME_UNKNOWN" if invocation_started else "QUEUED"
            cancelled = True
        except TimeoutError:
            result = {
                "error_code": "PROVIDER_CALL_INTERRUPTED",
                "latency_ms": round((time.monotonic() - started) * 1000, 3),
            }
            state = "OUTCOME_UNKNOWN"
        except Exception:
            result = {
                "error_code": "PROVIDER_CALL_OUTCOME_UNKNOWN",
                "latency_ms": round((time.monotonic() - started) * 1000, 3),
            }
            state = "OUTCOME_UNKNOWN"
        else:
            output_bytes: int | None = None
            try:
                output_bytes = len(response.content.encode("utf-8"))
                if output_bytes > 32_768:
                    raise ValueError
                result = {
                    "output": response.content,
                    "usage": response.usage.model_dump(mode="json")
                    if response.usage
                    else None,
                    "latency_ms": round((time.monotonic() - started) * 1000, 3),
                }
                state = "COMPLETED"
            except Exception:
                response_content = getattr(response, "content", None)
                result = {
                    "error_code": "PROVIDER_RESPONSE_INVALID"
                    if type(response_content) is not str
                    else "PROVIDER_RESPONSE_TOO_LARGE",
                    "output_bytes": output_bytes,
                    "latency_ms": round((time.monotonic() - started) * 1000, 3),
                }
                state = "FAILED"
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_eval_job_cases SET "
                "status=%s,result=%s,completed_at=CASE WHEN %s='QUEUED' THEN NULL ELSE "
                "clock_timestamp() END WHERE owner_id=%s AND job_id=%s AND case_id=%s "
                "AND status='RUNNING'",
                (state, _json(result), state, owner, job_id, case_id),
            )
            db.execute(
                "UPDATE agentrix_eval_case_attempts SET "
                "status=%s,result=%s,completed_at=clock_timestamp() WHERE owner_id=%s "
                "AND attempt_id=%s",
                (
                    "CANCELLED" if state == "QUEUED" else state,
                    _json(result),
                    owner,
                    attempt_id,
                ),
            )
        if cancelled:
            raise asyncio.CancelledError

    async def worker(initial: tuple[str, UUID] | None) -> None:
        claim = initial
        while True:
            if claim is None:

                def take_claim() -> tuple[str, UUID] | None:
                    with _connect(dsn) as db:
                        return claim_next(db)

                claim = await asyncio.to_thread(take_claim)
            if claim is None:
                return
            await process_claim(claim)
            claim = None

    workers = [asyncio.create_task(worker(first_claim))] + [
        asyncio.create_task(worker(None)) for _ in range(concurrency - 1)
    ]
    try:
        await asyncio.gather(*workers)
    except asyncio.CancelledError:
        # The providers may have completed remotely before cancellation was observed.
        await asyncio.gather(*workers, return_exceptions=True)
    except Exception:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        raise
    with _connect(dsn) as db:
        db.execute(
            "UPDATE agentrix_eval_jobs SET status=CASE WHEN status='CANCELLED' THEN "
            "'CANCELLED' WHEN EXISTS(SELECT 1 FROM agentrix_eval_job_cases WHERE "
            "owner_id=%s AND job_id=%s AND status='OUTCOME_UNKNOWN') THEN "
            "'OUTCOME_UNKNOWN' WHEN EXISTS(SELECT 1 FROM agentrix_eval_job_cases WHERE "
            "owner_id=%s AND job_id=%s AND status='QUEUED') THEN 'QUEUED' WHEN "
            "EXISTS(SELECT 1 FROM agentrix_eval_job_cases WHERE owner_id=%s AND "
            "job_id=%s AND status='FAILED') THEN 'FAILED' WHEN EXISTS(SELECT 1 FROM "
            "agentrix_eval_job_cases WHERE owner_id=%s AND job_id=%s AND "
            "status='CANCELLED') THEN 'CANCELLED' ELSE 'COMPLETED' "
            "END,updated_at=clock_timestamp() WHERE owner_id=%s AND job_id=%s",
            (owner, job_id, owner, job_id, owner, job_id, owner, job_id, owner, job_id),
        )
    return get_job(dsn, owner, job_id)


def list_jobs(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            ids = db.execute(
                "SELECT job_id FROM agentrix_eval_jobs WHERE owner_id=%s ORDER BY "
                "created_at DESC LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("JOB_LIST_FAILED") from None
    return [get_job(dsn, owner, row[0]) for row in ids]


def create_rubric(
    dsn: str, owner: UUID, name: str, definition: dict[str, Any]
) -> dict[str, Any]:
    rubric_id = uuid4()
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "INSERT INTO "
                "agentrix_eval_rubrics(owner_id,rubric_id,version,name,definition) "
                "VALUES(%s,%s,1,%s,%s) RETURNING created_at",
                (owner, rubric_id, name.strip(), _json(definition)),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("RUBRIC_CREATE_FAILED") from None
    return {
        "rubric_id": str(rubric_id),
        "version": 1,
        "name": name.strip(),
        "definition": definition,
        "created_at": row[0],
    }


def list_rubrics(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT rubric_id,version,name,definition,created_at FROM "
                "agentrix_eval_rubrics WHERE owner_id=%s ORDER BY created_at DESC "
                "LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("RUBRIC_LIST_FAILED") from None
    return [
        {
            "rubric_id": str(r[0]),
            "version": r[1],
            "name": r[2],
            "definition": r[3],
            "created_at": r[4],
        }
        for r in rows
    ]


def create_rubric_version(
    dsn: str, owner: UUID, rubric_id: UUID, name: str, definition: dict[str, Any]
) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT version FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
                "rubric_id=%s ORDER BY version DESC LIMIT 1 FOR UPDATE",
                (owner, rubric_id),
            ).fetchone()
            if rows is None:
                raise EvaluationLabError("RUBRIC_NOT_FOUND")
            version = rows[0] + 1
            created = db.execute(
                "INSERT INTO "
                "agentrix_eval_rubrics(owner_id,rubric_id,version,name,definition) "
                "VALUES(%s,%s,%s,%s,%s) RETURNING created_at",
                (owner, rubric_id, version, name.strip(), _json(definition)),
            ).fetchone()[0]
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("RUBRIC_VERSION_CREATE_FAILED") from None
    return {
        "rubric_id": str(rubric_id),
        "version": version,
        "name": name.strip(),
        "definition": definition,
        "created_at": created,
    }


def rubric_versions(dsn: str, owner: UUID, rubric_id: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT version,name,definition,created_at FROM agentrix_eval_rubrics "
                "WHERE owner_id=%s AND rubric_id=%s ORDER BY version DESC",
                (owner, rubric_id),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("RUBRIC_HISTORY_FAILED") from None
    if not rows:
        raise EvaluationLabError("RUBRIC_NOT_FOUND")
    return [
        {"version": row[0], "name": row[1], "definition": row[2], "created_at": row[3]}
        for row in rows
    ]


def list_judges(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT judge_id FROM agentrix_eval_judges WHERE owner_id=%s ORDER BY "
                "created_at DESC LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("JUDGE_LIST_FAILED") from None
    return [get_judge(dsn, owner, row[0]) for row in rows]


def create_judge_record(
    dsn: str,
    owner: UUID,
    job_id: UUID,
    rubric_id: UUID,
    rubric_version: int,
    config: dict[str, Any],
) -> UUID:
    judge_id = uuid4()
    try:
        with _connect(dsn) as db:
            job = db.execute(
                "SELECT j.dataset_id,j.dataset_version,v.cases,j.status "
                ",EXISTS(SELECT 1 FROM agentrix_eval_job_cases c WHERE "
                "c.owner_id=j.owner_id AND c.job_id=j.job_id AND c.status IN "
                "('QUEUED','RUNNING','OUTCOME_UNKNOWN')) "
                "FROM agentrix_eval_jobs "
                "j JOIN agentrix_eval_dataset_versions v ON v.owner_id=j.owner_id AND "
                "v.dataset_id=j.dataset_id AND v.version=j.dataset_version WHERE "
                "j.owner_id=%s AND j.job_id=%s",
                (owner, job_id),
            ).fetchone()
            if job is None:
                raise EvaluationLabError("JOB_NOT_FOUND")
            if job[3] not in _STABLE_JUDGE_SOURCE_STATUSES or job[4]:
                raise EvaluationLabError("JOB_NOT_TERMINAL")
            case_ids = {item["case_id"] for item in job[2]}
            requested_case = config.get("case_id")
            if requested_case is not None and requested_case not in case_ids:
                raise EvaluationLabError("JUDGE_CASE_NOT_FOUND")
            selected_count = 1 if requested_case is not None else len(case_ids)
            observation_count = selected_count * config["repetitions"]
            if (
                observation_count > MAX_JUDGE_OBSERVATIONS
                or observation_count * (2 * MAX_JUDGE_RESPONSE_BYTES + 2048)
                > MAX_JUDGE_RESULT_BYTES
            ):
                raise EvaluationLabError("JUDGE_OBSERVATION_LIMIT")
            if (
                db.execute(
                    "SELECT 1 FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
                    "rubric_id=%s AND version=%s",
                    (owner, rubric_id, rubric_version),
                ).fetchone()
                is None
            ):
                raise EvaluationLabError("RUBRIC_VERSION_NOT_FOUND")
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_judges(owner_id,judge_id,job_id,rubric_id,rubric",
                        "_version,config,status) VALUES(%s,%s,%s,%s,%s,%s,'QUEUED')",
                    )
                ),
                (owner, judge_id, job_id, rubric_id, rubric_version, _json(config)),
            )
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("JUDGE_CREATE_FAILED") from None
    return judge_id


def get_judge(dsn: str, owner: UUID, judge_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "".join(
                    (
                        "SELECT ",
                        "judge_id,job_id,rubric_id,rubric_version,config,results,status",
                        ",created_at FROM agentrix_eval_judges WHERE owner_id=%s AND",
                        " judge_id=%s",
                    )
                ),
                (owner, judge_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("JUDGE_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("JUDGE_NOT_FOUND")
    return {
        "judge_id": str(row[0]),
        "job_id": str(row[1]),
        "rubric_id": str(row[2]),
        "rubric_version": row[3],
        "config": row[4],
        "results": row[5],
        "status": row[6],
        "created_at": row[7],
    }


def _strict_json_object(raw: str) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    value = json.loads(
        raw,
        object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite")),
    )
    if type(value) is not dict:
        raise ValueError("not an object")
    return value


def validate_judgment(raw: str, rubric: dict[str, Any]) -> dict[str, Any]:
    if len(raw.encode("utf-8")) > MAX_JUDGE_RESPONSE_BYTES:
        raise EvaluationLabError("JUDGE_RESPONSE_TOO_LARGE")
    try:
        value = _strict_json_object(raw)
    except (ValueError, TypeError, json.JSONDecodeError):
        raise EvaluationLabError("JUDGE_RESPONSE_INVALID") from None
    criteria = {item["id"]: item for item in rubric["criteria"]}
    scores = value.get("scores")
    if type(scores) is not dict or set(scores) != set(criteria):
        raise EvaluationLabError("JUDGE_CRITERIA_INVALID")
    expected_schema = rubric.get("expected_json_schema")
    if expected_schema is None:
        if not set(value) <= {"scores", "reasoning", "evidence"}:
            raise EvaluationLabError("JUDGE_RESPONSE_INVALID")
    if not {"scores", "reasoning"} <= set(value):
        raise EvaluationLabError("JUDGE_RESPONSE_INVALID")
    if "evidence" not in value and rubric.get("require_evidence", True):
        raise EvaluationLabError("JUDGE_EVIDENCE_INVALID")
    if expected_schema is not None:
        try:
            validate_instance(value, expected_schema)
        except SchemaDefinitionError:
            raise EvaluationLabError("JUDGE_SCHEMA_INVALID") from None
        except SchemaViolation:
            raise EvaluationLabError("JUDGE_SCHEMA_VIOLATION") from None
    for key, score in scores.items():
        criterion = criteria[key]
        if (
            type(score) not in (float, int)
            or not math.isfinite(score)
            or not criterion["min_score"] <= score <= criterion["max_score"]
        ):
            raise EvaluationLabError("JUDGE_SCORE_OUT_OF_RANGE")
    reasoning, evidence = value.get("reasoning"), value.get("evidence", [])
    if (
        not isinstance(reasoning, str)
        or not reasoning.strip()
        or len(reasoning) > 2000
        or not isinstance(evidence, list)
        or (rubric.get("require_evidence", True) and not evidence)
        or len(evidence) > 20
        or any(
            not isinstance(item, str) or not item.strip() or len(item) > 500
            for item in evidence
        )
    ):
        raise EvaluationLabError("JUDGE_EVIDENCE_INVALID")
    normalized = {
        key: (float(scores[key]) - float(criteria[key]["min_score"]))
        / (float(criteria[key]["max_score"]) - float(criteria[key]["min_score"]))
        * 100
        for key in criteria
    }
    score = sum(normalized[key] * float(criteria[key]["weight"]) for key in criteria)
    return {
        "scores": scores,
        "normalized_scores": normalized,
        "reasoning": reasoning,
        "evidence": evidence,
        "weighted_score": score,
        "passed": score >= rubric["pass_threshold"],
    }


def _judge_consistency(
    completed: list[dict[str, Any]],
) -> tuple[float | None, float | None]:
    weighted_scores = [item["weighted_score"] for item in completed]
    passes = [item["passed"] for item in completed]
    pair_count = len(weighted_scores) * (len(weighted_scores) - 1) // 2
    agreement = (
        sum(
            weighted_scores[left] == weighted_scores[right]
            for left in range(len(weighted_scores))
            for right in range(left + 1, len(weighted_scores))
        )
        / pair_count
        if pair_count
        else (1.0 if weighted_scores else None)
    )
    pass_stability = (
        max(passes.count(True), passes.count(False)) / len(passes) if passes else None
    )
    return agreement, pass_stability


async def run_judge(
    dsn: str, owner: UUID, judge_id: UUID, provider: Any
) -> dict[str, Any]:
    record = get_judge(dsn, owner, judge_id)
    with _connect(dsn) as db:
        claimed = db.execute(
            "UPDATE agentrix_eval_judges SET status='RUNNING' WHERE owner_id=%s AND "
            "judge_id=%s AND status='QUEUED' RETURNING judge_id",
            (owner, judge_id),
        ).fetchone()
    if claimed is None:
        raise EvaluationLabError("JUDGE_NOT_QUEUED")
    job = get_job(dsn, owner, UUID(record["job_id"]))
    with _connect(dsn) as db:
        rubric = db.execute(
            "SELECT definition FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
            "rubric_id=%s AND version=%s",
            (owner, UUID(record["rubric_id"]), record["rubric_version"]),
        ).fetchone()[0]
        cases = db.execute(
            "SELECT cases FROM agentrix_eval_dataset_versions WHERE owner_id=%s AND "
            "dataset_id=%s AND version=%s",
            (owner, UUID(job["dataset_id"]), job["dataset_version"]),
        ).fetchone()[0]
    outputs = {item["case_id"]: item for item in job["cases"]}
    results: list[dict[str, Any]] = []
    selected_case = record["config"].get("case_id")
    if selected_case is not None and selected_case not in {
        case["case_id"] for case in cases
    }:
        raise EvaluationLabError("JUDGE_CASE_NOT_FOUND")
    for case in cases:
        if selected_case is not None and case["case_id"] != selected_case:
            continue
        observed = outputs.get(case["case_id"], {})
        if observed.get("status") != "COMPLETED":
            results.append(
                {
                    "case_id": case["case_id"],
                    "status": "UNAVAILABLE",
                    "error_code": "GENERATION_OUTPUT_UNAVAILABLE",
                }
            )
            continue
        repetitions: list[dict[str, Any]] = []
        scores: list[float] = []
        for _ in range(record["config"]["repetitions"]):
            response: ModelResponse | None = None
            invoked = False
            provider_returned = False
            try:
                evidence_instruction = (
                    " and `evidence` (a non-empty array of short strings from the "
                    "supplied input/output)"
                    if rubric.get("require_evidence", True)
                    else (
                        "; `evidence` is optional and, if present, must be an array "
                        + "of short strings from the supplied input/output"
                    )
                )
                prompt = (
                    "Return exactly one JSON object with keys `scores` (one numeric "
                    "value for every criterion ID) and `reasoning` (brief string)"
                    + evidence_instruction
                    + ". Do not add fields or infer evidence. "
                    + "Follow the supplied JSON schema when present.\n"
                    + json.dumps(
                        {
                            "instructions": rubric["judge_instructions"],
                            "rubric": rubric["criteria"],
                            "require_evidence": rubric.get("require_evidence", True),
                            "expected_json_schema": rubric.get("expected_json_schema"),
                            "input": case["input"],
                            "expected_output": case.get("expected_output"),
                            "output": observed.get("output"),
                        },
                        ensure_ascii=False,
                    )
                )
                request = ModelRequest(
                    model=record["config"]["model_id"],
                    messages=(ModelMessage(role="user", content=prompt),),
                    parameters=GenerationParameters(),
                )
                invoked = True
                provider_response = await asyncio.wait_for(
                    provider.generate(request), timeout=60
                )
                provider_returned = True
                if not isinstance(provider_response, ModelResponse):
                    raise EvaluationLabError("JUDGE_RESPONSE_INVALID")
                response = provider_response
                parsed = validate_judgment(response.content, rubric)
                scores.append(parsed["weighted_score"])
                repetitions.append(
                    {
                        "status": "COMPLETED",
                        "parsed": parsed,
                        "raw_response": response.content,
                        "usage": response.usage.model_dump(mode="json")
                        if response.usage
                        else None,
                    }
                )
            except asyncio.CancelledError:
                repetitions.append(
                    {
                        "status": "OUTCOME_UNKNOWN",
                        "error_code": "JUDGE_CALL_INTERRUPTED",
                    }
                )
                with _connect(dsn) as db:
                    db.execute(
                        "UPDATE agentrix_eval_judges SET "
                        "status='OUTCOME_UNKNOWN',results=%s WHERE owner_id=%s AND "
                        "judge_id=%s",
                        (
                            _json(
                                results
                                + [
                                    {
                                        "case_id": case["case_id"],
                                        "repetitions": repetitions,
                                    }
                                ]
                            ),
                            owner,
                            judge_id,
                        ),
                    )
                raise
            except TimeoutError:
                repetitions.append(
                    {"status": "OUTCOME_UNKNOWN", "error_code": "JUDGE_CALL_TIMEOUT"}
                )
                with _connect(dsn) as db:
                    db.execute(
                        "UPDATE agentrix_eval_judges SET "
                        "status='OUTCOME_UNKNOWN',results=%s WHERE owner_id=%s AND "
                        "judge_id=%s",
                        (
                            _json(
                                results
                                + [
                                    {
                                        "case_id": case["case_id"],
                                        "repetitions": repetitions,
                                    }
                                ]
                            ),
                            owner,
                            judge_id,
                        ),
                    )
                return get_judge(dsn, owner, judge_id)
            except EvaluationLabError as error:
                if not provider_returned:
                    repetitions.append(
                        {
                            "status": "OUTCOME_UNKNOWN",
                            "error_code": "PROVIDER_CALL_OUTCOME_UNKNOWN",
                        }
                    )
                    with _connect(dsn) as db:
                        db.execute(
                            "UPDATE agentrix_eval_judges SET "
                            "status='OUTCOME_UNKNOWN',results=%s WHERE owner_id=%s AND "
                            "judge_id=%s",
                            (
                                _json(
                                    results
                                    + [
                                        {
                                            "case_id": case["case_id"],
                                            "repetitions": repetitions,
                                        }
                                    ]
                                ),
                                owner,
                                judge_id,
                            ),
                        )
                    return get_judge(dsn, owner, judge_id)
                if response is None:
                    repetitions.append({"status": "FAILED", "error_code": error.code})
                    continue
                raw_response_bytes = len(response.content.encode("utf-8"))
                raw_response_too_large = raw_response_bytes > MAX_JUDGE_RESPONSE_BYTES
                repetitions.append(
                    {
                        "status": "FAILED",
                        "error_code": error.code,
                        "raw_response": response.content
                        if not raw_response_too_large
                        else None,
                        "raw_response_status": "OMITTED_TOO_LARGE"
                        if raw_response_too_large
                        else "PRESENT",
                        "raw_response_bytes": raw_response_bytes,
                    }
                )
            except Exception:
                if not invoked:
                    repetitions.append(
                        {"status": "FAILED", "error_code": "JUDGE_REQUEST_INVALID"}
                    )
                    with _connect(dsn) as db:
                        db.execute(
                            "UPDATE agentrix_eval_judges SET results=%s WHERE "
                            "owner_id=%s AND judge_id=%s",
                            (
                                _json(
                                    results
                                    + [
                                        {
                                            "case_id": case["case_id"],
                                            "repetitions": repetitions,
                                        }
                                    ]
                                ),
                                owner,
                                judge_id,
                            ),
                        )
                    continue
                if provider_returned and response is None:
                    repetitions.append(
                        {"status": "FAILED", "error_code": "JUDGE_RESPONSE_INVALID"}
                    )
                    continue
                repetitions.append(
                    {
                        "status": "OUTCOME_UNKNOWN",
                        "error_code": "PROVIDER_CALL_OUTCOME_UNKNOWN",
                    }
                )
                with _connect(dsn) as db:
                    db.execute(
                        "UPDATE agentrix_eval_judges SET "
                        "status='OUTCOME_UNKNOWN',results=%s WHERE owner_id=%s AND "
                        "judge_id=%s",
                        (
                            _json(
                                results
                                + [
                                    {
                                        "case_id": case["case_id"],
                                        "repetitions": repetitions,
                                    }
                                ]
                            ),
                            owner,
                            judge_id,
                        ),
                    )
                return get_judge(dsn, owner, judge_id)
            with _connect(dsn) as db:
                db.execute(
                    "UPDATE agentrix_eval_judges SET results=%s WHERE owner_id=%s AND "
                    "judge_id=%s",
                    (
                        _json(
                            results
                            + [{"case_id": case["case_id"], "repetitions": repetitions}]
                        ),
                        owner,
                        judge_id,
                    ),
                )
        completed = [
            item["parsed"] for item in repetitions if item.get("status") == "COMPLETED"
        ]
        agreement, pass_stability = _judge_consistency(completed)
        results.append(
            {
                "case_id": case["case_id"],
                "status": "COMPLETED" if scores else "FAILED",
                "repetitions": repetitions,
                "valid_rate": len(scores) / record["config"]["repetitions"],
                "valid_count": len(scores),
                "invalid_count": record["config"]["repetitions"] - len(scores),
                "requested_count": record["config"]["repetitions"],
                "mean": mean(scores) if scores else None,
                "stddev": pstdev(scores)
                if len(scores) > 1
                else (0 if scores else None),
                "variance": pstdev(scores) ** 2 if scores else None,
                "agreement": agreement,
                "agreement_definition": (
                    "fraction of unordered valid weighted-score pairs that are "
                    + "exactly equal; one valid observation yields 1.0"
                ),
                "pass_stability": pass_stability,
                "pass_stability_definition": (
                    "larger of pass and fail counts divided by valid observations"
                ),
            }
        )
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_eval_judges SET results=%s WHERE owner_id=%s AND "
                "judge_id=%s",
                (_json(results), owner, judge_id),
            )
    with _connect(dsn) as db:
        db.execute(
            "UPDATE agentrix_eval_judges SET status=%s WHERE owner_id=%s AND "
            "judge_id=%s",
            (
                "COMPLETED"
                if any(item["status"] == "COMPLETED" for item in results)
                else "FAILED",
                owner,
                judge_id,
            ),
        )
    return get_judge(dsn, owner, judge_id)


def create_pairwise_record(
    dsn: str,
    owner: UUID,
    job_a: UUID,
    job_b: UUID,
    rubric_id: UUID,
    rubric_version: int,
    config: dict[str, Any],
) -> UUID:
    a, b = get_job(dsn, owner, job_a), get_job(dsn, owner, job_b)
    if not _stable_judge_source(a) or not _stable_judge_source(b):
        raise EvaluationLabError("JOB_NOT_TERMINAL")
    if (a["dataset_id"], a["dataset_version"]) != (
        b["dataset_id"],
        b["dataset_version"],
    ):
        raise EvaluationLabError("PAIRWISE_DATASET_VERSION_MISMATCH")
    with _connect(dsn) as db:
        case_count = db.execute(
            "SELECT jsonb_array_length(cases) FROM agentrix_eval_dataset_versions "
            "WHERE owner_id=%s AND dataset_id=%s AND version=%s",
            (owner, UUID(a["dataset_id"]), a["dataset_version"]),
        ).fetchone()
    if case_count is None:
        raise EvaluationLabError("DATASET_VERSION_NOT_FOUND")
    observation_count = case_count[0] * config["repetitions"] * 2
    if (
        observation_count > MAX_PAIRWISE_OBSERVATIONS
        or observation_count * (2 * MAX_JUDGE_RESPONSE_BYTES + 2048)
        > MAX_JUDGE_RESULT_BYTES
    ):
        raise EvaluationLabError("PAIRWISE_OBSERVATION_LIMIT")
    config = {
        **config,
        "rubric_id": str(rubric_id),
        "rubric_version": rubric_version,
    }
    pairwise_id = uuid4()
    try:
        with _connect(dsn) as db:
            if (
                db.execute(
                    "SELECT 1 FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
                    "rubric_id=%s AND version=%s",
                    (owner, rubric_id, rubric_version),
                ).fetchone()
                is None
            ):
                raise EvaluationLabError("RUBRIC_VERSION_NOT_FOUND")
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_pairwise(owner_id,pairwise_id,job_a_id,job_b_id,",
                        "config,status) VALUES(%s,%s,%s,%s,%s,'QUEUED')",
                    )
                ),
                (owner, pairwise_id, job_a, job_b, _json(config)),
            )
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("PAIRWISE_CREATE_FAILED") from None
    return pairwise_id


def _stable_judge_source(job: dict[str, Any]) -> bool:
    """Return whether a job's persisted output can no longer change by resume."""
    return job["status"] in _STABLE_JUDGE_SOURCE_STATUSES and all(
        case["status"] not in _UNSTABLE_JUDGE_CASE_STATUSES for case in job["cases"]
    )


def get_pairwise(dsn: str, owner: UUID, pairwise_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT pairwise_id,job_a_id,job_b_id,config,results,status,created_at "
                "FROM agentrix_eval_pairwise WHERE owner_id=%s AND pairwise_id=%s",
                (owner, pairwise_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("PAIRWISE_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("PAIRWISE_NOT_FOUND")
    return {
        "pairwise_id": str(row[0]),
        "job_a_id": str(row[1]),
        "job_b_id": str(row[2]),
        "config": row[3],
        "rubric_id": row[3].get("rubric_id"),
        "rubric_version": row[3].get("rubric_version"),
        "comparisons": row[4],
        "status": row[5],
        "created_at": row[6],
    }


def list_pairwise(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT pairwise_id FROM agentrix_eval_pairwise WHERE owner_id=%s "
                "ORDER BY created_at DESC LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("PAIRWISE_LIST_FAILED") from None
    return [get_pairwise(dsn, owner, row[0]) for row in rows]


async def run_pairwise(
    dsn: str,
    owner: UUID,
    pairwise_id: UUID,
    rubric_id: UUID,
    rubric_version: int,
    provider: Any,
) -> dict[str, Any]:
    record = get_pairwise(dsn, owner, pairwise_id)
    with _connect(dsn) as db:
        claimed = db.execute(
            "UPDATE agentrix_eval_pairwise SET status='RUNNING' WHERE owner_id=%s AND "
            "pairwise_id=%s AND status='QUEUED' RETURNING pairwise_id",
            (owner, pairwise_id),
        ).fetchone()
    if claimed is None:
        raise EvaluationLabError("PAIRWISE_NOT_QUEUED")
    job_a = get_job(dsn, owner, UUID(record["job_a_id"]))
    job_b = get_job(dsn, owner, UUID(record["job_b_id"]))
    with _connect(dsn) as db:
        rubric = db.execute(
            "SELECT definition FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
            "rubric_id=%s AND version=%s",
            (owner, rubric_id, rubric_version),
        ).fetchone()[0]
        cases = db.execute(
            "SELECT cases FROM agentrix_eval_dataset_versions WHERE owner_id=%s AND "
            "dataset_id=%s AND version=%s",
            (owner, UUID(job_a["dataset_id"]), job_a["dataset_version"]),
        ).fetchone()[0]
    outs_a = {x["case_id"]: x for x in job_a["cases"]}
    outs_b = {x["case_id"]: x for x in job_b["cases"]}
    results: list[dict[str, Any]] = []
    for case in cases:
        a, b = outs_a.get(case["case_id"], {}), outs_b.get(case["case_id"], {})
        if a.get("status") != "COMPLETED" or b.get("status") != "COMPLETED":
            results.append(
                {
                    "case_id": case["case_id"],
                    "status": "UNAVAILABLE",
                    "error_code": "GENERATION_OUTPUT_UNAVAILABLE",
                }
            )
            continue
        repetitions: list[dict[str, Any]] = []
        for repetition_number in range(record["config"]["repetitions"]):
            order_results: list[dict[str, Any]] = []

            def persist_partial(
                current_case: dict[str, Any],
                current_repetitions: list[dict[str, Any]],
                current_orders: list[dict[str, Any]],
                current_repetition_number: int,
                status: str = "RUNNING",
            ) -> None:
                current = {
                    "repetition": current_repetition_number + 1,
                    "orders": current_orders,
                }
                partial = results + [
                    {
                        "case_id": current_case["case_id"],
                        "repetitions": current_repetitions + [current],
                    }
                ]
                with _connect(dsn) as db:
                    db.execute(
                        "UPDATE agentrix_eval_pairwise SET status=%s,results=%s WHERE "
                        "owner_id=%s AND pairwise_id=%s",
                        (status, _json(partial), owner, pairwise_id),
                    )

            for order in ("AB", "BA"):
                first, second = (a, b) if order == "AB" else (b, a)
                evidence_policy = (
                    " Evidence must be a non-empty array of short supplied strings."
                    if rubric.get("require_evidence", True)
                    else (
                        " Evidence is optional; if present, it must be an array "
                        + "of short supplied strings."
                    )
                )
                prompt = (
                    "Choose the better answer by the rubric, or TIE. Return JSON "
                    '{"preference":"A|B|TIE","reasoning":string,"evidence":[string]}.'
                    + evidence_policy
                    + "\n"
                    + json.dumps(
                        {
                            "rubric": rubric,
                            "input": case["input"],
                            "A": first.get("output"),
                            "B": second.get("output"),
                        },
                        ensure_ascii=False,
                    )
                )
                response: Any | None = None
                invoked = False
                try:
                    request = ModelRequest(
                        model=record["config"]["model_id"],
                        messages=(ModelMessage(role="user", content=prompt),),
                        parameters=GenerationParameters(max_tokens=512),
                    )
                    invoked = True
                    response = await asyncio.wait_for(
                        provider.generate(request), timeout=60
                    )
                except asyncio.CancelledError:
                    order_results.append(
                        {
                            "order": order,
                            "status": "OUTCOME_UNKNOWN",
                            "error_code": "PAIRWISE_CALL_INTERRUPTED",
                        }
                    )
                    persist_partial(
                        case,
                        repetitions,
                        order_results,
                        repetition_number,
                        "OUTCOME_UNKNOWN",
                    )
                    raise
                except TimeoutError:
                    order_results.append(
                        {
                            "order": order,
                            "status": "OUTCOME_UNKNOWN",
                            "error_code": "PAIRWISE_CALL_TIMEOUT",
                        }
                    )
                    persist_partial(
                        case,
                        repetitions,
                        order_results,
                        repetition_number,
                        "OUTCOME_UNKNOWN",
                    )
                    return get_pairwise(dsn, owner, pairwise_id)
                except Exception:
                    code = (
                        "PAIRWISE_CALL_OUTCOME_UNKNOWN"
                        if invoked
                        else "PAIRWISE_REQUEST_INVALID"
                    )
                    order_results.append(
                        {
                            "order": order,
                            "status": "OUTCOME_UNKNOWN" if invoked else "FAILED",
                            "error_code": code,
                        }
                    )
                    if invoked:
                        persist_partial(
                            case,
                            repetitions,
                            order_results,
                            repetition_number,
                            "OUTCOME_UNKNOWN",
                        )
                        return get_pairwise(dsn, owner, pairwise_id)
                    persist_partial(case, repetitions, order_results, repetition_number)
                    continue
                raw_response = getattr(response, "content", None)
                response_bytes = (
                    len(raw_response.encode("utf-8"))
                    if isinstance(raw_response, str)
                    else 0
                )
                try:
                    if (
                        not isinstance(raw_response, str)
                        or response_bytes > MAX_JUDGE_RESPONSE_BYTES
                    ):
                        raise ValueError
                    val = _strict_json_object(raw_response)
                    if (
                        not {"preference", "reasoning"} <= set(val)
                        or not set(val) <= {"preference", "reasoning", "evidence"}
                        or val["preference"] not in {"A", "B", "TIE"}
                        or not isinstance(val["reasoning"], str)
                        or not val["reasoning"].strip()
                        or len(val["reasoning"]) > 2000
                        or not isinstance(val.get("evidence", []), list)
                        or (
                            rubric.get("require_evidence", True)
                            and not val.get("evidence")
                        )
                        or len(val.get("evidence", [])) > 20
                        or any(
                            not isinstance(item, str)
                            or not item.strip()
                            or len(item) > 500
                            for item in val.get("evidence", [])
                        )
                    ):
                        raise ValueError
                    mapped = (
                        val["preference"]
                        if order == "AB" or val["preference"] == "TIE"
                        else ("B" if val["preference"] == "A" else "A")
                    )
                except Exception:
                    order_results.append(
                        {
                            "order": order,
                            "status": "FAILED",
                            "error_code": "PAIRWISE_RESPONSE_INVALID"
                            if response_bytes <= MAX_JUDGE_RESPONSE_BYTES
                            else "PAIRWISE_RESPONSE_TOO_LARGE",
                            "raw_response": raw_response
                            if isinstance(raw_response, str)
                            and response_bytes <= MAX_JUDGE_RESPONSE_BYTES
                            else None,
                            "raw_response_status": "PRESENT"
                            if isinstance(raw_response, str)
                            and response_bytes <= MAX_JUDGE_RESPONSE_BYTES
                            else "OMITTED_TOO_LARGE",
                            "raw_response_bytes": response_bytes,
                        }
                    )
                else:
                    order_results.append(
                        {
                            "order": order,
                            "status": "COMPLETED",
                            "raw_preference": val["preference"],
                            "preference": mapped,
                            "reasoning": val["reasoning"],
                            "evidence": val.get("evidence", []),
                            "raw_response": raw_response,
                        }
                    )
                persist_partial(case, repetitions, order_results, repetition_number)
            repetitions.append(
                {"repetition": repetition_number + 1, "orders": order_results}
            )
            with _connect(dsn) as db:
                db.execute(
                    "UPDATE agentrix_eval_pairwise SET results=%s WHERE owner_id=%s "
                    "AND pairwise_id=%s",
                    (
                        _json(
                            results
                            + [{"case_id": case["case_id"], "repetitions": repetitions}]
                        ),
                        owner,
                        pairwise_id,
                    ),
                )
        valid_pairs: list[list[str]] = [
            [
                item["preference"]
                for item in pair["orders"]
                if item["status"] == "COMPLETED"
            ]
            for pair in repetitions
        ]
        complete_pairs = [pair for pair in valid_pairs if len(pair) == 2]
        inversions = [pair[0] != pair[1] for pair in complete_pairs]
        results.append(
            {
                "case_id": case["case_id"],
                "status": "COMPLETED" if complete_pairs else "FAILED",
                "repetitions": repetitions,
                "valid_count": len(complete_pairs),
                "invalid_count": record["config"]["repetitions"] - len(complete_pairs),
                "requested_count": record["config"]["repetitions"],
                "position_bias_flag": any(inversions),
                "position_bias_reversal_count": sum(inversions),
            }
        )
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_eval_pairwise SET results=%s WHERE owner_id=%s AND "
                "pairwise_id=%s",
                (_json(results), owner, pairwise_id),
            )
    with _connect(dsn) as db:
        db.execute(
            "UPDATE agentrix_eval_pairwise SET status=%s WHERE owner_id=%s AND "
            "pairwise_id=%s",
            (
                "COMPLETED"
                if any(item["status"] == "COMPLETED" for item in results)
                else "FAILED",
                owner,
                pairwise_id,
            ),
        )
    return get_pairwise(dsn, owner, pairwise_id)


def dataset_versions(dsn: str, owner: UUID, dataset_id: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT version,fingerprint,created_at FROM "
                "agentrix_eval_dataset_versions WHERE owner_id=%s AND dataset_id=%s "
                "ORDER BY version DESC",
                (owner, dataset_id),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("DATASET_HISTORY_FAILED") from None
    if not rows:
        raise EvaluationLabError("DATASET_NOT_FOUND")
    return [{"version": r[0], "fingerprint": r[1], "created_at": r[2]} for r in rows]


def compare_jobs(dsn: str, owner: UUID, job_ids: list[UUID]) -> dict[str, Any]:
    jobs = [get_job(dsn, owner, job_id) for job_id in job_ids]
    versions = {(job["dataset_id"], job["dataset_version"]) for job in jobs}
    if len(versions) != 1:
        raise EvaluationLabError("COMPARISON_DATASET_VERSION_MISMATCH")
    try:
        with _connect(dsn) as db:
            judge_rows = db.execute(
                "SELECT judge_id,job_id,rubric_id,rubric_version,results,status,config "
                "FROM "
                "agentrix_eval_judges WHERE owner_id=%s AND job_id=ANY(%s) ORDER BY "
                "created_at DESC",
                (owner, job_ids),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("COMPARISON_JUDGE_READ_FAILED") from None
    artifact = {
        "comparison_id": str(uuid4()),
        "schema_version": 1,
        "dataset_id": jobs[0]["dataset_id"],
        "dataset_version": jobs[0]["dataset_version"],
        "jobs": [
            {
                "job_id": job["job_id"],
                "status": job["status"],
                "provider_id": job["config"]["provider_id"],
                "model_id": job["config"]["model_id"],
                "cases": [
                    {
                        "case_id": item["case_id"],
                        "status": item["status"],
                        "latency_ms": item.get("latency_ms"),
                        "usage": item.get("usage"),
                        "error_code": item.get("error_code"),
                        "output": item.get("output"),
                        "cost": {
                            "status": "UNAVAILABLE",
                            "reason": "No verified token price source is configured.",
                        },
                    }
                    for item in job["cases"]
                ],
            }
            for job in jobs
        ],
        "judges": [
            {
                "judge_id": str(row[0]),
                "job_id": str(row[1]),
                "rubric_id": str(row[2]),
                "rubric_version": row[3],
                "results": row[4],
                "status": row[5],
                "config": row[6],
            }
            for row in judge_rows
        ],
    }
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "INSERT INTO "
                "agentrix_eval_comparisons(owner_id,comparison_id,artifact) "
                "VALUES(%s,%s,%s) RETURNING created_at",
                (owner, UUID(artifact["comparison_id"]), _json(artifact)),
            ).fetchone()
            artifact["created_at"] = row[0].isoformat()
            db.execute(
                "UPDATE agentrix_eval_comparisons SET artifact=%s WHERE owner_id=%s "
                "AND comparison_id=%s",
                (_json(artifact), owner, UUID(artifact["comparison_id"])),
            )
    except Exception:
        raise EvaluationLabError("COMPARISON_PERSIST_FAILED") from None
    return artifact


def export_job(dsn: str, owner: UUID, job_id: UUID) -> dict[str, Any]:
    job = get_job(dsn, owner, job_id)
    return {"artifact_schema_version": 1, "artifact_id": str(job_id), "job": job}


def list_comparisons(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT artifact FROM agentrix_eval_comparisons WHERE owner_id=%s "
                "ORDER BY created_at DESC LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("COMPARISON_HISTORY_FAILED") from None
    return [row[0] for row in rows]


def get_comparison(dsn: str, owner: UUID, comparison_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT artifact FROM agentrix_eval_comparisons WHERE owner_id=%s AND "
                "comparison_id=%s",
                (owner, comparison_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("COMPARISON_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("COMPARISON_NOT_FOUND")
    return cast(dict[str, Any], row[0])


def create_rag_judge(
    dsn: str,
    owner: UUID,
    run_id: UUID,
    rubric_id: UUID,
    rubric_version: int,
    config: dict[str, Any],
) -> UUID:
    judge_id = uuid4()
    try:
        with _connect(dsn) as db:
            run_row = db.execute(
                "SELECT status,answer FROM agentrix_rag_runs WHERE owner_id=%s "
                "AND run_id=%s",
                (owner, run_id),
            ).fetchone()
            if run_row is None:
                raise EvaluationLabError("RAG_RUN_NOT_FOUND")
            if (
                run_row[0] != "COMPLETED"
                or not isinstance(run_row[1], str)
                or not run_row[1].strip()
            ):
                raise EvaluationLabError("RAG_ANSWER_UNAVAILABLE")
            if (
                db.execute(
                    "SELECT 1 FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
                    "rubric_id=%s AND version=%s",
                    (owner, rubric_id, rubric_version),
                ).fetchone()
                is None
            ):
                raise EvaluationLabError("RUBRIC_VERSION_NOT_FOUND")
            db.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_rag_judges(owner_id,judge_id,run_id,rubric_id,ru",
                        "bric_version,config,status) "
                        "VALUES(%s,%s,%s,%s,%s,%s,'QUEUED')",
                    )
                ),
                (owner, judge_id, run_id, rubric_id, rubric_version, _json(config)),
            )
    except EvaluationLabError:
        raise
    except Exception:
        raise EvaluationLabError("RAG_JUDGE_CREATE_FAILED") from None
    return judge_id


def get_rag_judge(dsn: str, owner: UUID, judge_id: UUID) -> dict[str, Any]:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "".join(
                    (
                        "SELECT ",
                        "judge_id,run_id,rubric_id,rubric_version,config,result,status,",
                        "created_at FROM agentrix_eval_rag_judges "
                        "WHERE owner_id=%s AND",
                        " judge_id=%s",
                    )
                ),
                (owner, judge_id),
            ).fetchone()
    except Exception:
        raise EvaluationLabError("RAG_JUDGE_READ_FAILED") from None
    if row is None:
        raise EvaluationLabError("RAG_JUDGE_NOT_FOUND")
    try:
        rag_run = get_persistent_rag_run(dsn, owner, row[1])
    except PersistentRagError:
        raise EvaluationLabError("RAG_RUN_NOT_FOUND") from None
    except Exception:
        raise EvaluationLabError("RAG_RUN_READ_FAILED") from None
    return {
        "judge_id": str(row[0]),
        "run_id": str(row[1]),
        "rubric_id": str(row[2]),
        "rubric_version": row[3],
        "config": row[4],
        "result": row[5],
        "status": row[6],
        "created_at": row[7],
        "rag_run": rag_run,
    }


def list_rag_judges(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    try:
        with _connect(dsn) as db:
            rows = db.execute(
                "SELECT judge_id FROM agentrix_eval_rag_judges WHERE owner_id=%s ORDER "
                "BY created_at DESC LIMIT 100",
                (owner,),
            ).fetchall()
    except Exception:
        raise EvaluationLabError("RAG_JUDGE_HISTORY_FAILED") from None
    return [get_rag_judge(dsn, owner, row[0]) for row in rows]


def _rag_judge_metrics(
    rag_run: dict[str, Any],
    relevant_chunk_ids: list[str] | None,
    parsed: dict[str, Any],
) -> dict[str, Any]:
    relevant = set(relevant_chunk_ids or [])
    retrieved = {
        item["chunk_id"]
        for item in rag_run.get("retrieved_chunks", [])
        if isinstance(item, dict) and isinstance(item.get("chunk_id"), str)
    }
    if not relevant:
        retrieval_metrics: dict[str, Any] = {
            "precision_at_k": {
                "status": "UNAVAILABLE",
                "reason": "NO_GROUND_TRUTH_LABELS",
            },
            "recall_at_k": {
                "status": "UNAVAILABLE",
                "reason": "NO_GROUND_TRUTH_LABELS",
            },
            "provenance": "UNAVAILABLE",
        }
    else:
        hits = len(retrieved & relevant)
        retrieval_metrics = {
            "precision_at_k": {
                "status": "AVAILABLE" if retrieved else "UNAVAILABLE",
                "value": hits / len(retrieved) if retrieved else None,
                **({} if retrieved else {"reason": "NO_RETRIEVED_CHUNKS"}),
            },
            "recall_at_k": {"status": "AVAILABLE", "value": hits / len(relevant)},
            "provenance": "USER_PROVIDED_RELEVANCE_LABELS",
        }
    normalized = parsed.get("normalized_scores", {})
    assessments: dict[str, Any] = {}
    for metric in (
        "groundedness",
        "relevance",
        "context_relevance",
        "citation_support",
        "unsupported_claims",
    ):
        score = normalized.get(metric)
        assessments[metric] = (
            {"status": "AVAILABLE", "score": score, "source": "MODEL_JUDGMENT"}
            if score is not None
            else {"status": "UNAVAILABLE", "reason": "RUBRIC_CRITERION_NOT_CONFIGURED"}
        )
    return {
        "retrieval_metrics": retrieval_metrics,
        "criterion_assessments": assessments,
    }


async def run_rag_judge(
    dsn: str, owner: UUID, judge_id: UUID, rag_run: dict[str, Any], provider: Any
) -> dict[str, Any]:
    record = get_rag_judge(dsn, owner, judge_id)
    with _connect(dsn) as db:
        claimed = db.execute(
            "UPDATE agentrix_eval_rag_judges SET status='RUNNING' WHERE owner_id=%s "
            "AND judge_id=%s AND status='QUEUED' RETURNING judge_id",
            (owner, judge_id),
        ).fetchone()
        rubric = db.execute(
            "SELECT definition FROM agentrix_eval_rubrics WHERE owner_id=%s AND "
            "rubric_id=%s AND version=%s",
            (owner, UUID(record["rubric_id"]), record["rubric_version"]),
        ).fetchone()[0]
    if claimed is None:
        raise EvaluationLabError("RAG_JUDGE_NOT_QUEUED")
    response: ModelResponse | None = None
    invoked = False
    provider_returned = False
    try:
        prompt = (
            "Return JSON with exact keys scores, reasoning"
            + (", evidence" if rubric.get("require_evidence", True) else "")
            + ". Score every criterion ID within its bounds; cite only supplied "
            "answer or retrieved chunk IDs. "
            + (
                "Evidence must contain supplied snippets. "
                if rubric.get("require_evidence", True)
                else "Evidence is optional if present. "
            )
            + "Follow the supplied JSON schema when present.\n"
            + json.dumps(
                {
                    "instructions": rubric["judge_instructions"],
                    "criteria": rubric["criteria"],
                    "require_evidence": rubric.get("require_evidence", True),
                    "expected_json_schema": rubric.get("expected_json_schema"),
                    "question": rag_run["question"],
                    "answer": rag_run["answer"],
                    "chunks": rag_run["retrieved_chunks"],
                    "citations": rag_run["citations"],
                },
                ensure_ascii=False,
            )
        )
        request = ModelRequest(
            model=record["config"]["model_id"],
            messages=(ModelMessage(role="user", content=prompt),),
            parameters=GenerationParameters(max_tokens=1024),
        )
        invoked = True
        provider_response = await asyncio.wait_for(
            provider.generate(request), timeout=60
        )
        provider_returned = True
        if not isinstance(provider_response, ModelResponse):
            raise EvaluationLabError("RAG_JUDGE_RESPONSE_INVALID")
        response = provider_response
        parsed = validate_judgment(response.content, rubric)
        metrics = _rag_judge_metrics(
            rag_run, record["config"].get("relevant_chunk_ids"), parsed
        )
        result = {
            "status": "COMPLETED",
            "parsed": parsed,
            "raw_response": response.content,
            "usage": response.usage.model_dump(mode="json") if response.usage else None,
            **metrics,
        }
        status = "COMPLETED"
    except TimeoutError:
        result, status = (
            {"status": "OUTCOME_UNKNOWN", "error_code": "RAG_JUDGE_TIMEOUT"},
            "OUTCOME_UNKNOWN",
        )
    except asyncio.CancelledError:
        result, status = (
            {"status": "OUTCOME_UNKNOWN", "error_code": "RAG_JUDGE_INTERRUPTED"},
            "OUTCOME_UNKNOWN",
        )
    except EvaluationLabError as error:
        if not provider_returned:
            result, status = (
                {
                    "status": "OUTCOME_UNKNOWN",
                    "error_code": "RAG_JUDGE_PROVIDER_OUTCOME_UNKNOWN",
                },
                "OUTCOME_UNKNOWN",
            )
        else:
            if response is None:
                result, status = (
                    {"status": "FAILED", "error_code": error.code},
                    "FAILED",
                )
                response = None
            else:
                raw_bytes = len(response.content.encode("utf-8"))
                too_large = raw_bytes > MAX_JUDGE_RESPONSE_BYTES
                result, status = (
                    {
                        "status": "FAILED",
                        "error_code": error.code,
                        "raw_response": None if too_large else response.content,
                        "raw_response_status": "OMITTED_TOO_LARGE"
                        if too_large
                        else "PRESENT",
                        "raw_response_bytes": raw_bytes,
                    },
                    "FAILED",
                )
    except Exception:
        if not invoked:
            result, status = (
                {"status": "FAILED", "error_code": "RAG_JUDGE_REQUEST_INVALID"},
                "FAILED",
            )
        elif not provider_returned:
            result, status = (
                {
                    "status": "OUTCOME_UNKNOWN",
                    "error_code": "RAG_JUDGE_PROVIDER_OUTCOME_UNKNOWN",
                },
                "OUTCOME_UNKNOWN",
            )
        else:
            if response is None:
                result, status = (
                    {"status": "FAILED", "error_code": "RAG_JUDGE_RESPONSE_INVALID"},
                    "FAILED",
                )
                response = None
            else:
                raw_bytes = len(response.content.encode("utf-8"))
                too_large = raw_bytes > MAX_JUDGE_RESPONSE_BYTES
                result, status = (
                    {
                        "status": "FAILED",
                        "error_code": "RAG_JUDGE_FAILED",
                        "raw_response": None if too_large else response.content,
                        "raw_response_status": "OMITTED_TOO_LARGE"
                        if too_large
                        else "PRESENT",
                        "raw_response_bytes": raw_bytes,
                    },
                    "FAILED",
                )
    with _connect(dsn) as db:
        db.execute(
            "UPDATE agentrix_eval_rag_judges SET status=%s,result=%s WHERE owner_id=%s "
            "AND judge_id=%s",
            (status, _json(result), owner, judge_id),
        )
    return get_rag_judge(dsn, owner, judge_id)


def claim_replacement(dsn: str, owner: UUID, job_id: UUID, case_id: str) -> bool:
    """Explicitly authorize a new call after an ambiguous prior result."""
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "UPDATE agentrix_eval_job_cases c SET "
                "status='QUEUED',result='{}'::jsonb,started_at=NULL,completed_at=NULL "
                "FROM agentrix_eval_jobs j WHERE c.owner_id=%s AND c.job_id=%s AND "
                "c.case_id=%s AND c.status='OUTCOME_UNKNOWN' AND j.owner_id=c.owner_id "
                "AND j.job_id=c.job_id AND j.status IN ('OUTCOME_UNKNOWN','CANCELLED') "
                "RETURNING c.case_id",
                (owner, job_id, case_id),
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE agentrix_eval_jobs SET "
                    "status='QUEUED',updated_at=clock_timestamp() WHERE owner_id=%s "
                    "AND job_id=%s",
                    (owner, job_id),
                )
    except Exception:
        raise EvaluationLabError("JOB_REPLACE_FAILED") from None
    if row is None:
        raise EvaluationLabError("OUTCOME_UNKNOWN_CASE_NOT_FOUND")
    return True


def recover_interrupted_jobs(dsn: str, owner: UUID) -> None:
    """A prior process may have lost the provider response after invocation."""
    try:
        with _connect(dsn) as db:
            db.execute(
                "".join(
                    (
                        "UPDATE agentrix_eval_job_cases SET ",
                        "status='OUTCOME_UNKNOWN',result=jsonb_build_object('error_code",
                        "','PROCESS_INTERRUPTED'),completed_at=clock_timestamp() WHERE",
                        " owner_id=%s AND status='RUNNING'",
                    )
                ),
                (owner,),
            )
            db.execute(
                "".join(
                    (
                        "UPDATE agentrix_eval_case_attempts SET ",
                        "status='OUTCOME_UNKNOWN',result=jsonb_build_object('error_code",
                        "','PROCESS_INTERRUPTED'),completed_at=clock_timestamp() WHERE",
                        " owner_id=%s AND status='RUNNING'",
                    )
                ),
                (owner,),
            )
            db.execute(
                "UPDATE agentrix_eval_jobs SET "
                "status='OUTCOME_UNKNOWN',updated_at=clock_timestamp() WHERE "
                "owner_id=%s AND status='RUNNING' AND EXISTS(SELECT 1 FROM "
                "agentrix_eval_job_cases c WHERE "
                "c.owner_id=agentrix_eval_jobs.owner_id AND "
                "c.job_id=agentrix_eval_jobs.job_id AND c.status='OUTCOME_UNKNOWN')",
                (owner,),
            )
            db.execute(
                "UPDATE agentrix_eval_jobs SET "
                "status='QUEUED',updated_at=clock_timestamp() WHERE owner_id=%s AND "
                "status='RUNNING'",
                (owner,),
            )
            db.execute(
                "UPDATE agentrix_eval_judges SET status='OUTCOME_UNKNOWN' WHERE "
                "owner_id=%s AND status='RUNNING'",
                (owner,),
            )
            db.execute(
                "UPDATE agentrix_eval_pairwise SET status='OUTCOME_UNKNOWN' WHERE "
                "owner_id=%s AND status='RUNNING'",
                (owner,),
            )
            db.execute(
                "".join(
                    (
                        "UPDATE agentrix_eval_rag_judges SET ",
                        "status='OUTCOME_UNKNOWN',result=COALESCE(result,'{}'::jsonb)||",
                        "jsonb_build_object('status','OUTCOME_UNKNOWN','error_code','PR",
                        "OCESS_INTERRUPTED') WHERE owner_id=%s AND status='RUNNING'",
                    )
                ),
                (owner,),
            )
    except Exception:
        raise EvaluationLabError("RECOVERY_FAILED") from None
