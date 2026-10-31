from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from agentrix.managed.models import ModelResponse, TokenUsage
from agentrix.worker.agent_nodes import (
    build_deterministic_agent_registry,
    build_groq_byok_agent_registry,
)
from agentrix.worker.errors import WorkerHandlerError
from agentrix.worker.provider_execution import LLM_HANDLER_ID
from agentrix.worker.registry import HandlerSafety, WorkerExecutionContext


def _context() -> WorkerExecutionContext:
    now = datetime.now(UTC)
    return WorkerExecutionContext(
        workflow_id=uuid4(),
        step_id=uuid4(),
        attempt_id=uuid4(),
        attempt_number=1,
        fencing_token=1,
        operation_id=uuid4(),
        lease_expires_at=now,
        execution_deadline_at=now,
        worker_id=uuid4(),
        has_input=True,
        cancellation=asyncio.Event(),
    )


def test_deterministic_agent_node_chain_runs_without_external_provider() -> None:
    registry = build_deterministic_agent_registry(
        model_id="agentrix-fixture-v1",
        response=ModelResponse(
            content="Agentrix coordinates and evaluates AI workflows.",
            usage=TokenUsage(input_tokens=14, output_tokens=8, total_tokens=22),
            provider_model_id="agentrix-fixture-v1",
            provider_request_id="fixture-request-001",
            finish_reason="stop",
        ),
    )
    context = _context()

    async def execute() -> tuple[object, object, object, object]:
        source = await registry.execute(
            "python.agentrix.workflow_input",
            {"question": "Explain what Agentrix does."},
            context,
        )
        prompt = await registry.execute(
            "python.agentrix.prompt_template",
            {
                "template": "Answer this question: {{question}}",
                "values": source,
            },
            context,
        )
        generated = await registry.execute(
            "python.agentrix.llm_fixture",
            {"user_prompt": prompt["prompt"], "model": "agentrix-fixture-v1"},
            context,
        )
        output = await registry.execute(
            "python.agentrix.workflow_output", {"value": generated["text"]}, context
        )
        return source, prompt, generated, output

    source, prompt, generated, output = asyncio.run(execute())
    assert source == {"question": "Explain what Agentrix does."}
    assert prompt == {"prompt": "Answer this question: Explain what Agentrix does."}
    assert generated["text"] == "Agentrix coordinates and evaluates AI workflows."
    assert generated["usage"] == {
        "input_tokens": 14,
        "output_tokens": 8,
        "total_tokens": 22,
    }
    assert generated["request_id"] == "fixture-request-001"
    assert output == {"result": generated["text"]}
    assert set(registry.identifiers()) == {
        "python.agentrix.workflow_input",
        "python.agentrix.prompt_template",
        "python.agentrix.llm_fixture",
        "python.agentrix.workflow_output",
    }
    registry.close()


def test_groq_byok_registry_registers_only_the_executable_four_node_chain() -> None:
    registry = build_groq_byok_agent_registry(
        client_factory=lambda **_: object(),
    )
    assert set(registry.identifiers()) == {
        "python.agentrix.workflow_input",
        "python.agentrix.prompt_template",
        LLM_HANDLER_ID,
        "python.agentrix.workflow_output",
    }
    assert registry.safety_for(LLM_HANDLER_ID) is HandlerSafety.EFFECTFUL
    registry.close()


@pytest.mark.parametrize(
    ("payload", "error_code"),
    [
        (
            {"template": "Answer {{missing}}", "values": {}},
            "missing_template_reference",
        ),
        (
            {"template": "Answer {{bad-name}}", "values": {}},
            "invalid_template_reference",
        ),
    ],
)
def test_prompt_template_rejects_missing_and_invalid_references(
    payload: dict[str, object], error_code: str
) -> None:
    registry = build_deterministic_agent_registry(
        model_id="fixture-v1", response=ModelResponse(content="fixture")
    )
    with pytest.raises(WorkerHandlerError) as failure:
        asyncio.run(
            registry.execute("python.agentrix.prompt_template", payload, _context())
        )
    assert failure.value.error_code == error_code
    registry.close()


def test_fixture_llm_rejects_unavailable_model_and_empty_visible_response() -> None:
    registry = build_deterministic_agent_registry(
        model_id="fixture-v1", response=ModelResponse(content="fixture")
    )
    with pytest.raises(WorkerHandlerError) as unavailable:
        asyncio.run(
            registry.execute(
                "python.agentrix.llm_fixture",
                {"user_prompt": "hello", "model": "other-model"},
                _context(),
            )
        )
    assert unavailable.value.error_code == "fixture_model_unavailable"
    registry.close()

    empty_registry = build_deterministic_agent_registry(
        model_id="fixture-v1", response=ModelResponse(content=" ")
    )
    with pytest.raises(WorkerHandlerError) as empty_response:
        asyncio.run(
            empty_registry.execute(
                "python.agentrix.llm_fixture",
                {"user_prompt": "hello", "model": "fixture-v1"},
                _context(),
            )
        )
    assert empty_response.value.error_code == "empty_model_response"
    empty_registry.close()


@pytest.mark.parametrize(
    "parameters",
    [
        {"max_output_tokens": "32"},
        {"max_output_tokens": True},
        {"temperature": "0.5"},
        {"temperature": True},
    ],
)
def test_fixture_llm_rejects_non_numeric_generation_parameters(
    parameters: dict[str, object],
) -> None:
    registry = build_deterministic_agent_registry(
        model_id="fixture-v1", response=ModelResponse(content="fixture")
    )
    with pytest.raises(WorkerHandlerError) as failure:
        asyncio.run(
            registry.execute(
                "python.agentrix.llm_fixture",
                {"user_prompt": "hello", **parameters},
                _context(),
            )
        )
    assert failure.value.error_code == "invalid_model_parameters"
    registry.close()
