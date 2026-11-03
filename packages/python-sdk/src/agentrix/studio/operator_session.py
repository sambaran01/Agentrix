"""Validate the existing loopback coordinator session for Studio RAG routes."""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

_COOKIE_NAME = "agentrix_provider_session"
_COOKIE_VALUE = re.compile(r"^[0-9a-f]{64}$")
_CSRF_VALUE = re.compile(r"^[0-9a-f]{64}$")
_MAX_RESPONSE_BYTES = 4096


class OperatorSessionError(RuntimeError):
    """A safe, non-sensitive failure while validating the local operator session."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def validate_loopback_coordinator_url(value: str) -> str:
    """Accept only an origin on loopback; the URL is never request-controlled."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        loopback = host == "localhost" or (
            host is not None and ipaddress.ip_address(host).is_loopback
        )
        if (
            parsed.scheme not in {"http", "https"}
            or not loopback
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
        ):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("coordinator URL must use a loopback origin") from None
    return parsed.geturl().rstrip("/")


def _session_cookie(cookie_header: str | None) -> str:
    if cookie_header is None or len(cookie_header) > 8192:
        raise OperatorSessionError("UNAUTHORIZED")
    matches: list[str] = []
    for item in cookie_header.split(";"):
        name, separator, value = item.strip().partition("=")
        if separator and name == _COOKIE_NAME:
            matches.append(value)
    if len(matches) != 1 or not _COOKIE_VALUE.fullmatch(matches[0]):
        raise OperatorSessionError("UNAUTHORIZED")
    return f"{_COOKIE_NAME}={matches[0]}"


def authenticate_operator_session(
    coordinator_url: str,
    cookie_header: str | None,
    *,
    csrf_header: str | None,
    mutating: bool,
) -> UUID:
    """Ask the coordinator to validate its HttpOnly session, returning its owner.

    The browser cookie is reduced to the one known session cookie before it is
    sent to a fixed, validated loopback coordinator URL. The bearer operator
    credential is never forwarded or accepted by this service.
    """
    cookie = _session_cookie(cookie_header)
    try:
        base = validate_loopback_coordinator_url(coordinator_url)
        request = Request(
            f"{base}/v1/provider-sessions",
            headers={"Accept": "application/json", "Cookie": cookie},
            method="GET",
        )
        with urlopen(request, timeout=2.0) as response:
            if response.status != 200:
                raise OperatorSessionError("UNAUTHORIZED")
            body = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(body) > _MAX_RESPONSE_BYTES:
            raise OperatorSessionError("INVALID_SESSION")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise OperatorSessionError("INVALID_SESSION")
        owner_id = UUID(payload["owner_id"])
        csrf_token = payload["csrf_token"]
        if not isinstance(csrf_token, str) or not _CSRF_VALUE.fullmatch(csrf_token):
            raise OperatorSessionError("INVALID_SESSION")
        if mutating:
            if not isinstance(csrf_header, str) or not _CSRF_VALUE.fullmatch(
                csrf_header
            ):
                raise OperatorSessionError("CSRF_REQUIRED")
            if not hmac.compare_digest(csrf_header, csrf_token):
                raise OperatorSessionError("CSRF_REQUIRED")
        return owner_id
    except OperatorSessionError:
        raise
    except HTTPError as error:
        if error.code in {401, 403}:
            raise OperatorSessionError("UNAUTHORIZED") from None
        raise OperatorSessionError("SESSION_AUTHORITY_UNAVAILABLE") from None
    except (URLError, TimeoutError, OSError):
        raise OperatorSessionError("SESSION_AUTHORITY_UNAVAILABLE") from None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise OperatorSessionError("INVALID_SESSION") from None
