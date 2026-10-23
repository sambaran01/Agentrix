"""Typed evidence returned by deterministic scenario assertions."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from agentrix.scenarios.models import JsonValue


class AssertionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    assertion_type: Literal[
        "max_tool_effects",
        "final_state",
        "final_output",
        "citations_supported",
    ]
    passed: bool
    expected: JsonValue
    observed: JsonValue
    observed_present: bool = True
    message: str
    evidence_effect_ids: tuple[str, ...] = ()
    evidence_event_ids: tuple[str, ...] = ()
    evidence_document_ids: tuple[str, ...] | None = None
    path: tuple[str, ...] | None = None
