"""Bounded HTTP parser probes against an explicitly local test coordinator."""

from __future__ import annotations

import argparse
import json
import socket
from urllib.parse import urlsplit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "::1", "localhost"}
        or url.username
        or url.password
        or url.path not in {"", "/"}
    ):
        raise SystemExit("Only a plain loopback test HTTP endpoint is permitted")
    probes = {
        "duplicate_conflicting_content_length": (
            b"POST /v1/workflows HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Length: 0\r\n"
            b"Content-Length: 1\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"x"
        ),
        "invalid_header_control": (
            b"GET /version HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"X-Test: x\x00y\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ),
        "duplicate_host": (
            b"GET /version HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Host: attacker.invalid\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ),
        "remote_absolute_authority": (
            b"GET http://attacker.invalid/version HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ),
        "hostile_origin_unknown_route": (
            b"POST /v1/unknown HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Origin: https://attacker.invalid\r\n"
            b"Content-Length: 0\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ),
        "valid_health": (
            b"GET /health/live HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        ),
    }
    results = []
    for name, payload in probes.items():
        with socket.create_connection(
            (url.hostname, url.port or 80), timeout=3
        ) as conn:
            conn.settimeout(3)
            conn.sendall(payload)
            received = bytearray()
            while len(received) <= 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                received.extend(chunk)
        first_line = received.split(b"\r\n", 1)[0]
        status = int(first_line.split(b" ")[1])
        expected = (
            200
            if name == "valid_health"
            else 403
            if name == "hostile_origin_unknown_route"
            else 400
        )
        assert status == expected, f"{name}: HTTP {status}, expected {expected}"
        assert len(received) <= 16384, name
        assert b"attacker.invalid" not in received, name
        assert b"access-control-allow-origin: *" not in received.lower(), name
        results.append({"probe": name, "status": status, "bytes": len(received)})
    print(
        json.dumps(
            {
                "result": "PASS",
                "probes": results,
                "external_requests": 0,
                "scope": "Framing probes; not exhaustive smuggling verification",
            }
        )
    )


if __name__ == "__main__":
    main()
