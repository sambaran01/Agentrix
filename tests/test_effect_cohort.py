from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.distributed.provider import AuditProvider, parse_effect_request


def _provider(tmp_path: Path) -> AuditProvider:
    provider = AuditProvider.__new__(AuditProvider)
    provider.audit_path = tmp_path / "provider-audit.jsonl"
    provider.commits = []
    provider.by_key = {}
    provider.replays = 0
    provider.invocations = 0
    provider.lost_acknowledgments = 0
    provider.lost_acknowledgment_dropped = False
    return provider


def test_lost_ack_is_selected_only_after_commit_and_same_key_replays(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path)
    status, first, lost_ack = provider.invoke(
        "safe-operation", "safe-key", drop_ack_once=True
    )
    after_lost_ack = provider.snapshot()

    assert status == 200
    assert first["committed"] is True
    assert lost_ack is True
    assert after_lost_ack["committed_effect_count"] == 1
    assert after_lost_ack["provider_invocation_count"] == 1
    assert after_lost_ack["lost_ack_count"] == 1

    retry_status, retry, retry_lost_ack = provider.invoke(
        "safe-operation", "safe-key", drop_ack_once=True
    )
    after_retry = provider.snapshot()
    assert retry_status == 200
    assert retry == {"effect_id": first["effect_id"], "committed": False}
    assert retry_lost_ack is False
    assert after_retry["provider_invocation_count"] == 2
    assert after_retry["lost_ack_count"] == 1
    assert after_retry["committed_effect_count"] == 1
    assert after_retry["duplicate_committed_effect_count"] == 0
    assert after_retry["idempotent_replay_count"] == 1


def test_unsafe_explicit_provider_repeat_can_commit_twice(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    for _ in range(2):
        status, response, lost_ack = provider.invoke("unsafe-operation", None)
        assert status == 200
        assert response["committed"] is True
        assert lost_ack is False
    audit = provider.snapshot()

    assert audit["provider_invocation_count"] == 2
    assert audit["committed_effect_count"] == 2
    assert audit["duplicate_committed_effect_count"] == 1
    assert audit["idempotent_replay_count"] == 0
    assert audit["lost_ack_count"] == 0


def test_provider_fault_control_is_strictly_boolean() -> None:
    try:
        parse_effect_request(
            {
                "operation_id": "invalid-control",
                "idempotency_key": "invalid-key",
                "drop_ack_once": "yes",
            }
        )
    except ValueError as error:
        assert str(error) == "invalid_identifier"
    else:
        raise AssertionError("non-boolean fault controls must be rejected")
