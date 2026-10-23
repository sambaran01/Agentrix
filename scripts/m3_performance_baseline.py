"""Measure local durable-workflow latency against a running coordinator."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import platform
from time import perf_counter

from agentrix.durable import AsyncDurableClient, DurableStepInput, WorkflowStatus


def percentile(samples: list[float], value: float) -> float:
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(value * len(ordered)) - 1)]


async def measure(
    base_url: str, sample_count: int, wait_timeout: float
) -> dict[str, object]:
    measurements: dict[str, list[float]] = {
        "workflow_create_http_ms": [],
        "first_step_claim_ms": [],
        "handler_to_result_commit_ms": [],
        "event_retrieval_http_ms": [],
        "three_step_end_to_end_ms": [],
    }
    async with AsyncDurableClient(base_url) as client:
        for sample in range(sample_count):
            steps = [
                DurableStepInput(
                    name=f"step-{ordinal}",
                    handler_id="json.identity",
                    input={"sample": sample, "ordinal": ordinal},
                )
                for ordinal in range(3)
            ]
            create_started = perf_counter()
            workflow = await client.create_workflow(
                name=f"m3-perf-{sample}", steps=steps
            )
            measurements["workflow_create_http_ms"].append(
                (perf_counter() - create_started) * 1000
            )
            workflow = await client.wait_for_workflow(
                workflow.id, timeout=wait_timeout, poll_interval=0.05
            )
            if workflow.status is not WorkflowStatus.COMPLETED:
                raise RuntimeError(f"workflow {workflow.id} ended in {workflow.status}")
            measurements["three_step_end_to_end_ms"].append(
                (workflow.completed_at - workflow.created_at).total_seconds() * 1000
            )

            steps = await client.list_steps(workflow.id, limit=10)
            step_attempts = [
                await client.list_attempts(workflow.id, step.id, limit=10)
                for step in steps
            ]
            first_attempt = step_attempts[0][0]
            if first_attempt.handler_started_at is None:
                raise RuntimeError("completed first attempt lacks handler start time")
            measurements["first_step_claim_ms"].append(
                (first_attempt.started_at - workflow.created_at).total_seconds() * 1000
            )
            if first_attempt.completed_at is None:
                raise RuntimeError("completed first attempt lacks completion time")
            measurements["handler_to_result_commit_ms"].append(
                (
                    first_attempt.completed_at - first_attempt.handler_started_at
                ).total_seconds()
                * 1000
            )

            event_started = perf_counter()
            await client.list_events(workflow.id, limit=100)
            measurements["event_retrieval_http_ms"].append(
                (perf_counter() - event_started) * 1000
            )

    return {
        "coordinator": base_url,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "samples": sample_count,
        "steps_per_workflow": 3,
        "handler": "json.identity",
        "latency_ms": {
            name: {
                "p50": round(percentile(values, 0.50), 3),
                "p95": round(percentile(values, 0.95), 3),
            }
            for name, values in measurements.items()
        },
        "limitations": [
            "Local single-process measurements, not production benchmarks.",
            "Includes client polling and host scheduling where noted.",
            "No machine-specific pass/fail thresholds are applied.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--samples", type=int, default=25)
    parser.add_argument("--wait-timeout", type=float, default=30.0)
    args = parser.parse_args()
    if not 1 <= args.samples <= 500:
        parser.error("--samples must be between 1 and 500")
    if not 1 <= args.wait_timeout <= 3600:
        parser.error("--wait-timeout must be between 1 and 3600 seconds")
    print(
        json.dumps(
            asyncio.run(measure(args.base_url, args.samples, args.wait_timeout)),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
