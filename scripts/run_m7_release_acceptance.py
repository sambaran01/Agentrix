"""Exercise M7 policy decisions against an already running disposable local stack.

The caller owns PostgreSQL, coordinator, workers, and optional log files. This
script never provisions authority or starts/stops services. It leaves one
pending request for authenticated browser inspection and decision.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Mapping[str, object] | None = None,
    expected: int = 200,
) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = client.request(method, path, headers=headers, json=body)
    require(
        response.status_code == expected,
        f"{method} {path}: HTTP {response.status_code}, expected {expected}",
    )
    if expected in (200, 201):
        return response.json()
    return None


def until(description: str, check: Callable[[], Any], timeout: float = 20) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {description}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coordinator-url", required=True)
    parser.add_argument("--log-path", action="append", type=Path, default=[])
    args = parser.parse_args()
    token = os.environ.get("AGENTRIX_M7_OPERATOR_TOKEN", "")
    require(
        token.startswith("agx_op_v1_") and len(token) == 74,
        "Set AGENTRIX_M7_OPERATOR_TOKEN to the disposable local operator credential",
    )
    require(
        args.coordinator_url.startswith("http://127.0.0.1:"),
        "Coordinator must use IPv4 loopback",
    )
    run_tag = uuid4().hex[:12]
    marker = f"m7_secret_{secrets.token_hex(16)}"

    with httpx.Client(
        base_url=args.coordinator_url, timeout=5, trust_env=False
    ) as client:
        request(client, "GET", "/health/ready")
        workers = request(client, "GET", "/v1/console/workers?limit=100&offset=0")
        require(isinstance(workers, dict), "Worker response is invalid")
        runtimes = {
            item.get("capabilities", {}).get("runtime")
            for item in workers.get("items", [])
            if item.get("status") == "ACTIVE"
        }
        require(
            {"rust", "python"} <= runtimes,
            "An active Rust and Python worker are required",
        )

        def create(label: str, handler: str) -> tuple[str, str, str]:
            policy = {
                "schema_version": 1,
                "policy_id": f"m7-release-{run_tag}",
                "version": 1,
                "default_decision": "DENY",
                "rules": [{"handler_id": handler, "decision": "REQUIRE_APPROVAL"}],
            }
            payload: dict[str, object] = {
                "name": f"m7-release-{label}-{run_tag}",
                "input": {},
                "steps": [
                    {"name": label, "handler_id": handler, "input": {"probe": marker}}
                ],
                "policy": policy,
            }
            request(client, "POST", "/v1/workflows", body=payload, expected=401)
            created = request(
                client, "POST", "/v1/workflows", token=token, body=payload, expected=201
            )
            require(
                isinstance(created, dict) and isinstance(created.get("id"), str),
                "Workflow creation response is invalid",
            )
            workflow_id = created["id"]

            def pending() -> object:
                page = request(
                    client, "GET", "/v1/approvals?limit=100&offset=0", token=token
                )
                if not isinstance(page, dict):
                    return None
                return next(
                    (
                        item
                        for item in page.get("items", [])
                        if item.get("workflow_run_id") == workflow_id
                    ),
                    None,
                )

            approval = until(f"{label} approval request", pending)
            require(
                isinstance(approval, dict) and isinstance(approval.get("id"), str),
                "Pending approval is invalid",
            )
            steps = request(client, "GET", f"/v1/workflows/{workflow_id}/steps")
            require(
                isinstance(steps, list)
                and len(steps) == 1
                and steps[0]["status"] == "WAITING_APPROVAL",
                "Protected step did not pause",
            )
            step_id = steps[0]["id"]
            attempts = request(
                client,
                "GET",
                f"/v1/workflows/{workflow_id}/steps/{step_id}/attempts?limit=10",
            )
            require(attempts == [], "Pending approval consumed an attempt")
            detail = request(
                client, "GET", f"/v1/approvals/{approval['id']}", token=token
            )
            require(
                isinstance(detail, dict)
                and detail["approval"]["status"] == "PENDING"
                and detail["handler_dispatched"] is False,
                "Persisted request or dispatch state is wrong",
            )
            require(
                marker not in json.dumps(detail),
                "Approval detail exposed protected step input",
            )
            return workflow_id, step_id, approval["id"]

        approved_workflow, _, approved_id = create("approve-rust", "json.identity")
        decision = {"decision_id": str(uuid4()), "expected_version": 1}
        path = f"/v1/approvals/{approved_id}/approve"
        request(client, "POST", path, body=decision, expected=401)
        request(
            client,
            "POST",
            path,
            token="agx_op_v1_" + "0" * 64,
            body=decision,
            expected=401,
        )
        request(
            client,
            "POST",
            path,
            token=token,
            body={**decision, "actor_credential_id": str(uuid4())},
            expected=400,
        )
        detail = request(client, "GET", f"/v1/approvals/{approved_id}", token=token)
        require(
            isinstance(detail, dict) and detail["approval"]["status"] == "PENDING",
            "Unauthorized or forged decision changed state",
        )
        first = request(client, "POST", path, token=token, body=decision)
        duplicate = request(client, "POST", path, token=token, body=decision)
        require(
            first == duplicate
            and isinstance(first, dict)
            and first["status"] == "APPROVED",
            "Duplicate decision was not idempotent",
        )
        request(
            client,
            "POST",
            f"/v1/approvals/{approved_id}/reject",
            token=token,
            body={"decision_id": str(uuid4()), "expected_version": 1},
            expected=409,
        )

        def completed() -> object:
            workflow = request(client, "GET", f"/v1/workflows/{approved_workflow}")
            require(isinstance(workflow, dict), "Workflow response is invalid")
            if workflow["status"] == "FAILED":
                raise RuntimeError("Approved Rust workflow failed")
            return workflow if workflow["status"] == "COMPLETED" else None

        until("approved Rust workflow completion", completed)
        approved_detail = request(
            client, "GET", f"/v1/approvals/{approved_id}", token=token
        )
        require(
            isinstance(approved_detail, dict)
            and approved_detail["handler_dispatched"] is True
            and approved_detail["step_status"] == "COMPLETED",
            "Approved operation did not dispatch and complete",
        )
        history = request(
            client,
            "GET",
            f"/v1/approvals/{approved_id}/history?limit=10&offset=0",
            token=token,
        )
        require(
            isinstance(history, dict)
            and [event["event_type"] for event in history["items"]]
            == ["APPROVED", "REQUESTED"],
            "Approval audit transition history is wrong",
        )
        require(
            all(event["approval_id"] == approved_id for event in history["items"]),
            "Approval audit event lost request identity",
        )

        rejected_workflow, rejected_step, rejected_id = create(
            "reject-python", "python.agent.echo"
        )
        rejected = request(
            client,
            "POST",
            f"/v1/approvals/{rejected_id}/reject",
            token=token,
            body={"decision_id": str(uuid4()), "expected_version": 1},
        )
        require(
            isinstance(rejected, dict) and rejected["status"] == "REJECTED",
            "Rejection was not persisted",
        )
        attempts = request(
            client,
            "GET",
            f"/v1/workflows/{rejected_workflow}/steps/{rejected_step}/attempts?limit=10",
        )
        require(attempts == [], "Rejected operation allocated a handler attempt")
        rejected_run = request(client, "GET", f"/v1/workflows/{rejected_workflow}")
        rejected_steps = request(
            client, "GET", f"/v1/workflows/{rejected_workflow}/steps"
        )
        require(
            rejected_run["status"] == "FAILED"
            and rejected_steps[0]["status"] == "FAILED",
            "Rejection did not terminate the workflow and step as specified",
        )

        browser_workflow, browser_step, browser_id = create(
            "browser-python", "python.agent.echo"
        )
        browser_history = request(
            client,
            "GET",
            f"/v1/approvals/{browser_id}/history?limit=10&offset=0",
            token=token,
        )
        require(
            isinstance(browser_history, dict)
            and browser_history["items"][0]["event_type"] == "REQUESTED",
            "Browser request has no persisted audit event",
        )

    for path in args.log_path:
        contents = path.read_text(encoding="utf-8", errors="replace")
        require(
            token not in contents and marker not in contents,
            f"Sensitive value appeared in {path.name}",
        )

    print(
        json.dumps(
            {
                "result": "passed",
                "run_tag": run_tag,
                "approved_workflow_id": approved_workflow,
                "approved_approval_id": approved_id,
                "rejected_workflow_id": rejected_workflow,
                "rejected_approval_id": rejected_id,
                "browser_workflow_id": browser_workflow,
                "browser_step_id": browser_step,
                "browser_approval_id": browser_id,
                "log_paths_checked": [str(path) for path in args.log_path],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
