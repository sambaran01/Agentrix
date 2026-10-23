"""Pure evaluation of scenario assertions against immutable run evidence."""

from collections.abc import Mapping, Sequence
from typing import cast

from agentrix.evaluation.models import AssertionResult
from agentrix.scenarios.models import (
    Assertion,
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
