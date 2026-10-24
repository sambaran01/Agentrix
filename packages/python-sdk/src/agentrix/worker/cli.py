"""CLI entry point for operator-selected trusted worker applications."""

from __future__ import annotations

import importlib
from typing import Annotated

import typer

worker_app = typer.Typer(name="worker", help="Run an Agentrix Python worker.")


@worker_app.command("start")
def start(
    app: Annotated[
        str,
        typer.Option(
            "--app",
            envvar="AGENTRIX_WORKER_APP",
            help="Trusted Python entry point in module:attribute form.",
        ),
    ],
) -> None:
    """Start a worker using explicitly trusted, locally installed Python code."""
    from agentrix.worker.config import WorkerConfig
    from agentrix.worker.errors import WorkerError
    from agentrix.worker.registry import WorkerRegistry

    try:
        module_name, separator, attribute_name = app.partition(":")
        if not separator or not module_name or not attribute_name:
            raise ValueError("--app must use module:attribute syntax")
        module = importlib.import_module(module_name)
        application = getattr(module, attribute_name)
        registry = application() if callable(application) else application
        if not isinstance(registry, WorkerRegistry):
            raise ValueError("trusted worker entry point must provide a WorkerRegistry")
        config = WorkerConfig.from_env()
        from agentrix.worker.runtime import Worker

        Worker(registry=registry, config=config).run()
    except (ImportError, AttributeError, ValueError, WorkerError) as error:
        typer.echo(f"Worker could not start: {error}", err=True)
        raise typer.Exit(code=2) from None
