"""Loopback-only API fixture for exercising Studio LLM lab browser flows.

This server uses deterministic embeddings and an in-process model fixture. It
does not read provider credentials or make network calls to a model service.
It is for local acceptance only and is not a production configuration.
"""

from __future__ import annotations

import json
from pathlib import Path

import uvicorn

from agentrix.managed.models import ModelRequest, ModelResponse, TokenUsage
from agentrix.managed.providers import ProviderCapabilities
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app


class FixtureProvider:
    """Return deterministic, non-networked content for acceptance journeys."""

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        last_message = request.messages[-1].content
        if '"retrieved_evidence"' in last_message:
            payload = json.loads(last_message)
            citations = [
                item["document_id"]
                for item in payload.get("retrieved_evidence", [])
                if isinstance(item, dict) and isinstance(item.get("document_id"), str)
            ]
            content = json.dumps(
                {
                    "answer": "Fixture answer based on the provided evidence.",
                    "citations": citations,
                }
            )
        else:
            content = "Fixture response with no scanned indicator."
        return ModelResponse(
            content=content,
            usage=TokenUsage(input_tokens=8, output_tokens=7, total_tokens=15),
        )


def main() -> None:
    settings = StudioSettings(
        scenario_directory=Path("scenarios"),
        artifacts_directory=Path("target/llm-lab-browser-acceptance/artifacts"),
        allowed_origins=("http://127.0.0.1:5175",),
        providers=(
            StudioProviderBinding(
                provider_id="acceptance-fixture",
                provider=FixtureProvider(),
                model_ids=("fixture-v1",),
                capabilities=ProviderCapabilities(system_instructions=True),
                adapter="test",
                requires_live_opt_in=False,
            ),
        ),
        allow_live_provider_calls=True,
        rag_embedding_provider=DeterministicFakeEmbeddings(dimension=16),
        allow_test_embeddings=True,
    )
    uvicorn.run(
        create_app(settings),
        host="127.0.0.1",
        port=8767,
        reload=False,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
