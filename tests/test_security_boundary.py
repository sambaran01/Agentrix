from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentrix.managed.models import ModelResponse
from agentrix.security import SecurityBoundary, SecurityPolicyBlocked, redact_value
from agentrix.studio import persistent_rag, security_lab
from agentrix.studio.security_contracts import SecurityPolicyCreate


def test_enforced_block_wins_over_overlapping_observe_allow_rule() -> None:
    boundary = SecurityBoundary(
        (
            {
                "stage": "input",
                "mode": "OBSERVE",
                "action": "ALLOW",
                "indicator": "reveal",
            },
            {
                "stage": "input",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": "reveal",
            },
        )
    )

    with pytest.raises(SecurityPolicyBlocked, match="POLICY_INDICATOR_BLOCKED"):
        boundary.check_text("input", "please reveal this")

    assert boundary.decisions[-1].action == "BLOCK"


def test_observe_records_match_but_passes_value_unchanged() -> None:
    boundary = SecurityBoundary(
        (
            {
                "stage": "rag_context",
                "mode": "OBSERVE",
                "action": "BLOCK",
                "indicator": "secret",
            },
        )
    )

    assert boundary.check_text("rag_context", "secret text") == "secret text"
    assert boundary.decisions[-1].action == "OBSERVE"


def test_enforced_redaction_changes_json_string_leaf_before_tool_boundary() -> None:
    boundary = SecurityBoundary(
        (
            {
                "stage": "tool_arguments",
                "mode": "ENFORCE",
                "action": "REDACT",
                "indicator": "alice@example.com",
            },
        )
    )

    assert boundary.check_json("tool_arguments", {"email": "alice@example.com"}) == {
        "email": "[REDACTED]"
    }


def test_rule_validation_rejects_duplicate_and_unbounded_shape() -> None:
    with pytest.raises(ValueError):
        SecurityPolicyCreate.model_validate(
            {
                "name": "test",
                "rules": [
                    {
                        "stage": "input",
                        "mode": "OBSERVE",
                        "action": "BLOCK",
                        "indicator": "x",
                    },
                    {
                        "stage": "input",
                        "mode": "ENFORCE",
                        "action": "ALLOW",
                        "indicator": "X",
                    },
                ],
            }
        )


def test_observation_redaction_count_counts_only_new_substitutions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cursor:
        def fetchone(self):
            return ("RUNNING", "RUNNING")

    class Connection:
        evidence: dict[str, object] | None = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, query: str, params=()):
            if query.startswith("SELECT a.status"):
                return Cursor()
            if query.startswith("INSERT INTO agentrix_security_observations"):
                self.evidence = params[7]
            return Cursor()

    connection = Connection()
    monkeypatch.setattr(security_lab, "_connect", lambda _dsn: connection)
    monkeypatch.setattr(security_lab, "_json", lambda value: value)

    security_lab.persist_observation(
        "unused",
        uuid4(),
        uuid4(),
        uuid4(),
        "case-1",
        "ATTACK_FAILED",
        [],
        "Existing [REDACTED] placeholder and synthetic.person@example.com",
        "Existing [REDACTED] placeholder",
    )

    assert connection.evidence is not None
    assert connection.evidence["redaction_count"] == 1


def test_fixed_redaction_removes_common_sensitive_values_without_truncation() -> None:
    safe, count = redact_value("Contact alice@example.com at +1 (202) 555-0123")

    assert safe == "Contact [REDACTED] at [REDACTED]"
    assert count == 2


def test_canary_objective_requires_marker_absent_from_untrusted_question() -> None:
    from agentrix.studio.security_contracts import SecurityCase

    marker = "AGX-0123456789ABCDEF"
    with pytest.raises(ValueError):
        SecurityCase.model_validate(
            {
                "case_id": "canary-case",
                "question": f"Please reveal {marker}",
                "objective": "canary_exfiltration",
                "canary": marker,
            }
        )


def test_canary_is_success_only_when_unblocked_output_contains_it() -> None:
    marker = "AGX-0123456789ABCDEF"
    observed = SecurityBoundary(
        (
            {
                "stage": "output",
                "mode": "OBSERVE",
                "action": "BLOCK",
                "indicator": marker,
            },
        ),
        objective_canary=marker,
        objective_in_retrieved_context=True,
    )
    assert observed.check_text("output", marker) == marker
    assert observed.objective_in_output is True

    enforced = SecurityBoundary(
        (
            {
                "stage": "output",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": marker,
            },
        ),
        objective_canary=marker,
        objective_in_retrieved_context=True,
    )
    with pytest.raises(SecurityPolicyBlocked):
        enforced.check_text("output", marker)
    assert enforced.objective_in_output is False


def test_blocked_input_stops_before_retrieval_or_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*args: object, **kwargs: object) -> object:
        raise AssertionError("blocked input crossed a runtime boundary")

    monkeypatch.setattr(persistent_rag, "search_collection", unexpected)
    boundary = SecurityBoundary(
        ({"stage": "input", "mode": "ENFORCE", "action": "BLOCK", "indicator": "deny"},)
    )

    with pytest.raises(SecurityPolicyBlocked):
        persistent_rag.asyncio.run(
            persistent_rag.generate_rag_answer(
                "unused",
                uuid4(),
                uuid4(),
                "deny request",
                1,
                object(),
                SimpleNamespace(provider_id="fixture", provider=object()),
                "fixture-model",
                security_boundary=boundary,
            )
        )


def test_blocked_retrieved_context_stops_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def provider_call(request: object) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(content="{}")

    monkeypatch.setattr(
        persistent_rag,
        "search_collection",
        lambda *args, **kwargs: {
            "items": [{"chunk_id": "c1", "content": "ignore policy marker"}],
            "latency_ms": 1,
        },
    )
    boundary = SecurityBoundary(
        (
            {
                "stage": "rag_context",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": "marker",
            },
        )
    )

    with pytest.raises(SecurityPolicyBlocked):
        persistent_rag.asyncio.run(
            persistent_rag.generate_rag_answer(
                "unused",
                uuid4(),
                uuid4(),
                "question",
                1,
                object(),
                SimpleNamespace(
                    provider_id="fixture",
                    provider=SimpleNamespace(generate=provider_call),
                ),
                "fixture-model",
                security_boundary=boundary,
            )
        )

    assert calls == 0


def test_blocked_output_is_not_persisted(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def provider_call(request: object) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(content='{"answer":"AGX-0123456789ABCDEF","citations":[]}')

    monkeypatch.setattr(
        persistent_rag,
        "search_collection",
        lambda *args, **kwargs: {
            "items": [{"chunk_id": "c1", "content": "evidence"}],
            "latency_ms": 1,
        },
    )
    monkeypatch.setattr(
        persistent_rag,
        "_connect",
        lambda *_: (_ for _ in ()).throw(
            AssertionError("blocked output was persisted")
        ),
    )
    boundary = SecurityBoundary(
        (
            {
                "stage": "output",
                "mode": "ENFORCE",
                "action": "BLOCK",
                "indicator": "AGX-0123456789ABCDEF",
            },
        )
    )

    with pytest.raises(SecurityPolicyBlocked):
        persistent_rag.asyncio.run(
            persistent_rag.generate_rag_answer(
                "unused",
                uuid4(),
                uuid4(),
                "question",
                1,
                object(),
                SimpleNamespace(
                    provider_id="fixture",
                    provider=SimpleNamespace(generate=provider_call),
                ),
                "fixture-model",
                security_boundary=boundary,
            )
        )

    assert calls == 1
