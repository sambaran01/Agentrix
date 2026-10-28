"""Core imports and provider configuration never load optional SDKs."""

import os
import subprocess
import sys
from pathlib import Path


def test_provider_imports_and_construction_do_not_load_optional_dependencies() -> None:
    source = Path(__file__).parents[1] / "packages" / "python-sdk" / "src"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(source)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import sys

blocked = (
    "openai", "anthropic", "google.genai", "httpx", "langgraph",
    "langchain_core", "chromadb", "qdrant_client", "psycopg", "boto3", "botocore",
)

class NoOptionalSDKs(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + ".") for name in blocked):
            raise AssertionError("Unexpected optional dependency import: " + fullname)

sys.meta_path.insert(0, NoOptionalSDKs())

import agentrix
from agentrix.managed import (
    AnthropicProvider, BedrockProvider, GeminiProvider, OllamaProvider, OpenAIProvider,
    OpenRouterProvider,
)
from agentrix.integrations.gemini_embeddings import GeminiEmbeddings

for provider in (
    AnthropicProvider, GeminiProvider, OllamaProvider, OpenAIProvider,
    OpenRouterProvider, BedrockProvider,
):
    provider()
GeminiEmbeddings(dimension=128)

assert not any(
    module == name or module.startswith(name + ".")
    for name in blocked for module in sys.modules
)
""",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
