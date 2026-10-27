"""Default-deny value redaction for persisted local reports."""

from agentrix.scenarios.models import JsonObject, JsonValue
from agentrix.sensitive import is_sensitive_name as is_sensitive_name

REDACTED = "[REDACTED]"


def redact_object(value: JsonObject) -> JsonObject:
    return {
        key: redact_value(item, sensitive=is_sensitive_name(key, item))
        for key, item in value.items()
    }


def redact_report(value: JsonObject) -> JsonObject:
    report = redact_object(value)
    assertions = report.get("assertions")
    if not isinstance(assertions, list):
        return report

    for assertion in assertions:
        if not isinstance(assertion, dict):
            continue
        path = assertion.get("path")
        if not isinstance(path, list) or not any(
            isinstance(segment, str) and is_sensitive_name(segment) for segment in path
        ):
            continue
        if "expected" in assertion:
            assertion["expected"] = REDACTED
        if "observed" in assertion:
            assertion["observed"] = REDACTED
        assertion["message"] = "Assertion details redacted."
        assertion["path"] = [
            REDACTED
            if isinstance(segment, str) and is_sensitive_name(segment)
            else segment
            for segment in path
        ]
    return report


def redact_value(value: JsonValue, *, sensitive: bool = False) -> JsonValue:
    if sensitive:
        return REDACTED
    if isinstance(value, dict):
        return redact_object(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value
