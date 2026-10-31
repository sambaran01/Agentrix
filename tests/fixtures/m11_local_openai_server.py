"""Loopback-only OpenAI-compatible responder for M11 BYOK acceptance."""

from __future__ import annotations

import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class ProviderHandler(BaseHTTPRequestHandler):
    server_version = "AgentrixLocalProvider/1"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_POST(self) -> None:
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
        size = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(size))
        model = request.get("model")
        if model != os.environ.get("AGENTRIX_TEST_MODEL_ID"):
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"model unavailable"}}')
            return

        counter_path = Path(os.environ["AGENTRIX_TEST_PROVIDER_COUNTER"])
        try:
            count = int(counter_path.read_text(encoding="ascii"))
        except FileNotFoundError:
            count = 0
        count += 1
        counter_path.write_text(str(count), encoding="ascii")
        body = json.dumps(
            {
                "id": f"local-provider-request-{count}",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": (
                                "Agentrix coordinates and observes AI workflow "
                                "execution."
                            ),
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
        self.send_header("x-request-id", f"local-provider-request-{count}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    port = int(os.environ.get("AGENTRIX_TEST_PROVIDER_PORT", "18765"))
    ThreadingHTTPServer(("127.0.0.1", port), ProviderHandler).serve_forever()


if __name__ == "__main__":
    main()
