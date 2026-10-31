"""Trusted local acceptance worker app for encrypted BYOK integration tests."""

from __future__ import annotations

import os
from collections.abc import Callable
from urllib.parse import urlsplit

from agentrix.worker.agent_nodes import build_groq_byok_agent_registry
from agentrix.worker.registry import WorkerRegistry


def build_registry() -> WorkerRegistry:
    """Use the managed Groq adapter while routing only to a loopback test server."""
    endpoint = os.environ.get("AGENTRIX_TEST_PROVIDER_BASE_URL", "")
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/v1"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("local provider must be an explicit loopback /v1 endpoint")

    def client_factory(**options: object) -> object:
        import openai

        api_key = options.get("api_key")
        timeout = options.get("timeout")
        retries = options.get("max_retries")
        if not isinstance(api_key, str) or not api_key:
            raise ValueError("resolved provider credential is missing")
        if not isinstance(timeout, (int, float)) or retries != 0:
            raise ValueError("provider client settings are invalid")
        factory: Callable[..., object] = openai.AsyncOpenAI
        return factory(
            api_key=api_key,
            base_url=endpoint,
            timeout=timeout,
            max_retries=0,
        )

    return build_groq_byok_agent_registry(client_factory=client_factory)
