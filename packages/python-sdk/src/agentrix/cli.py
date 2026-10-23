import typer

from agentrix.scenarios.loader import ScenarioValidationError, load_scenario

app = typer.Typer(
    name="agentrix",
    help="Build agents. Break them. Trust them.",
)


@app.callback()
def main_callback() -> None:
    """Run local agent reliability checks."""


@app.command()
def validate(scenario_file: str) -> None:
    """Validate a scenario YAML file without executing it."""
    try:
        scenario = load_scenario(scenario_file)
    except ScenarioValidationError as error:
        typer.echo(f"Invalid scenario: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(
        f"Valid scenario: {scenario.id} (schema version {scenario.schema_version})"
    )


def main() -> None:
    app()
