from __future__ import annotations

import os
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentrix.managed.models import ModelResponse, TokenUsage
from agentrix.studio.evaluation_contracts import (
    DatasetCreate,
    EvaluationJobCreate,
    RagJudgeCreate,
    RubricCreate,
)
from agentrix.studio.evaluation_lab import (
    EvaluationLabError,
    _judge_consistency,
    _rag_judge_metrics,
    cancel_job,
    claim_replacement,
    create_dataset,
    create_dataset_version,
    create_job,
    dataset_action,
    execute_job,
    get_dataset,
    get_dataset_version,
    get_job,
    list_rag_judges,
    recover_interrupted_jobs,
    validate_judgment,
)


def test_dataset_rejects_duplicate_case_ids() -> None:
    with pytest.raises(ValidationError):
        DatasetCreate.model_validate(
            {
                "name": "sample",
                "cases": [
                    {"case_id": "same", "input": {}},
                    {"case_id": "same", "input": {}},
                ],
            }
        )


def test_job_rejects_unknown_generation_parameters_before_persistence() -> None:
    valid = {
        "dataset_id": str(uuid4()),
        "dataset_version": 1,
        "provider_id": "local",
        "model_id": "fixture",
        "prompt_template": "{{input}}",
        "parameters": {"max_tokens": 64},
        "acknowledge_provider_data_sharing": True,
    }
    assert EvaluationJobCreate.model_validate(valid).parameters == {"max_tokens": 64}
    with pytest.raises(ValidationError):
        EvaluationJobCreate.model_validate(
            {**valid, "parameters": {"max_output_tokens": 64}}
        )


def test_rubric_rejects_duplicate_criteria_and_unbalanced_weights() -> None:
    criterion = {
        "id": "quality",
        "name": "Quality",
        "weight": 0.4,
        "min_score": 0,
        "max_score": 5,
        "instructions": "Score quality",
    }
    base = {
        "name": "rubric",
        "criteria": [criterion, {**criterion, "id": "other"}],
        "pass_threshold": 70,
        "judge_instructions": "Evaluate the output.",
    }
    with pytest.raises(ValidationError):
        RubricCreate.model_validate(base)
    with pytest.raises(ValidationError):
        RubricCreate.model_validate({**base, "criteria": [criterion, criterion]})


def test_rag_judge_request_requires_uuid_identifiers() -> None:
    with pytest.raises(ValidationError):
        RagJudgeCreate.model_validate(
            {
                "run_id": "not-a-uuid",
                "rubric_id": str(uuid4()),
                "rubric_version": 1,
                "provider_id": "fixture",
                "model_id": "fixture-v1",
                "acknowledge_provider_data_sharing": True,
            }
        )


def test_rag_judge_accepts_bounded_user_relevance_labels() -> None:
    request = RagJudgeCreate.model_validate(
        {
            "run_id": str(uuid4()),
            "rubric_id": str(uuid4()),
            "rubric_version": 1,
            "relevant_chunk_ids": ["chunk-1", "chunk-2"],
            "provider_id": "fixture",
            "model_id": "fixture-v1",
            "acknowledge_provider_data_sharing": True,
        }
    )
    assert request.relevant_chunk_ids == ("chunk-1", "chunk-2")
    with pytest.raises(ValidationError):
        RagJudgeCreate.model_validate(
            {
                "run_id": str(uuid4()),
                "rubric_id": str(uuid4()),
                "rubric_version": 1,
                "relevant_chunk_ids": ["chunk-1", "chunk-1"],
                "provider_id": "fixture",
                "model_id": "fixture-v1",
                "acknowledge_provider_data_sharing": True,
            }
        )


def test_rag_metrics_keep_labels_and_model_judgments_explicit() -> None:
    rag_run = {
        "retrieved_chunks": [
            {"chunk_id": "chunk-1"},
            {"chunk_id": "chunk-2"},
        ]
    }
    parsed = {"normalized_scores": {"relevance": 75.0}}
    labeled = _rag_judge_metrics(rag_run, ["chunk-2", "chunk-3"], parsed)
    assert labeled["retrieval_metrics"]["precision_at_k"]["value"] == 0.5
    assert labeled["retrieval_metrics"]["recall_at_k"]["value"] == 0.5
    assert (
        labeled["retrieval_metrics"]["provenance"] == "USER_PROVIDED_RELEVANCE_LABELS"
    )
    assert labeled["criterion_assessments"]["relevance"] == {
        "status": "AVAILABLE",
        "score": 75.0,
        "source": "MODEL_JUDGMENT",
    }
    assert (
        labeled["criterion_assessments"]["unsupported_claims"]["status"]
        == "UNAVAILABLE"
    )
    unlabeled = _rag_judge_metrics(rag_run, None, parsed)
    assert (
        unlabeled["retrieval_metrics"]["recall_at_k"]["reason"]
        == "NO_GROUND_TRUTH_LABELS"
    )
    no_retrieval = _rag_judge_metrics({"retrieved_chunks": []}, ["chunk-1"], parsed)
    assert (
        no_retrieval["retrieval_metrics"]["precision_at_k"]["reason"]
        == "NO_RETRIEVED_CHUNKS"
    )
    assert no_retrieval["retrieval_metrics"]["recall_at_k"]["value"] == 0


def test_rag_judge_history_reloads_owner_scoped_original_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentrix.studio import evaluation_lab

    owner, judge_id, run_id, rubric_id = uuid4(), uuid4(), uuid4(), uuid4()

    class Cursor:
        def __init__(self, query: str) -> None:
            self.query = query

        def fetchall(self) -> list[tuple[object, ...]]:
            assert "WHERE owner_id=%s" in self.query
            return [(judge_id,)]

        def fetchone(self) -> tuple[object, ...]:
            assert "WHERE owner_id=%s AND judge_id=%s" in self.query
            return (
                judge_id,
                run_id,
                rubric_id,
                2,
                {"provider_id": "fixture", "model_id": "fixture-v1"},
                None,
                "COMPLETED",
                "2026-11-04T00:00:00Z",
            )

    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, query: str, params: tuple[object, ...]) -> Cursor:
            assert params[0] == owner
            return Cursor(query)

    evidence = {
        "run_id": str(run_id),
        "answer": "Original persisted answer",
        "retrieved_chunks": [{"chunk_id": "chunk-1", "text": "Source text"}],
        "citations": [{"chunk_id": "chunk-1"}],
    }
    monkeypatch.setattr(evaluation_lab, "_connect", lambda _dsn: Connection())
    monkeypatch.setattr(
        evaluation_lab, "get_persistent_rag_run", lambda _dsn, who, ident: evidence
    )

    assert list_rag_judges("postgresql://unused", owner) == [
        {
            "judge_id": str(judge_id),
            "run_id": str(run_id),
            "rubric_id": str(rubric_id),
            "rubric_version": 2,
            "config": {"provider_id": "fixture", "model_id": "fixture-v1"},
            "result": None,
            "status": "COMPLETED",
            "created_at": "2026-11-04T00:00:00Z",
            "rag_run": evidence,
        }
    ]


def test_judgment_requires_unique_json_keys_and_bounded_scores() -> None:
    rubric = {
        "criteria": [{"id": "quality", "weight": 1.0, "min_score": 0, "max_score": 5}],
        "pass_threshold": 3,
    }
    accepted = validate_judgment(
        '{"scores":{"quality":4},"reasoning":"Good","evidence":["Matches expected"]}',
        rubric,
    )
    assert accepted["passed"] is True
    for raw in (
        '{"scores":{"quality":true},"reasoning":"Bad","evidence":["x"]}',
        '{"scores":{"quality":6},"reasoning":"Bad","evidence":["x"]}',
        '{"scores":{"quality":4,"quality":3},"reasoning":"Bad","evidence":["x"]}',
        '{"scores":{"quality":NaN},"reasoning":"Bad","evidence":["x"]}',
    ):
        with pytest.raises(EvaluationLabError):
            validate_judgment(raw, rubric)


def test_judgment_evidence_is_optional_when_rubric_allows_it() -> None:
    rubric = {
        "criteria": [{"id": "quality", "weight": 1.0, "min_score": 0, "max_score": 5}],
        "pass_threshold": 60,
        "require_evidence": False,
    }
    without_evidence = validate_judgment(
        '{"scores":{"quality":4},"reasoning":"Supported by the answer."}',
        rubric,
    )
    with_evidence = validate_judgment(
        '{"scores":{"quality":4},"reasoning":"Supported by the '
        'answer.","evidence":["answer text"]}',
        rubric,
    )
    assert without_evidence["evidence"] == []
    assert with_evidence["evidence"] == ["answer text"]


def test_score_agreement_and_pass_stability_measure_different_things() -> None:
    observations = [
        {"weighted_score": 80.0, "passed": True},
        {"weighted_score": 90.0, "passed": True},
    ]
    assert _judge_consistency(observations) == (0.0, 1.0)
    assert _judge_consistency(observations[:1]) == (1.0, 1.0)
    assert _judge_consistency([]) == (None, None)


def test_pg_dataset_snapshots_are_immutable_and_owner_scoped() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated migrated pgvector test database")
    owner, other = uuid4(), uuid4()
    original = [{"case_id": "case-1", "input": {"question": "old"}, "metadata": {}}]
    revised = [{"case_id": "case-1", "input": {"question": "new"}, "metadata": {}}]
    created = create_dataset(dsn, owner, "evaluation-test", "", original)
    dataset_id = __import__("uuid").UUID(created["dataset_id"])
    try:
        new_version = create_dataset_version(dsn, owner, dataset_id, revised)
        old_snapshot = get_dataset_version(dsn, owner, dataset_id, 1)
        current = get_dataset(dsn, owner, dataset_id)
        assert new_version["version"] == 2
        assert old_snapshot["fingerprint"] == created["fingerprint"]
        assert old_snapshot["cases"] == original
        assert current["cases"] == revised
        with pytest.raises(EvaluationLabError, match="DATASET_NOT_FOUND"):
            get_dataset(dsn, other, dataset_id)
    finally:
        import psycopg

        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM agentrix_eval_jobs WHERE owner_id=%s", (owner,)
            )
        dataset_action(dsn, owner, dataset_id, archive=False)


def test_pg_timeout_is_ambiguous_until_explicit_replacement() -> None:
    import asyncio

    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated migrated pgvector test database")
    owner = uuid4()
    dataset = create_dataset(
        dsn,
        owner,
        "timeout-test",
        "",
        [{"case_id": "ambiguous", "input": {"q": "x"}, "metadata": {}}],
    )
    dataset_id = __import__("uuid").UUID(dataset["dataset_id"])

    class SlowProvider:
        calls = 0

        async def generate(self, request: object, /) -> ModelResponse:
            self.calls += 1
            await asyncio.sleep(2)
            return ModelResponse(content="late")

    class GoodProvider:
        async def generate(self, request: object, /) -> ModelResponse:
            return ModelResponse(
                content="answer",
                usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            )

    job = create_job(
        dsn,
        owner,
        dataset_id,
        1,
        {
            "provider_id": "fixture",
            "model_id": "fixture-a",
            "prompt_template": "{{input}}",
            "parameters": {},
            "concurrency": 1,
            "timeout_seconds": 1,
        },
    )
    job_id = __import__("uuid").UUID(job["job_id"])
    slow = SlowProvider()
    try:
        first = asyncio.run(execute_job(dsn, owner, job_id, slow))
        assert first["status"] == "OUTCOME_UNKNOWN"
        assert slow.calls == 1
        with pytest.raises(EvaluationLabError, match="JOB_NOT_QUEUED"):
            asyncio.run(execute_job(dsn, owner, job_id, GoodProvider()))
        claim_replacement(dsn, owner, job_id, "ambiguous")
        retried = asyncio.run(execute_job(dsn, owner, job_id, GoodProvider()))
        assert retried["cases"][0]["output"] == "answer"
        assert len(retried["attempts"]) == 2
        assert retried["attempts"][0]["status"] == "OUTCOME_UNKNOWN"
    finally:
        import psycopg

        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM agentrix_eval_jobs WHERE owner_id=%s", (owner,)
            )
        dataset_action(dsn, owner, dataset_id, archive=False)


def test_pg_cancellation_preserves_unknown_attempt_and_safe_resume() -> None:
    import asyncio

    import psycopg

    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated migrated pgvector test database")
    owner = uuid4()
    dataset = create_dataset(
        dsn,
        owner,
        "cancel-test",
        "",
        [
            {"case_id": "a", "input": {"q": "first"}, "metadata": {}},
            {"case_id": "b", "input": {"q": "second"}, "metadata": {}},
            {"case_id": "c", "input": {"q": "third"}, "metadata": {}},
            {"case_id": "d", "input": {"q": "fourth"}, "metadata": {}},
        ],
    )
    job = create_job(
        dsn,
        owner,
        __import__("uuid").UUID(dataset["dataset_id"]),
        1,
        {
            "provider_id": "fixture",
            "model_id": "fixture-a",
            "prompt_template": "{{input}}",
            "parameters": {},
            "concurrency": 2,
            "timeout_seconds": 10,
        },
    )
    job_id = __import__("uuid").UUID(job["job_id"])
    started = asyncio.Event()
    started_count = 0

    class BlockingProvider:
        async def generate(self, request: object, /) -> ModelResponse:
            nonlocal started_count
            started_count += 1
            if started_count == 2:
                started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    class GoodProvider:
        async def generate(self, request: object, /) -> ModelResponse:
            return ModelResponse(content="safe remaining case")

    async def cancel_inflight() -> dict[str, object]:
        task = asyncio.create_task(execute_job(dsn, owner, job_id, BlockingProvider()))
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.to_thread(cancel_job, dsn, owner, job_id)
        task.cancel()
        return await task

    try:
        interrupted = asyncio.run(cancel_inflight())
        assert interrupted["status"] == "CANCELLED"
        interrupted_statuses = [case["status"] for case in interrupted["cases"]]
        assert interrupted_statuses.count("OUTCOME_UNKNOWN") == 2
        assert interrupted_statuses.count("QUEUED") == 2
        resumed = asyncio.run(execute_job(dsn, owner, job_id, GoodProvider()))
        resumed_statuses = [case["status"] for case in resumed["cases"]]
        assert resumed_statuses.count("OUTCOME_UNKNOWN") == 2
        assert resumed_statuses.count("COMPLETED") == 2
        assert len(resumed["attempts"]) == 4
        assert [attempt["status"] for attempt in resumed["attempts"]].count(
            "OUTCOME_UNKNOWN"
        ) == 2
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM agentrix_eval_jobs WHERE owner_id=%s", (owner,)
            )
        dataset_action(
            dsn, owner, __import__("uuid").UUID(dataset["dataset_id"]), archive=False
        )


def test_pg_restart_classifies_running_invocation_as_unknown() -> None:
    import psycopg

    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated migrated pgvector test database")
    owner = uuid4()
    dataset = create_dataset(
        dsn,
        owner,
        "recovery-test",
        "",
        [{"case_id": "interrupted", "input": {"q": "x"}, "metadata": {}}],
    )
    job = create_job(
        dsn,
        owner,
        __import__("uuid").UUID(dataset["dataset_id"]),
        1,
        {
            "provider_id": "fixture",
            "model_id": "fixture-a",
            "prompt_template": "{{input}}",
            "parameters": {},
            "timeout_seconds": 10,
        },
    )
    job_id = __import__("uuid").UUID(job["job_id"])
    try:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "UPDATE agentrix_eval_jobs SET status='RUNNING' WHERE owner_id=%s AND "
                "job_id=%s",
                (owner, job_id),
            )
            connection.execute(
                "UPDATE agentrix_eval_job_cases SET status='RUNNING' WHERE owner_id=%s "
                "AND job_id=%s",
                (owner, job_id),
            )
            connection.execute(
                "".join(
                    (
                        "INSERT INTO ",
                        "agentrix_eval_case_attempts(owner_id,attempt_id,job_id,case_id",
                        ",status) VALUES(%s,%s,%s,%s,'RUNNING')",
                    )
                ),
                (owner, uuid4(), job_id, "interrupted"),
            )
        recover_interrupted_jobs(dsn, owner)
        recovered = get_job(dsn, owner, job_id)
        assert recovered["status"] == "OUTCOME_UNKNOWN"
        assert recovered["cases"][0]["status"] == "OUTCOME_UNKNOWN"
        assert recovered["attempts"][0]["status"] == "OUTCOME_UNKNOWN"
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM agentrix_eval_jobs WHERE owner_id=%s", (owner,)
            )
        dataset_action(
            dsn, owner, __import__("uuid").UUID(dataset["dataset_id"]), archive=False
        )


def test_pg_legacy_invalid_job_config_is_terminal_without_attempts() -> None:
    import asyncio

    import psycopg

    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated migrated pgvector test database")
    owner = uuid4()
    dataset = create_dataset(
        dsn,
        owner,
        "invalid-config-test",
        "",
        [{"case_id": "case", "input": {"q": "x"}, "metadata": {}}],
    )
    job = create_job(
        dsn,
        owner,
        __import__("uuid").UUID(dataset["dataset_id"]),
        1,
        {
            "provider_id": "fixture",
            "model_id": "fixture-a",
            "prompt_template": "{{input}}",
            "parameters": {"max_output_tokens": 64},
            "timeout_seconds": 10,
        },
    )
    job_id = __import__("uuid").UUID(job["job_id"])

    class MustNotRun:
        async def generate(self, request: object, /) -> ModelResponse:
            raise AssertionError("invalid config must fail before provider invocation")

    try:
        with pytest.raises(EvaluationLabError, match="INVALID_JOB_CONFIG"):
            asyncio.run(execute_job(dsn, owner, job_id, MustNotRun()))
        from agentrix.studio.evaluation_lab import get_job

        failed = get_job(dsn, owner, job_id)
        assert failed["status"] == "FAILED"
        assert failed["cases"][0]["status"] == "FAILED"
        assert failed["cases"][0]["error_code"] == "INVALID_JOB_CONFIG"
        assert failed["attempts"] == []
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "DELETE FROM agentrix_eval_jobs WHERE owner_id=%s", (owner,)
            )
        dataset_action(
            dsn, owner, __import__("uuid").UUID(dataset["dataset_id"]), archive=False
        )
