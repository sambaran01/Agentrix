"""Safe discovery of server-side YAML scenario fixtures."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from agentrix.artifacts import contains_symlink_component
from agentrix.scenarios.loader import ScenarioValidationError, load_scenario
from agentrix.scenarios.models import Scenario
from agentrix.studio.contracts import ScenarioListItem

MAX_STUDIO_SCENARIOS = 256
MAX_STUDIO_SCENARIO_DIRECTORIES = 4096


class ScenarioCatalogError(ValueError):
    """The trusted local scenario catalog could not be loaded safely."""


@dataclass(frozen=True, slots=True)
class RegisteredScenario:
    item: ScenarioListItem
    scenario: Scenario


class ScenarioCatalog:
    """A bounded, in-memory view of validated server-side scenario files."""

    def __init__(self, entries: tuple[RegisteredScenario, ...] = ()) -> None:
        if len(entries) > MAX_STUDIO_SCENARIOS:
            raise ScenarioCatalogError("Scenario catalog exceeds its item limit.")
        identifiers = [entry.item.scenario_id for entry in entries]
        if len(set(identifiers)) != len(identifiers):
            raise ScenarioCatalogError("Scenario identifiers must be unique.")
        self._entries = {entry.item.scenario_id: entry for entry in entries}
        self._ordered_items = tuple(
            entry.item
            for entry in sorted(entries, key=lambda entry: entry.item.scenario_id)
        )

    @classmethod
    def load(cls, directory: str | Path) -> ScenarioCatalog:
        root = Path(directory)
        if root.is_symlink() or contains_symlink_component(root):
            raise ScenarioCatalogError("Scenario catalog root must not be a link.")
        try:
            resolved_root = root.resolve(strict=True)
        except FileNotFoundError:
            return cls()
        except OSError:
            raise ScenarioCatalogError(
                "Scenario catalog could not be read safely."
            ) from None
        if not resolved_root.is_dir():
            raise ScenarioCatalogError("Scenario catalog root must be a directory.")

        files: list[Path] = []
        directory_count = 0
        for current, directory_names, file_names in os.walk(
            resolved_root, followlinks=False
        ):
            directory_count += 1
            if directory_count > MAX_STUDIO_SCENARIO_DIRECTORIES:
                raise ScenarioCatalogError(
                    "Scenario catalog exceeds its directory limit."
                )
            current_path = Path(current)
            directory_names[:] = sorted(
                name
                for name in directory_names
                if not (current_path / name).is_symlink()
            )
            for file_name in sorted(file_names):
                candidate = current_path / file_name
                if candidate.suffix.casefold() not in (".yaml", ".yml"):
                    continue
                if candidate.is_symlink():
                    continue
                files.append(candidate)
                if len(files) > MAX_STUDIO_SCENARIOS:
                    raise ScenarioCatalogError(
                        "Scenario catalog exceeds its item limit."
                    )

        entries: list[RegisteredScenario] = []
        for path in files:
            try:
                resolved_path = path.resolve(strict=True)
                resolved_path.relative_to(resolved_root)
                if contains_symlink_component(path):
                    continue
                scenario = load_scenario(path)
            except (OSError, ValueError, ScenarioValidationError):
                # Invalid local files are not registered and are never reflected.
                continue
            if (
                len(scenario.id) > 128
                or len(scenario.agent) > 128
                or len(scenario.simulation.faults) > 32
                or len(scenario.assertions) > 100
                or any(
                    len(fault.identifier) > 256 for fault in scenario.simulation.faults
                )
            ):
                continue
            entries.append(
                RegisteredScenario(
                    item=ScenarioListItem(
                        scenario_id=scenario.id,
                        agent_id=scenario.agent,
                        schema_version=scenario.schema_version,
                        fault_count=len(scenario.simulation.faults),
                        assertion_count=len(scenario.assertions),
                    ),
                    scenario=scenario,
                )
            )
        try:
            return cls(tuple(entries))
        except ScenarioCatalogError:
            raise
        except ValueError:
            raise ScenarioCatalogError(
                "Scenario catalog contains invalid or duplicate identifiers."
            ) from None

    def page(
        self, *, limit: int, offset: int
    ) -> tuple[tuple[ScenarioListItem, ...], int]:
        return self._ordered_items[offset : offset + limit], len(self._ordered_items)

    def get(self, scenario_id: str) -> RegisteredScenario | None:
        return self._entries.get(scenario_id)

    def __len__(self) -> int:
        return len(self._entries)
