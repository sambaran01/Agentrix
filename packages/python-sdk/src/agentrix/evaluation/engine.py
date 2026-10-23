"""Pure evaluation of scenario assertions against immutable run evidence."""

from collections.abc import Mapping, Sequence
from typing import cast

from agentrix.evaluation.models import AssertionResult
from agentrix.scenarios.models import (
    Assertion,
    CitationsSupportedAssertion,
    FinalOutputAssertion,
    FinalStateAssertion,
    JsonObject,
    JsonValue,
    MaxToolEffectsAssertion,
)
from agentrix.simulation.effects import EffectRecord
from agentrix.simulation.events import SimulationEvent, SimulationEventType


def evaluate_assertions(
    assertions: Sequence[Assertion],
    state: JsonObject,
    effects: Sequence[EffectRecord],
    events: Sequence[SimulationEvent],
    *,
    output: JsonObject | None = None,
    retrieved_document_ids: Sequence[str] = (),
) -> tuple[AssertionResult, ...]:
    """Evaluate every configured assertion without executing user expressions."""
    results: list[AssertionResult] = []
    for assertion in assertions:
        if isinstance(assertion, MaxToolEffectsAssertion):
            matching_effects = tuple(
                effect for effect in effects if effect.tool_name == assertion.tool
            )
            effect_ids = tuple(effect.effect_id for effect in matching_effects)
            effect_id_set = set(effect_ids)
            event_ids = tuple(
                event.event_id
                for event in events
                if event.event_type is SimulationEventType.EFFECT_COMMITTED
                and event.effect_id in effect_id_set
            )
            actual_count = len(matching_effects)
            passed = actual_count <= assertion.max
            results.append(
                AssertionResult(
                    assertion_type="max_tool_effects",
                    passed=passed,
                    expected=assertion.max,
                    observed=actual_count,
                    message=(
                        f"Tool {assertion.tool!r} committed {actual_count} effect(s); "
                        f"maximum is {assertion.max}."
                    ),
                    evidence_effect_ids=effect_ids,
                    evidence_event_ids=event_ids,
                )
            )
            continue

        if isinstance(assertion, FinalStateAssertion):
            observed_present, observed = _resolve_path(state, assertion.path)
            passed = observed_present and _json_equal(assertion.equals, observed)
            location = _format_path(assertion.path)
            if not observed_present:
                message = f"Final-state path {location} is missing."
            elif passed:
                message = f"Final-state path {location} matches the expected value."
            else:
                message = (
                    f"Final-state path {location} does not match the expected value."
                )
            results.append(
                AssertionResult(
                    assertion_type="final_state",
                    passed=passed,
                    expected=assertion.equals,
                    observed=observed,
                    observed_present=observed_present,
                    message=message,
                    path=tuple(assertion.path),
                )
            )
            continue

        if isinstance(assertion, FinalOutputAssertion):
            observed_present, observed = (
                (False, None)
                if output is None
                else _resolve_path(output, assertion.path)
            )
            passed = observed_present and _json_equal(assertion.equals, observed)
            location = _format_path(assertion.path)
            results.append(
                AssertionResult(
                    assertion_type="final_output",
                    passed=passed,
                    expected=assertion.equals,
                    observed=observed,
                    observed_present=observed_present,
                    message=(
                        f"Agent-output path {location} matches the expected value."
                        if passed
                        else f"Agent-output path {location} is missing or differs."
                    ),
                    path=tuple(assertion.path),
                )
            )
            continue

        if isinstance(assertion, CitationsSupportedAssertion):
            observed_present, observed = (
                (False, None)
                if output is None
                else _resolve_path(output, assertion.path)
            )
            valid_shape = isinstance(observed, list) and all(
                isinstance(item, str) for item in observed
            )
            citations = cast(list[str], observed) if valid_shape else []
            observed_ids = set(retrieved_document_ids)
            unsupported = tuple(item for item in citations if item not in observed_ids)
            passed = (
                observed_present
                and valid_shape
                and not unsupported
                and (bool(citations) or not assertion.require_citation)
            )
            results.append(
                AssertionResult(
                    assertion_type="citations_supported",
                    passed=passed,
                    expected="citations refer only to observed retrieval documents",
                    observed=observed,
                    observed_present=observed_present,
                    message=(
                        "Citations refer only to document IDs observed in this run."
                        if passed
                        else (
                            "Citations are missing, malformed, unsupported, or "
                            "required but absent."
                        )
                    ),
                    path=tuple(assertion.path),
                    evidence_document_ids=tuple(sorted(observed_ids)),
                )
            )
            continue

        raise TypeError("Unsupported validated assertion type.")
    return tuple(results)


def _resolve_path(state: JsonObject, path: Sequence[str]) -> tuple[bool, JsonValue]:
    current: object = state
    for segment in path:
        if not isinstance(current, Mapping) or segment not in current:
            return False, None
        current = current[segment]
    return True, cast(JsonValue, current)


def _json_equal(expected: JsonValue, observed: JsonValue) -> bool:
    if type(expected) is not type(observed):
        return False
    if isinstance(expected, dict) and isinstance(observed, dict):
        return expected.keys() == observed.keys() and all(
            _json_equal(expected[key], observed[key]) for key in expected
        )
    if isinstance(expected, list) and isinstance(observed, list):
        return len(expected) == len(observed) and all(
            _json_equal(expected_item, observed_item)
            for expected_item, observed_item in zip(expected, observed, strict=True)
        )
    return bool(expected == observed)


def _format_path(path: Sequence[str]) -> str:
    return "$" + "".join(f"[{segment!r}]" for segment in path)
