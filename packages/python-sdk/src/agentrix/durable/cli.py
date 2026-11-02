"""Separate Typer commands for workflows executed by the Rust coordinator."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, cast

import typer
from pydantic import BaseModel, ValidationError

from agentrix.durable.errors import DurableError
from agentrix.durable.models import (
    DurableAttempt,
    DurableEvent,
    DurableExternalOperation,
    DurableStep,
    DurableStepResolution,
    DurableStepResult,
    DurableTimelinePage,
    DurableTracePage,
    DurableWorker,
    DurableWorkerPage,
    DurableWorkflow,
    DurableWorkflowExplanation,
    DurableWorkflowInput,
    DurableWorkflowMetricsResponse,
)
from agentrix.reports.redaction import redact_value
from agentrix.scenarios.models import JsonValue

MAX_WORKFLOW_FILE_BYTES = 2 * 1024 * 1024

durable_app = typer.Typer(
    name="durable",
    help="Submit a durable workflow to Rust and inspect its persisted state.",
    no_args_is_help=True,
)


@durable_app.callback()
def durable_callback(
    context: typer.Context,
    coordinator_url: Annotated[
        str,
        typer.Option(
            "--coordinator-url",
            envvar="AGENTRIX_COORDINATOR_URL",
            help="Rust coordinator URL (default: loopback).",
        ),
    ] = "http://127.0.0.1:8080",
) -> None:
    context.ensure_object(dict)
    context.obj["coordinator_url"] = coordinator_url
    context.obj["worker_auth_token"] = os.environ.get("AGENTRIX_WORKER_AUTH_TOKEN")
    context.obj["operator_credential"] = os.environ.get("AGENTRIX_OPERATOR_CREDENTIAL")


@durable_app.command()
def submit(
    context: typer.Context,
    workflow_file: Path,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Submit a JSON workflow definition referencing Rust handler IDs."""
    request = _read_workflow_file(workflow_file)
    _run(
        context,
        "create_workflow",
        json_output,
        name=request.name,
        input=request.input,
        steps=request.steps,
    )


@durable_app.command()
def status(
    context: typer.Context,
    workflow_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Read durable workflow status."""
    _run(context, "get_workflow", json_output, workflow_id)


@durable_app.command()
def steps(
    context: typer.Context,
    workflow_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """List one bounded page of step metadata."""
    _run(context, "list_steps", json_output, workflow_id, limit=limit, offset=offset)


@durable_app.command()
def results(
    context: typer.Context,
    workflow_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Read one bounded page of persisted step outputs."""
    _run(context, "list_results", json_output, workflow_id, limit=limit, offset=offset)


@durable_app.command()
def events(
    context: typer.Context,
    workflow_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    after_sequence: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """List one bounded event page in append order."""
    _run(
        context,
        "list_events",
        json_output,
        workflow_id,
        limit=limit,
        after_sequence=after_sequence,
    )


@durable_app.command()
def timeline(
    context: typer.Context,
    workflow_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Show the merged persisted workflow and diagnostic timeline."""
    _run(
        context,
        "get_workflow_timeline",
        json_output,
        workflow_id,
        limit=limit,
        offset=offset,
    )


@durable_app.command()
def trace(
    context: typer.Context,
    workflow_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Show payload-free diagnostic spans for a workflow."""
    _run(
        context,
        "get_workflow_trace",
        json_output,
        workflow_id,
        limit=limit,
        offset=offset,
    )


@durable_app.command()
def metrics(
    context: typer.Context,
    workflow_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Show bounded metrics calculated from one workflow's persisted evidence."""
    _run(context, "get_workflow_metrics", json_output, workflow_id)


@durable_app.command()
def explain(
    context: typer.Context,
    workflow_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Explain a workflow outcome from persisted coordinator evidence."""
    _run(context, "explain_workflow", json_output, workflow_id)


@durable_app.command("workers")
def workers(
    context: typer.Context,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """List registered workers using the configured worker credential."""
    _run(context, "list_workers", json_output, limit=limit, offset=offset)


@durable_app.command("worker")
def worker(
    context: typer.Context,
    worker_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Inspect one worker registration and its lease state."""
    _run(context, "get_worker", json_output, worker_id)


@durable_app.command()
def attempts(
    context: typer.Context,
    workflow_id: str,
    step_id: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """List attempts for a durable step."""
    _run(context, "list_attempts", json_output, workflow_id, step_id, limit=limit)


@durable_app.command()
def effect(
    context: typer.Context,
    workflow_id: str,
    step_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Inspect a step's external-operation status and sanitized evidence."""
    _run(context, "get_external_operation", json_output, workflow_id, step_id)


@durable_app.command()
def cancel(
    context: typer.Context,
    workflow_id: str,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Request durable workflow cancellation."""
    _run(context, "cancel_workflow", json_output, workflow_id)


@durable_app.command()
def resolve(
    context: typer.Context,
    workflow_id: str,
    step_id: str,
    resolution_file: Path,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print JSON response.")
    ] = False,
) -> None:
    """Resolve an ambiguous external outcome with an expected version."""
    resolution = _read_resolution_file(resolution_file)
    _run(
        context,
        "resolve_external_operation",
        json_output,
        workflow_id,
        step_id,
        resolution,
    )


def _read_workflow_file(path: Path) -> DurableWorkflowInput:
    try:
        with path.open("rb") as workflow_file:
            content = workflow_file.read(MAX_WORKFLOW_FILE_BYTES + 1)
    except OSError:
        typer.echo("Cannot read workflow JSON file.", err=True)
        raise typer.Exit(code=2) from None
    if len(content) > MAX_WORKFLOW_FILE_BYTES:
        typer.echo("Workflow JSON exceeds the 2 MiB coordinator limit.", err=True)
        raise typer.Exit(code=2)
    try:
        return DurableWorkflowInput.model_validate_json(content)
    except (ValidationError, ValueError, RecursionError):
        typer.echo(
            "Invalid workflow JSON; provide a name, JSON input, and "
            "Rust handler steps.",
            err=True,
        )
        raise typer.Exit(code=2) from None


def _read_resolution_file(path: Path) -> DurableStepResolution:
    try:
        with path.open("rb") as resolution_file:
            content = resolution_file.read(MAX_WORKFLOW_FILE_BYTES + 1)
    except OSError:
        typer.echo("Cannot read resolution JSON file.", err=True)
        raise typer.Exit(code=2) from None
    if len(content) > MAX_WORKFLOW_FILE_BYTES:
        typer.echo("Resolution JSON exceeds the 2 MiB coordinator limit.", err=True)
        raise typer.Exit(code=2)
    try:
        return DurableStepResolution.model_validate_json(content)
    except (ValidationError, ValueError, RecursionError):
        typer.echo(
            "Invalid resolution JSON; structured evidence and "
            "expected_version are required.",
            err=True,
        )
        raise typer.Exit(code=2) from None


def _run(
    context: typer.Context,
    method: str,
    json_output: bool,
    *args: object,
    **kwargs: object,
) -> None:
    options = cast(dict[str, str | None], context.obj)
    base_url = options["coordinator_url"]
    worker_auth_token = options.get("worker_auth_token")
    operator_credential = options.get("operator_credential")
    assert base_url is not None
    try:
        result = asyncio.run(
            _call(
                base_url,
                method,
                args,
                kwargs,
                worker_auth_token,
                operator_credential,
            )
        )
    except DurableError as error:
        typer.echo(f"Durable workflow request failed: {error}", err=True)
        raise typer.Exit(code=2) from None
    except (OSError, ValueError):
        typer.echo(
            "Invalid durable workflow request; internal details are omitted.", err=True
        )
        raise typer.Exit(code=2) from None
    except Exception:
        typer.echo(
            "Durable coordinator request failed; internal details are omitted.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    _display(result, json_output)


async def _call(
    base_url: str,
    method: str,
    args: tuple[object, ...],
    kwargs: dict[str, object],
    worker_auth_token: str | None = None,
    operator_credential: str | None = None,
) -> object:
    from agentrix.durable import AsyncDurableClient

    if worker_auth_token is not None and operator_credential is not None:
        client_context = AsyncDurableClient(
            base_url,
            worker_auth_token=worker_auth_token,
            operator_credential=operator_credential,
        )
    elif worker_auth_token is not None:
        client_context = AsyncDurableClient(
            base_url, worker_auth_token=worker_auth_token
        )
    elif operator_credential is not None:
        client_context = AsyncDurableClient(
            base_url, operator_credential=operator_credential
        )
    else:
        client_context = AsyncDurableClient(base_url)
    async with client_context as client:
        action = getattr(client, method)
        return await action(*args, **kwargs)


def _display(result: object, json_output: bool) -> None:
    if json_output:
        try:
            typer.echo(_json_payload(result))
        except (TypeError, ValueError, RecursionError):
            typer.echo("Coordinator response cannot be safely rendered.", err=True)
            raise typer.Exit(code=2) from None
        return
    if isinstance(result, DurableWorkflow):
        typer.echo(f"Workflow ID: {result.id}")
        typer.echo(f"Name: {result.name}")
        typer.echo(f"Status: {result.status.value}")
        typer.echo(f"Version: {result.version}")
    elif isinstance(result, DurableStep):
        typer.echo(f"Step ID: {result.id}")
        typer.echo(f"Name: {result.name}")
        typer.echo(f"Status: {result.status.value}")
        typer.echo(f"Version: {result.version}")
    elif isinstance(result, DurableStepResult):
        typer.echo(
            f"Step ID: {result.step_id}; status: {result.status.value}; "
            f"output present: {result.has_output}"
        )
    elif isinstance(result, DurableEvent):
        typer.echo(f"Event {result.sequence}: {result.event_type}")
    elif isinstance(result, DurableAttempt):
        typer.echo(
            f"Attempt {result.attempt_number}: {result.status.value}; "
            f"error: {result.error_code or 'none'}"
        )
    elif isinstance(result, DurableExternalOperation):
        typer.echo(
            f"External operation: {result.status.value}; version: {result.version}"
        )
    elif isinstance(result, DurableTimelinePage):
        typer.echo(
            f"Workflow timeline: {result.workflow_id}; "
            f"entries: {len(result.entries)}; diagnostics: {result.diagnostic_status}"
        )
        if result.diagnostic_reason_codes:
            typer.echo(
                "Diagnostic reasons: " + ", ".join(result.diagnostic_reason_codes)
            )
        if result.diagnostic_known_limitations:
            typer.echo(
                "Diagnostic limits: " + ", ".join(result.diagnostic_known_limitations)
            )
        for item in result.entries:
            occurred_at = (
                item.occurred_at.isoformat() if item.occurred_at else "unknown"
            )
            typer.echo(
                f"occurred={occurred_at} "
                f"recorded={item.recorded_at.isoformat()} {item.event_type} "
                f"[{item.source}] status={item.status or 'unknown'}"
            )
    elif isinstance(result, DurableTracePage):
        typer.echo(
            f"Workflow trace: {result.workflow_id}; "
            f"spans: {len(result.spans)}; status: {result.status}"
        )
        if result.reason_codes:
            typer.echo("Completeness reasons: " + ", ".join(result.reason_codes))
        if result.known_limitations:
            typer.echo("Trace limitations: " + ", ".join(result.known_limitations))
        for span in result.spans:
            typer.echo(
                f"{span.operation} target={span.target or 'unknown'} "
                f"status={span.status} duration_ms={span.duration_ms}"
            )
    elif isinstance(result, DurableWorker):
        typer.echo(f"Worker ID: {result.worker_id}")
        typer.echo(f"Runtime: {result.capabilities.runtime}")
        typer.echo(f"Status: {result.status}")
        typer.echo(f"Generation: {result.registration_generation}")
        typer.echo(f"Available: {result.available}")
        typer.echo(f"Lease expires: {result.lease_expires_at.isoformat()}")
    elif isinstance(result, DurableWorkerPage):
        typer.echo(f"Workers: {len(result.items)}")
        for worker_item in result.items:
            typer.echo(
                f"{worker_item.worker_id} {worker_item.status} "
                f"generation={worker_item.registration_generation} "
                f"available={worker_item.available}"
            )
    elif isinstance(result, DurableWorkflowMetricsResponse):
        typer.echo(f"Workflow metrics: {result.workflow_id}")
        typer.echo(f"Status: {result.metrics.workflow_status}")
        typer.echo(f"Attempts: {result.metrics.attempt_count}")
        typer.echo(f"Scheduled retries: {result.metrics.scheduled_retry_count}")
        typer.echo(
            f"Tool/model/retrieval spans: {result.metrics.tool_count}/"
            f"{result.metrics.model_count}/{result.metrics.retrieval_count}"
        )
    elif isinstance(result, DurableWorkflowExplanation):
        typer.echo(f"Workflow: {result.workflow_id}; status: {result.status}")
        typer.echo(f"Reason: {result.reason_code}; evidence: {result.evidence_status}")
        typer.echo(result.message)
    elif isinstance(result, Sequence) and not isinstance(result, (str, bytes)):
        for item in result:
            _display(item, False)
    else:
        typer.echo("Durable coordinator request completed.")


def _json_payload(result: object) -> str:
    if isinstance(result, BaseModel):
        data: JsonValue = cast(JsonValue, result.model_dump(mode="json"))
    elif isinstance(result, Sequence) and not isinstance(result, (str, bytes)):
        data = cast(
            JsonValue,
            [
                item.model_dump(mode="json") if isinstance(item, BaseModel) else item
                for item in result
            ],
        )
    else:
        data = cast(JsonValue, result)
    return typer_json(redact_value(data))


def typer_json(value: JsonValue) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
