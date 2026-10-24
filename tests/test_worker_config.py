from uuid import UUID

import pytest

from agentrix.worker.config import WorkerConfig
from agentrix.worker.errors import WorkerConfigurationError


def test_worker_config_loads_and_validates_environment() -> None:
    config = WorkerConfig.from_env(
        {
            "AGENTRIX_WORKER_ID": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
            "AGENTRIX_WORKER_AUTH_TOKEN": "a" * 40,
            "AGENTRIX_COORDINATOR_URL": "http://localhost:8080",
            "AGENTRIX_WORKER_MAX_CONCURRENCY": "3",
        }
    )
    config.validate()
    assert config.worker_id == UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a4")
    assert config.concurrency == 3
    assert "a" * 40 not in repr(config)


def test_worker_diagnostics_can_be_disabled_for_a_baseline() -> None:
    values = {
        "AGENTRIX_WORKER_ID": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
        "AGENTRIX_WORKER_AUTH_TOKEN": "a" * 40,
        "AGENTRIX_DIAGNOSTICS_ENABLED": "false",
    }

    assert WorkerConfig.from_env(values).diagnostics_enabled is False
    assert (
        WorkerConfig.from_env(
            {**values, "AGENTRIX_DIAGNOSTICS_ENABLED": "true"}
        ).diagnostics_enabled
        is True
    )

    with pytest.raises(WorkerConfigurationError, match="AGENTRIX_DIAGNOSTICS_ENABLED"):
        WorkerConfig.from_env({**values, "AGENTRIX_DIAGNOSTICS_ENABLED": "sometimes"})


@pytest.mark.parametrize(
    ("url", "token"),
    [
        ("http://coordinator.example:8080", "a" * 40),
        ("https://user:secret@coordinator.example", "a" * 40),
        ("http://127.0.0.1:8080", "short"),
    ],
)
def test_worker_config_rejects_remote_plaintext_and_bad_credentials(
    url: str, token: str
) -> None:
    config = WorkerConfig(
        coordinator_url=url,
        auth_token=token,
        worker_id=UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a4"),
    )
    with pytest.raises(WorkerConfigurationError):
        config.validate()
