"""Typer commands for validating, running, and inspecting local scenarios."""

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from agentrix import (
    Agentrix,
    ComparisonStatus,
    EvidenceCategory,
    RecordingCompleteness,
    RegressionResult,
    ReplayError,
    ReplayOutcome,
    ReplayResult,
    RunStatus,
    read_recording,
)
from agentrix.durable.cli import durable_app
from agentrix.plugins import AgentPluginError, register_installed_agent
from agentrix.recording.errors import RecordingReadError
from agentrix.regression.artifacts import (
    RegressionArtifactWriteError,
    write_regression_artifact,
)
from agentrix.reports import ReportReadError, RunReport, read_run_report
from agentrix.runner.models import ExecutionResult
from agentrix.scenarios.loader import ScenarioValidationError, load_scenario
from agentrix.worker.cli import worker_app

app = typer.Typer(
    name="agentrix",
    help="Build agents. Break them. Trust them.",
)
app.add_typer(durable_app, name="durable")
app.add_typer(worker_app, name="worker")
studio_app = typer.Typer(help="Run the optional loopback-only local Studio API.")
app.add_typer(studio_app, name="studio")


@app.callback()
def main_callback() -> None:
    """Run local agent reliability checks."""


@studio_app.command("serve")
def studio_serve(
    host: Annotated[
        str,
        typer.Option("--host", help="Loopback IP literal to bind (default 127.0.0.1)."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", min=1, max=65535, help="Local API port."),
    ] = 8765,
    scenarios_dir: Annotated[
        Path,
        typer.Option(
            "--scenarios-dir", help="Trusted local directory scanned at startup."
        ),
    ] = Path("scenarios"),
    allow_live_provider_calls: Annotated[
        bool,
        typer.Option(
            "--allow-live-provider-calls",
            help=(
                "Explicitly permit configured provider calls from Studio "
                "evaluation, comparison, judge, RAG, and injection workflows."
            ),
        ),
    ] = False,
) -> None:
    """Start the bounded Python Studio API on loopback."""
    try:
        from agentrix.studio.server import run_studio_server

        run_studio_server(
            host=host,
            port=port,
            scenario_directory=scenarios_dir,
            allow_live_provider_calls=allow_live_provider_calls,
        )
    except ImportError:
        typer.echo("Install `agentrix[studio]` to run the local Studio API.", err=True)
        raise typer.Exit(code=2) from None
    except ValueError as error:
        typer.echo(f"Invalid Studio server configuration: {error}", err=True)
        raise typer.Exit(code=2) from None
    except RuntimeError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from None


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
    record: Annotated[
        bool,
        typer.Option(
            "--record",
            help="Capture interactions through Agentrix-registered tools.",
        ),
    ] = False,
    recordings_dir: Annotated[
        Path,
        typer.Option(
            "--recordings-dir",
            help="Directory where recordings are stored when --record is enabled.",
        ),
    ] = Path(".agentrix/recordings"),
) -> None:
    """Run a validated scenario with its installed agent plugin."""
    try:
        scenario = load_scenario(scenario_file)
    except ScenarioValidationError as error:
        typer.echo(f"Invalid scenario: {error}", err=True)
        raise typer.Exit(code=2) from None

    agentrix = Agentrix(report_dir=runs_dir, recording_dir=recordings_dir)
    try:
        register_installed_agent(agentrix, scenario.agent)
    except AgentPluginError as error:
        typer.echo(f"Cannot resolve scenario agent: {error}", err=True)
        raise typer.Exit(code=2) from None

    try:
        result = asyncio.run(agentrix.run(scenario, record=record))
    except Exception:
        typer.echo("Scenario execution failed; internal details are omitted.", err=True)
        raise typer.Exit(code=2) from None

    typer.echo(f"Run ID: {result.run_id}")
    if result.recording_id is not None:
        typer.echo(f"Recording ID: {result.recording_id}")
        if result.recording_completeness is not None:
            typer.echo(f"Recording completeness: {result.recording_completeness.value}")
        if result.recording_path is not None:
            typer.echo(f"Recording: {result.recording_path}")
        if result.recording_error is not None:
            typer.echo(
                "Recording error: "
                f"{result.recording_error.code}: {result.recording_error.message}"
            )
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

    if record and (
        result.recording_error is not None
        or result.recording_completeness is not RecordingCompleteness.COMPLETE
    ):
        raise typer.Exit(code=2)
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


@app.command()
def replay(
    recording_id: str,
    recordings_dir: Annotated[
        Path,
        typer.Option("--recordings-dir", help="Directory containing local recordings."),
    ] = Path(".agentrix/recordings"),
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the typed replay result as JSON."),
    ] = False,
) -> None:
    """Replay a recording with no live calls through managed tools."""
    try:
        recording = read_recording(recording_id, recordings_dir)
    except RecordingReadError as error:
        typer.echo(f"Cannot read recording: {error}", err=True)
        raise typer.Exit(code=2) from None

    agentrix = Agentrix(recording_dir=recordings_dir)
    try:
        register_installed_agent(agentrix, recording.agent_identifier)
        result = asyncio.run(agentrix.replay(recording_id))
    except (AgentPluginError, ReplayError) as error:
        typer.echo(f"Replay unavailable: {error}", err=True)
        raise typer.Exit(code=2) from None
    except RecordingReadError as error:
        typer.echo(f"Cannot read recording: {error}", err=True)
        raise typer.Exit(code=2) from None
    except Exception:
        typer.echo("Replay failed; internal details are omitted.", err=True)
        raise typer.Exit(code=2) from None

    _display_replay_result(result, json_output=json_output)
    if result.outcome is ReplayOutcome.REPLAYED:
        raise typer.Exit(code=0)
    if result.outcome is ReplayOutcome.DIVERGED:
        raise typer.Exit(code=1)
    raise typer.Exit(code=2)


@app.command()
def regress(
    recording_id: str,
    recordings_dir: Annotated[
        Path,
        typer.Option("--recordings-dir", help="Directory containing local recordings."),
    ] = Path(".agentrix/recordings"),
    runs_dir: Annotated[
        Path,
        typer.Option("--runs-dir", help="Directory containing source run reports."),
    ] = Path(".agentrix/runs"),
    required_categories: Annotated[
        list[EvidenceCategory] | None,
        typer.Option(
            "--require",
            help=(
                "Required evidence category; repeat as needed. Interactions are "
                "always required; explicit values replace the optional defaults."
            ),
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the typed regression result as JSON."),
    ] = False,
    save_artifact: Annotated[
        bool,
        typer.Option(
            "--save-artifact",
            help="Save the typed result under .agentrix/regressions.",
        ),
    ] = False,
) -> None:
    """Compare a trusted agent's strict replay with its source run evidence."""
    try:
        recording = read_recording(recording_id, recordings_dir)
    except RecordingReadError as error:
        typer.echo(f"Cannot read recording: {error}", err=True)
        raise typer.Exit(code=2) from None

    agentrix = Agentrix(recording_dir=recordings_dir, report_dir=runs_dir)
    try:
        register_installed_agent(agentrix, recording.agent_identifier)
        result = asyncio.run(
            agentrix.regress(
                recording_id,
                required_categories=(
                    None if required_categories is None else set(required_categories)
                ),
            )
        )
    except AgentPluginError as error:
        typer.echo(f"Cannot resolve recording agent: {error}", err=True)
        raise typer.Exit(code=2) from None
    except Exception:
        typer.echo("Regression failed; internal details are omitted.", err=True)
        raise typer.Exit(code=2) from None

    if save_artifact:
        try:
            write_regression_artifact(result)
        except RegressionArtifactWriteError:
            typer.echo("Regression artifact could not be saved safely.", err=True)
            raise typer.Exit(code=2) from None

    _display_regression_result(result, json_output=json_output)
    if result.status is ComparisonStatus.MATCH:
        raise typer.Exit(code=0)
    if result.status in (ComparisonStatus.REGRESSION, ComparisonStatus.DIVERGED):
        raise typer.Exit(code=1)
    raise typer.Exit(code=2)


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
    if result.recording_error is not None:
        typer.echo(f"Recording error: {result.recording_error.message}")


def _display_replay_result(result: ReplayResult, *, json_output: bool) -> None:
    if json_output:
        typer.echo(result.model_dump_json(indent=2))
        return
    typer.echo(f"Replay ID: {result.replay_id}")
    typer.echo(f"Recording ID: {result.source_recording_id}")
    typer.echo(f"Source run ID: {result.source_run_id}")
    typer.echo(f"Scenario: {result.scenario_identifier}")
    typer.echo(f"Agent: {result.agent_identifier}")
    typer.echo(f"Outcome: {result.outcome.value}")
    typer.echo(
        "Interactions: "
        f"{result.consumed_interaction_count}/{result.expected_interaction_count}"
    )
    typer.echo(
        "Historical effects: "
        f"{len(result.historical_effect_ids)} (no effects recommitted)"
    )
    if result.mismatch is not None:
        typer.echo(f"Mismatch: {result.mismatch.message}", err=True)
    if result.error is not None:
        typer.echo(f"Error: {result.error.code}: {result.error.message}", err=True)


def _display_regression_result(result: RegressionResult, *, json_output: bool) -> None:
    if json_output:
        typer.echo(result.model_dump_json(indent=2))
        return
    typer.echo(f"Regression ID: {result.regression_id}")
    typer.echo(f"Recording ID: {result.source_recording_id or '<unavailable>'}")
    typer.echo(f"Source run ID: {result.source_run_id or '<unavailable>'}")
    typer.echo(f"Replay ID: {result.replay_id or '<not run>'}")
    typer.echo(f"Agent: {result.agent_identifier or '<unavailable>'}")
    typer.echo(f"Status: {result.status.value}")
    typer.echo("Evidence:")
    for item in result.evidence:
        requirement = "required" if item.required else "optional"
        typer.echo(f"  {item.category.value}: {item.status.value} ({requirement})")
    if result.differences:
        typer.echo("Differences:")
        for difference in result.differences:
            location = "" if difference.path is None else f" at {difference.path}"
            typer.echo(
                f"  {difference.category.value}: {difference.code}{location}: "
                f"{difference.message}"
            )
    if result.unavailable_evidence:
        typer.echo(
            "Unavailable evidence: "
            + ", ".join(category.value for category in result.unavailable_evidence)
        )
    for diagnostic in result.diagnostics:
        typer.echo(f"Diagnostic: {diagnostic.code}: {diagnostic.message}")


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
