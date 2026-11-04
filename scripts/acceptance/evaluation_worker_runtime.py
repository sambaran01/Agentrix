"""Standalone trusted worker launcher for local offline acceptance."""

from __future__ import annotations

from agentrix.worker.agent_nodes import _register_input_prompt_output
from agentrix.worker.config import WorkerConfig
from agentrix.worker.registry import WorkerRegistry
from agentrix.worker.runtime import Worker


def build_registry() -> WorkerRegistry:
    """Build the three pure workflow-node handlers used by offline runs."""
    registry = WorkerRegistry()
    _register_input_prompt_output(registry)
    return registry


def main() -> None:
    """Run the configured standalone Python worker process."""
    Worker(registry=build_registry(), config=WorkerConfig.from_env()).run()


if __name__ == "__main__":
    main()
