"""CLI-facing server bootstrap with strict loopback binding."""

from __future__ import annotations

from pathlib import Path

from agentrix.studio.settings import StudioSettings, validate_loopback_host


class StudioDependencyError(RuntimeError):
    """The optional Studio server dependencies are not installed."""


def run_studio_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    scenario_directory: Path = Path("scenarios"),
    allow_live_provider_calls: bool = False,
) -> None:
    safe_host = validate_loopback_host(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port must be an integer from 1 through 65535")
    try:
        import uvicorn

        from agentrix.studio.service import create_app
    except ImportError:
        raise StudioDependencyError(
            "Install `agentrix[studio]` to run the local Studio API."
        ) from None
    settings = StudioSettings(
        scenario_directory=scenario_directory,
        allow_live_provider_calls=allow_live_provider_calls,
    )
    uvicorn.run(
        create_app(settings),
        host=safe_host,
        port=port,
        reload=False,
        access_log=False,
        log_level="info",
    )
