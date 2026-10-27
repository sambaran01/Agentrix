"""Shared field-name policy for default sensitive-value redaction."""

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
    "idempotencykey",
)
_NON_SECRET_TOKEN_FIELDS = frozenset(
    {
        "maxtokens",
        "inputtokens",
        "outputtokens",
        "prompttokens",
        "completiontokens",
        "totaltokens",
        "tokencount",
    }
)
_TOKEN_LIMIT_FIELDS = frozenset({"maxtokens"})
_MISSING_VALUE = object()


def is_sensitive_name(name: str, value: object = _MISSING_VALUE) -> bool:
    normalized = "".join(
        character for character in name.casefold() if character.isalnum()
    )
    if normalized in _NON_SECRET_TOKEN_FIELDS:
        valid_count = type(value) is int and value >= 0
        absent_limit = normalized in _TOKEN_LIMIT_FIELDS and value is None
        return not (valid_count or absent_limit)
    return any(part in normalized for part in _SENSITIVE_PARTS)
