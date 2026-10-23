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
        "prompttokens",
        "completiontokens",
        "totaltokens",
        "tokencount",
        "tokenusage",
    }
)


def is_sensitive_name(name: str) -> bool:
    normalized = "".join(
        character for character in name.casefold() if character.isalnum()
    )
    if normalized in _NON_SECRET_TOKEN_FIELDS:
        return False
    return any(part in normalized for part in _SENSITIVE_PARTS)
