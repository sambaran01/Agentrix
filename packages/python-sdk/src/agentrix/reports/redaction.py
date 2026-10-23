"""Default-deny value redaction for persisted local reports."""

from agentrix.scenarios.models import JsonObject, JsonValue

REDACTED = "[REDACTED]"
_SENSITIVE_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "credential",
    "authorization",
    "apikey",
    "privatekey",
    "accesskey",
    "cardnumber",
    "securitycode",
    "ssn",
)


def redact_object(value: JsonObject) -> JsonObject:
    return {
        key: redact_value(item, sensitive=is_sensitive_name(key))
        for key, item in value.items()
    }


def redact_value(value: JsonValue, *, sensitive: bool = False) -> JsonValue:
    if sensitive:
        return REDACTED
    if isinstance(value, dict):
        return redact_object(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value


def is_sensitive_name(name: str) -> bool:
    normalized = "".join(
        character for character in name.casefold() if character.isalnum()
    )
    return any(part in normalized for part in _SENSITIVE_PARTS)
