from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import UUID

import pytest

from agentrix.studio.operator_session import (
    OperatorSessionError,
    authenticate_operator_session,
)

OWNER_ID = "4a34e999-2e39-4e79-aa91-1b17aaf1500b"
CSRF_TOKEN = "a" * 64
SESSION_COOKIE = "agentrix_provider_session=" + ("b" * 64)


class _SessionHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.server.received_cookie = self.headers.get("Cookie")  # type: ignore[attr-defined]
        self.server.request_count += 1  # type: ignore[attr-defined]
        payload = json.dumps(self.server.payload).encode()  # type: ignore[attr-defined]
        self.send_response(self.server.status)  # type: ignore[attr-defined]
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def session_server() -> Any:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SessionHandler)
    server.payload = {
        "owner_id": OWNER_ID,
        "csrf_token": CSRF_TOKEN,
        "expires_at": "2099-01-01T00:00:00Z",
    }
    server.status = 200
    server.request_count = 0
    server.received_cookie = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_session_resolves_owner_from_coordinator_and_forwards_only_session_cookie(
    session_server: Any,
) -> None:
    base_url, server = session_server

    owner = authenticate_operator_session(
        base_url,
        f"other=ignored; {SESSION_COOKIE}",
        csrf_header=CSRF_TOKEN,
        mutating=True,
    )

    assert owner == UUID(OWNER_ID)
    assert server.request_count == 1
    assert server.received_cookie == SESSION_COOKIE


def test_session_rejects_missing_cookie_without_contacting_coordinator(
    session_server: Any,
) -> None:
    base_url, server = session_server

    with pytest.raises(OperatorSessionError, match="UNAUTHORIZED"):
        authenticate_operator_session(base_url, None, csrf_header=None, mutating=False)

    assert server.request_count == 0


def test_session_rejects_mutation_with_invalid_csrf(session_server: Any) -> None:
    base_url, _server = session_server

    with pytest.raises(OperatorSessionError, match="CSRF"):
        authenticate_operator_session(
            base_url,
            SESSION_COOKIE,
            csrf_header="c" * 64,
            mutating=True,
        )


def test_session_rejects_coordinator_response_without_owner_identity(
    session_server: Any,
) -> None:
    base_url, server = session_server
    server.payload = {"csrf_token": CSRF_TOKEN, "expires_at": "2099-01-01T00:00:00Z"}

    with pytest.raises(OperatorSessionError, match="INVALID_SESSION"):
        authenticate_operator_session(
            base_url,
            SESSION_COOKIE,
            csrf_header=None,
            mutating=False,
        )
