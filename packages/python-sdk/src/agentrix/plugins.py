"""Installed agent-plugin discovery for the local CLI."""

from __future__ import annotations

import inspect
from importlib.metadata import EntryPoint, entry_points
from typing import TYPE_CHECKING, Protocol

from agentrix.adapters.registry import AgentNotFoundError

if TYPE_CHECKING:
    from agentrix import Agentrix

AGENT_ENTRY_POINT_GROUP = "agentrix.agents"


class AgentPlugin(Protocol):
    """A trusted installed plugin that registers an agent and its tools."""

    def __call__(self, app: Agentrix, /) -> None: ...


class AgentPluginError(ValueError):
    """An installed agent plugin is missing, ambiguous, or invalid."""


def register_installed_agent(app: Agentrix, name: str) -> None:
    """Load the exact installed entry point selected by a scenario agent name."""
    candidates = [
        candidate
        for candidate in entry_points(group=AGENT_ENTRY_POINT_GROUP)
        if candidate.name == name
    ]
    if not candidates:
        raise AgentPluginError(f"Installed agent plugin {name!r} was not found.")
    if len(candidates) != 1:
        raise AgentPluginError(f"Installed agent plugin name {name!r} is ambiguous.")

    entry_point: EntryPoint = candidates[0]
    try:
        registrar = entry_point.load()
    except Exception as error:
        raise AgentPluginError(
            f"Installed agent plugin {name!r} could not be loaded "
            f"({type(error).__name__})."
        ) from None
    if not callable(registrar):
        raise AgentPluginError(
            f"Installed agent plugin {name!r} must load a registration callable."
        )
    try:
        registration_result = registrar(app)
        if inspect.isawaitable(registration_result):
            close = getattr(registration_result, "close", None)
            if callable(close):
                close()
            raise AgentPluginError(
                f"Installed agent plugin {name!r} must register synchronously."
            )
        app.get_agent(name)
    except AgentPluginError:
        raise
    except AgentNotFoundError:
        raise AgentPluginError(
            f"Installed agent plugin {name!r} did not register that agent name."
        ) from None
    except Exception as error:
        raise AgentPluginError(
            f"Installed agent plugin {name!r} failed to register "
            f"({type(error).__name__})."
        ) from None
