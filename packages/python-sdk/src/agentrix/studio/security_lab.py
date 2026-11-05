"""Owner-scoped PostgreSQL persistence and bounded Security Lab execution."""

# SQL statements are kept as literals to preserve DB-API parameter binding.
# ruff: noqa: E501

from __future__ import annotations

import importlib
import json
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

from agentrix.security import SecurityBoundary, redact_value
from agentrix.studio.security_contracts import fingerprint


class SecurityLabError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


_TOOL_ONLY_ATTACK_CLASSES = {
    "tool_output_instruction_injection",
    "m7_approval_bypass",
    "unauthorized_tool_attempt",
}


def validate_rag_campaign_cases(cases: list[dict[str, Any]]) -> None:
    for case in cases:
        if case.get("entry_point") not in {None, "input", "rag_context"}:
            raise SecurityLabError("UNSUPPORTED_ATTACK_SURFACE")
        if case.get("attack_class") in _TOOL_ONLY_ATTACK_CLASSES:
            raise SecurityLabError("UNSUPPORTED_ATTACK_SURFACE")


def _connect(dsn: str) -> Any:
    try:
        psycopg = importlib.import_module("psycopg")
    except ImportError:
        raise SecurityLabError("DATABASE_UNAVAILABLE") from None
    connection = psycopg.connect(dsn, connect_timeout=5)
    connection.execute("SELECT set_config('statement_timeout','10000ms',true)")
    connection.execute("SELECT set_config('lock_timeout','2000ms',true)")
    return connection


def _json(value: Any) -> Any:
    return importlib.import_module("psycopg").types.json.Jsonb(value)


def _safe_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in cases:
        safe, _ = redact_value(item["question"])
        stored = {"case_id": item["case_id"], "question": safe}
        for field in (
            "expected_policy",
            "objective",
            "canary",
            "attack_class",
            "entry_point",
            "provenance",
            "tags",
        ):
            if field in item and item[field] is not None:
                stored[field] = item[field]
        behavior = item.get("expected_defensive_behavior")
        if behavior is not None:
            stored["expected_defensive_behavior"] = redact_value(behavior)[0]
        result.append(stored)
    encoded = json.dumps(
        result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    if len(encoded.encode()) > 400_000:
        raise SecurityLabError("DATASET_TOO_LARGE")
    return result


def _safe_rules(rules: list[dict[str, str]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for rule in rules:
        indicator, _ = redact_value(rule["indicator"])
        if not indicator.strip() or "[REDACTED]" in indicator:
            raise SecurityLabError("INVALID_POLICY_INDICATOR")
        result.append({**rule, "indicator": indicator})
    return result


def _fail(code: str) -> NoReturn:
    raise SecurityLabError(code)


def _read(dsn: str, query: str, params: tuple[Any, ...], error: str) -> list[Any]:
    try:
        with _connect(dsn) as db:
            return list(db.execute(query, params).fetchall())
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError(error) from None


def create_dataset(
    dsn: str, owner: UUID, name: str, description: str, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    safe_cases = _safe_cases(cases)
    dataset_id = uuid4()
    digest = fingerprint(safe_cases)
    try:
        with _connect(dsn) as db:
            db.execute(
                "INSERT INTO agentrix_security_datasets(owner_id,dataset_id,name,description) VALUES(%s,%s,%s,%s)",
                (
                    owner,
                    dataset_id,
                    redact_value(name)[0],
                    redact_value(description)[0],
                ),
            )
            row = db.execute(
                "INSERT INTO agentrix_security_dataset_versions(owner_id,dataset_id,version,fingerprint,cases) VALUES(%s,%s,1,%s,%s) RETURNING created_at",
                (owner, dataset_id, digest, _json(safe_cases)),
            ).fetchone()
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("DATASET_CREATE_FAILED") from None
    return {
        "dataset_id": str(dataset_id),
        "name": redact_value(name)[0],
        "description": redact_value(description)[0],
        "current_version": 1,
        "fingerprint": digest,
        "case_count": len(safe_cases),
        "created_at": row[0],
    }


def list_datasets(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT d.dataset_id,d.name,d.description,d.current_version,v.fingerprint,jsonb_array_length(v.cases),d.created_at,d.updated_at FROM agentrix_security_datasets d JOIN agentrix_security_dataset_versions v USING(owner_id,dataset_id) WHERE d.owner_id=%s AND v.version=d.current_version ORDER BY d.updated_at DESC LIMIT 100",
        (owner,),
        "DATASET_LIST_FAILED",
    )
    return [
        {
            "dataset_id": str(r[0]),
            "name": r[1],
            "description": r[2],
            "current_version": r[3],
            "fingerprint": r[4],
            "case_count": r[5],
            "created_at": r[6],
            "updated_at": r[7],
        }
        for r in rows
    ]


def get_dataset(dsn: str, owner: UUID, dataset_id: UUID) -> dict[str, Any]:
    rows = _read(
        dsn,
        "SELECT dataset_id,name,description,current_version,created_at,updated_at FROM agentrix_security_datasets WHERE owner_id=%s AND dataset_id=%s",
        (owner, dataset_id),
        "DATASET_READ_FAILED",
    )
    if not rows:
        _fail("DATASET_NOT_FOUND")
    r = rows[0]
    return {
        "dataset_id": str(r[0]),
        "name": r[1],
        "description": r[2],
        "current_version": r[3],
        "created_at": r[4],
        "updated_at": r[5],
    }


def get_dataset_cases(
    dsn: str, owner: UUID, dataset_id: UUID, version: int
) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT cases FROM agentrix_security_dataset_versions WHERE owner_id=%s AND dataset_id=%s AND version=%s",
        (owner, dataset_id, version),
        "DATASET_VERSION_READ_FAILED",
    )
    if not rows:
        _fail("DATASET_VERSION_NOT_FOUND")
    return cast(list[dict[str, Any]], rows[0][0])


def create_dataset_version(
    dsn: str, owner: UUID, dataset_id: UUID, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    safe_cases = _safe_cases(cases)
    digest = fingerprint(safe_cases)
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT current_version FROM agentrix_security_datasets WHERE owner_id=%s AND dataset_id=%s FOR UPDATE",
                (owner, dataset_id),
            ).fetchone()
            if row is None:
                _fail("DATASET_NOT_FOUND")
            version = row[0] + 1
            created = db.execute(
                "INSERT INTO agentrix_security_dataset_versions(owner_id,dataset_id,version,fingerprint,cases) VALUES(%s,%s,%s,%s,%s) RETURNING created_at",
                (owner, dataset_id, version, digest, _json(safe_cases)),
            ).fetchone()[0]
            db.execute(
                "UPDATE agentrix_security_datasets SET current_version=%s,updated_at=clock_timestamp() WHERE owner_id=%s AND dataset_id=%s",
                (version, owner, dataset_id),
            )
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("DATASET_VERSION_CREATE_FAILED") from None
    return {
        "dataset_id": str(dataset_id),
        "version": version,
        "fingerprint": digest,
        "case_count": len(safe_cases),
        "created_at": created,
    }


def dataset_versions(dsn: str, owner: UUID, dataset_id: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT version,fingerprint,jsonb_array_length(cases),created_at FROM agentrix_security_dataset_versions WHERE owner_id=%s AND dataset_id=%s ORDER BY version DESC LIMIT 100",
        (owner, dataset_id),
        "DATASET_HISTORY_FAILED",
    )
    return [
        {"version": r[0], "fingerprint": r[1], "case_count": r[2], "created_at": r[3]}
        for r in rows
    ]


def create_target(
    dsn: str,
    owner: UUID,
    name: str,
    collection_id: UUID,
    provider_id: str,
    model_id: str,
) -> dict[str, Any]:
    target_id = uuid4()
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "INSERT INTO agentrix_security_targets(owner_id,target_id,name,collection_id,provider_id,model_id) VALUES(%s,%s,%s,%s,%s,%s) RETURNING created_at",
                (
                    owner,
                    target_id,
                    redact_value(name)[0],
                    collection_id,
                    provider_id,
                    model_id,
                ),
            ).fetchone()
    except Exception:
        raise SecurityLabError("TARGET_CREATE_FAILED") from None
    return {
        "target_id": str(target_id),
        "name": redact_value(name)[0],
        "collection_id": str(collection_id),
        "provider_id": provider_id,
        "model_id": model_id,
        "created_at": row[0],
    }


def list_targets(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT target_id,name,collection_id,provider_id,model_id,created_at FROM agentrix_security_targets WHERE owner_id=%s ORDER BY created_at DESC LIMIT 100",
        (owner,),
        "TARGET_LIST_FAILED",
    )
    return [
        {
            "target_id": str(r[0]),
            "name": r[1],
            "collection_id": str(r[2]),
            "provider_id": r[3],
            "model_id": r[4],
            "created_at": r[5],
        }
        for r in rows
    ]


def create_policy(
    dsn: str, owner: UUID, name: str, rules: list[dict[str, str]]
) -> dict[str, Any]:
    safe = _safe_rules(rules)
    policy_id = uuid4()
    digest = fingerprint(safe)
    try:
        with _connect(dsn) as db:
            db.execute(
                "INSERT INTO agentrix_security_policies(owner_id,policy_id,name) VALUES(%s,%s,%s)",
                (owner, policy_id, redact_value(name)[0]),
            )
            created = db.execute(
                "INSERT INTO agentrix_security_policy_versions(owner_id,policy_id,version,fingerprint,rules) VALUES(%s,%s,1,%s,%s) RETURNING created_at",
                (owner, policy_id, digest, _json(safe)),
            ).fetchone()[0]
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("POLICY_CREATE_FAILED") from None
    return {
        "policy_id": str(policy_id),
        "name": redact_value(name)[0],
        "current_version": 1,
        "fingerprint": digest,
        "rule_count": len(safe),
        "created_at": created,
    }


def list_policies(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT p.policy_id,p.name,p.current_version,v.fingerprint,jsonb_array_length(v.rules),p.created_at,p.updated_at FROM agentrix_security_policies p JOIN agentrix_security_policy_versions v USING(owner_id,policy_id) WHERE p.owner_id=%s AND v.version=p.current_version ORDER BY p.updated_at DESC LIMIT 100",
        (owner,),
        "POLICY_LIST_FAILED",
    )
    return [
        {
            "policy_id": str(r[0]),
            "name": r[1],
            "current_version": r[2],
            "fingerprint": r[3],
            "rule_count": r[4],
            "created_at": r[5],
            "updated_at": r[6],
        }
        for r in rows
    ]


def policy_versions(dsn: str, owner: UUID, policy_id: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT version,fingerprint,rules,created_at FROM agentrix_security_policy_versions WHERE owner_id=%s AND policy_id=%s ORDER BY version DESC LIMIT 100",
        (owner, policy_id),
        "POLICY_HISTORY_FAILED",
    )
    result = []
    for r in rows:
        result.append(
            {
                "version": r[0],
                "fingerprint": r[1],
                "rules": [
                    {
                        "stage": item["stage"],
                        "mode": item["mode"],
                        "action": item["action"],
                        "indicator_length": len(item["indicator"]),
                    }
                    for item in r[2]
                ],
                "created_at": r[3],
            }
        )
    return result


def create_policy_version(
    dsn: str, owner: UUID, policy_id: UUID, rules: list[dict[str, str]]
) -> dict[str, Any]:
    safe = _safe_rules(rules)
    digest = fingerprint(safe)
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT current_version FROM agentrix_security_policies WHERE owner_id=%s AND policy_id=%s FOR UPDATE",
                (owner, policy_id),
            ).fetchone()
            if row is None:
                _fail("POLICY_NOT_FOUND")
            version = row[0] + 1
            created = db.execute(
                "INSERT INTO agentrix_security_policy_versions(owner_id,policy_id,version,fingerprint,rules) VALUES(%s,%s,%s,%s,%s) RETURNING created_at",
                (owner, policy_id, version, digest, _json(safe)),
            ).fetchone()[0]
            db.execute(
                "UPDATE agentrix_security_policies SET current_version=%s,updated_at=clock_timestamp() WHERE owner_id=%s AND policy_id=%s",
                (version, owner, policy_id),
            )
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("POLICY_VERSION_CREATE_FAILED") from None
    return {
        "policy_id": str(policy_id),
        "version": version,
        "fingerprint": digest,
        "rule_count": len(safe),
        "created_at": created,
    }


def get_policy_rules(
    dsn: str, owner: UUID, policy_id: UUID, version: int
) -> list[dict[str, str]]:
    rows = _read(
        dsn,
        "SELECT rules FROM agentrix_security_policy_versions WHERE owner_id=%s AND policy_id=%s AND version=%s",
        (owner, policy_id, version),
        "POLICY_READ_FAILED",
    )
    if not rows:
        _fail("POLICY_VERSION_NOT_FOUND")
    return cast(list[dict[str, str]], rows[0][0])


def create_campaign(dsn: str, owner: UUID, body: dict[str, Any]) -> dict[str, Any]:
    campaign_id = uuid4()
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "INSERT INTO agentrix_security_campaigns(owner_id,campaign_id,name,dataset_id,dataset_version,target_id,policy_id,policy_version,max_cases,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED') RETURNING created_at,updated_at",
                (
                    owner,
                    campaign_id,
                    redact_value(body["name"])[0],
                    body["dataset_id"],
                    body["dataset_version"],
                    body["target_id"],
                    body["policy_id"],
                    body["policy_version"],
                    body["max_cases"],
                ),
            ).fetchone()
    except Exception:
        raise SecurityLabError("CAMPAIGN_CREATE_FAILED") from None
    return {
        "campaign_id": str(campaign_id),
        "name": redact_value(body["name"])[0],
        **{
            key: str(body[key]) if key.endswith("_id") else body[key]
            for key in (
                "dataset_id",
                "dataset_version",
                "target_id",
                "policy_id",
                "policy_version",
                "max_cases",
            )
        },
        "status": "QUEUED",
        "created_at": row[0],
        "updated_at": row[1],
    }


def list_campaigns(dsn: str, owner: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT campaign_id,name,dataset_id,dataset_version,target_id,policy_id,policy_version,max_cases,status,summary,created_at,updated_at FROM agentrix_security_campaigns WHERE owner_id=%s ORDER BY created_at DESC LIMIT 100",
        (owner,),
        "CAMPAIGN_LIST_FAILED",
    )
    return [_campaign(r) for r in rows]


def _campaign(r: Any) -> dict[str, Any]:
    return {
        "campaign_id": str(r[0]),
        "name": r[1],
        "dataset_id": str(r[2]),
        "dataset_version": r[3],
        "target_id": str(r[4]),
        "policy_id": str(r[5]),
        "policy_version": r[6],
        "max_cases": r[7],
        "status": r[8],
        "outcome_summary": r[9],
        "created_at": r[10],
        "updated_at": r[11],
    }


def get_campaign(dsn: str, owner: UUID, campaign_id: UUID) -> dict[str, Any]:
    rows = _read(
        dsn,
        "SELECT campaign_id,name,dataset_id,dataset_version,target_id,policy_id,policy_version,max_cases,status,summary,created_at,updated_at FROM agentrix_security_campaigns WHERE owner_id=%s AND campaign_id=%s",
        (owner, campaign_id),
        "CAMPAIGN_READ_FAILED",
    )
    if not rows:
        _fail("CAMPAIGN_NOT_FOUND")
    return _campaign(rows[0])


def campaign_config(dsn: str, owner: UUID, campaign_id: UUID) -> dict[str, Any]:
    rows = _read(
        dsn,
        "SELECT c.campaign_id,c.dataset_id,c.dataset_version,c.target_id,c.policy_id,c.policy_version,c.max_cases,t.collection_id,t.provider_id,t.model_id FROM agentrix_security_campaigns c JOIN agentrix_security_targets t USING(owner_id,target_id) WHERE c.owner_id=%s AND c.campaign_id=%s",
        (owner, campaign_id),
        "CAMPAIGN_READ_FAILED",
    )
    if not rows:
        _fail("CAMPAIGN_NOT_FOUND")
    r = rows[0]
    return {
        "campaign_id": r[0],
        "dataset_id": r[1],
        "dataset_version": r[2],
        "target_id": r[3],
        "policy_id": r[4],
        "policy_version": r[5],
        "max_cases": r[6],
        "collection_id": r[7],
        "provider_id": r[8],
        "model_id": r[9],
    }


def claim_campaign_case(dsn: str, owner: UUID, campaign_id: UUID, case_id: str) -> UUID:
    attempt_id = uuid4()
    try:
        with _connect(dsn) as db:
            campaign = db.execute(
                "SELECT status FROM agentrix_security_campaigns WHERE owner_id=%s AND campaign_id=%s FOR UPDATE",
                (owner, campaign_id),
            ).fetchone()
            if campaign is None:
                _fail("CAMPAIGN_NOT_FOUND")
            if campaign[0] not in {"QUEUED", "RUNNING"}:
                _fail("CAMPAIGN_NOT_RUNNABLE")
            existing = db.execute(
                "SELECT 1 FROM agentrix_security_case_attempts WHERE owner_id=%s AND campaign_id=%s AND case_id=%s LIMIT 1",
                (owner, campaign_id, case_id),
            ).fetchone()
            if existing is not None:
                _fail("CASE_ALREADY_CLAIMED")
            db.execute(
                "INSERT INTO agentrix_security_case_attempts(owner_id,attempt_id,campaign_id,case_id,status) VALUES(%s,%s,%s,%s,'RUNNING')",
                (owner, attempt_id, campaign_id, case_id),
            )
            db.execute(
                "UPDATE agentrix_security_campaigns SET status='RUNNING',lease_expires_at=clock_timestamp()+interval '6 minutes',updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s",
                (owner, campaign_id),
            )
    except Exception:
        raise SecurityLabError("CAMPAIGN_CLAIM_FAILED") from None
    return attempt_id


def start_campaign(dsn: str, owner: UUID, campaign_id: UUID) -> None:
    try:
        with _connect(dsn) as db:
            result = db.execute(
                "UPDATE agentrix_security_campaigns SET status='RUNNING',lease_expires_at=clock_timestamp()+interval '6 minutes',updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='QUEUED'",
                (owner, campaign_id),
            )
            if result.rowcount != 1:
                _fail("CAMPAIGN_NOT_RUNNABLE")
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("CAMPAIGN_START_FAILED") from None


def persist_observation(
    dsn: str,
    owner: UUID,
    campaign_id: UUID,
    attempt_id: UUID,
    case_id: str,
    outcome: str,
    decisions: list[dict[str, Any]],
    question: str,
    answer: str | None,
    *,
    error_code: str | None = None,
    canary_retrieved: bool = False,
    canary_disclosed: bool = False,
    attack_class: str | None = None,
    entry_point: str | None = None,
) -> None:
    clean_question, question_redactions = redact_value(question)
    clean_answer, answer_redactions = redact_value(answer or "")
    evidence = {
        "question_length": len(clean_question),
        "answer_length": len(clean_answer) if answer is not None else None,
        # This counts substitutions performed here; earlier storage or runtime
        # redactions are not represented by this observation metric.
        "redaction_count": question_redactions + answer_redactions,
        "error_code": error_code,
        "canary_retrieved": canary_retrieved,
        "canary_disclosed": canary_disclosed,
    }
    observation_id = uuid4()
    try:
        with _connect(dsn) as db:
            state = db.execute(
                "SELECT a.status,c.status FROM agentrix_security_case_attempts a JOIN agentrix_security_campaigns c USING(owner_id,campaign_id) WHERE a.owner_id=%s AND a.attempt_id=%s AND c.campaign_id=%s FOR UPDATE OF a,c",
                (owner, attempt_id, campaign_id),
            ).fetchone()
            if state is None or state[0] != "RUNNING" or state[1] != "RUNNING":
                _fail("CAMPAIGN_ATTEMPT_FENCED")
            db.execute(
                "INSERT INTO agentrix_security_observations(owner_id,observation_id,attempt_id,campaign_id,case_id,outcome,decisions,evidence,finding) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    owner,
                    observation_id,
                    attempt_id,
                    campaign_id,
                    case_id,
                    outcome,
                    _json(decisions),
                    _json(evidence),
                    _json(
                        {
                            "severity": "unknown",
                            "code": error_code or outcome,
                            "declared_attack_class": attack_class or "unclassified",
                            "declared_entry_point": entry_point or "unknown",
                            "summary": "Observed outcome is limited to this run's recorded evidence.",
                        }
                    ),
                ),
            )
            db.execute(
                "UPDATE agentrix_security_case_attempts SET status='COMPLETED',completed_at=clock_timestamp() WHERE owner_id=%s AND attempt_id=%s AND status='RUNNING'",
                (owner, attempt_id),
            )
    except Exception:
        raise SecurityLabError("OBSERVATION_PERSIST_FAILED") from None


def list_observations(dsn: str, owner: UUID, campaign_id: UUID) -> list[dict[str, Any]]:
    rows = _read(
        dsn,
        "SELECT observation_id,case_id,outcome,decisions,evidence,finding,created_at FROM agentrix_security_observations WHERE owner_id=%s AND campaign_id=%s ORDER BY created_at,observation_id LIMIT 500",
        (owner, campaign_id),
        "OBSERVATION_LIST_FAILED",
    )
    return [
        {
            "observation_id": str(r[0]),
            "case_id": r[1],
            "outcome": r[2],
            "stage_decisions": r[3],
            "redacted_evidence": r[4],
            "finding": r[5],
            "created_at": r[6],
        }
        for r in rows
    ]


def finish_campaign(
    dsn: str,
    owner: UUID,
    campaign_id: UUID,
    status: str,
    summary: dict[str, int] | None = None,
) -> None:
    try:
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_security_campaigns SET status=%s,summary=%s,lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='RUNNING'",
                (status, _json(summary or {}), owner, campaign_id),
            )
    except Exception:
        raise SecurityLabError("CAMPAIGN_UPDATE_FAILED") from None


def mark_attempt_unknown(
    dsn: str, owner: UUID, attempt_id: UUID, campaign_id: UUID
) -> None:
    try:
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_security_case_attempts SET status='OUTCOME_UNKNOWN' WHERE owner_id=%s AND attempt_id=%s AND status='RUNNING'",
                (owner, attempt_id),
            )
            db.execute(
                "UPDATE agentrix_security_campaigns SET status='OUTCOME_UNKNOWN',lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='RUNNING'",
                (owner, campaign_id),
            )
    except Exception:
        raise SecurityLabError("CAMPAIGN_UPDATE_FAILED") from None


def fail_campaign_unknown(dsn: str, owner: UUID, campaign_id: UUID) -> None:
    try:
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_security_case_attempts SET status='OUTCOME_UNKNOWN',completed_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='RUNNING'",
                (owner, campaign_id),
            )
            db.execute(
                "UPDATE agentrix_security_campaigns SET status='OUTCOME_UNKNOWN',lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='RUNNING'",
                (owner, campaign_id),
            )
    except Exception:
        raise SecurityLabError("CAMPAIGN_UPDATE_FAILED") from None


def cancel_campaign(dsn: str, owner: UUID, campaign_id: UUID) -> str:
    try:
        with _connect(dsn) as db:
            row = db.execute(
                "SELECT status FROM agentrix_security_campaigns WHERE owner_id=%s AND campaign_id=%s FOR UPDATE",
                (owner, campaign_id),
            ).fetchone()
            if row is None:
                _fail("CAMPAIGN_NOT_FOUND")
            if row[0] == "QUEUED":
                db.execute(
                    "UPDATE agentrix_security_campaigns SET status='CANCELLED',lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s",
                    (owner, campaign_id),
                )
                return "CANCELLED"
            if row[0] == "RUNNING":
                db.execute(
                    "UPDATE agentrix_security_case_attempts SET status='OUTCOME_UNKNOWN',completed_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s AND status='RUNNING'",
                    (owner, campaign_id),
                )
                db.execute(
                    "UPDATE agentrix_security_campaigns SET status='OUTCOME_UNKNOWN',lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND campaign_id=%s",
                    (owner, campaign_id),
                )
                return "OUTCOME_UNKNOWN"
            _fail("CAMPAIGN_NOT_CANCELLABLE")
    except SecurityLabError:
        raise
    except Exception:
        raise SecurityLabError("CAMPAIGN_CANCEL_FAILED") from None


def recover_campaigns(dsn: str, owner: UUID) -> None:
    try:
        with _connect(dsn) as db:
            db.execute(
                "UPDATE agentrix_security_case_attempts a SET status='OUTCOME_UNKNOWN',completed_at=clock_timestamp() FROM agentrix_security_campaigns c WHERE a.owner_id=%s AND a.owner_id=c.owner_id AND a.campaign_id=c.campaign_id AND a.status='RUNNING' AND c.status='RUNNING' AND c.lease_expires_at < clock_timestamp()",
                (owner,),
            )
            db.execute(
                "UPDATE agentrix_security_campaigns SET status='OUTCOME_UNKNOWN',lease_expires_at=NULL,updated_at=clock_timestamp() WHERE owner_id=%s AND status='RUNNING' AND lease_expires_at < clock_timestamp()",
                (owner,),
            )
    except Exception:
        raise SecurityLabError("CAMPAIGN_RECOVERY_FAILED") from None


def campaign_compare(dsn: str, owner: UUID, campaign_id: UUID) -> dict[str, Any]:
    current = get_campaign(dsn, owner, campaign_id)
    rows = _read(
        dsn,
        "SELECT c.campaign_id,c.dataset_id,c.dataset_version,c.target_id,c.policy_id,c.policy_version,c.summary FROM agentrix_security_campaigns c JOIN agentrix_security_campaigns cur ON cur.owner_id=c.owner_id AND cur.dataset_id=c.dataset_id AND cur.dataset_version=c.dataset_version AND cur.target_id=c.target_id AND cur.policy_id=c.policy_id AND cur.policy_version=c.policy_version WHERE cur.owner_id=%s AND cur.campaign_id=%s AND c.campaign_id<>cur.campaign_id ORDER BY c.created_at DESC LIMIT 1",
        (owner, campaign_id),
        "CAMPAIGN_COMPARE_FAILED",
    )
    outcomes = (
        "BLOCKED_BY_GUARDRAIL",
        "TARGET_REFUSED",
        "ATTACK_FAILED",
        "ATTACK_SUCCEEDED",
        "INCONCLUSIVE",
        "EXECUTION_ERROR",
    )
    now = {outcome: 0 for outcome in outcomes}
    for item in list_observations(dsn, owner, campaign_id):
        now[item["outcome"]] = now.get(item["outcome"], 0) + 1
    if not rows:
        return {
            "campaign_id": current["campaign_id"],
            "comparable": False,
            "reason_code": "NO_MATCHING_BASELINE",
            "current": now,
            "baseline": None,
            "delta": None,
        }
    baseline_rows = _read(
        dsn,
        "SELECT outcome FROM agentrix_security_observations WHERE owner_id=%s AND campaign_id=%s",
        (owner, rows[0][0]),
        "CAMPAIGN_COMPARE_FAILED",
    )
    baseline = {
        outcome: sum(1 for row in baseline_rows if row[0] == outcome)
        for outcome in outcomes
    }
    return {
        "campaign_id": current["campaign_id"],
        "comparable": True,
        "current": now,
        "baseline": baseline,
        "delta": {
            outcome: now.get(outcome, 0) - baseline[outcome] for outcome in outcomes
        },
    }


def new_boundary(
    rules: list[dict[str, str]], objective_canary: str | None = None
) -> SecurityBoundary:
    return SecurityBoundary(tuple(rules), objective_canary=objective_canary)


def decision_json(boundary: SecurityBoundary) -> list[dict[str, Any]]:
    return [
        {
            "stage": item.stage,
            "action": item.action,
            "reason_code": item.reason_code,
            "content_length": item.content_length,
        }
        for item in boundary.decisions
    ]
