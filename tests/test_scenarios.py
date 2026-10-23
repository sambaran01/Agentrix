from pathlib import Path

import pytest

from agentrix.scenarios.loader import ScenarioValidationError, load_scenario

VALID_SCENARIO = """\
schema_version: 1
id: refund-timeout-001
agent: support-agent
input:
  message: Refund order #123
simulation:
  initial_state:
    orders:
      "123":
        paid: true
        refunded: false
  faults:
    - tool: refund_order
      occurrence: 1
      behavior: timeout_after_commit
assertions:
  - type: max_tool_effects
    tool: refund_order
    max: 1
  - type: final_state
    path: [orders, "123", refunded]
    equals: true
limits:
  max_tool_calls: 20
  timeout_seconds: 30
"""


def write_scenario(tmp_path: Path, contents: str) -> Path:
    scenario_path = tmp_path / "scenario.yaml"
    scenario_path.write_text(contents, encoding="utf-8")
    return scenario_path


def test_loads_valid_scenario(tmp_path: Path) -> None:
    scenario = load_scenario(write_scenario(tmp_path, VALID_SCENARIO))

    assert scenario.schema_version == 1
    assert scenario.id == "refund-timeout-001"
    assert scenario.simulation.faults[0].behavior == "timeout_after_commit"
    assert scenario.assertions[0].type == "max_tool_effects"


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (
            VALID_SCENARIO.replace("schema_version: 1", "schema_version: 2"),
            "schema_version",
        ),
        (VALID_SCENARIO.replace("agent: support-agent\n", ""), "agent"),
        (VALID_SCENARIO + "unexpected: true\n", "unexpected"),
        (
            VALID_SCENARIO.replace(
                "simulation:\n",
                "simulation:\n  surprise: true\n",
            ),
            "simulation.surprise",
        ),
        (
            "schema_version: 1\nid: first\nid: second\n",
            "duplicate",
        ),
        (
            VALID_SCENARIO.replace(
                "message: Refund order #123",
                "message: !python/object/apply:os.system ['whoami']",
            ),
            "tag",
        ),
        ("schema_version: [broken\n", "line"),
        ("   \n", "empty"),
        (VALID_SCENARIO.replace("timeout_after_commit", "sometimes"), "behavior"),
        (VALID_SCENARIO.replace("occurrence: 1", "occurrence: 0"), "occurrence"),
        (VALID_SCENARIO.replace("occurrence: 1", "occurrence: -1"), "occurrence"),
        (
            VALID_SCENARIO.replace(
                "      behavior: timeout_after_commit\n",
                "      behavior: timeout_after_commit\n"
                "    - tool: refund_order\n"
                "      occurrence: 1\n"
                "      behavior: error_response\n",
            ),
            "conflict",
        ),
        (
            VALID_SCENARIO.replace("type: max_tool_effects", "type: magic_assertion"),
            "type",
        ),
        (VALID_SCENARIO.replace("    max: 1", "    max: -1"), "max"),
        (
            VALID_SCENARIO.replace('path: [orders, "123", refunded]', "path: []"),
            "path",
        ),
        (
            VALID_SCENARIO.replace("message: Refund order #123", "message: 2026-10-23"),
            "JSON",
        ),
    ],
)
def test_rejects_invalid_scenarios(tmp_path: Path, contents: str, message: str) -> None:
    with pytest.raises(ScenarioValidationError, match=message):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_empty_assertions(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace(
        "assertions:\n"
        "  - type: max_tool_effects\n"
        "    tool: refund_order\n"
        "    max: 1\n"
        "  - type: final_state\n"
        '    path: [orders, "123", refunded]\n'
        "    equals: true\n",
        "assertions: []\n",
    )

    with pytest.raises(ScenarioValidationError, match="assertions"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_non_json_mapping_keys(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace(
        "  message: Refund order #123\n", "  ? [not, a, key]\n  : value\n"
    )

    with pytest.raises(ScenarioValidationError, match="JSON"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_yaml_aliases(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace(
        "message: Refund order #123",
        "message: &message Refund order #123\n  repeated: *message",
    )

    with pytest.raises(ScenarioValidationError, match="aliases"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_non_json_initial_state(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace("paid: true", "paid: 2026-10-23")

    with pytest.raises(ScenarioValidationError, match="JSON"):
        load_scenario(write_scenario(tmp_path, contents))


@pytest.mark.parametrize("behavior", ["timeout_before_execution", "error_response"])
def test_accepts_supported_fault_behaviors(tmp_path: Path, behavior: str) -> None:
    contents = VALID_SCENARIO.replace("timeout_after_commit", behavior)

    scenario = load_scenario(write_scenario(tmp_path, contents))

    assert scenario.simulation.faults[0].behavior == behavior


def test_rejects_conflicting_faults_for_same_tool_attempt(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace(
        "      behavior: timeout_after_commit\n",
        "      behavior: timeout_after_commit\n"
        "    - tool: refund_order\n"
        "      occurrence: 1\n"
        "      behavior: error_response\n",
    )

    with pytest.raises(ScenarioValidationError, match="conflicting fault rules"):
        load_scenario(write_scenario(tmp_path, contents))


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("max_tool_calls: 20", "max_tool_calls: 0", "max_tool_calls"),
        ("max_tool_calls: 20", "max_tool_calls: null", "max_tool_calls"),
        ("timeout_seconds: 30", "timeout_seconds: 0", "timeout_seconds"),
        ("timeout_seconds: 30", "timeout_seconds: null", "timeout_seconds"),
    ],
)
def test_rejects_invalid_execution_limits(
    tmp_path: Path, old: str, new: str, field: str
) -> None:
    contents = VALID_SCENARIO.replace(old, new)

    with pytest.raises(ScenarioValidationError, match=field):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_duplicate_nested_keys_with_location(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace(
        "  message: Refund order #123\n",
        "  message: first\n  message: second\n",
    )

    with pytest.raises(ScenarioValidationError, match=r"line [0-9]+"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_file_larger_than_limit(tmp_path: Path) -> None:
    contents = "#" * (1024 * 1024 + 1)

    with pytest.raises(ScenarioValidationError, match="size"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_excessive_nesting(tmp_path: Path) -> None:
    contents = (
        "schema_version: 1\nid: nested\nagent: agent\ninput:\n  value: "
        + "[" * 70
        + "0"
        + "]" * 70
        + "\nsimulation:\n  initial_state: {}\nassertions:\n  - type: final_state\n"
        "    path: [value]\n    equals: null\n"
    )

    with pytest.raises(ScenarioValidationError, match="nesting"):
        load_scenario(write_scenario(tmp_path, contents))


def test_rejects_non_finite_timeout(tmp_path: Path) -> None:
    contents = VALID_SCENARIO.replace("timeout_seconds: 30", "timeout_seconds: .inf")

    with pytest.raises(ScenarioValidationError, match="timeout_seconds"):
        load_scenario(write_scenario(tmp_path, contents))
