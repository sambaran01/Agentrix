"""Loopback-only fake effect provider with an independent append-only commit audit.

This fixture represents a provider's commit boundary. It is not an Agentrix
workflow event or worker invocation counter. Start it as a separate process.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

MAX_REQUEST_BYTES = 4096
MAX_COMMITS = 10000
IDENTIFIER = re.compile(r"^[a-zA-Z0-9_-]{1,96}$")


def parse_effect_request(body: object) -> tuple[str, str | None, bool]:
    if (
        not isinstance(body, dict)
        or not {"operation_id", "idempotency_key"}.issubset(body)
        or set(body) - {"operation_id", "idempotency_key", "drop_ack_once"}
    ):
        raise ValueError("invalid_request")
    operation_id = body["operation_id"]
    key = body["idempotency_key"]
    drop_ack_once = body.get("drop_ack_once", False)
    if (
        not isinstance(operation_id, str)
        or IDENTIFIER.fullmatch(operation_id) is None
        or (
            key is not None
            and (not isinstance(key, str) or IDENTIFIER.fullmatch(key) is None)
        )
        or type(drop_ack_once) is not bool
    ):
        raise ValueError("invalid_identifier")
    return operation_id, key, drop_ack_once


class AuditProvider(HTTPServer):
    def __init__(self, port: int, audit_path: Path) -> None:
        super().__init__(("127.0.0.1", port), ProviderHandler)
        self.audit_path = audit_path
        self.commits: list[dict[str, str | None]] = []
        self.by_key: dict[str, dict[str, str | None]] = {}
        self.replays = 0
        self.invocations = 0
        self.lost_acknowledgments = 0
        self.lost_acknowledgment_dropped = False
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                self.commits.append(record)
                if record["idempotency_key"] is not None:
                    self.by_key[record["idempotency_key"]] = record

    def commit(self, operation_id: str, key: str | None) -> tuple[int, dict[str, Any]]:
        if key is not None and key in self.by_key:
            previous = self.by_key[key]
            if previous["operation_id"] != operation_id:
                return HTTPStatus.CONFLICT, {"error": "idempotency_key_reused"}
            self.replays += 1
            return HTTPStatus.OK, {
                "effect_id": previous["effect_id"],
                "committed": False,
            }
        if len(self.commits) >= MAX_COMMITS:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "audit_capacity_exceeded"}
        record = {
            "effect_id": uuid4().hex,
            "operation_id": operation_id,
            "idempotency_key": key,
        }
        with self.audit_path.open("a", encoding="utf-8") as audit:
            audit.write(json.dumps(record, separators=(",", ":")) + "\n")
            audit.flush()
            os.fsync(audit.fileno())
        self.commits.append(record)
        if key is not None:
            self.by_key[key] = record
        return HTTPStatus.OK, {"effect_id": record["effect_id"], "committed": True}

    def invoke(
        self, operation_id: str, key: str | None, *, drop_ack_once: bool = False
    ) -> tuple[int, dict[str, Any], bool]:
        """Commit or replay an effect and report whether this response is lost.

        The deterministic lost-ack control is confined to this loopback test
        fixture. A dropped response is selected only after an effect commit,
        and only once for that operation ID. Repeating a safe key therefore
        exercises provider idempotency without inventing a successful ACK.
        """
        self.invocations += 1
        status, response = self.commit(operation_id, key)
        should_drop_ack = (
            status == HTTPStatus.OK
            and response.get("committed") is True
            and drop_ack_once
            and not self.lost_acknowledgment_dropped
        )
        if should_drop_ack:
            self.lost_acknowledgment_dropped = True
            self.lost_acknowledgments += 1
        return status, response, should_drop_ack

    def snapshot(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for commit in self.commits:
            operation_id = str(commit["operation_id"])
            counts[operation_id] = counts.get(operation_id, 0) + 1
        return {
            "schema_version": "agentrix-provider-audit/v1",
            "committed_effect_count": len(self.commits),
            "duplicate_committed_effect_count": sum(
                count - 1 for count in counts.values() if count > 1
            ),
            "idempotent_replay_count": self.replays,
            "provider_invocation_count": getattr(self, "invocations", 0),
            "lost_ack_count": getattr(self, "lost_acknowledgments", 0),
            "commits": self.commits,
        }


class ProviderHandler(BaseHTTPRequestHandler):
    server: AuditProvider

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ready"})
        elif self.path == "/audit":
            self._json(HTTPStatus.OK, self.server.snapshot())
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != "/effect":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_REQUEST_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "invalid_size"})
            return
        try:
            body = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return
        try:
            operation_id, key, drop_ack_once = parse_effect_request(body)
        except ValueError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        status, response, drop_response = self.server.invoke(
            operation_id, key, drop_ack_once=drop_ack_once
        )
        if drop_response:
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()
            return
        self._json(status, response)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--audit-file", required=True, type=Path)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be a TCP port")
    args.audit_file.parent.mkdir(parents=True, exist_ok=True)
    provider = AuditProvider(args.port, args.audit_file)
    try:
        provider.serve_forever(poll_interval=0.1)
    finally:
        provider.server_close()


if __name__ == "__main__":
    main()
