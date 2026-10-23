"""Typer commands for validating, running, and inspecting local scenarios."""

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from agentrix import Agentrix, RunStatus
from agentrix.plugins import AgentPluginError, register_installed_agent
from agentrix.reports import ReportReadError, RunReport, read_run_report
from agentrix.runner.models import ExecutionResult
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


@app.command()
def test(
    scenario_file: str,
    runs_dir: Annotated[
        Path,
        typer.Option(
            "--runs-dir",
            help="Directory where versioned run reports are stored.",
        ),
    ] = Path(".agentrix/runs"),
) -> None:
    """Run a validated scenario with its installed agent plugin."""
    try:
        scenario = load_scenario(scenario_file)
    except ScenarioValidationError as error:
        typer.echo(f"Invalid scenario: {error}", err=True)
        raise typer.Exit(code=2) from None

    agentrix = Agentrix(report_dir=runs_dir)
    try:
        register_installed_agent(agentrix, scenario.agent)
    except AgentPluginError as error:
        typer.echo(f"Cannot resolve scenario agent: {error}", err=True)
        raise typer.Exit(code=2) from None

    try:
        result = asyncio.run(agentrix.run(scenario))
    except Exception:
        typer.echo("Scenario execution failed; internal details are omitted.", err=True)
        raise typer.Exit(code=2) from None

    typer.echo(f"Run ID: {result.run_id}")
    if result.report_path is not None:
        typer.echo(f"Report: {result.report_path}")
        try:
            report = read_run_report(result.run_id, runs_dir)
        except ReportReadError as error:
            typer.echo(f"Report could not be inspected: {error}", err=True)
            raise typer.Exit(code=2) from None
        _display_report(report)
    else:
        _display_execution_summary(result)

    if result.status is RunStatus.PASSED:
        raise typer.Exit(code=0)
    if result.status is RunStatus.FAILED:
        raise typer.Exit(code=1)
    raise typer.Exit(code=2)


@app.command()
def report(
    run_id: str,
    runs_dir: Annotated[
        Path,
        typer.Option("--runs-dir", help="Directory containing local run reports."),
    ] = Path(".agentrix/runs"),
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the validated, redacted report as JSON."),
    ] = False,
) -> None:
    """Inspect a persisted, versioned run report without executing code."""
    try:
        loaded_report = read_run_report(run_id, runs_dir)
    except ReportReadError as error:
        typer.echo(f"Cannot read report: {error}", err=True)
        raise typer.Exit(code=2) from None
    _display_report(loaded_report, json_output=json_output)


def _display_execution_summary(result: ExecutionResult) -> None:
    typer.echo(f"Scenario: {result.scenario_id}")
    typer.echo(f"Agent: {result.agent_name}")
    typer.echo(f"Status: {result.status.value}")
    if result.assertions:
        typer.echo("Assertions:")
        for assertion in result.assertions:
            outcome = "PASS" if assertion.passed else "FAIL"
            typer.echo(f"  {outcome} {assertion.assertion_type}")
    if result.error is not None:
        typer.echo(f"Error: {result.error.code.value}: {result.error.message}")
    if result.report_error is not None:
        typer.echo(f"Report error: {result.report_error.message}")


def _display_report(report: RunReport, *, json_output: bool = False) -> None:
    if json_output:
        typer.echo(report.model_dump_json(indent=2))
        return

    typer.echo(
        f"Scenario: {report.scenario_id} (schema v{report.scenario_schema_version})"
    )
    typer.echo(f"Agent: {report.agent_name}")
    typer.echo(f"Status: {report.status.value}")
    typer.echo(f"Invocation: {report.invocation_outcome.value}")
    typer.echo("Assertions:")
    for assertion in report.assertions:
        outcome = "PASS" if assertion.passed else "FAIL"
        expected = json.dumps(assertion.expected, ensure_ascii=False)
        observed = (
            json.dumps(assertion.observed, ensure_ascii=False)
            if assertion.observed_present
            else "<missing>"
        )
        typer.echo(f"  {outcome} {assertion.assertion_type}: {assertion.message}")
        typer.echo(f"    expected={expected}; observed={observed}")
        if assertion.evidence_effect_ids:
            typer.echo("    effects=" + ", ".join(assertion.evidence_effect_ids))
        if assertion.evidence_event_ids:
            typer.echo("    events=" + ", ".join(assertion.evidence_event_ids))

    typer.echo(f"Committed effects: {len(report.effects)}")
    for effect in report.effects:
        typer.echo(
            f"  - {effect.effect_id} {effect.tool_name} (sequence {effect.sequence})"
        )
    if report.error is not None:
        typer.echo(f"Error: {report.error.code.value}: {report.error.message}")


def main() -> None:
    app()
