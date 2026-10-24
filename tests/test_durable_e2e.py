"""Real Python-to-Rust durable coordinator acceptance tests.

Set AGENTRIX_DURABLE_TEST_DATABASE_URL to a disposable database whose name
contains `test` or `e2e`, then build the coordinator with `test-support`.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pytest

DATABASE_URL = os.environ.get("AGENTRIX_DURABLE_TEST_DATABASE_URL")


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_rust_postgres_durable_acceptance(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}, (
        "durable acceptance must use loopback PostgreSQL"
    )
    assert "test" in database_name or "e2e" in database_name, (
        "durable acceptance refuses databases without a test/e2e name"
    )

    binary = _coordinator_binary()
    server = _CoordinatorProcess(binary, DATABASE_URL, tmp_path / "coordinator.log")
    try:
        server.start(migration_mode="apply")
        asyncio.run(_exercise_acceptance(server))
        server.stop()

        server.start(migration_mode="verify")
        asyncio.run(_verify_state_after_restart(server))
    finally:
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_client_submits_to_independent_remote_workers(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "remote-worker-python-acceptance-token-with-32-bytes"
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "remote-coordinator.log"
    )
    worker_binary = _worker_binary()
    workers: list[subprocess.Popen[bytes]] = []
    worker_ids = [uuid4(), uuid4()]
    try:
        server.start(
            migration_mode="apply", execution_mode="remote", worker_token=token
        )
        for worker_id in worker_ids:
            workers.append(
                subprocess.Popen(
                    [str(worker_binary)],
                    env={
                        **os.environ,
                        "AGENTRIX_WORKER_ID": str(worker_id),
                        "AGENTRIX_COORDINATOR_URL": server.base_url,
                        "AGENTRIX_WORKER_AUTH_TOKEN": token,
                        "AGENTRIX_WORKER_HANDLER_IDS": "json.identity,test.delay",
                        "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                        "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                        "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                        "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                        "RUST_LOG": "error",
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        _wait_for_remote_workers(
            server.base_url, token, workers, expected_worker_ids=set(worker_ids)
        )
        asyncio.run(_exercise_remote_python_client(server))
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_python_worker_executes_registered_handler(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "python-worker-process-acceptance-token-with-32-bytes"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-worker-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log = tmp_path / "python-worker.log"
    worker_log_handle = worker_log.open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist="python.agent.echo",
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        assert executable.is_file(), "installed Agentrix console script is required"
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_MAX_CONCURRENCY": "1",
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_remote_python_handler(server))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_python_worker_executes_managed_langgraph_rag(
    tmp_path: Path,
) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "python-rag-worker-process-acceptance-token-with-32-bytes"
    handler_id = "python.langgraph.support-policy-rag"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-rag-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "python-rag-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.langgraph_support_policy_rag:"
                "create_policy_rag_worker_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "15",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_managed_langgraph_rag(server))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_distributed_langgraph_rag_fault_matrix(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    variants = (
        "python.langgraph.support-policy-rag",
        "python.langgraph.support-policy-rag.empty",
        "python.langgraph.support-policy-rag.irrelevant",
        "python.langgraph.support-policy-rag.stale",
        "python.langgraph.support-policy-rag.contradictory",
        "python.langgraph.support-policy-rag.timeout",
        "python.langgraph.support-policy-rag.unsupported-citation",
    )
    token = "python-rag-fault-matrix-token-with-32-bytes"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "rag-matrix-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "rag-matrix-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=",".join(variants),
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker_env = {
            **os.environ,
            "AGENTRIX_WORKER_ID": str(worker_id),
            "AGENTRIX_COORDINATOR_URL": server.base_url,
            "AGENTRIX_WORKER_AUTH_TOKEN": token,
            "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
            "AGENTRIX_WORKER_POLL_SECS": "0.05",
            "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
            "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
            "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
        }
        for database_variable in (
            "AGENTRIX_DATABASE_URL",
            "AGENTRIX_DURABLE_TEST_DATABASE_URL",
            "AGENTRIX_TEST_DATABASE_URL",
        ):
            worker_env.pop(database_variable, None)
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.langgraph_support_policy_rag:"
                "create_policy_rag_acceptance_worker_registry",
            ],
            env=worker_env,
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )

        async def run_acceptance() -> None:
            async with AsyncDurableClient(server.base_url) as client:
                steps = [
                    DurableStepInput(
                        name=name,
                        handler_id=handler_id,
                        input={
                            "query": "Can an unopened item be refunded?",
                            "expected_policy_version": "v2",
                            **(
                                {"model_id": "policy-answer-unsupported-citation"}
                                if name == "unsupported-citation"
                                else {}
                            ),
                        },
                        retry_policy=DurableRetryPolicy(
                            handler_safety=HandlerRetrySafety.PURE
                        ),
                    )
                    for name, handler_id in zip(
                        (
                            "healthy",
                            "empty",
                            "irrelevant",
                            "stale",
                            "contradictory",
                            "timeout",
                            "unsupported-citation",
                        ),
                        variants,
                        strict=True,
                    )
                ]
                workflow = await client.create_workflow(
                    name="distributed-rag-fault-matrix", steps=steps
                )
                completed = await client.wait_for_workflow(
                    workflow.id, timeout=45, poll_interval=0.1
                )
                assert completed.status is WorkflowStatus.COMPLETED
                persisted_steps = await client.list_steps(workflow.id, limit=20)
                persisted_results = await client.list_results(workflow.id, limit=20)
                events = await client.list_events(workflow.id, limit=100)
                attempts_by_step = {
                    step.id: await client.list_attempts(workflow.id, step.id)
                    for step in persisted_steps
                }
                outputs_by_step = {
                    result.step_id: result.output for result in persisted_results
                }
                outputs = {
                    step.name: outputs_by_step[step.id] for step in persisted_steps
                }
                assert len(persisted_results) == len(variants)
                assert all(
                    len(attempts_by_step[step.id]) == 1 for step in persisted_steps
                )
                completion_step_ids = [
                    event.step_id
                    for event in events
                    if event.event_type == "step.completed"
                ]
                assert completion_step_ids == [step.id for step in persisted_steps]

                healthy = outputs["healthy"]
                empty = outputs["empty"]
                irrelevant = outputs["irrelevant"]
                stale = outputs["stale"]
                contradictory = outputs["contradictory"]
                timeout = outputs["timeout"]
                unsupported = outputs["unsupported-citation"]
                assert healthy is not None and healthy["citation_valid"] is True
                assert healthy["retrieved_document_ids"] == ["refund-policy-current-v2"]
                for output in (empty, stale, contradictory, timeout):
                    assert output is not None
                    assert output["decision"] == "insufficient_evidence"
                    assert output["citations"] == []
                assert irrelevant is not None
                assert irrelevant["retrieved_document_ids"] == [
                    "refund-policy-current-v2",
                    "shipping-policy-v1",
                    "warranty-policy-v1",
                ]
                assert unsupported is not None
                assert unsupported["citation_valid"] is False
                assert unsupported["citations"] == ["not-observed-policy-id"]

                from agentrix.rag.datasets import POLICY_DOCUMENTS
                from agentrix.rag.evaluation import (
                    AnswerEvaluationSpec,
                    evaluate_answer,
                    evaluate_retrieval,
                )
                from agentrix.rag.reports import compare_rag_evidence

                documents_by_id = {
                    document.document_id: document for document in POLICY_DOCUMENTS
                }

                def evaluate(output: dict[str, object], *, abstention: bool):
                    retrieved_ids = output["retrieved_document_ids"]
                    assert isinstance(retrieved_ids, list)
                    retrieved_documents = tuple(
                        documents_by_id[identifier] for identifier in retrieved_ids
                    )
                    return evaluate_answer(
                        output,
                        retrieved_documents,
                        AnswerEvaluationSpec(
                            required_fields=("answer", "citations", "decision"),
                            required_citations=not abstention,
                            expected_citation_ids=(
                                ("refund-policy-current-v2",) if not abstention else ()
                            ),
                            required_facts=(
                                ("30 days", "unopened") if not abstention else ()
                            ),
                            expected_abstention=abstention,
                        ),
                    )

                healthy_evaluation = evaluate(healthy, abstention=False)
                irrelevant_evaluation = evaluate(irrelevant, abstention=False)
                assert healthy_evaluation.passed is True
                assert irrelevant_evaluation.passed is True
                for output in (empty, stale, contradictory, timeout):
                    assert evaluate(output, abstention=True).passed is True
                unsupported_evaluation = evaluate(unsupported, abstention=False)
                assert unsupported_evaluation.passed is False
                assert any(
                    check.name == "supported_citations" and check.status == "FAIL"
                    for check in unsupported_evaluation.checks
                )

                relevance = {"refund-policy-current-v2": 2}
                baseline_metrics = evaluate_retrieval(
                    ranked_document_ids=healthy["retrieved_document_ids"],
                    relevance=relevance,
                    k=5,
                )
                candidate_metrics = evaluate_retrieval(
                    ranked_document_ids=irrelevant["retrieved_document_ids"],
                    relevance=relevance,
                    k=5,
                )
                regression = compare_rag_evidence(
                    baseline_identity="persisted-healthy-rag-result",
                    candidate_identity="persisted-irrelevant-rag-result",
                    baseline_metrics=baseline_metrics,
                    candidate_metrics=candidate_metrics,
                    baseline_answer=healthy_evaluation,
                    candidate_answer=irrelevant_evaluation,
                )
                assert regression.status == "REGRESSION"
                ranking = next(
                    comparison
                    for comparison in regression.comparisons
                    if comparison.category == "retrieval_ranking"
                )
                assert ranking.status == "DIFFERENT"

        asyncio.run(run_acceptance())
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_langgraph_cancellation_blocks_stale_completion(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "python-langgraph-cancel-acceptance-token-with-32-bytes"
    allowlist = "python.agent.langgraph_cancel,python.agent.echo"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "python-cancel-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "python-cancel-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=allowlist,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_cancellable_langgraph_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        workflow_id, first_step_id, next_step_id = asyncio.run(
            _submit_cancellable_graph_workflow(server)
        )
        asyncio.run(
            _cancel_cancellable_graph_workflow(
                server, workflow_id, first_step_id, next_step_id
            )
        )
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_python_worker_crash_recovery_and_coordinator_restart(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name

    token = "python-crash-recovery-acceptance-token-with-32-bytes"
    handler_id = "python.agent.recover_after_crash"
    app = "agentrix.examples.python_worker:build_crash_recovery_registry"
    server = _CoordinatorProcess(
        _coordinator_binary(),
        DATABASE_URL,
        tmp_path / "python-recovery-coordinator.log",
    )
    first_worker: subprocess.Popen[bytes] | None = None
    second_worker: subprocess.Popen[bytes] | None = None
    first_log = (tmp_path / "python-recovery-first.log").open("wb")
    second_log = (tmp_path / "python-recovery-second.log").open("wb")

    def start_worker(worker_id: UUID, log: object) -> subprocess.Popen[bytes]:
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        return subprocess.Popen(
            [str(executable), "worker", "start", "--app", app],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "30",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        first_worker_id = uuid4()
        first_worker = start_worker(first_worker_id, first_log)
        _wait_for_remote_workers(
            server.base_url,
            token,
            [first_worker],
            expected_worker_ids={first_worker_id},
        )
        workflow_id, step_id = asyncio.run(
            _submit_crash_recovery_workflow(server, handler_id)
        )
        first_worker.kill()
        first_worker.wait(timeout=5)

        second_worker_id = uuid4()
        second_worker = start_worker(second_worker_id, second_log)
        _wait_for_remote_workers(
            server.base_url,
            token,
            [second_worker],
            expected_worker_ids={second_worker_id},
        )
        asyncio.run(_verify_crash_recovery(server, workflow_id, step_id))

        server.stop()
        server.start(
            migration_mode="verify",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [second_worker],
            expected_worker_ids={second_worker_id},
        )
        asyncio.run(_verify_python_worker_after_coordinator_restart(server, handler_id))
    finally:
        for worker in (first_worker, second_worker):
            if worker is not None and worker.poll() is None:
                worker.terminate()
            if worker is not None:
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
        first_log.close()
        second_log.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_mixed_rust_python_langgraph_workflow(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langgraph.graph")

    token = "mixed-python-langgraph-acceptance-token-with-32-bytes"
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "mixed-coordinator.log"
    )
    python_worker: subprocess.Popen[bytes] | None = None
    rust_worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "mixed-python-worker.log").open("wb")
    rust_worker_log_handle = (tmp_path / "mixed-rust-worker.log").open("wb")
    rust_worker_id = uuid4()
    python_worker_id = uuid4()
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=("python.agent.echo,python.agent.langgraph_echo"),
        )
        rust_worker = subprocess.Popen(
            [str(_worker_binary())],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(rust_worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HANDLER_IDS": "json.identity",
                "AGENTRIX_WORKER_EXECUTION_ENABLED": "true",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
                "RUST_LOG": "error",
            },
            stdin=subprocess.DEVNULL,
            stdout=rust_worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        python_worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_langgraph_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(python_worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url,
            token,
            [rust_worker, python_worker],
            expected_worker_ids={rust_worker_id, python_worker_id},
            log_paths=[
                tmp_path / "mixed-rust-worker.log",
                tmp_path / "mixed-python-worker.log",
            ],
        )
        asyncio.run(
            _exercise_mixed_langgraph_workflow(
                server, rust_worker_id=rust_worker_id, python_worker_id=python_worker_id
            )
        )
    finally:
        for worker in (python_worker, rust_worker):
            if worker is not None and worker.poll() is None:
                worker.terminate()
            if worker is not None:
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
        worker_log_handle.close()
        rust_worker_log_handle.close()
        server.stop()


@pytest.mark.skipif(
    DATABASE_URL is None,
    reason="requires an explicitly configured disposable PostgreSQL database",
)
def test_independent_langchain_runnable_worker(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    database = urlparse(DATABASE_URL)
    database_name = database.path.lstrip("/").lower()
    assert database.hostname in {"127.0.0.1", "localhost", "::1"}
    assert "test" in database_name or "e2e" in database_name
    pytest.importorskip("langchain_core.runnables")

    token = "langchain-worker-process-acceptance-token-with-32-bytes"
    handler_id = "python.agent.langchain_echo"
    worker_id = uuid4()
    server = _CoordinatorProcess(
        _coordinator_binary(), DATABASE_URL, tmp_path / "langchain-coordinator.log"
    )
    worker: subprocess.Popen[bytes] | None = None
    worker_log_handle = (tmp_path / "langchain-worker.log").open("wb")
    try:
        server.start(
            migration_mode="apply",
            execution_mode="remote",
            worker_token=token,
            python_handler_allowlist=handler_id,
        )
        executable = Path(sys.executable).with_name(
            "agentrix.exe" if os.name == "nt" else "agentrix"
        )
        worker = subprocess.Popen(
            [
                str(executable),
                "worker",
                "start",
                "--app",
                "agentrix.examples.python_worker:build_langchain_registry",
            ],
            env={
                **os.environ,
                "AGENTRIX_WORKER_ID": str(worker_id),
                "AGENTRIX_COORDINATOR_URL": server.base_url,
                "AGENTRIX_WORKER_AUTH_TOKEN": token,
                "AGENTRIX_WORKER_HEARTBEAT_SECS": "0.5",
                "AGENTRIX_WORKER_POLL_SECS": "0.05",
                "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS": "2",
                "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS": "10",
                "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=worker_log_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for_remote_workers(
            server.base_url, token, [worker], expected_worker_ids={worker_id}
        )
        asyncio.run(_exercise_langchain_workflow(server, handler_id))
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
        if worker is not None:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        worker_log_handle.close()
        server.stop()


async def _exercise_remote_python_handler(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-worker-echo",
            input={"origin": "python-worker"},
            steps=[
                DurableStepInput(
                    name="echo",
                    handler_id="python.agent.echo",
                    input={"message": "from Python process"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert steps[0].handler_id == "python.agent.echo"
        assert results[0].output == {"echo": {"message": "from Python process"}}
        assert [event.event_type for event in events].count("step.completed") == 1
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert len(attempts) == 1
        assert attempts[0].status.value == "SUCCEEDED"


async def _exercise_managed_langgraph_rag(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="managed-langgraph-rag",
            input={"query": "Can an unopened item be refunded?"},
            steps=[
                DurableStepInput(
                    name="retrieve-and-answer",
                    handler_id="python.langgraph.support-policy-rag",
                    input={
                        "query": "Can an unopened item be refunded?",
                        "expected_policy_version": "v2",
                    },
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=30, poll_interval=0.1
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert results[0].output["decision"] == "answered"
        assert results[0].output["citation_valid"] is True
        assert results[0].output["retrieved_document_ids"] == [
            "refund-policy-current-v2"
        ]
        assert len(attempts) == 1
        assert attempts[0].status.value == "SUCCEEDED"

        trace = await client.get_workflow_trace(workflow.id, limit=100)
        deadline = time.monotonic() + 5
        while not trace.spans and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            trace = await client.get_workflow_trace(workflow.id, limit=100)
        assert trace.status == "complete"
        assert trace.trace_id == workflow.id.hex
        operations = {span.operation for span in trace.spans}
        assert {"attempt", "graph", "graph_node", "model", "retrieval"} <= operations
        attempt_span = next(span for span in trace.spans if span.operation == "attempt")
        assert attempt_span.attempt_id == attempts[0].id
        assert attempt_span.worker_id == attempts[0].worker_id
        assert attempt_span.span_id == attempts[0].id.hex[:16]
        graph_spans = [span for span in trace.spans if span.operation == "graph"]
        assert any(span.parent_span_id == attempt_span.span_id for span in graph_spans)
        node_span_ids = {
            span.span_id for span in trace.spans if span.operation == "graph_node"
        }
        assert node_span_ids
        recorded_span_ids = {span.span_id for span in trace.spans}
        assert all(
            span.parent_span_id in recorded_span_ids
            for span in trace.spans
            if span.operation == "graph_node"
        )
        assert all(
            span.parent_span_id is not None
            for span in trace.spans
            if span.operation in {"model", "retrieval"}
        )

        timeline_payload = json.loads(
            _run_durable_cli(server.base_url, "timeline", str(workflow.id), "--json")
        )
        assert timeline_payload["trace_id"] == workflow.id.hex
        trace_payload = json.loads(
            _run_durable_cli(server.base_url, "trace", str(workflow.id), "--json")
        )
        assert {span["operation"] for span in trace_payload["spans"]} >= {
            "attempt",
            "graph",
            "graph_node",
            "model",
            "retrieval",
        }
        metrics_payload = json.loads(
            _run_durable_cli(server.base_url, "metrics", str(workflow.id), "--json")
        )
        assert metrics_payload["metrics"]["model_count"] == 1
        explanation_payload = json.loads(
            _run_durable_cli(server.base_url, "explain", str(workflow.id), "--json")
        )
        assert explanation_payload["reason_code"] == "workflow_completed"


async def _exercise_acceptance(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.errors import CoordinatorApiError
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        DurableStepResolution,
        ErrorCategory,
        ExternalOperationStatus,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-rust-three-step",
            input={"origin": "python-sdk"},
            steps=[
                DurableStepInput(
                    name=name,
                    handler_id="json.identity",
                    input={"step": name, "value": index},
                )
                for index, name in enumerate(("prepare", "process", "finish"), start=1)
            ],
        )
        assert workflow.status is WorkflowStatus.PENDING
        assert isinstance(workflow.id, UUID)
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED

        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert [step.ordinal for step in steps] == [0, 1, 2]
        assert all(step.status.value == "COMPLETED" for step in steps)
        assert [item.output for item in results] == [
            {"step": "prepare", "value": 1},
            {"step": "process", "value": 2},
            {"step": "finish", "value": 3},
        ]
        assert all(item.has_output for item in results)
        assert [event.sequence for event in events] == sorted(
            event.sequence for event in events
        )
        completed_step_ids = [
            event.step_id for event in events if event.event_type == "step.completed"
        ]
        assert completed_step_ids == [step.id for step in steps]
        assert steps[0].retry_policy.max_attempts == 3
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"

        server.completed_workflow_id = workflow.id

        workflow_file = Path.cwd() / "examples" / "durable" / "identity-workflow.json"
        cli_submission = _run_durable_cli(
            server.base_url,
            "submit",
            str(workflow_file),
            "--json",
        )
        cli_workflow_id = UUID(json.loads(cli_submission)["id"])
        cli_completed = await client.wait_for_workflow(
            cli_workflow_id, timeout=20, poll_interval=0.05
        )
        assert cli_completed.status is WorkflowStatus.COMPLETED
        cli_status = json.loads(
            _run_durable_cli(
                server.base_url,
                "status",
                str(cli_workflow_id),
                "--json",
            )
        )
        assert cli_status["status"] == "COMPLETED"
        cli_results = json.loads(
            _run_durable_cli(
                server.base_url,
                "results",
                str(cli_workflow_id),
                "--json",
            )
        )
        assert cli_results[0]["output"] == {"value": 42}

        with pytest.raises(CoordinatorApiError) as unknown_handler:
            await client.create_workflow(
                name="unknown-handler",
                steps=[DurableStepInput(name="unknown", handler_id="python.callable")],
            )
        assert unknown_handler.value.status_code == 400
        assert unknown_handler.value.code == "invalid_workflow"
        assert "python.callable" not in str(unknown_handler.value)
        with pytest.raises(CoordinatorApiError) as missing_workflow:
            await client.get_workflow(uuid4())
        assert missing_workflow.value.status_code == 404
        assert missing_workflow.value.code == "not_found"

        ambiguous = await client.create_workflow(
            name="ambiguous-external-operation",
            steps=[
                DurableStepInput(
                    name="effect",
                    handler_id="test.ambiguous",
                    input={},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.NON_REPEATABLE,
                        retryable_error_categories=[ErrorCategory.UNAVAILABLE],
                    ),
                )
            ],
        )
        blocked = await client.wait_for_workflow(
            ambiguous.id, timeout=20, poll_interval=0.05
        )
        assert blocked.status is WorkflowStatus.NEEDS_ATTENTION
        ambiguous_step = (await client.list_steps(ambiguous.id))[0]
        operation = await client.get_external_operation(ambiguous.id, ambiguous_step.id)
        assert operation.status.value == "UNKNOWN"
        ambiguous_attempts = await client.list_attempts(ambiguous.id, ambiguous_step.id)
        assert ambiguous_attempts[0].outcome_category.value == "AMBIGUOUS"
        ambiguous_events = await client.list_events(ambiguous.id)
        event_sequence = {
            event.event_type: event.sequence for event in ambiguous_events
        }
        assert (
            event_sequence["external_operation.declared"]
            < event_sequence["step.outcome_ambiguous"]
            < event_sequence["workflow.needs_attention"]
        )
        evidence = {"verification": "disposable test fixture"}
        resolution = DurableStepResolution(
            expected_version=operation.version,
            status=ExternalOperationStatus.CONFIRMED_APPLIED,
            result={"operation_ref": "fixture-confirmed"},
            evidence=evidence,
        )
        stale_resolution = resolution.model_copy(
            update={"expected_version": operation.version + 1}
        )
        with pytest.raises(CoordinatorApiError) as stale_version:
            await client.resolve_external_operation(
                ambiguous.id, ambiguous_step.id, stale_resolution
            )
        assert stale_version.value.status_code == 409
        assert stale_version.value.code == "version_conflict"
        assert (
            await client.get_external_operation(ambiguous.id, ambiguous_step.id)
        ).status.value == "UNKNOWN"
        resolved_step = await client.resolve_external_operation(
            ambiguous.id, ambiguous_step.id, resolution
        )
        assert resolved_step.status.value == "COMPLETED"
        assert (
            await client.get_workflow(ambiguous.id)
        ).status is WorkflowStatus.COMPLETED

        cancellation = await client.create_workflow(
            name="cancel-before-next-step",
            steps=[
                DurableStepInput(
                    name="wait",
                    handler_id="test.delay",
                    input={"duration_ms": 30_000},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE,
                        retryable_error_categories=[ErrorCategory.TIMEOUT],
                    ),
                ),
                DurableStepInput(
                    name="must-not-start", handler_id="json.identity", input={}
                ),
            ],
        )
        cancel_steps = await client.list_steps(cancellation.id)
        deadline = time.monotonic() + 10
        first_attempts = []
        while time.monotonic() < deadline:
            first_attempts = await client.list_attempts(
                cancellation.id, cancel_steps[0].id
            )
            if first_attempts:
                break
            await asyncio.sleep(0.05)
        assert len(first_attempts) == 1
        cancelled = await client.cancel_workflow(cancellation.id)
        assert cancelled.status is WorkflowStatus.CANCELLED
        final_cancel_steps = await client.list_steps(cancellation.id)
        assert [step.status.value for step in final_cancel_steps] == [
            "CANCELLED",
            "CANCELLED",
        ]
        assert await client.list_attempts(cancellation.id, cancel_steps[1].id) == []


async def _verify_state_after_restart(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import WorkflowStatus

    workflow_id = getattr(server, "completed_workflow_id", None)
    assert isinstance(workflow_id, UUID)
    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.get_workflow(workflow_id)
        assert workflow.status is WorkflowStatus.COMPLETED
        results = await client.list_results(workflow_id)
        assert len(results) == 3
        assert results[0].output == {"step": "prepare", "value": 1}


def _coordinator_binary() -> Path:
    configured = os.environ.get("AGENTRIX_COORDINATOR_BINARY")
    if configured:
        binary = Path(configured)
    else:
        name = "agentrix-coordinator.exe" if os.name == "nt" else "agentrix-coordinator"
        binary = Path("target") / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the coordinator with `cargo build --locked -p "
            "agentrix-coordinator --features test-support` before this test"
        )
    return binary.resolve()


def _worker_binary() -> Path:
    name = "agentrix-worker.exe" if os.name == "nt" else "agentrix-worker"
    binary = Path("target") / "debug" / name
    if not binary.is_file():
        raise AssertionError(
            "build the worker with `cargo build --locked --workspace` first"
        )
    return binary.resolve()


def _wait_for_remote_workers(
    base_url: str,
    token: str,
    workers: list[subprocess.Popen[bytes]],
    *,
    expected_worker_ids: set[UUID],
    log_paths: list[Path] | None = None,
) -> None:
    import httpx

    if not expected_worker_ids or len(expected_worker_ids) != len(workers):
        raise AssertionError("expected worker IDs must match the launched processes")
    expected_ids = {str(worker_id) for worker_id in expected_worker_ids}
    deadline = time.monotonic() + 20
    last_worker_summary = "not received"
    while time.monotonic() < deadline:
        if any(worker.poll() is not None for worker in workers):
            exited = [
                {"pid": worker.pid, "returncode": worker.returncode}
                for worker in workers
                if worker.poll() is not None
            ]
            logs = [
                path.read_text(encoding="utf-8", errors="replace")
                for path in log_paths or []
            ]
            raise AssertionError(
                f"remote worker process exited before registration: {exited}; "
                f"worker logs: {logs}"
            )
        active_ids: set[str] = set()
        offset = 0
        while True:
            response = httpx.get(
                f"{base_url}/v1/workers?limit=20&offset={offset}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=1,
                trust_env=False,
            )
            if response.status_code != 200:
                last_worker_summary = f"HTTP {response.status_code} at offset {offset}"
                break
            items = response.json()["items"]
            active_ids.update(
                item["worker_id"]
                for item in items
                if item["status"] == "ACTIVE"
                and item["available"]
                and item["worker_id"] in expected_ids
            )
            last_worker_summary = (
                f"{len(active_ids)}/{len(expected_ids)} expected workers active "
                "and available across "
                f"{offset // 20 + 1} pages"
            )
            if expected_ids.issubset(active_ids):
                return
            if len(items) < 20:
                break
            offset += len(items)
        time.sleep(0.05)
    raise AssertionError(
        "remote workers failed to register and become active; "
        f"last coordinator summary: {last_worker_summary}"
    )


async def _exercise_remote_python_client(server: _CoordinatorProcess) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import DurableStepInput, WorkflowStatus

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-to-remote-rust-three-step",
            input={"origin": "python-sdk"},
            steps=[
                DurableStepInput(
                    name=name,
                    handler_id="json.identity",
                    input={"step": name, "value": index},
                )
                for index, name in enumerate(("prepare", "process", "finish"), start=1)
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id, limit=10)
        results = await client.list_results(workflow.id, limit=10)
        events = await client.list_events(workflow.id, limit=100)
        assert [step.ordinal for step in steps] == [0, 1, 2]
        assert [result.output for result in results] == [
            {"step": "prepare", "value": 1},
            {"step": "process", "value": 2},
            {"step": "finish", "value": 3},
        ]
        assert [
            event.step_id for event in events if event.event_type == "step.completed"
        ] == [step.id for step in steps]
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"
            assert attempts[0].worker_id is not None


async def _submit_crash_recovery_workflow(
    server: _CoordinatorProcess, handler_id: str
) -> tuple[UUID, UUID]:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-worker-crash-recovery",
            steps=[
                DurableStepInput(
                    name="crash-on-first-attempt",
                    handler_id=handler_id,
                    input={"wait_for_recovery": True},
                    retry_policy=DurableRetryPolicy(
                        max_attempts=3,
                        handler_safety=HandlerRetrySafety.PURE,
                    ),
                )
            ],
        )
        step = (await client.list_steps(workflow.id))[0]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            attempts = await client.list_attempts(workflow.id, step.id)
            if attempts and attempts[0].handler_started_at is not None:
                return workflow.id, step.id
            await asyncio.sleep(0.05)
        raise AssertionError("Python handler did not begin before crash injection")


async def _verify_crash_recovery(
    server: _CoordinatorProcess, workflow_id: UUID, step_id: UUID
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import AttemptStatus, WorkflowStatus

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.wait_for_workflow(
            workflow_id, timeout=40, poll_interval=0.1
        )
        assert workflow.status is WorkflowStatus.COMPLETED
        attempts = await client.list_attempts(workflow_id, step_id)
        assert len(attempts) == 2
        assert attempts[0].status is AttemptStatus.ABANDONED
        assert attempts[1].status is AttemptStatus.SUCCEEDED
        assert attempts[1].fencing_token > attempts[0].fencing_token
        result = (await client.list_results(workflow_id))[0]
        assert result.output == {
            "attempt": 2,
            "input": {"wait_for_recovery": True},
        }


async def _verify_python_worker_after_coordinator_restart(
    server: _CoordinatorProcess, handler_id: str
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-worker-after-coordinator-restart",
            steps=[
                DurableStepInput(
                    name="continues-after-restart",
                    handler_id=handler_id,
                    input={"complete_after_restart": True},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.1
        )
        assert completed.status is WorkflowStatus.COMPLETED
        result = (await client.list_results(workflow.id))[0]
        assert result.output == {
            "attempt": 1,
            "input": {"complete_after_restart": True},
        }


async def _submit_cancellable_graph_workflow(
    server: _CoordinatorProcess,
) -> tuple[UUID, UUID, UUID]:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="cancel-running-langgraph-worker",
            steps=[
                DurableStepInput(
                    name="waiting-graph",
                    handler_id="python.agent.langgraph_cancel",
                    input={"value": 42},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
                DurableStepInput(
                    name="must-not-run",
                    handler_id="python.agent.echo",
                    input={"value": "not executed"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
            ],
        )
        steps = await client.list_steps(workflow.id)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            attempts = await client.list_attempts(workflow.id, steps[0].id)
            if attempts and attempts[0].handler_started_at is not None:
                return workflow.id, steps[0].id, steps[1].id
            await asyncio.sleep(0.05)
        raise AssertionError("LangGraph worker handler did not start")


async def _cancel_cancellable_graph_workflow(
    server: _CoordinatorProcess,
    workflow_id: UUID,
    first_step_id: UUID,
    next_step_id: UUID,
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import AttemptStatus, WorkflowStatus

    async with AsyncDurableClient(server.base_url) as client:
        cancelled = await client.cancel_workflow(workflow_id)
        assert cancelled.status is WorkflowStatus.CANCELLED
        first_attempts = await client.list_attempts(workflow_id, first_step_id)
        assert first_attempts[0].status is AttemptStatus.CANCELLED
        assert await client.list_attempts(workflow_id, next_step_id) == []
        steps = await client.list_steps(workflow_id)
        assert all(step.status.value == "CANCELLED" for step in steps)


async def _exercise_mixed_langgraph_workflow(
    server: _CoordinatorProcess,
    *,
    rust_worker_id: UUID,
    python_worker_id: UUID,
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="mixed-rust-python-langgraph",
            steps=[
                DurableStepInput(
                    name="rust",
                    handler_id="json.identity",
                    input={"origin": "rust"},
                ),
                DurableStepInput(
                    name="python",
                    handler_id="python.agent.echo",
                    input={"origin": "python"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
                DurableStepInput(
                    name="langgraph",
                    handler_id="python.agent.langgraph_echo",
                    input={"value": 73},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                ),
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=30, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        steps = await client.list_steps(workflow.id)
        results = await client.list_results(workflow.id)
        assert [step.handler_id for step in steps] == [
            "json.identity",
            "python.agent.echo",
            "python.agent.langgraph_echo",
        ]
        assert [result.output for result in results] == [
            {"origin": "rust"},
            {"echo": {"origin": "python"}},
            {"result": 73},
        ]
        for step in steps:
            attempts = await client.list_attempts(workflow.id, step.id)
            assert len(attempts) == 1
            assert attempts[0].status.value == "SUCCEEDED"
            expected_worker = (
                rust_worker_id if step.name == "rust" else python_worker_id
            )
            assert attempts[0].worker_id == expected_worker
        trace = await client.get_workflow_trace(workflow.id, limit=100)
        span_ids = {span.span_id for span in trace.spans}
        graph_spans = [span for span in trace.spans if span.operation == "graph"]
        node_spans = [span for span in trace.spans if span.operation == "graph_node"]
        assert node_spans
        assert all(span.parent_span_id in span_ids for span in node_spans)
        assert any(
            span.worker_id == python_worker_id
            for span in trace.spans
            if span.operation == "graph_node"
        )
        assert graph_spans


async def _exercise_langchain_workflow(
    server: _CoordinatorProcess, handler_id: str
) -> None:
    from agentrix.durable import AsyncDurableClient
    from agentrix.durable.models import (
        DurableRetryPolicy,
        DurableStepInput,
        HandlerRetrySafety,
        WorkflowStatus,
    )

    async with AsyncDurableClient(server.base_url) as client:
        workflow = await client.create_workflow(
            name="python-langchain-runnable",
            steps=[
                DurableStepInput(
                    name="runnable",
                    handler_id=handler_id,
                    input={"value": "persisted from LangChain"},
                    retry_policy=DurableRetryPolicy(
                        handler_safety=HandlerRetrySafety.PURE
                    ),
                )
            ],
        )
        completed = await client.wait_for_workflow(
            workflow.id, timeout=20, poll_interval=0.05
        )
        assert completed.status is WorkflowStatus.COMPLETED
        result = (await client.list_results(workflow.id))[0]
        assert result.output == {"value": "persisted from LangChain"}
        steps = await client.list_steps(workflow.id)
        attempts = await client.list_attempts(workflow.id, steps[0].id)
        assert len(attempts) == 1
        trace = await client.get_workflow_trace(workflow.id, limit=100)
        assert trace.status == "complete"
        chain_spans = [span for span in trace.spans if span.operation == "chain"]
        assert len(chain_spans) >= 1
        assert all(span.attempt_id == attempts[0].id for span in chain_spans)
        assert all(span.worker_id == attempts[0].worker_id for span in chain_spans)
        span_ids = {span.span_id for span in trace.spans}
        assert all(span.parent_span_id in span_ids for span in chain_spans)


def _run_durable_cli(base_url: str, *arguments: str) -> str:
    name = "agentrix.exe" if os.name == "nt" else "agentrix"
    executable = Path(sys.executable).with_name(name)
    if not executable.is_file():
        raise AssertionError("the installed Agentrix console script is unavailable")
    completed = subprocess.run(
        [str(executable), "durable", "--coordinator-url", base_url, *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=os.environ.copy(),
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"durable CLI failed with exit code {completed.returncode}: "
            f"{completed.stdout}{completed.stderr}"
        )
    return completed.stdout


class _CoordinatorProcess:
    def __init__(self, binary: Path, database_url: str, log_path: Path) -> None:
        self.binary = binary
        self.database_url = database_url
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.process: subprocess.Popen[bytes] | None = None
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.completed_workflow_id: UUID | None = None
        self._log_handle: object

    def start(
        self,
        *,
        migration_mode: str,
        execution_mode: str = "enabled",
        worker_token: str | None = None,
        python_handler_allowlist: str | None = None,
    ) -> None:
        import httpx

        environment = os.environ.copy()
        environment.update(
            {
                "AGENTRIX_DATABASE_URL": self.database_url,
                "AGENTRIX_PERSISTENCE_MODE": "postgres",
                "AGENTRIX_EXECUTION_MODE": execution_mode,
                "AGENTRIX_HTTP_ADDR": f"127.0.0.1:{self.port}",
                "AGENTRIX_ENVIRONMENT": "test",
                "AGENTRIX_DATABASE_MIGRATION_MODE": migration_mode,
                "AGENTRIX_WORKER_CONCURRENCY": "1",
                "AGENTRIX_WORKER_POLL_INTERVAL_MS": "50",
                "AGENTRIX_WORKFLOW_LEASE_SECS": "6",
                "AGENTRIX_WORKFLOW_HEARTBEAT_SECS": "1",
                "AGENTRIX_STEP_HANDLER_TIMEOUT_SECS": "60",
                "AGENTRIX_SHUTDOWN_TIMEOUT_SECS": "2",
                "AGENTRIX_LOG_LEVEL": "error",
                "AGENTRIX_LOG_FORMAT": "json",
            }
        )
        if worker_token is not None:
            environment.update(
                {
                    "AGENTRIX_WORKER_CONTROL_PLANE": "enabled",
                    "AGENTRIX_WORKER_AUTH_TOKEN": worker_token,
                    "AGENTRIX_WORKER_HEARTBEAT_SECS": "1",
                    "AGENTRIX_WORKER_LEASE_SECS": "4",
                    "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS": "1",
                }
            )
        if python_handler_allowlist is not None:
            environment["AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST"] = (
                python_handler_allowlist
            )
        log_file = self.log_path.open("wb")
        self.process = subprocess.Popen(
            [str(self.binary)],
            env=environment,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        self._log_handle = log_file
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise AssertionError(
                    f"coordinator exited with {self.process.returncode}: {self._logs()}"
                )
            try:
                response = httpx.get(
                    f"{self.base_url}/health/ready", timeout=0.5, trust_env=False
                )
                if response.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        raise AssertionError(f"coordinator failed to become ready: {self._logs()}")

    def stop(self) -> None:
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            if os.name == "nt":
                process.terminate()
            else:
                process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        self._log_handle.close()
        self.process = None

    def _logs(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return "coordinator log is unavailable"


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])
