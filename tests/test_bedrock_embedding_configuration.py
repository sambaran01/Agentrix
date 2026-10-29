from __future__ import annotations

import pytest

from agentrix.integrations.bedrock_embeddings import BedrockEmbeddings
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    configured_embedding_provider,
)


def test_configured_auth_mode_wins_over_process_environment(monkeypatch) -> None:
    monkeypatch.setenv("AGENTRIX_BEDROCK_AUTH_MODE", "iam")
    provider = configured_embedding_provider(
        {
            "AGENTRIX_EMBEDDING_PROVIDER": "bedrock",
            "AGENTRIX_EMBEDDING_MODEL": "amazon.titan-embed-text-v2:0",
            "AGENTRIX_EMBEDDING_DIMENSION": "512",
            "AGENTRIX_BEDROCK_AUTH_MODE": "api_key",
        }
    )
    assert isinstance(provider, BedrockEmbeddings)
    assert provider._auth_mode == "api_key"


def test_explicit_configuration_selects_bedrock_embedding_profile() -> None:
    provider = configured_embedding_provider(
        {
            "AGENTRIX_EMBEDDING_PROVIDER": "bedrock",
            "AGENTRIX_EMBEDDING_MODEL": "amazon.titan-embed-text-v2:0",
            "AGENTRIX_EMBEDDING_DIMENSION": "512",
            "AGENTRIX_BEDROCK_REGION": "us-east-1",
            "AGENTRIX_BEDROCK_PROFILE": "developer",
        }
    )

    assert isinstance(provider, BedrockEmbeddings)
    assert provider.profile.provider == "bedrock"
    assert provider.profile.model_id == "amazon.titan-embed-text-v2:0"
    assert provider.profile.dimension == 512
    assert provider.region_name == "us-east-1"


@pytest.mark.parametrize(
    "config",
    [
        {
            "AGENTRIX_EMBEDDING_PROVIDER": "bedrock",
            "AGENTRIX_EMBEDDING_MODEL": "cohere.embed-english-v3:0",
            "AGENTRIX_EMBEDDING_DIMENSION": "1024",
        },
        {
            "AGENTRIX_EMBEDDING_PROVIDER": "bedrock",
            "AGENTRIX_EMBEDDING_MODEL": "amazon.titan-embed-text-v2:0",
            "AGENTRIX_EMBEDDING_DIMENSION": "1536",
        },
    ],
)
def test_bedrock_embedding_configuration_rejects_mismatched_space(
    config: dict[str, str],
) -> None:
    with pytest.raises(EmbeddingContractError):
        configured_embedding_provider(config)
