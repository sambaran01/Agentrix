"""Explicit, local-only runtime for the M11.7 browser acceptance workflow.

Run with ``uv run python scripts/acceptance/evaluation_lab_runtime.py`` after
the disposable PostgreSQL and loopback coordinator are available. The
providers below are deterministic in-process fixtures; this runtime never
reads model credentials or makes an external model call.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from agentrix.managed.models import ModelRequest, ModelResponse, TokenUsage
from agentrix.managed.providers import ProviderCapabilities
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app


class LocalEvaluationProvider:
    """Deterministic output and strict judge responses for local acceptance."""

    def __init__(self, variant: str) -> None:
        self.variant = variant

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        prompt = request.messages[-1].content
        if prompt.startswith(
            "Return exactly one JSON object with keys `scores`"
        ) or prompt.startswith("Return JSON with exact keys scores, reasoning"):
            payload = json.loads(prompt.split("\n", 1)[1])
            criteria = payload.get("rubric", payload.get("criteria", []))
            output = payload.get("output")
            evidence = payload.get("chunks", [])
            evidence_text = str(output) or str(
                payload.get("answer")
                or payload.get("question")
                or "RAG fixture evidence"
            )
            if evidence:
                evidence_text = str(evidence[0].get("chunk_id", evidence_text))
            answer = {
                "scores": {item["id"]: item["max_score"] for item in criteria},
                "reasoning": "Deterministic local acceptance judgment.",
                "evidence": [evidence_text[:400]],
            }
            content = json.dumps(answer, ensure_ascii=False)
        elif prompt.startswith("Choose the better answer by the rubric"):
            payload = json.loads(prompt.split("\n", 1)[1])
            answer_a = str(payload.get("A", ""))
            answer_b = str(payload.get("B", ""))
            if "alpha" in answer_a.lower():
                preference = "A"
            elif "alpha" in answer_b.lower():
                preference = "B"
            else:
                preference = "TIE"
            content = json.dumps(
                {
                    "preference": preference,
                    "reasoning": "The same alpha variant is preferred regardless of "
                    + "display order.",
                    "evidence": [answer_a[:200], answer_b[:200]],
                },
                ensure_ascii=False,
            )
        elif len(request.messages) >= 2 and request.messages[0].content.startswith(
            "Answer only from supplied evidence."
        ):
            payload = json.loads(prompt)
            evidence = payload.get("evidence", [])
            citations = [
                item["chunk_id"]
                for item in evidence
                if isinstance(item, dict) and isinstance(item.get("chunk_id"), str)
            ]
            content = json.dumps(
                {
                    "answer": "The return window is thirty days "
                    + "based on the supplied policy excerpt.",
                    "citations": citations,
                },
                ensure_ascii=False,
            )
        else:
            content = self._generation(prompt)
        return ModelResponse(
            content=content,
            usage=TokenUsage(input_tokens=8, output_tokens=7, total_tokens=15),
        )

    def _generation(self, prompt: str) -> str:
        question = prompt.rsplit("Request:", maxsplit=1)[-1].strip()
        if self.variant == "alpha":
            return f"Adapter alpha: {question} — 30 days for unused items."
        return f"Adapter beta concise: {question} — return within 30 days if unused."


def _require_local_database_url() -> str:
    value = os.environ.get("AGENTRIX_DATABASE_URL")
    if not value:
        raise RuntimeError(
            "AGENTRIX_DATABASE_URL must point to the disposable local acceptance "
            "database"
        )
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.hostname not in {
        "127.0.0.1",
        "::1",
        "localhost",
    }:
        raise RuntimeError(
            "Evaluation Lab acceptance requires a loopback PostgreSQL URL"
        )
    return value


def _settings() -> StudioSettings:
    coordinator_url = os.environ.get("AGENTRIX_CONSOLE_COORDINATOR_URL")
    if not coordinator_url:
        raise RuntimeError(
            "AGENTRIX_CONSOLE_COORDINATOR_URL must point to the loopback coordinator"
        )
    database_url = _require_local_database_url()
    capabilities = ProviderCapabilities(system_instructions=True)
    providers = (
        StudioProviderBinding(
            provider_id="agentrix-local-alpha",
            provider=LocalEvaluationProvider("alpha"),
            model_ids=("agentrix-local-alpha-v1",),
            capabilities=capabilities,
            adapter="deterministic-local-alpha",
            requires_live_opt_in=False,
        ),
        StudioProviderBinding(
            provider_id="agentrix-local-beta",
            provider=LocalEvaluationProvider("beta"),
            model_ids=("agentrix-local-beta-v1",),
            capabilities=capabilities,
            adapter="deterministic-local-beta",
            requires_live_opt_in=False,
        ),
        StudioProviderBinding(
            provider_id="local-fixture",
            provider=LocalEvaluationProvider("alpha"),
            model_ids=("agentrix-local-openai-v1",),
            capabilities=capabilities,
            adapter="deterministic-local-rag-fixture",
            requires_live_opt_in=False,
        ),
    )
    return StudioSettings(
        scenario_directory=Path("scenarios"),
        artifacts_directory=Path("target/m117-browser/studio-artifacts"),
        allowed_origins=("http://127.0.0.1:5174", "http://localhost:5174"),
        providers=providers,
        allow_live_provider_calls=False,
        rag_embedding_provider=DeterministicFakeEmbeddings(dimension=16),
        allow_test_embeddings=True,
        rag_database_url=database_url,
        rag_coordinator_url=coordinator_url,
    )


def main() -> None:
    """Start the opt-in acceptance API on loopback port 8766."""
    uvicorn.run(
        create_app(_settings()),
        host="127.0.0.1",
        port=8766,
        reload=False,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
