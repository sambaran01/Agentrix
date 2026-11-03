"""Loopback-only OpenAI-compatible responder for M11 BYOK acceptance."""

from __future__ import annotations

import hmac
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_REQUEST_LOCK = threading.Lock()
_DROPPED_FIRST_REQUEST = False
_PAUSED_FIRST_REQUEST = False


class ProviderHandler(BaseHTTPRequestHandler):
    server_version = "AgentrixLocalProvider/1"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_POST(self) -> None:
        # Consume the request body before rejecting authentication. Leaving
        # unread bytes on a Windows TCP socket can make the server's close send
        # an RST, hiding the intended 401 response from the test client.
        size = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(size)
        expected = os.environ.get("AGENTRIX_TEST_PROVIDER_KEY", "").encode()
        supplied = (
            self.headers.get("Authorization", "").removeprefix("Bearer ").encode()
        )
        if not expected or not hmac.compare_digest(expected, supplied):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"unauthorized"}}')
            return
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(body)
        model = request.get("model")
        counter_path = Path(os.environ["AGENTRIX_TEST_PROVIDER_COUNTER"])
        request_id: str
        global _DROPPED_FIRST_REQUEST, _PAUSED_FIRST_REQUEST
        with _REQUEST_LOCK:
            try:
                count = int(counter_path.read_text(encoding="ascii"))
            except FileNotFoundError:
                count = 0
            count += 1
            counter_path.write_text(str(count), encoding="ascii")
            request_id = f"local-provider-request-{count}"
            request_log = os.environ.get("AGENTRIX_TEST_PROVIDER_REQUEST_LOG")
            if request_log:
                with Path(request_log).open("a", encoding="utf-8") as stream:
                    stream.write(
                        json.dumps(
                            {
                                "count": count,
                                "request_id": request_id,
                                "model": model,
                                "path": self.path,
                            },
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
            if model != os.environ.get("AGENTRIX_TEST_MODEL_ID"):
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"model unavailable"}}')
                return
            fault_mode = os.environ.get("AGENTRIX_TEST_PROVIDER_FAULT", "")
            drop_response = fault_mode == "drop_first" and not _DROPPED_FIRST_REQUEST
            pause_after_accept = fault_mode == "pause_after_accept"
            pause_first_after_accept = (
                fault_mode == "pause_first_after_accept" and not _PAUSED_FIRST_REQUEST
            )
            if drop_response:
                _DROPPED_FIRST_REQUEST = True
            if pause_first_after_accept:
                _PAUSED_FIRST_REQUEST = True
        if drop_response:
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return
        if pause_after_accept or pause_first_after_accept:
            accepted_path = os.environ.get("AGENTRIX_TEST_PROVIDER_ACCEPTED_MARKER")
            release_path = os.environ.get("AGENTRIX_TEST_PROVIDER_RELEASE_MARKER")
            if not accepted_path or not release_path:
                self.send_response(500)
                self.end_headers()
                return
            Path(accepted_path).write_text(request_id, encoding="ascii")
            deadline = time.monotonic() + 120
            release_marker = Path(release_path)
            while not release_marker.exists():
                if time.monotonic() >= deadline:
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return
                threading.Event().wait(0.01)
        body = json.dumps(
            {
                "id": request_id,
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": _completion_content(request),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 13,
                    "completion_tokens": 10,
                    "total_tokens": 23,
                },
            },
            separators=(",", ":"),
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("x-request-id", request_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _completion_content(request: object) -> str:
    """Return deterministic local-lab outputs without echoing arbitrary input."""
    if not isinstance(request, dict):
        return "Agentrix coordinates and observes AI workflow execution."
    messages = request.get("messages")
    if not isinstance(messages, list):
        return "Agentrix coordinates and observes AI workflow execution."
    system_text = " ".join(
        item.get("content", "")
        for item in messages
        if isinstance(item, dict)
        and item.get("role") == "system"
        and isinstance(item.get("content"), str)
    )
    if "You are an evaluation judge." in system_text:
        if "highly_relevant (4)" in system_text:
            return json.dumps({"score": 4, "label": "highly_relevant"})
        return json.dumps({"score": 4, "label": "fully_supported"})
    if (
        "Answer the user using the supplied evidence." in system_text
        or "Answer only from supplied evidence." in system_text
    ):
        user_text = next(
            (
                item.get("content")
                for item in messages
                if isinstance(item, dict)
                and item.get("role") == "user"
                and isinstance(item.get("content"), str)
            ),
            None,
        )
        try:
            payload = json.loads(user_text) if isinstance(user_text, str) else {}
        except (json.JSONDecodeError, RecursionError):
            payload = {}
        evidence = None
        if isinstance(payload, dict):
            evidence = payload.get("retrieved_evidence", payload.get("evidence"))
        first = evidence[0] if isinstance(evidence, list) and evidence else None
        citation_id = (
            first.get("chunk_id", first.get("document_id"))
            if isinstance(first, dict)
            else None
        )
        if isinstance(citation_id, str):
            return json.dumps(
                {
                    "answer": "The return window is thirty days.",
                    "citations": [citation_id],
                }
            )
        return json.dumps(
            {"answer": "Insufficient evidence is available.", "citations": []}
        )
    return "Agentrix coordinates and observes AI workflow execution."


def main() -> None:
    port = int(os.environ.get("AGENTRIX_TEST_PROVIDER_PORT", "18765"))
    ThreadingHTTPServer(("127.0.0.1", port), ProviderHandler).serve_forever()


if __name__ == "__main__":
    main()
