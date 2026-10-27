"""Explicitly approved, one-request OpenAI embedding acceptance.

The offline guard tests are safe to run routinely. A live request requires both
the run switch and the separate approval switch, plus an existing credential.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

import pytest


def _blocked_reason(environment: Mapping[str, str]) -> str | None:
    if environment.get("AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS") != "1":
        return (
            "BLOCKED: explicit AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS=1 opt-in is "
            "required."
        )
    if environment.get("AGENTRIX_OPENAI_EMBEDDINGS_APPROVED") != "1":
        return (
            "BLOCKED: explicit AGENTRIX_OPENAI_EMBEDDINGS_APPROVED=1 approval "
            "is required before incurring provider cost."
        )
    if not environment.get("OPENAI_API_KEY", "").strip():
        return "BLOCKED: an existing OPENAI_API_KEY credential is required."
    if not environment.get("AGENTRIX_OPENAI_EMBEDDING_MODEL", "").strip():
        return "BLOCKED: AGENTRIX_OPENAI_EMBEDDING_MODEL is required."
    dimension = environment.get("AGENTRIX_OPENAI_EMBEDDING_DIMENSION", "")
    if not dimension.isdecimal() or int(dimension) <= 0:
        return (
            "BLOCKED: AGENTRIX_OPENAI_EMBEDDING_DIMENSION must be a positive integer."
        )
    return None


@pytest.mark.parametrize(
    "environment,expected",
    [
        ({}, "opt-in"),
        ({"AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS": "1"}, "approval"),
        (
            {
                "AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS": "1",
                "AGENTRIX_OPENAI_EMBEDDINGS_APPROVED": "1",
            },
            "credential",
        ),
        (
            {
                "AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS": "1",
                "AGENTRIX_OPENAI_EMBEDDINGS_APPROVED": "1",
                "OPENAI_API_KEY": "guard-only-secret",
            },
            "MODEL",
        ),
        (
            {
                "AGENTRIX_RUN_LIVE_OPENAI_EMBEDDINGS": "1",
                "AGENTRIX_OPENAI_EMBEDDINGS_APPROVED": "1",
                "OPENAI_API_KEY": "guard-only-secret",
                "AGENTRIX_OPENAI_EMBEDDING_MODEL": "embedding-model",
            },
            "DIMENSION",
        ),
    ],
)
def test_openai_embeddings_live_guard_fails_closed(
    environment: dict[str, str], expected: str
) -> None:
    reason = _blocked_reason(environment)
    assert reason is not None and reason.startswith("BLOCKED:")
    assert expected in reason
    assert "guard-only-secret" not in reason


@pytest.mark.live
def test_openai_embeddings_live_one_bounded_request(
    record_property: Callable[[str, object], None],
) -> None:
    """Embed two fixed short inputs in one HTTP request with retries disabled."""
    reason = _blocked_reason(os.environ)
    if reason is not None:
        record_property("evidence", "BLOCKED")
        pytest.skip(reason)

    httpx2 = pytest.importorskip("httpx2", reason="BLOCKED: install agentrix[openai].")
    pytest.importorskip("openai", reason="BLOCKED: install agentrix[openai].")

    from openai import OpenAI

    from agentrix.integrations.openai_embeddings import OpenAIEmbeddings

    class OneCallTransport(httpx2.BaseTransport):
        def __init__(self) -> None:
            self.calls = 0
            self.delegate = httpx2.HTTPTransport(retries=0)

        def handle_request(self, request: object) -> object:
            if self.calls >= 1:
                raise RuntimeError("The live harness one-call limit was reached.")
            self.calls += 1
            return self.delegate.handle_request(request)

        def close(self) -> None:
            self.delegate.close()

    transport = OneCallTransport()
    with httpx2.Client(
        transport=transport,
        timeout=20.0,
        follow_redirects=False,
        trust_env=False,
    ) as http_client:
        with OpenAI(
            api_key=os.environ["OPENAI_API_KEY"],
            base_url="https://api.openai.com/v1",
            timeout=20.0,
            max_retries=0,
            http_client=http_client,
        ) as client:
            embeddings = OpenAIEmbeddings(
                model_id=os.environ["AGENTRIX_OPENAI_EMBEDDING_MODEL"],
                dimension=int(os.environ["AGENTRIX_OPENAI_EMBEDDING_DIMENSION"]),
                timeout=20,
                client=client,
            )
            vectors = embeddings.embed_documents(
                ("Agentrix local acceptance.", "Vector check.")
            )

    assert transport.calls == 1
    assert len(vectors) == 2
    assert all(
        len(vector) == int(os.environ["AGENTRIX_OPENAI_EMBEDDING_DIMENSION"])
        for vector in vectors
    )
    assert all(
        value == value and abs(value) != float("inf")
        for vector in vectors
        for value in vector
    )
    record_property("provider_request_count", transport.calls)
    record_property("evidence", "live-success")
