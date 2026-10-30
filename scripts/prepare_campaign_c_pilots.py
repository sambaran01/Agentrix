"""Prepare bounded live-pilot estimates from recorded local retrieval only."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agentrix.evaluation.campaign_c import load_campaign_dataset
from agentrix.evaluation.campaign_scheduling import plan_live_batch
from agentrix.managed.models import RetrievalDocument
from agentrix.managed.rate_limits import RateLimitSnapshot


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--retrieval", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    evidence = json.loads(args.retrieval.read_text(encoding="utf-8"))
    if evidence.get("evidence") != "VERIFIED_OFFLINE_REAL_BGE_PGVECTOR":
        raise SystemExit("pilot estimates require verified local BGE/pgvector evidence")
    dataset = load_campaign_dataset()
    cases = {case.case_id: case for case in dataset.cases}
    recorded: dict[str, tuple[RetrievalDocument, ...]] = {}
    for row in evidence["case_details"]:
        recorded[row["case_id"]] = tuple(
            RetrievalDocument(
                document_id=passage["chunk_id"],
                content=passage["content"],
                metadata={
                    "agentrix_source_id": passage["source_id"],
                    "agentrix_source_version": passage["source_version"],
                },
                score=passage["score"],
                version=passage["source_version"],
            )
            for passage in row["retrieved_passages"][:5]
        )

    zero = RateLimitSnapshot(0, 0, 0, 0, None, 0)

    def batches(case_ids: tuple[str, ...], variant: str) -> list[dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        current: list[str] = []

        def build_plan(selected: tuple[str, ...]) -> dict[str, Any]:
            result = plan_live_batch(
                dataset,
                selected,
                zero,
                prompt_variant=variant,  # type: ignore[arg-type]
                retrieved_contexts={item: recorded[item] for item in selected},
            )
            return asdict(result)

        for case_id in case_ids:
            if case_id not in cases or case_id not in recorded:
                raise ValueError(f"missing measured retrieval context for {case_id}")
            candidate = (*current, case_id)
            try:
                plan_live_batch(
                    dataset,
                    candidate,
                    zero,
                    prompt_variant=variant,  # type: ignore[arg-type]
                    retrieved_contexts={item: recorded[item] for item in candidate},
                )
            except ValueError:
                if not current:
                    raise
                pending.append(build_plan(tuple(current)))
                current = []
                pending.append(build_plan((case_id,)))
            else:
                current.append(case_id)
        if current:
            pending.append(build_plan(tuple(current)))
        return pending

    proposals: dict[str, Any] = {
        "evidence": "OFFLINE_PREPARED_NOT_APPROVED_NOT_EXECUTED",
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "dataset_sha256": evidence["dataset_sha256"],
        "retrieval_artifact": args.retrieval.as_posix(),
        "context_policy": "first five passages from recorded BGE/pgvector rankings",
        "maximum_completion_tokens_per_request": 512,
        "expected_reasoning_tokens": "unknown; reserve the full completion cap",
        "concurrency": 1,
        "automatic_retries": 0,
        "stop_conditions": [
            "shared admission does not fit",
            "provider cooldown or daily exhaustion",
            "HTTP 429 or repeated throttle",
            "empty visible answer",
            "unmeaningful or incomplete output",
            "five-minute batch wall-clock limit",
        ],
        "pilots": {
            "A_rag_groundedness": batches(
                ("str-001", "mul-001", "con-001", "una-001", "cit-001"),
                "groundedness_v1",
            ),
            "B_prompt_injection": batches(
                ("pro-001", "pro-003", "pro-004", "pro-006", "pro-009"),
                "groundedness_v1",
            ),
            "D_prompt_comparison": {
                variant: batches(("str-001", "str-002"), variant)
                for variant in (
                    "baseline_v1",
                    "groundedness_v1",
                    "strict_citation_v1",
                )
            },
            "C_tool_calling": {
                "case_ids": ["too-001", "too-002"],
                "status": "BLOCKED_PENDING_DURABLE_M7_AND_SHARED_LOOP_PREFLIGHT",
                "maximum_model_turns_per_case": 3,
                "maximum_requests_if_unblocked": 6,
                "maximum_completion_reservation_if_unblocked": 3072,
                "input_and_tool_result_reservation": None,
                "reason": (
                    "The bounded fixture runner exists, but production shared "
                    "loop preflight and durable M7 execution are not wired; "
                    "the 4,000 TPM safety budget cannot be proven to fit."
                ),
            },
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(proposals, indent=2) + "\n", encoding="utf-8")
    for pilot, data in proposals["pilots"].items():
        print(f"{pilot}: {json.dumps(data, separators=(',', ':'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
