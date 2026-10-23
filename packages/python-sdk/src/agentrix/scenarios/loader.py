"""Bounded, safe YAML loading for scenario schema version 1."""

from pathlib import Path
from typing import cast

import yaml
from pydantic import ValidationError
from yaml.events import (
    AliasEvent,
    DocumentStartEvent,
    MappingEndEvent,
    MappingStartEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)
from yaml.nodes import MappingNode

from agentrix.scenarios.models import Scenario

MAX_SCENARIO_BYTES = 1024 * 1024
MAX_NESTING_DEPTH = 64


class ScenarioValidationError(ValueError):
    """A safe, user-facing scenario file or schema validation failure."""


def _location(mark: object) -> str:
    if mark is None:
        return ""
    line = getattr(mark, "line", None)
    column = getattr(mark, "column", None)
    if isinstance(line, int) and isinstance(column, int):
        return f"line {line + 1}, column {column + 1}: "
    return ""


class _ScenarioLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[object, object]:
        seen: dict[object, yaml.Node] = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError as error:
                raise yaml.constructor.ConstructorError(
                    "while constructing a scenario mapping",
                    node.start_mark,
                    "mapping keys must be scalar JSON-compatible strings",
                    key_node.start_mark,
                ) from error
            if duplicate:
                previous = seen[key]
                raise yaml.constructor.ConstructorError(
                    "while constructing a scenario mapping",
                    node.start_mark,
                    "duplicate mapping key "
                    f"{key!r}; first occurrence at "
                    f"line {previous.start_mark.line + 1}, "
                    f"column {previous.start_mark.column + 1}",
                    key_node.start_mark,
                )
            seen[key] = key_node
        return cast(dict[object, object], super().construct_mapping(node, deep=deep))


def _check_yaml_structure(contents: str) -> None:
    depth = 0
    document_count = 0
    try:
        for event in yaml.parse(contents, Loader=_ScenarioLoader):
            if isinstance(event, AliasEvent):
                raise ScenarioValidationError(
                    f"{_location(event.start_mark)}YAML aliases are not supported"
                )
            if isinstance(event, DocumentStartEvent):
                document_count += 1
                if document_count > 1:
                    raise ScenarioValidationError(
                        f"{_location(event.start_mark)}multiple YAML documents "
                        "are not supported"
                    )
            if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
                depth += 1
                if depth > MAX_NESTING_DEPTH:
                    raise ScenarioValidationError(
                        f"{_location(event.start_mark)}nesting exceeds "
                        f"the maximum depth of {MAX_NESTING_DEPTH}"
                    )
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                depth -= 1
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        problem = getattr(error, "problem", None) or str(error).splitlines()[0]
        raise ScenarioValidationError(
            f"{_location(mark)}invalid YAML: {problem}"
        ) from None
    if document_count == 0:
        raise ScenarioValidationError("empty scenario file")


def _format_validation_error(error: ValidationError) -> str:
    diagnostics: list[str] = []
    for item in error.errors(include_url=False):
        location = ".".join(str(part) for part in item["loc"]) or "scenario"
        diagnostics.append(f"{location}: {item['msg']}")
    return "scenario validation failed:\n" + "\n".join(
        f"- {diagnostic}" for diagnostic in diagnostics
    )


def load_scenario(path: str | Path) -> Scenario:
    """Read, safely parse, and validate a bounded scenario YAML file."""
    scenario_path = Path(path)
    try:
        with scenario_path.open("rb") as scenario_file:
            contents = scenario_file.read(MAX_SCENARIO_BYTES + 1)
    except OSError as error:
        raise ScenarioValidationError(
            f"cannot read scenario file {scenario_path}: {error.strerror or error}"
        ) from None

    if len(contents) > MAX_SCENARIO_BYTES:
        raise ScenarioValidationError(
            f"scenario file exceeds the maximum size of {MAX_SCENARIO_BYTES} bytes"
        )
    try:
        text = contents.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ScenarioValidationError(
            f"invalid UTF-8 at byte {error.start}: scenario files must be UTF-8"
        ) from None
    if not text.strip():
        raise ScenarioValidationError("empty scenario file")

    _check_yaml_structure(text)
    try:
        value = yaml.load(text, Loader=_ScenarioLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        problem = getattr(error, "problem", None) or str(error).splitlines()[0]
        raise ScenarioValidationError(
            f"{_location(mark)}invalid YAML: {problem}"
        ) from None
    if value is None:
        raise ScenarioValidationError("empty scenario document")
    try:
        return Scenario.model_validate(value)
    except ValidationError as error:
        raise ScenarioValidationError(_format_validation_error(error)) from None
