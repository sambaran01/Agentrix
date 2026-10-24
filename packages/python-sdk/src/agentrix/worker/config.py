"""Validated settings for the standalone Python worker process."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address
from uuid import UUID, uuid4

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

from .errors import WorkerConfigurationError

_SAFE_TOKEN = re.compile(r"^[\x21-\x7e]{32,4096}$")


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    coordinator_url: str = "http://127.0.0.1:8080"
    auth_token: str = field(default="", repr=False)
    worker_id: UUID = field(default_factory=uuid4)
    concurrency: int = 1
    heartbeat_interval: float = 5.0
    poll_interval: float = 0.25
    request_timeout: float = 5.0
    execution_timeout: float = 300.0
    shutdown_timeout: float = 5.0
    retry_base_delay: float = 0.25
    retry_max_delay: float = 5.0
    max_metadata_bytes: int = 4096
    runtime_version: str = "0.1.0"
    diagnostics_enabled: bool = True

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> WorkerConfig:
        values = os.environ if environ is None else environ
        try:
            raw_worker_id = values["AGENTRIX_WORKER_ID"]
            worker_id = UUID(raw_worker_id)
        except (KeyError, ValueError):
            raise WorkerConfigurationError(
                "AGENTRIX_WORKER_ID must be a canonical UUID"
            ) from None
        if str(worker_id) != raw_worker_id:
            raise WorkerConfigurationError(
                "AGENTRIX_WORKER_ID must be a canonical UUID"
            )
        return cls(
            coordinator_url=values.get(
                "AGENTRIX_COORDINATOR_URL", "http://127.0.0.1:8080"
            ),
            auth_token=values.get("AGENTRIX_WORKER_AUTH_TOKEN", ""),
            worker_id=worker_id,
            concurrency=_integer(values, "AGENTRIX_WORKER_MAX_CONCURRENCY", 1, 64, 1),
            heartbeat_interval=_number(
                values, "AGENTRIX_WORKER_HEARTBEAT_SECS", 0.1, 60.0, 5.0
            ),
            poll_interval=_number(
                values, "AGENTRIX_WORKER_POLL_SECS", 0.02, 60.0, 0.25
            ),
            request_timeout=_number(
                values, "AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS", 0.1, 30.0, 5.0
            ),
            execution_timeout=_number(
                values, "AGENTRIX_WORKER_EXECUTION_TIMEOUT_SECS", 0.1, 3600.0, 300.0
            ),
            shutdown_timeout=_number(
                values, "AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS", 0.1, 30.0, 5.0
            ),
            retry_base_delay=_number(
                values, "AGENTRIX_WORKER_RETRY_BASE_SECS", 0.05, 10.0, 0.25
            ),
            retry_max_delay=_number(
                values, "AGENTRIX_WORKER_RETRY_MAX_SECS", 0.1, 60.0, 5.0
            ),
            max_metadata_bytes=_integer(
                values, "AGENTRIX_WORKER_MAX_METADATA_BYTES", 256, 16_384, 4096
            ),
            runtime_version=values.get("AGENTRIX_WORKER_RUNTIME_VERSION", "0.1.0"),
            diagnostics_enabled=_boolean(values, "AGENTRIX_DIAGNOSTICS_ENABLED", True),
        )

    def validate(self) -> None:
        if httpx is None:
            raise WorkerConfigurationError(
                "Python worker requires httpx; install `agentrix[worker]`."
            )
        if str(self.worker_id) != str(UUID(str(self.worker_id))):
            raise WorkerConfigurationError("worker_id must be a canonical UUID")
        if not _SAFE_TOKEN.fullmatch(self.auth_token):
            raise WorkerConfigurationError(
                "AGENTRIX_WORKER_AUTH_TOKEN must be visible ASCII with "
                "32 to 4096 characters"
            )
        try:
            parsed_url = httpx.URL(self.coordinator_url)
        except Exception:
            raise WorkerConfigurationError("coordinator URL is invalid") from None
        if (
            parsed_url.scheme not in {"http", "https"}
            or parsed_url.host is None
            or parsed_url.username
            or parsed_url.password
            or parsed_url.path not in {"", "/"}
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise WorkerConfigurationError(
                "coordinator URL must be an HTTP(S) origin without credentials or path"
            )
        is_loopback = parsed_url.host == "localhost"
        try:
            is_loopback = is_loopback or ip_address(parsed_url.host).is_loopback
        except ValueError:
            pass
        if parsed_url.scheme != "https" and not is_loopback:
            raise WorkerConfigurationError(
                "non-loopback coordinator URLs require HTTPS"
            )
        if self.concurrency < 1 or self.concurrency > 64:
            raise WorkerConfigurationError("concurrency must be between 1 and 64")
        if not 0 < self.heartbeat_interval <= 60:
            raise WorkerConfigurationError(
                "heartbeat interval is outside supported bounds"
            )
        if self.retry_base_delay > self.retry_max_delay:
            raise WorkerConfigurationError("retry base delay exceeds retry maximum")
        if not self.runtime_version.strip() or len(self.runtime_version.encode()) > 64:
            raise WorkerConfigurationError("runtime version is invalid")
        for value in (
            self.heartbeat_interval,
            self.poll_interval,
            self.request_timeout,
            self.execution_timeout,
            self.shutdown_timeout,
            self.retry_base_delay,
            self.retry_max_delay,
        ):
            if not math.isfinite(value) or value <= 0:
                raise WorkerConfigurationError(
                    "worker timing values must be finite and positive"
                )


def _integer(
    values: Mapping[str, str], name: str, minimum: int, maximum: int, default: int
) -> int:
    raw = values.get(name)
    try:
        parsed = default if raw is None else int(raw)
    except ValueError:
        raise WorkerConfigurationError(f"{name} must be an integer") from None
    if not minimum <= parsed <= maximum:
        raise WorkerConfigurationError(
            f"{name} must be between {minimum} and {maximum}"
        )
    return parsed


def _number(
    values: Mapping[str, str], name: str, minimum: float, maximum: float, default: float
) -> float:
    raw = values.get(name)
    try:
        parsed = default if raw is None else float(raw)
    except ValueError:
        raise WorkerConfigurationError(f"{name} must be numeric") from None
    if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
        raise WorkerConfigurationError(
            f"{name} must be between {minimum} and {maximum}"
        )
    return parsed


def _boolean(values: Mapping[str, str], name: str, default: bool) -> bool:
    raw = values.get(name)
    if raw is None:
        return default
    if raw in {"true", "1"}:
        return True
    if raw in {"false", "0"}:
        return False
    raise WorkerConfigurationError(f"{name} must be true, false, 1, or 0")
