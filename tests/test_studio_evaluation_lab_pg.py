from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentrix.managed.models import ModelRequest, ModelResponse, TokenUsage
from agentrix.studio.evaluation_lab import (
    EvaluationLabError,
    compare_jobs,
    create_dataset,
    create_job,
    create_judge_record,
    create_pairwise_record,
    create_rubric,
    create_rubric_version,
    execute_job,
    get_comparison,
    get_judge,
    get_pairwise,
    list_rubrics,
    rubric_versions,
    run_judge,
    run_pairwise,
)


class LocalEvaluationProvider:
    """Produce deterministic model outputs and strict judge JSON without I/O."""

    def __init__(self, variant: str) -> None:
        self.variant = variant

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        prompt = request.messages[-1].content
        if prompt.startswith("Return exactly one JSON object with keys `scores`"):
            payload = json.loads(prompt.split("\n", 1)[1])
            response = {
                "scores": {item["id"]: item["max_score"] for item in payload["rubric"]},
                "reasoning": "Local acceptance judgment.",
                "evidence": [str(payload.get("output") or "No generated output")],
            }
            content = json.dumps(response)
        elif prompt.startswith("Choose the better answer by the rubric"):
            payload = json.loads(prompt.split("\n", 1)[1])
            answer_a, answer_b = str(payload.get("A", "")), str(payload.get("B", ""))
            preference = (
                "A"
                if "alpha" in answer_a.lower()
                else "B"
                if "alpha" in answer_b.lower()
                else "TIE"
            )
            content = json.dumps(
                {
                    "preference": preference,
                    "reasoning": "The same alpha variant is preferred in either order.",
                    "evidence": [answer_a, answer_b],
                }
            )
        else:
            content = f"Local {self.variant} output for {prompt}"
        return ModelResponse(
            content=content,
            usage=TokenUsage(input_tokens=3, output_tokens=4, total_tokens=7),
        )


def _cleanup_owner(dsn: str, owner: UUID) -> None:
    import psycopg

    with psycopg.connect(dsn) as connection:
        for table in (
            "agentrix_eval_comparisons",
            "agentrix_eval_pairwise",
            "agentrix_eval_judges",
            "agentrix_eval_rag_judges",
            "agentrix_eval_jobs",
            "agentrix_eval_rubrics",
            "agentrix_eval_datasets",
        ):
            connection.execute(f"DELETE FROM {table} WHERE owner_id=%s", (owner,))


def test_pg_persists_repeated_judgments_pairwise_reversal_and_comparison() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires an isolated migrated Evaluation Lab PostgreSQL database")

    owner, other_owner = uuid4(), uuid4()
    dataset = create_dataset(
        dsn,
        owner,
        "evaluation-pg-acceptance",
        "Isolated persistent evaluation evidence.",
        [
            {
                "case_id": "case-one",
                "input": {"question": "First?"},
                "expected_output": "first",
            },
            {
                "case_id": "case-two",
                "input": {"question": "Second?"},
                "expected_output": "second",
            },
        ],
    )
    dataset_id = UUID(dataset["dataset_id"])
    job_a: dict[str, Any] | None = None
    job_b: dict[str, Any] | None = None
    try:
        alpha, beta, judge = (
            LocalEvaluationProvider("alpha"),
            LocalEvaluationProvider("beta"),
            LocalEvaluationProvider("judge"),
        )
        jobs = []
        for provider_id, model_id, provider in (
            ("local-alpha", "alpha-v1", alpha),
            ("local-beta", "beta-v1", beta),
        ):
            job = create_job(
                dsn,
                owner,
                dataset_id,
                1,
                {
                    "provider_id": provider_id,
                    "model_id": model_id,
                    "prompt_template": "{{input}}",
                    "parameters": {},
                    "timeout_seconds": 5,
                },
            )
            jobs.append(
                asyncio.run(execute_job(dsn, owner, UUID(job["job_id"]), provider))
            )
        job_a, job_b = jobs
        assert job_a["status"] == job_b["status"] == "COMPLETED"
        assert all(
            item["status"] == "COMPLETED" for item in job_a["cases"] + job_b["cases"]
        )
        assert "alpha" in job_a["cases"][0]["output"]
        assert "beta" in job_b["cases"][0]["output"]

        definition = {
            "criteria": [
                {
                    "id": "accuracy",
                    "name": "Accuracy",
                    "weight": 1.0,
                    "min_score": 0,
                    "max_score": 100,
                    "instructions": "Judge factual accuracy.",
                }
            ],
            "pass_threshold": 80,
            "judge_instructions": "Use only evidence supplied in the evaluation case.",
            "expected_json_schema": None,
        }
        rubric = create_rubric(dsn, owner, "evaluation-pg-rubric", definition)
        rubric_id = UUID(rubric["rubric_id"])
        version_two = create_rubric_version(
            dsn, owner, rubric_id, rubric["name"], {**definition, "pass_threshold": 75}
        )
        assert version_two["version"] == 2
        assert [item["version"] for item in rubric_versions(dsn, owner, rubric_id)] == [
            2,
            1,
        ]
        assert len(list_rubrics(dsn, owner)) == 2

        judge_id = create_judge_record(
            dsn,
            owner,
            UUID(job_a["job_id"]),
            rubric_id,
            2,
            {"provider_id": "local-judge", "model_id": "judge-v1", "repetitions": 3},
        )
        judgment = asyncio.run(run_judge(dsn, owner, judge_id, judge))
        assert judgment["status"] == "COMPLETED"
        assert len(judgment["results"]) == 2
        for result in judgment["results"]:
            assert result["valid_rate"] == 1
            assert result["mean"] == 100
            assert result["stddev"] == 0
            assert result["agreement"] == 1
            assert len(result["repetitions"]) == 3
        assert get_judge(dsn, owner, judge_id)["results"] == judgment["results"]
        with pytest.raises(EvaluationLabError, match="JUDGE_NOT_FOUND"):
            get_judge(dsn, other_owner, judge_id)

        pairwise_id = create_pairwise_record(
            dsn,
            owner,
            UUID(job_a["job_id"]),
            UUID(job_b["job_id"]),
            rubric_id,
            2,
            {"provider_id": "local-judge", "model_id": "judge-v1", "repetitions": 2},
        )
        pairwise_record = get_pairwise(dsn, owner, pairwise_id)
        assert pairwise_record["rubric_id"] == str(rubric_id)
        assert pairwise_record["rubric_version"] == 2
        pairwise = asyncio.run(
            run_pairwise(dsn, owner, pairwise_id, rubric_id, 2, judge)
        )
        assert pairwise["status"] == "COMPLETED"
        assert {item["case_id"] for item in pairwise["comparisons"]} == {
            "case-one",
            "case-two",
        }
        for case_id in ("case-one", "case-two"):
            case_comparisons = [
                item for item in pairwise["comparisons"] if item["case_id"] == case_id
            ]
            assert all(item["position_bias_flag"] is False for item in case_comparisons)
            observations = [
                result
                for item in case_comparisons
                for repetition in item["repetitions"]
                for result in repetition["orders"]
                if result["status"] == "COMPLETED"
            ]
            orders = [item["order"] for item in observations]
            assert orders.count("AB") == orders.count("BA")
            assert orders.count("AB") >= 2
            assert {item["preference"] for item in observations} == {"A"}
            assert all(item["raw_response"] for item in observations)
        assert (
            get_pairwise(dsn, owner, pairwise_id)["comparisons"]
            == pairwise["comparisons"]
        )
        with pytest.raises(EvaluationLabError, match="PAIRWISE_NOT_FOUND"):
            get_pairwise(dsn, other_owner, pairwise_id)

        artifact = compare_jobs(
            dsn, owner, [UUID(job_a["job_id"]), UUID(job_b["job_id"])]
        )
        assert artifact["dataset_id"] == dataset_id.__str__()
        assert artifact["dataset_version"] == 1
        assert len(artifact["jobs"]) == 2
        for compared_job in artifact["jobs"]:
            assert len(compared_job["cases"]) == 2
            assert all(case["output"] for case in compared_job["cases"])
            assert all(
                case["cost"]["status"] == "UNAVAILABLE"
                for case in compared_job["cases"]
            )
        assert len(artifact["judges"]) == 1
        assert get_comparison(dsn, owner, UUID(artifact["comparison_id"])) == artifact
        with pytest.raises(EvaluationLabError, match="COMPARISON_NOT_FOUND"):
            get_comparison(dsn, other_owner, UUID(artifact["comparison_id"]))
    finally:
        _cleanup_owner(dsn, owner)


def test_pg_judge_and_pairwise_reject_nonterminal_source_jobs() -> None:
    dsn = os.environ.get("AGENTRIX_PGVECTOR_TEST_DSN")
    if not dsn:
        pytest.skip("requires an isolated migrated Evaluation Lab PostgreSQL database")

    owner = uuid4()
    dataset = create_dataset(
        dsn, owner, "nonterminal-judge-source", "", [{"case_id": "case", "input": {}}]
    )
    dataset_id = UUID(dataset["dataset_id"])
    job_config = {
        "provider_id": "fixture",
        "model_id": "fixture-v1",
        "prompt_template": "{{input}}",
        "parameters": {},
        "timeout_seconds": 10,
    }
    job_a = create_job(dsn, owner, dataset_id, 1, job_config)
    job_b = create_job(dsn, owner, dataset_id, 1, job_config)
    try:
        import psycopg

        job_ids = (UUID(job_a["job_id"]), UUID(job_b["job_id"]))
        case_states = {
            "QUEUED": "QUEUED",
            "RUNNING": "RUNNING",
            "CANCELLED": "CANCELLED",
            "OUTCOME_UNKNOWN": "OUTCOME_UNKNOWN",
        }
        for job_status, case_status in case_states.items():
            with psycopg.connect(dsn) as connection:
                connection.execute(
                    "UPDATE agentrix_eval_jobs SET status=%s WHERE owner_id=%s "
                    "AND job_id=ANY(%s)",
                    (job_status, owner, list(job_ids)),
                )
                connection.execute(
                    "UPDATE agentrix_eval_job_cases SET status=%s WHERE owner_id=%s "
                    "AND job_id=ANY(%s)",
                    (case_status, owner, list(job_ids)),
                )
            with pytest.raises(EvaluationLabError, match="JOB_NOT_TERMINAL"):
                create_judge_record(dsn, owner, job_ids[0], uuid4(), 1, {})
            with pytest.raises(EvaluationLabError, match="JOB_NOT_TERMINAL"):
                create_pairwise_record(
                    dsn,
                    owner,
                    job_ids[0],
                    job_ids[1],
                    uuid4(),
                    1,
                    {"repetitions": 1},
                )
    finally:
        _cleanup_owner(dsn, owner)
