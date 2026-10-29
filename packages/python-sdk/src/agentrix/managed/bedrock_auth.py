"""Shared Bedrock SDK authentication selection; never signs HTTP requests."""

from __future__ import annotations

import importlib
import os
from typing import Any, Literal, cast

from agentrix.managed.errors import ProviderConfigurationError

BedrockAuthMode = Literal["legacy", "api_key", "iam", "aws_profile"]


def resolve_auth_mode(value: str | None = None) -> BedrockAuthMode:
    selected = (
        value
        if value is not None
        else os.environ.get("AGENTRIX_BEDROCK_AUTH_MODE", "legacy")
    )
    # Empty optional dotenv fields keep the pre-existing SDK behavior.
    if selected == "":
        selected = "legacy"
    if not isinstance(selected, str) or selected not in {
        "legacy",
        "api_key",
        "iam",
        "aws_profile",
    }:
        raise ProviderConfigurationError(
            "AGENTRIX_BEDROCK_AUTH_MODE must be api_key, iam, or aws_profile "
            "(or omitted for legacy SDK selection)."
        )
    return cast(BedrockAuthMode, selected)


def signature_options(mode: BedrockAuthMode) -> dict[str, str]:
    if mode == "legacy":
        return {}
    return {"signature_version": "bearer" if mode == "api_key" else "v4"}


def validate_sdk_auth(
    client: Any, mode: BedrockAuthMode, method_name: str | None = None
) -> None:
    """Honor the installed SDK's service/operation bearer declarations."""
    if mode != "api_key":
        return
    model = client.meta.service_model
    options = model.metadata.get("auth", ())
    if method_name is not None:
        operation = client.meta.method_to_api_mapping[method_name]
        operation_auth = model.operation_model(operation).auth
        if operation_auth is not None:
            options = operation_auth
    if "smithy.api#httpBearerAuth" not in options:
        raise ProviderConfigurationError(
            "The installed AWS SDK does not advertise bearer authentication "
            "for this Bedrock service/operation. Upgrade the SDK or explicitly "
            "choose another authentication mode; no fallback was attempted."
        )


def credential_presence(mode: BedrockAuthMode) -> bool | None:
    if mode == "api_key":
        return bool(os.environ.get("AWS_BEARER_TOKEN_BEDROCK", "").strip())
    if mode == "iam":
        return all(
            os.environ.get(key, "").strip()
            for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
        )
    return None


def create_session(
    boto3: Any,
    mode: BedrockAuthMode,
    *,
    region: str | None,
    profile: str | None,
) -> Any:
    kwargs: dict[str, Any] = {}
    if region is not None:
        kwargs["region_name"] = region
    if mode in {"api_key", "iam"}:
        core = importlib.import_module("botocore.session").get_session()
        core.get_component("config_store").set_config_variable("profile", None)
        kwargs["botocore_session"] = core
    if mode == "api_key":
        token = os.environ.get("AWS_BEARER_TOKEN_BEDROCK", "")
        if (
            not token
            or len(token) > 32768
            or any(ord(char) <= 32 or ord(char) == 127 for char in token)
        ):
            raise ProviderConfigurationError(
                "Set AWS_BEARER_TOKEN_BEDROCK to a nonempty Bedrock API key. "
                "Either short-term or long-term keys use this same mode."
            )
        # Isolate only this client session: do not mutate global environment or
        # resolve unrelated IAM roles/SSO/credential_process for bearer requests.
        # The SDK's own scoped token resolver and bearer signer remain intact.
        resolver = importlib.import_module("botocore.credentials").CredentialResolver(
            []
        )
        core.register_component("credential_provider", resolver)
    elif mode == "iam":
        if credential_presence(mode) is not True:
            raise ProviderConfigurationError(
                "IAM mode requires AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; "
                "temporary credentials also require AWS_SESSION_TOKEN."
            )
        kwargs["aws_access_key_id"] = os.environ["AWS_ACCESS_KEY_ID"]
        kwargs["aws_secret_access_key"] = os.environ["AWS_SECRET_ACCESS_KEY"]
        if os.environ.get("AWS_SESSION_TOKEN"):
            kwargs["aws_session_token"] = os.environ["AWS_SESSION_TOKEN"]
    if mode in {"legacy", "aws_profile"} and profile is not None:
        kwargs["profile_name"] = profile
    return boto3.Session(**kwargs)
