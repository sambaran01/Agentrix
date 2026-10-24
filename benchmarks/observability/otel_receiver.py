"""Loopback OTLP/HTTP and OTLP/gRPC receiver for acceptance and benchmarks."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import Any


class OtlpReceiver:
    """Accept local trace exports and retain counts, never payload bodies."""

    def __init__(self, *, sensitive_values: tuple[str, ...] = ()) -> None:
        self._sensitive_values = tuple(value.encode() for value in sensitive_values)
        self._lock = Lock()
        self._counts = {
            "http_success": 0,
            "http_failure": 0,
            "grpc_success": 0,
            "grpc_failure": 0,
            "spans": 0,
            "sensitive_payload_hits": 0,
        }
        self._http: ThreadingHTTPServer | None = None
        self._http_thread: Thread | None = None
        self._grpc: Any = None
        self._grpc_executor: ThreadPoolExecutor | None = None
        self._grpc_port: int | None = None

    def start(self) -> None:
        try:
            import grpc
            from opentelemetry.proto.collector.trace.v1 import (
                trace_service_pb2,
                trace_service_pb2_grpc,
            )
        except ImportError as error:
            raise RuntimeError(
                "the local OTLP receiver requires `agentrix[otel]` and grpcio"
            ) from error

        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if self.path != "/v1/traces":
                    receiver._count("http_failure")
                    self.send_error(404)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(size)
                try:
                    request = trace_service_pb2.ExportTraceServiceRequest()
                    request.ParseFromString(body)
                except Exception:
                    receiver._count("http_failure")
                    self.send_error(400)
                    return
                receiver._record("http", body, request)
                response = trace_service_pb2.ExportTraceServiceResponse()
                payload = response.SerializeToString()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        class TraceService(trace_service_pb2_grpc.TraceServiceServicer):
            def Export(self, request: Any, _context: Any) -> Any:
                body = request.SerializeToString()
                receiver._record("grpc", body, request)
                return trace_service_pb2.ExportTraceServiceResponse()

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        self._http_thread = Thread(target=self._http.serve_forever, daemon=True)
        self._http_thread.start()

        self._grpc_executor = ThreadPoolExecutor(max_workers=2)
        self._grpc = grpc.server(self._grpc_executor)
        trace_service_pb2_grpc.add_TraceServiceServicer_to_server(
            TraceService(), self._grpc
        )
        self._grpc_port = self._grpc.add_insecure_port("127.0.0.1:0")
        if not self._grpc_port:
            self.stop()
            raise RuntimeError("could not bind the loopback OTLP/gRPC receiver")
        self._grpc.start()

    @property
    def http_endpoint(self) -> str:
        if self._http is None:
            raise RuntimeError("receiver is not started")
        host, port = self._http.server_address[:2]
        return f"http://{host}:{port}/v1/traces"

    @property
    def grpc_endpoint(self) -> str:
        if self._grpc is None:
            raise RuntimeError("receiver is not started")
        if self._grpc_port is None:
            raise RuntimeError("receiver is not started")
        return f"http://127.0.0.1:{self._grpc_port}"

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def stop(self) -> None:
        if self._grpc is not None:
            self._grpc.stop(1).wait(timeout=2)
            self._grpc = None
        if self._grpc_executor is not None:
            self._grpc_executor.shutdown(wait=True, cancel_futures=True)
            self._grpc_executor = None
        self._grpc_port = None
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
            self._http = None
        if self._http_thread is not None:
            self._http_thread.join(timeout=2)
            self._http_thread = None

    def _record(self, protocol: str, body: bytes, request: Any) -> None:
        spans = sum(
            len(scope.spans)
            for resource in request.resource_spans
            for scope in resource.scope_spans
        )
        sensitive_hits = sum(value in body for value in self._sensitive_values)
        with self._lock:
            self._counts[f"{protocol}_success"] += 1
            self._counts["spans"] += spans
            self._counts["sensitive_payload_hits"] += sensitive_hits

    def _count(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def __enter__(self) -> OtlpReceiver:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
