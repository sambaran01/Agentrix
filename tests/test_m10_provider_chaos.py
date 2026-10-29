"""Real loopback HTTP failure boundaries, with no model/runtime/cloud dependency."""

import asyncio
from contextlib import suppress

import httpx
import pytest

from agentrix import ModelMessage, ModelRequest
from agentrix.managed.errors import (
    MalformedModelResponseError,
    ProviderConnectionError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.ollama import OllamaProvider


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("throttle", ProviderRateLimitError),
        ("malformed", MalformedModelResponseError),
        ("partial", ProviderConnectionError),
        ("timeout", ProviderTimeoutError),
        ("cancel", asyncio.CancelledError),
    ],
)
def test_local_fake_provider_failure_has_one_request_and_no_fallback(
    fault: str, expected: type[BaseException]
) -> None:
    async def run() -> None:
        accepted = asyncio.Event()
        tasks: set[asyncio.Task[None]] = set()
        requests: list[str] = []

        async def handle(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            task = asyncio.current_task()
            assert task is not None
            tasks.add(task)
            try:
                header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
                requests.append(header.split(b"\r\n", 1)[0].decode("ascii"))
                accepted.set()
                if fault in {"timeout", "cancel"}:
                    await asyncio.sleep(2)
                else:
                    status = (
                        b"429 Too Many Requests" if fault == "throttle" else b"200 OK"
                    )
                    body = b"{broken-json"
                    length = len(body) + (100 if fault == "partial" else 0)
                    writer.write(
                        b"HTTP/1.1 "
                        + status
                        + b"\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {length}\r\n".encode("ascii")
                        + b"Connection: close\r\n\r\n"
                        + body
                    )
                    await writer.drain()
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()
                tasks.discard(task)

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = httpx.AsyncClient(trust_env=False)
        provider = OllamaProvider(
            endpoint=f"http://127.0.0.1:{port}",
            timeout_seconds=0.3 if fault == "timeout" else 2,
            max_retries=0,
            client=client,
        )
        request = ModelRequest(
            model="m10-no-real-model",
            messages=(ModelMessage(role="user", content="synthetic bounded probe"),),
        )
        invocation = asyncio.create_task(provider.generate(request))
        try:
            await asyncio.wait_for(accepted.wait(), 2)
            if fault == "cancel":
                invocation.cancel()
            with pytest.raises(expected):
                await asyncio.wait_for(invocation, 3)
            assert requests == ["POST /api/chat HTTP/1.1"]
        finally:
            if not invocation.done():
                invocation.cancel()
                with suppress(asyncio.CancelledError):
                    await invocation
            await client.aclose()
            server.close()
            await server.wait_closed()
            pending = list(tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            assert not tasks

    asyncio.run(run())
