from typer.testing import CliRunner

from agentrix import __version__
from agentrix.cli import app


def test_package_exposes_version() -> None:
    assert __version__ == "0.1.0"


def test_cli_help_succeeds() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "agentrix" in result.output
