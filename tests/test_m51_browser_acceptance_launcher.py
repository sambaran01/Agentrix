from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

LAUNCHER_PATH = (
    Path(__file__).resolve().parents[1] / "web" / "e2e" / "launch_browser_acceptance.py"
)
SPEC = importlib.util.spec_from_file_location(
    "agentrix_m51_browser_acceptance_launcher", LAUNCHER_PATH
)
assert SPEC is not None and SPEC.loader is not None
LAUNCHER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = LAUNCHER
SPEC.loader.exec_module(LAUNCHER)


def test_npm_command_runs_through_windows_command_interpreter() -> None:
    command = LAUNCHER._platform_command(["npm", "--version"], is_windows=True)

    assert Path(command[0]).name.lower() == "cmd.exe"
    assert command[1:3] == ["/d", "/c"]
    result = subprocess.run(
        command,
        cwd=LAUNCHER.ROOT / "web",
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip()


def test_native_commands_are_not_routed_through_cmd() -> None:
    assert LAUNCHER._platform_command(["cargo", "build"], is_windows=True) == [
        "cargo",
        "build",
    ]


def test_manual_coordinator_controls_only_allow_valid_state_transitions() -> None:
    assert LAUNCHER._manual_action("disconnect", coordinator_down=False) == "disconnect"
    assert LAUNCHER._manual_action("reconnect", coordinator_down=True) == "reconnect"
    assert LAUNCHER._manual_action("quit", coordinator_down=False) == "quit"
    assert LAUNCHER._manual_action("reconnect", coordinator_down=False) is None
    assert LAUNCHER._manual_action("disconnect", coordinator_down=True) is None
    assert LAUNCHER._manual_action("unknown", coordinator_down=False) is None


def test_coordinator_restart_keeps_the_published_loopback_port() -> None:
    ports = {"coordinator": 28738}

    assert LAUNCHER._coordinator_port(ports, lambda: 5917) == 28738
    assert ports["coordinator"] == 28738


def test_coordinator_start_allocates_a_port_when_none_is_published() -> None:
    ports: dict[str, int] = {}

    assert LAUNCHER._coordinator_port(ports, lambda: 5917) == 5917
    assert ports == {"coordinator": 5917}
