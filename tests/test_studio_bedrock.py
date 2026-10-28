from __future__ import annotations

from pathlib import Path

import pytest

from agentrix.studio import StudioSettings
from agentrix.studio.service import StudioRuntime


def test_bedrock_metadata_is_present_without_credential_or_model_probe(
    tmp_path: Path, monkeypatch
) -> None:
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "AGENTRIX_BEDROCK_MODEL",
        "AGENTRIX_BEDROCK_REGION",
        "AGENTRIX_BEDROCK_PROFILE",
        "AGENTRIX_BEDROCK_API",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.adapter == "aws-bedrock-runtime"
    assert row.configured is False
    assert row.credentials_configured is None
    assert row.aws_region is None
    assert row.inference_profile_configured is None
    assert row.invocation_apis is None
    assert row.endpoint_status == "not_checked"
    assert row.health_status == "not_checked"
    assert "AWS_ACCESS_KEY_ID" not in row.model_dump_json()


def test_local_aws_credential_hints_are_reported_without_exposing_values(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "DO_NOT_EXPOSE_ACCESS_KEY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "DO_NOT_EXPOSE_SECRET_KEY")
    monkeypatch.setenv("AGENTRIX_BEDROCK_MODEL", "amazon.nova-micro-v1:0")
    monkeypatch.setenv("AGENTRIX_BEDROCK_REGION", "us-west-2")

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.configured is True
    assert row.credentials_configured is True
    assert row.aws_region == "us-west-2"
    assert row.converse is True
    assert row.streaming is True
    assert row.converse_stream is True
    assert row.invocation_apis == ("converse", "converse_stream")
    assert row.endpoint_status == "not_checked"
    serialized = row.model_dump_json()
    assert "DO_NOT_EXPOSE" not in serialized


def test_bedrock_region_from_named_profile_is_reported(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "aws-config"
    config.write_text("[profile agentrix-test]\nregion = us-west-2\n", encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_PROFILE", "agentrix-test")
    monkeypatch.delenv("AGENTRIX_BEDROCK_REGION", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.setenv("AGENTRIX_BEDROCK_MODEL", "amazon.nova-micro-v1:0")

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.aws_region == "us-west-2"


def test_bedrock_embedding_profile_is_reported_without_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTRIX_BEDROCK_MODEL", "amazon.nova-micro-v1:0")
    monkeypatch.setenv("AGENTRIX_EMBEDDING_PROVIDER", "bedrock")
    monkeypatch.setenv("AGENTRIX_EMBEDDING_MODEL", "amazon.titan-embed-text-v2:0")
    monkeypatch.setenv("AGENTRIX_EMBEDDING_DIMENSION", "1024")

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.embeddings is True
    assert row.embedding_model_id == "amazon.titan-embed-text-v2:0"
    assert row.embedding_dimensions == 1024
    assert row.embedding_profile == "bedrock:amazon.titan-embed-text-v2:0:1024"


def test_bedrock_embedding_profile_is_reported_without_chat_model(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("AGENTRIX_BEDROCK_MODEL", raising=False)
    monkeypatch.setenv("AGENTRIX_EMBEDDING_PROVIDER", "bedrock")
    monkeypatch.setenv("AGENTRIX_EMBEDDING_MODEL", "amazon.titan-embed-text-v2:0")
    monkeypatch.setenv("AGENTRIX_EMBEDDING_DIMENSION", "512")

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.configured is False
    assert row.embeddings is True
    assert row.embedding_model_id == "amazon.titan-embed-text-v2:0"
    assert row.embedding_dimensions == 512
    assert row.embedding_profile == "bedrock:amazon.titan-embed-text-v2:0:512"


@pytest.mark.parametrize(
    "credential_name",
    (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SECURITY_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN",
    ),
)
def test_bedrock_model_id_matching_credential_is_not_exposed(
    tmp_path: Path, monkeypatch, credential_name: str
) -> None:
    sentinel = f"CREDENTIAL_SENTINEL_{credential_name}"
    monkeypatch.setenv(credential_name, sentinel)
    monkeypatch.setenv("AGENTRIX_BEDROCK_MODEL", sentinel)

    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    row = next(
        item for item in runtime.provider_page().items if item.provider_id == "bedrock"
    )

    assert row.configured is False
    assert row.model_ids == ()
    if sentinel in row.model_dump_json():
        pytest.fail("configured Bedrock model metadata exposed a credential")
