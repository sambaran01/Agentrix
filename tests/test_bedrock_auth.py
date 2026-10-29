"""Authentication selection uses SDK signers, never a network request."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from agentrix.managed.bedrock import BedrockProvider
from agentrix.managed.errors import ProviderConfigurationError


def test_named_profile_uses_standard_sdk_chain(monkeypatch, tmp_path):
    credentials = tmp_path / "credentials"
    credentials.write_text(
        "[synthetic-profile]\naws_access_key_id=synthetic-access\n"
        "aws_secret_access_key=synthetic-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_PROFILE", "synthetic-profile")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-ignored-partial-key")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-ignored-token")
    provider = BedrockProvider(auth_mode="aws_profile", region_name="us-east-1")
    assert provider.credentials_configured is True
    client = provider._build_client("bedrock-runtime")
    assert client._request_signer._credentials.method == "shared-credentials-file"
    assert client.meta.config.signature_version == "v4"
    client.close()


def test_role_mode_delegates_without_requiring_profile_or_static_keys(monkeypatch):
    from agentrix.managed.bedrock_auth import create_session

    captured = {}

    def session(**kwargs):
        captured.update(kwargs)
        return object()

    create_session(
        SimpleNamespace(Session=session),
        "aws_profile",
        region="us-east-1",
        profile=None,
    )
    assert captured == {"region_name": "us-east-1"}
    provider = BedrockProvider(auth_mode="aws_profile")
    assert provider.credentials_configured is None
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/synthetic-role")
    assert provider.credentials_configured is True


def test_api_key_control_client_uses_same_bearer_auth(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-control-token")
    provider = BedrockProvider(auth_mode="api_key", region_name="us-east-1")
    client = provider._build_client("bedrock")
    assert client.meta.config.signature_version == "bearer"
    assert client._request_signer._credentials is None
    client.close()


@pytest.mark.parametrize("operation_auth", [[], ["aws.auth#sigv4"]])
def test_unsupported_operation_auth_fails_before_request(operation_auth):
    from agentrix.managed.bedrock_auth import validate_sdk_auth

    model = SimpleNamespace(
        metadata={"auth": ["smithy.api#httpBearerAuth"]},
        operation_model=lambda name: SimpleNamespace(auth=operation_auth),
    )
    client = SimpleNamespace(
        meta=SimpleNamespace(
            service_model=model, method_to_api_mapping={"synthetic": "Synthetic"}
        )
    )
    with pytest.raises(ProviderConfigurationError, match="no fallback"):
        validate_sdk_auth(client, "api_key", "synthetic")


@pytest.mark.parametrize("mode", ["api_key", "iam", "aws_profile"])
def test_embeddings_reuse_selected_sdk_auth(mode, monkeypatch):
    from agentrix.integrations.bedrock_embeddings import BedrockEmbeddings

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "synthetic-secret")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-token")
    embeddings = BedrockEmbeddings(auth_mode=mode, region_name="us-east-1")
    assert embeddings._get_client().meta.config.signature_version == (
        "bearer" if mode == "api_key" else "v4"
    )
    embeddings.close()


@pytest.mark.parametrize(
    "code",
    [
        "InvalidBearerTokenException",
        "ExpiredTokenException",
        "ExpiredToken",
        "UnauthorizedException",
    ],
)
@pytest.mark.parametrize("mode", ["api_key", "iam", "aws_profile"])
def test_invalid_expired_credentials_are_sanitized_without_retry(mode, code):
    from agentrix.managed.errors import ProviderAuthenticationError
    from agentrix.managed.models import ModelMessage, ModelRequest

    class Failure(Exception):
        response = {"Error": {"Code": code, "Message": "synthetic-secret"}}

    class Client:
        calls = 0

        def converse(self, **kwargs):
            self.calls += 1
            raise Failure("synthetic-secret")

    client = Client()
    provider = BedrockProvider(auth_mode=mode, client=client, max_retries=3)
    with pytest.raises(ProviderAuthenticationError) as error:
        asyncio.run(
            provider.generate(
                ModelRequest(
                    model="amazon.nova-micro-v1:0",
                    messages=(ModelMessage(role="user", content="synthetic"),),
                )
            )
        )
    assert client.calls == 1
    assert "synthetic-secret" not in str(error.value)


@pytest.mark.parametrize("mode", ["api_key", "iam", "aws_profile"])
def test_studio_displays_only_mode_and_presence(mode, monkeypatch, tmp_path):
    from agentrix.studio import StudioSettings
    from agentrix.studio.service import StudioRuntime

    monkeypatch.setenv("AGENTRIX_BEDROCK_AUTH_MODE", mode)
    monkeypatch.setenv("AGENTRIX_BEDROCK_MODEL", "amazon.nova-micro-v1:0")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
    ):
        monkeypatch.setenv(name, "synthetic-secret-canary")
    runtime = StudioRuntime(StudioSettings(scenario_directory=tmp_path))
    page = runtime.provider_page()
    row = next(row for row in page.items if row.provider_id == "bedrock")
    assert row.auth_mode == mode
    assert row.credentials_configured is True
    assert row.endpoint_status == "not_checked"
    assert "synthetic-secret-canary" not in page.model_dump_json()


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch, tmp_path):
    for name in tuple(os.environ):
        if name.startswith("AWS_") or name.startswith("AGENTRIX_BEDROCK_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))


@pytest.mark.parametrize("label", ["short-term", "long-term"])
def test_same_api_key_mode_for_either_lifetime(label, monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", f"synthetic-{label}-canary")
    provider = BedrockProvider(auth_mode="api_key", region_name="us-east-1")
    assert provider.auth_mode == "api_key"
    assert provider.credentials_configured is True
    client = provider._build_client("bedrock-runtime")
    assert client.meta.config.signature_version == "bearer"
    assert client._request_signer._credentials is None
    client.close()


@pytest.mark.parametrize("mode", ["api_key", "iam", "aws_profile"])
def test_environment_mode_and_presence_without_resolution(mode, monkeypatch):
    monkeypatch.setenv("AGENTRIX_BEDROCK_AUTH_MODE", mode)
    provider = BedrockProvider()
    assert provider.auth_mode == mode
    assert provider.credentials_configured is (None if mode == "aws_profile" else False)


def test_legacy_configuration_is_preserved():
    assert BedrockProvider().auth_mode == "legacy"


@pytest.mark.parametrize("bad_mode", ["secret-mistaken-for-mode", "iam ", False, 0, []])
def test_unknown_mode_does_not_echo_input(bad_mode):
    with pytest.raises(ProviderConfigurationError) as error:
        BedrockProvider(auth_mode=bad_mode)
    assert "secret-mistaken-for-mode" not in str(error.value)


@pytest.mark.parametrize("mode", ["api_key", "iam"])
def test_missing_credentials_fail_before_sdk_lookup(mode):
    provider = BedrockProvider(auth_mode=mode, region_name="us-east-1")
    with pytest.raises(ProviderConfigurationError):
        provider._build_client("bedrock-runtime")


def test_iam_selects_sigv4_despite_bearer_environment(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "unrelated-missing-profile")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "synthetic-secret")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "synthetic-sts-session")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-other-mode")
    provider = BedrockProvider(auth_mode="iam", region_name="us-east-1")
    assert provider.credentials_configured is True
    client = provider._build_client("bedrock-runtime")
    assert client.meta.config.signature_version == "v4"
    credentials = client._request_signer._credentials
    assert credentials.access_key == "synthetic-access"
    assert credentials.token == "synthetic-sts-session"
    client.close()


def test_api_key_does_not_load_unrelated_profile_or_iam_credentials(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "unrelated-missing-profile")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-ignored-access")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-token")
    provider = BedrockProvider(auth_mode="api_key", region_name="us-east-1")
    client = provider._build_client("bedrock-runtime")
    assert client._request_signer._credentials is None
    client.close()


@pytest.mark.parametrize("mode", ["api_key", "iam", "aws_profile"])
@pytest.mark.parametrize(
    "operation",
    [
        "converse",
        "converse_stream",
        "invoke_model",
        "get_foundation_model_availability",
        "get_inference_profile",
    ],
)
def test_sdk_prepares_only_selected_auth_without_network(mode, operation, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "synthetic-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "synthetic-secret")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-token")
    provider = BedrockProvider(auth_mode=mode, region_name="us-east-1")
    client = provider._build_client(
        "bedrock" if operation.startswith("get_") else "bedrock-runtime"
    )
    from agentrix.managed.bedrock_auth import validate_sdk_auth

    validate_sdk_auth(client, provider.auth_mode, getattr(client, operation).__name__)

    class Captured(Exception):
        pass

    def intercept(request, **kwargs):
        value = request.headers["Authorization"]
        if isinstance(value, bytes):
            value = value.decode()
        if mode == "api_key":
            assert value == "Bearer synthetic-token"
        else:
            assert value.startswith("AWS4-HMAC-SHA256 ")
            assert "synthetic-token" not in value
        raise Captured()

    client.meta.events.register("before-send.*.*", intercept)
    with pytest.raises(Captured):
        if operation == "get_foundation_model_availability":
            client.get_foundation_model_availability(modelId="amazon.nova-micro-v1:0")
        elif operation == "get_inference_profile":
            client.get_inference_profile(
                inferenceProfileIdentifier="us.amazon.nova-micro-v1:0"
            )
        elif operation == "invoke_model":
            client.invoke_model(modelId="amazon.titan-embed-text-v2:0", body=b"{}")
        else:
            getattr(client, operation)(
                modelId="amazon.nova-micro-v1:0",
                messages=[{"role": "user", "content": [{"text": "synthetic"}]}],
            )
    client.close()
