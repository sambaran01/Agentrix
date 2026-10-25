"""Summarize retained distributed stress reports and plan controlled profiles.

This is an offline preflight tool. It reads existing JSON reports only and
never starts a coordinator, worker, container, or database connection.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INPUTS = (
    ROOT / "target/distributed/m46-baseline-10.json",
    ROOT / "target/distributed/m46-moderate-50.json",
    ROOT / "target/distributed/m46-stress-100.json",
    ROOT / "target/distributed/m46-sustained-600s.json",
)
DEFAULT_OUTPUT = ROOT / "target/distributed/m46-profile-preflight.json"


def _load_report(path: Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read report {path}: {error}") from error
    if not isinstance(report, dict):
        raise ValueError(f"report must be a JSON object: {path}")
    if report.get("schema_version") != "agentrix-distributed-stress/v1":
        raise ValueError(f"unsupported stress report schema: {path}")
    if report.get("status") != "passed":
        raise ValueError(f"stress report did not pass: {path}")
    return report


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def _run_summary(path: Path, report: dict[str, Any]) -> dict[str, Any]:
    profile = report["profile"]
    metrics = report["metrics"]
    topology = report["topology"]
    claim = metrics["persisted_claim_to_handler_start_latency"]
    handler = metrics["persisted_handler_start_to_commit_latency"]
    attempt = metrics["persisted_attempt_start_to_commit_latency"]
    workflow_p50s = [
        values["p50"]
        for values in metrics["workflow_end_to_end_latency_by_workload"].values()
    ]
    connections = report["postgres_connection_usage"]
    return {
        "source": _relative(path),
        "status": report["status"],
        "seed": report["seed"],
        "requested_concurrency": profile["requested_concurrency"],
        "measured_workflows": profile["measured_workflows"],
        "warmups_per_workload": profile["warmups_per_workload"],
        "warmups_excluded": profile["warmups_excluded_from_measurements"],
        "measured_duration_seconds": profile["measured_duration_seconds"],
        "completed_workflows_per_second": metrics["completed_workflows_per_second"],
        "median_workload_p50_end_to_end_ms": statistics.median(workflow_p50s),
        "workload_sample_counts": metrics["measured_sample_count_by_workload"],
        "worker_topology": {
            "rust_processes": topology["rust_worker_processes"],
            "python_processes": topology["python_worker_processes"],
            "worker_concurrency": topology["worker_concurrency"],
        },
        "diagnostics_enabled": profile["diagnostics_enabled"],
        "otel_export_enabled": profile["otel_export_enabled"],
        "timings_ms": {
            "persisted_claim_to_handler_start": {
                "p50": claim["p50"],
                "p95": claim["p95"],
                "sample_count": claim["sample_count"],
            },
            "persisted_handler_start_to_commit": {
                "p50": handler["p50"],
                "p95": handler["p95"],
                "sample_count": handler["sample_count"],
            },
            "persisted_attempt_start_to_commit": {
                "p50": attempt["p50"],
                "p95": attempt["p95"],
                "sample_count": attempt["sample_count"],
            },
            "workflow_end_to_end_by_workload": {
                name: {"p50": values["p50"], "p95": values["p95"]}
                for name, values in metrics[
                    "workflow_end_to_end_latency_by_workload"
                ].items()
            },
        },
        "database_connections": {
            "peak_total": connections.get("peak_database_connections"),
            "peak_active": connections.get("peak_active_database_connections"),
            "configured_max_connections": connections.get("max_connections_setting"),
            "samples": connections.get("sample_count"),
            "sampling_interval_seconds": 0.25,
        },
        "process_resources": report["process_resources"],
        "environment": report["environment"],
    }


def _normalized_environment(environment: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in environment.items()
        if key not in {"database_name", "isolated_schema"}
    }


def _runner_command(
    *,
    output: str,
    concurrency: int = 50,
    rust_workers: int = 2,
    python_workers: int = 2,
    worker_concurrency: int = 1,
    workflows: int = 300,
) -> str:
    return (
        "pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 "
        f"-Workflows {workflows} -WarmupsPerWorkload 3 "
        f"-Concurrency {concurrency} -RustWorkers {rust_workers} "
        f"-PythonWorkers {python_workers} -WorkerConcurrency {worker_concurrency} "
        f"-Output target/distributed/{output}"
    )


def _experiment_plan() -> dict[str, Any]:
    return {
        "fixed_conditions": {
            "workflows_per_run": 300,
            "warmups_per_workload": 3,
            "warmups_excluded": True,
            "fixture_seed": 462026,
            "workloads": ["pure", "mixed", "langgraph", "rag", "retry", "diagnostic"],
            "default_worker_processes": {"rust": 2, "python": 2},
            "default_worker_concurrency": 1,
            "otel_export": False,
            "database_runner": "scripts/run_m46_distributed_stress.ps1",
            "comparison_rule": (
                "Change one factor per run group; keep all other settings fixed."
            ),
        },
        "experiments": [
            {
                "factor": "client_submission_concurrency",
                "levels": [10, 50, 100],
                "status": "runnable_with_existing_harness",
                "commands": [
                    _runner_command(
                        output=f"m46-profile-concurrency-{value}.json",
                        concurrency=value,
                    )
                    for value in (10, 50, 100)
                ],
            },
            {
                "factor": "worker_execution_concurrency_per_process",
                "levels": [1, 2, 4],
                "status": "runnable_with_existing_harness",
                "clarification": (
                    "This is task concurrency per worker process, not process count."
                ),
                "commands": [
                    _runner_command(
                        output=f"m46-profile-worker-concurrency-{value}.json",
                        worker_concurrency=value,
                    )
                    for value in (1, 2, 4)
                ],
            },
            {
                "factor": "total_worker_process_count",
                "requested_levels": [1, 2, 4],
                "status": "partially_blocked_by_existing_harness",
                "supported_level": 4,
                "blocker": (
                    "Both the PowerShell runner and run_stress.py require at least "
                    "two Rust and two Python worker processes. Total process counts "
                    "1 and 2 cannot be run; 4 total (2 Rust + 2 Python) is the minimum."
                ),
            },
            {
                "factor": "rust_worker_process_count",
                "levels": [2, 3, 4],
                "fixed_python_processes": 2,
                "status": "runnable_with_existing_harness",
                "commands": [
                    _runner_command(
                        output=f"m46-profile-rust-workers-{count}.json",
                        rust_workers=count,
                    )
                    for count in (2, 3, 4)
                ],
            },
            {
                "factor": "python_worker_process_count",
                "levels": [2, 3, 4],
                "fixed_rust_processes": 2,
                "status": "runnable_with_existing_harness",
                "commands": [
                    _runner_command(
                        output=f"m46-profile-python-workers-{count}.json",
                        python_workers=count,
                    )
                    for count in (2, 3, 4)
                ],
            },
            {
                "factor": "diagnostics_enabled",
                "levels": [False, True],
                "status": "not_configurable_in_existing_harness",
                "blocker": (
                    "run_stress.py sets AGENTRIX_DIAGNOSTICS_ENABLED=true for the "
                    "coordinator and workers and reports diagnostics_enabled=true. "
                    "--Otlp only changes export mode; it does not disable diagnostics."
                ),
            },
            {
                "factor": "poll_interval",
                "status": "not_configurable_in_existing_harness",
                "baseline_values": {
                    "coordinator_worker_claim_poll_ms": 50,
                    "python_worker_claim_poll_ms": 50,
                    "client_workflow_status_poll_ms": 50,
                },
                "safe_candidate_values_ms": [50, 100, 250],
                "blocker": (
                    "All three values are fixed in run_stress.py. The SDK status "
                    "poll supports 50 ms through 60 s; the Python worker supports "
                    "20 ms through 60 s; coordinator worker polling supports "
                    "20 ms through 5 s. Vary each component separately after the "
                    "harness exposes an override."
                ),
            },
            {
                "factor": "coordinator_database_pool_size",
                "status": "not_configurable_in_existing_harness",
                "baseline_value": 32,
                "safe_candidate_values": [16, 32, 64],
                "blocker": (
                    "run_stress.py explicitly sets AGENTRIX_DATABASE_POOL_SIZE=32, "
                    "overriding inherited environment. The coordinator supports "
                    "pool sizes 1 through 100, but this harness has no CLI override."
                ),
            },
        ],
    }


def build_preflight(paths: list[Path]) -> dict[str, Any]:
    records = [(path, _load_report(path)) for path in paths]
    summaries = [_run_summary(path, report) for path, report in records]
    environments = [
        _normalized_environment(report["environment"]) for _, report in records
    ]
    topologies = [report["topology"] for _, report in records]
    profiles = [report["profile"] for _, report in records]
    sample_counts = [profile["measured_workflows"] for profile in profiles]
    concurrency_rates = {
        report["profile"]["requested_concurrency"]: report["metrics"][
            "completed_workflows_per_second"
        ]
        for _, report in records
    }
    rate_10 = concurrency_rates.get(10)
    rate_100 = concurrency_rates.get(100)
    by_concurrency = {
        summary["requested_concurrency"]: summary for summary in summaries
    }
    low_concurrency = by_concurrency.get(10)
    high_concurrency = by_concurrency.get(100)
    median_latency_change = None
    if low_concurrency is not None and high_concurrency is not None:
        low_latency = low_concurrency["median_workload_p50_end_to_end_ms"]
        high_latency = high_concurrency["median_workload_p50_end_to_end_ms"]
        median_latency_change = high_latency / low_latency if low_latency else None
    return {
        "schema_version": "agentrix-scaling-profile-preflight/v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "offline_preflight_only",
        "database_backed_runs_started": False,
        "raw_inputs": [_relative(path) for path in paths],
        "comparison_checks": {
            "environment_matches_except_database_schema": all(
                environment == environments[0] for environment in environments[1:]
            ),
            "worker_topology_matches": all(
                topology == topologies[0] for topology in topologies[1:]
            ),
            "fixture_seed_matches": len({report["seed"] for _, report in records}) == 1,
            "workload_set_matches": len(
                {tuple(profile["workloads"]) for profile in profiles}
            )
            == 1,
            "warmup_count_matches": len(
                {profile["warmups_per_workload"] for profile in profiles}
            )
            == 1,
            "measured_workflow_count_matches": len(set(sample_counts)) == 1,
            "diagnostics_setting_matches": len(
                {profile["diagnostics_enabled"] for profile in profiles}
            )
            == 1,
            "otel_setting_matches": len(
                {profile["otel_export_enabled"] for profile in profiles}
            )
            == 1,
        },
        "observed_throughput": {
            "runs": [
                {
                    "source": summary["source"],
                    "requested_concurrency": summary["requested_concurrency"],
                    "measured_workflows": summary["measured_workflows"],
                    "workflows_per_second": summary["completed_workflows_per_second"],
                }
                for summary in summaries
            ],
            "concurrency_10_to_100_relative_change_percent": (
                (rate_100 / rate_10 - 1) * 100
                if rate_10 is not None and rate_100 is not None
                else None
            ),
            "interpretation": (
                "Throughput rises only slightly across retained profiles, but "
                "sample count changes with concurrency and there are no repeated "
                "matched-size runs. This does not establish a platform ceiling or "
                "a platform bottleneck."
            ),
        },
        "ranked_bottleneck_evidence": [
            {
                "rank": 1,
                "finding": "Client-side batch barrier is a confirmed pacing mechanism.",
                "evidence": (
                    "The harness awaits each whole asyncio.gather batch before "
                    "submitting the next one. Workflows are closed-loop create, "
                    "poll, list results, validate."
                ),
                "confidence": "mechanism confirmed; throughput impact unquantified",
            },
            {
                "rank": 2,
                "finding": (
                    "Workflow-level waiting grows sharply at higher concurrency."
                ),
                "evidence": {
                    "median_workload_p50_end_to_end_ms_by_concurrency": {
                        str(summary["requested_concurrency"]): summary[
                            "median_workload_p50_end_to_end_ms"
                        ]
                        for summary in summaries
                    },
                    "concurrency_100_to_10_latency_ratio": median_latency_change,
                    "workflow_rate_10_to_100_change_percent": (
                        (rate_100 / rate_10 - 1) * 100
                        if rate_10 is not None and rate_100 is not None
                        else None
                    ),
                },
                "confidence": (
                    "observed; cannot distinguish client batch delay from worker "
                    "queueing or server-side scheduling"
                ),
            },
            {
                "rank": 3,
                "finding": "PostgreSQL pool or query saturation is not demonstrated.",
                "evidence": {
                    "sampled_peak_active_connections": [
                        {
                            "source": summary["source"],
                            "concurrency": summary["requested_concurrency"],
                            "peak": summary["database_connections"]["peak_active"],
                        }
                        for summary in summaries
                    ],
                    "coordinator_pool_size": 32,
                    "pool_configuration_source": "benchmarks/distributed/run_stress.py",
                },
                "confidence": (
                    "low: samples are global, not coordinator-pool usage, and no "
                    "pool-acquire or per-query durations are available"
                ),
            },
            {
                "rank": 4,
                "finding": (
                    "CPU and memory pressure cannot be ranked from retained data."
                ),
                "evidence": (
                    "psutil is unavailable; host memory and process CPU/RSS are null."
                ),
                "confidence": "unavailable",
            },
        ],
        "client_pacing": {
            "submission_pattern": (
                "Submits an asyncio.gather batch of at most --concurrency workflows, "
                "waits for every workflow in that batch to finish, then submits the "
                "next batch."
            ),
            "per_workflow_pattern": (
                "create_workflow -> wait_for_workflow (50 ms status polling) -> "
                "list_results -> result validation."
            ),
            "assessment": (
                "The client has a closed-loop batch barrier. A slow workflow delays "
                "the next batch's submission; offered load is not a continuous "
                "open-loop arrival stream. This can pace throughput, but current "
                "reports do not quantify how much."
            ),
            "source": "benchmarks/distributed/run_stress.py",
        },
        "timing_limits": {
            "available": [
                "Client end-to-end workflow latency by workload.",
                "Persisted claim-to-handler-start timestamp difference.",
                "Persisted handler-start-to-commit timestamp difference.",
                "Persisted attempt-start-to-commit timestamp difference.",
                "Sampled total and active PostgreSQL connection counts.",
            ],
            "unavailable_or_not_isolated": [
                "Per-request submission latency.",
                "A persisted queue-entered timestamp and true queue wait.",
                "Claim request/response latency.",
                "Database pool-acquire wait and individual SQL query duration.",
                "Result submission request latency.",
                "Separate Rust handler execution duration.",
                "Coordinator queue depth.",
                "Per-process CPU/RSS and host total memory (psutil unavailable).",
            ],
            "interpretation": (
                "Persisted stage differences include multiple events and are not "
                "isolated database timings. Connection counts are sampled every "
                "250 ms and cannot establish pool saturation or query contention."
            ),
        },
        "runs": summaries,
        "experiment_plan": _experiment_plan(),
        "next_step": (
            "After the database slot is scheduled, run the supported command groups "
            "with one variable changed per group. Diagnostics, poll, and pool-size "
            "experiments need an isolated harness override before they can be run."
        ),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inputs",
        nargs="+",
        type=Path,
        default=list(DEFAULT_INPUTS),
        help="existing distributed stress JSON files to inspect (no database access)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="preflight JSON output under ignored target/",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    paths = [path if path.is_absolute() else ROOT / path for path in args.inputs]
    output = args.output if args.output.is_absolute() else ROOT / args.output
    try:
        report = build_preflight(paths)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    except (KeyError, TypeError, ValueError) as error:
        print(f"profile preflight failed: {error}", file=sys.stderr)
        return 2
    print(f"Wrote offline profile preflight: {_relative(output)}")
    print("Database-backed profiles were not run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
