"""Catalog pages keep their validated, stable startup order."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from agentrix.scenarios.loader import load_scenario
from agentrix.studio.catalog import (
    MAX_STUDIO_SCENARIOS,
    RegisteredScenario,
    ScenarioCatalog,
    ScenarioCatalogError,
)
from agentrix.studio.contracts import ScenarioListItem


def _catalog(*identifiers: str) -> ScenarioCatalog:
    scenario = load_scenario(
        Path(__file__).resolve().parents[1] / "scenarios/examples/refund-safe.yaml"
    )
    return ScenarioCatalog(
        tuple(
            RegisteredScenario(
                item=ScenarioListItem(
                    scenario_id=identifier,
                    agent_id=scenario.agent,
                    schema_version=scenario.schema_version,
                    fault_count=len(scenario.simulation.faults),
                    assertion_count=len(scenario.assertions),
                ),
                scenario=scenario,
            )
            for identifier in identifiers
        )
    )


def test_pages_are_sorted_and_stable_across_offsets() -> None:
    catalog = _catalog("zeta", "alpha", "delta", "beta")

    first, total = catalog.page(limit=2, offset=0)
    second, second_total = catalog.page(limit=2, offset=2)
    empty, empty_total = catalog.page(limit=2, offset=4)

    assert [item.scenario_id for item in first] == ["alpha", "beta"]
    assert [item.scenario_id for item in second] == ["delta", "zeta"]
    assert empty == ()
    assert total == second_total == empty_total == 4
    assert catalog.get("zeta") is not None


def test_page_items_have_frozen_identity_after_catalog_creation() -> None:
    catalog = _catalog("zeta", "alpha")
    items, _ = catalog.page(limit=2, offset=0)

    with pytest.raises(ValidationError):
        items[0].scenario_id = "changed"  # type: ignore[misc]

    assert [item.scenario_id for item in catalog.page(limit=2, offset=0)[0]] == [
        "alpha",
        "zeta",
    ]


def test_invalid_catalog_is_rejected_before_any_page_can_be_served() -> None:
    with pytest.raises(ScenarioCatalogError, match="unique"):
        _catalog("same", "same")

    with pytest.raises(ScenarioCatalogError, match="item limit"):
        _catalog(*(f"scenario-{index}" for index in range(MAX_STUDIO_SCENARIOS + 1)))
