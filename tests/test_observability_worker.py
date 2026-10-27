from __future__ import annotations

import http.client
from pathlib import Path
from runpy import run_path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("psycopg", reason="observability benchmark tests require pgvector")

from agentrix.durable import DurableWorkflowInput
from agentrix.examples.observability_worker import (
    _rag_answer_passes,
    build_observability_benchmark_worker_registry,
)

fixture_steps = run_path(
    str(
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "observability"
        / "run_baseline.py"
    )
)["fixture_steps"]


def test_observability_benchmark_registry_composes_shared_handlers() -> None:
    registry = build_observability_benchmark_worker_registry()
    identifiers = registry.identifiers()

    assert "python.agent.echo" in identifiers
    assert "python.agent.delay" in identifiers
    assert "python.agent.wait_for_cancel" in identifiers
    assert len(identifiers) == len(set(identifiers))


@pytest.mark.parametrize("workload", ["simple", "agent", "rag"])
def test_observability_benchmark_fixtures_match_durable_schema(
    workload: str,
) -> None:
    DurableWorkflowInput(
        name="benchmark-fixture",
        steps=fixture_steps(workload, 0),
    )


def test_observability_rag_evaluation_checks_answer_and_abstention() -> None:
    answer = {
        "answer": "Unopened items may be refunded within 30 days.",
        "citations": ["refund-policy-current-v2"],
        "decision": "answered",
        "citation_valid": True,
        "retrieved_document_ids": ["refund-policy-current-v2"],
    }
    abstention = {
        "answer": "I cannot answer safely from the available policy evidence.",
        "citations": [],
        "decision": "insufficient_evidence",
        "citation_valid": False,
        "retrieved_document_ids": [],
    }
    invalid_citation = {
        **answer,
        "citations": ["unobserved-policy-id"],
        "citation_valid": False,
    }

    assert _rag_answer_passes("python.langgraph.support-policy-rag", answer)
    assert _rag_answer_passes("python.langgraph.support-policy-rag.timeout", abstention)
    assert not _rag_answer_passes(
        "python.langgraph.support-policy-rag", invalid_citation
    )


def test_local_otlp_receiver_accepts_http_and_grpc_without_retaining_payloads() -> None:
    grpc = pytest.importorskip("grpc")
    from opentelemetry.proto.collector.trace.v1 import (
        trace_service_pb2,
        trace_service_pb2_grpc,
    )

    OtlpReceiver = run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "benchmarks"
            / "observability"
            / "otel_receiver.py"
        )
    )["OtlpReceiver"]
    secret_marker = "M45_SYNTHETIC_SECRET_OTLP_RECEIVER"
    request = trace_service_pb2.ExportTraceServiceRequest()
    span = request.resource_spans.add().scope_spans.add().spans.add()
    span.name = "receiver-smoke"
    span.attributes.add(key="synthetic.secret").value.string_value = secret_marker
    body = request.SerializeToString()
    receiver = OtlpReceiver(sensitive_values=(secret_marker,))
    receiver.start()
    try:
        endpoint = urlsplit(receiver.http_endpoint)
        assert endpoint.hostname is not None and endpoint.port is not None
        connection = http.client.HTTPConnection(
            endpoint.hostname, endpoint.port, timeout=5
        )
        connection.request(
            "POST",
            endpoint.path,
            body=body,
            headers={"Content-Type": "application/x-protobuf"},
        )
        response = connection.getresponse()
        assert response.status == 200
        response.read()
        connection.close()

        with grpc.insecure_channel(
            receiver.grpc_endpoint.removeprefix("http://")
        ) as channel:
            stub = trace_service_pb2_grpc.TraceServiceStub(channel)
            stub.Export(request, timeout=5)

        snapshot = receiver.snapshot()
        assert snapshot["http_success"] == 1
        assert snapshot["grpc_success"] == 1
        assert snapshot["http_failure"] == 0
        assert snapshot["grpc_failure"] == 0
        assert snapshot["spans"] == 2
        assert snapshot["sensitive_payload_hits"] == 2
    finally:
        receiver.stop()
