"""Small ASGI guards for the loopback-only Studio API."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

ASGIApp = Callable[..., Awaitable[None]]


async def _send_error(send: Any, status: int, code: str, message: str) -> None:
    payload = json.dumps(
        {"error": {"code": code, "message": message}}, separators=(",", ":")
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (
                            b"content-security-policy",
                            b"default-src 'none'; frame-ancestors 'none'",
                        ),
                        (b"cache-control", b"no-store"),
                    ]
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class OriginCheckMiddleware:
    def __init__(self, app: ASGIApp, *, allowed_origins: tuple[str, ...]) -> None:
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method", "GET").upper() not in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        }:
            await self.app(scope, receive, send)
            return
        origins = [
            value.decode("latin-1")
            for name, value in scope.get("headers", [])
            if name.lower() == b"origin"
        ]
        if len(origins) != 1 or origins[0] not in self.allowed_origins:
            await _send_error(
                send,
                403,
                "ORIGIN_NOT_ALLOWED",
                "A permitted local browser origin is required.",
            )
            return
        await self.app(scope, receive, send)


class RequestBodyLimitMiddleware:
    """Buffer one bounded JSON request before FastAPI parses it."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int,
        read_timeout_seconds: float = 10.0,
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.read_timeout_seconds = read_timeout_seconds

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        lengths = [
            value.decode("ascii", errors="ignore")
            for name, value in scope.get("headers", [])
            if name.lower() == b"content-length"
        ]
        if len(lengths) > 1:
            await _send_error(
                send, 400, "INVALID_CONTENT_LENGTH", "Request is invalid."
            )
            return
        if lengths:
            try:
                content_length = int(lengths[0])
            except ValueError:
                await _send_error(
                    send, 400, "INVALID_CONTENT_LENGTH", "Request is invalid."
                )
                return
            if content_length < 0:
                await _send_error(
                    send, 400, "INVALID_CONTENT_LENGTH", "Request is invalid."
                )
                return
            if content_length > self.max_bytes:
                await _send_error(
                    send,
                    413,
                    "REQUEST_TOO_LARGE",
                    "Request body exceeds the configured size limit.",
                )
                return

        body = bytearray()
        try:
            async with asyncio.timeout(self.read_timeout_seconds):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        continue
                    body.extend(message.get("body", b""))
                    if len(body) > self.max_bytes:
                        await _send_error(
                            send,
                            413,
                            "REQUEST_TOO_LARGE",
                            "Request body exceeds the configured size limit.",
                        )
                        return
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await _send_error(
                send, 408, "REQUEST_TIMEOUT", "Request body was not received in time."
            )
            return

        replayed = False

        async def replay_body() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            await disconnect_event.wait()
            return {"type": "http.disconnect"}

        disconnect_event = asyncio.Event()
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["studio_disconnect_event"] = disconnect_event

        async def watch_disconnect() -> None:
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    disconnect_event.set()
                    return

        disconnect_watcher = asyncio.create_task(watch_disconnect())
        try:
            await self.app(scope, replay_body, send)
        finally:
            disconnect_watcher.cancel()
            await asyncio.gather(disconnect_watcher, return_exceptions=True)
