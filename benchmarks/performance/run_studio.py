"""Owned M10B Studio benchmark. Credentials stay in memory and child environments."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv/Scripts/python.exe"
CLI = ROOT / ".venv/Scripts/agentrix.exe"
NODE = shutil.which("node")
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
PLAYWRIGHT = Path(
    "C:/Users/Lenovo/Desktop/Glassbox/frontend/node_modules/playwright-core"
)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def validate_page(label: str, payload: object) -> None:
    """Validate actual API envelopes rather than silently accepting wrong shapes."""
    if label == "workflow_list":
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise RuntimeError("Workflow list did not return an items page")
        if len(payload["items"]) > 50:
            raise RuntimeError("Workflow list exceeded page size")
    if label == "steps_page" and (not isinstance(payload, list) or len(payload) > 100):
        raise RuntimeError("Step page exceeded page size")
    if label == "trace_page":
        if not isinstance(payload, dict) or not isinstance(payload.get("spans"), list):
            raise RuntimeError("Trace did not return a spans page")
        if len(payload["spans"]) > 100:
            raise RuntimeError("Trace page exceeded page size")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--coordinator", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    run = "m10b-console-" + uuid4().hex[:12]
    out = ROOT / "target/benchmark-results/m10b/console" / run
    out.mkdir(parents=True)
    for port in (8080, 8765, 5173):
        with socket.socket() as check:
            check.bind(("127.0.0.1", port))
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "AGENTRIX_",
                "AWS_",
                "OPENAI_",
                "ANTHROPIC_",
                "GOOGLE_",
                "GEMINI_",
                "OPENROUTER_",
            )
        )
    }
    env.update(
        AGENTRIX_HTTP_ADDR="127.0.0.1:8080",
        AGENTRIX_PERSISTENCE_MODE="postgres",
        AGENTRIX_DATABASE_URL="postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_m10b_console",
        AGENTRIX_DATABASE_MIGRATION_MODE="apply",
        AGENTRIX_EXECUTION_MODE="remote",
        AGENTRIX_WORKER_CONTROL_PLANE="enabled",
        AGENTRIX_WORKER_AUTH_TOKEN=secrets.token_hex(32),
        AGENTRIX_WORKER_HEARTBEAT_SECS="1",
        AGENTRIX_WORKER_LEASE_SECS="10",
        AGENTRIX_WORKER_EXPIRATION_SCAN_SECS="1",
        AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST="python.agent.echo,python.agent.delay",
        AGENTRIX_REDIS_URL="redis://127.0.0.1:33560",
        AGENTRIX_COORDINATOR_URL="http://127.0.0.1:8080",
        AGENTRIX_OTEL_EXPORTER="none",
        AGENTRIX_PLAYWRIGHT_CORE=str(PLAYWRIGHT),
        AGENTRIX_M7_BROWSER_PATH=str(EDGE),
    )
    env["PYTHONPATH"] = str(ROOT)
    processes = []
    handles = []
    secrets_to_scan = [env["AGENTRIX_WORKER_AUTH_TOKEN"]]
    report = {
        "run": run,
        "output": str(out),
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "binaries": {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (args.coordinator, args.worker)
        },
        "commands": [],
        "results": {},
    }

    def safe(text):
        for value in secrets_to_scan:
            text = text.replace(value, "[REDACTED]")
        return re.sub(r"agx_op_v1_[0-9a-f]{64}", "[REDACTED]", text)

    def command(label, cmd, child_env=env, cwd=ROOT, timeout=120, expected=0):
        result = subprocess.run(
            [str(x) for x in cmd],
            cwd=cwd,
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
        report["commands"].append(
            {
                "label": label,
                "command": [str(x) for x in cmd],
                "cwd": str(cwd),
                "exit_code": result.returncode,
                "expected": expected,
            }
        )
        (out / (label + ".stdout.log")).write_text(
            safe(result.stdout), encoding="utf-8"
        )
        (out / (label + ".stderr.log")).write_text(
            safe(result.stderr), encoding="utf-8"
        )
        if result.returncode != expected:
            raise RuntimeError(
                f"{label} exited {result.returncode}, expected {expected}: "
                + safe(result.stderr[-2000:])
            )
        return result.stdout

    def start(label, cmd, child_env=env, cwd=ROOT):
        stdout = (out / (label + ".stdout.log")).open("w", encoding="utf-8")
        stderr = (out / (label + ".stderr.log")).open("w", encoding="utf-8")
        handles.extend([stdout, stderr])
        proc = subprocess.Popen(
            [str(x) for x in cmd],
            cwd=cwd,
            env=child_env,
            stdout=stdout,
            stderr=stderr,
            creationflags=NO_WINDOW,
        )
        processes.append((label, proc))
        report["commands"].append(
            {
                "label": label,
                "command": [str(x) for x in cmd],
                "cwd": str(cwd),
                "pid": proc.pid,
            }
        )
        (out / "pids.json").write_text(
            json.dumps(
                {
                    "run": run,
                    "processes": [
                        {"name": name, "pid": process.pid}
                        for name, process in processes
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return proc

    def ready(url):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            for label, proc in processes:
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"{label} exited before readiness: {proc.returncode}"
                    )
            try:
                with httpx.Client(trust_env=False, timeout=2) as client:
                    if client.get(url).status_code == 200:
                        return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError("Readiness timed out: " + url)

    try:
        # Capture the credential CLI directly to memory, never to a log/tool output.
        setup = subprocess.run(
            [str(args.coordinator), "operator-credential", "setup"],
            env=env,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=45,
            creationflags=NO_WINDOW,
        )
        action = "setup"
        if setup.returncode != 0:
            if "already" not in setup.stderr.lower():
                raise RuntimeError(
                    "Operator setup failed: " + safe(setup.stderr[-1000:])
                )
            action = "rotate"
            setup = subprocess.run(
                [str(args.coordinator), "operator-credential", action],
                env=env,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=45,
                creationflags=NO_WINDOW,
            )
        match = re.search(r"agx_op_v1_[0-9a-f]{64}", setup.stdout)
        if setup.returncode != 0 or not match:
            raise RuntimeError("Operator credential provisioning failed")
        token = match.group()
        secrets_to_scan.append(token)
        acceptance_env = dict(env, AGENTRIX_M7_OPERATOR_TOKEN=token)
        report["commands"].append(
            {
                "label": "operator-credential",
                "command": [str(args.coordinator), "operator-credential", action],
                "exit_code": setup.returncode,
                "stdout": "captured in memory; intentionally not saved",
            }
        )
        start("coordinator", [args.coordinator])
        ready("http://127.0.0.1:8080/health/ready")
        rust_env = dict(
            env,
            AGENTRIX_WORKER_ID=str(uuid4()),
            AGENTRIX_WORKER_EXECUTION_ENABLED="true",
            AGENTRIX_WORKER_HANDLER_IDS="json.identity",
            AGENTRIX_WORKER_MAX_CONCURRENCY="2",
        )
        python_env = dict(
            env, AGENTRIX_WORKER_ID=str(uuid4()), AGENTRIX_WORKER_MAX_CONCURRENCY="2"
        )
        start("rust-worker", [args.worker], rust_env)
        start(
            "python-worker",
            [
                CLI,
                "worker",
                "start",
                "--app",
                "benchmarks.distributed.workers:build_distributed_stress_registry",
            ],
            python_env,
        )
        start(
            "studio",
            [CLI, "studio", "serve", "--scenarios-dir", ROOT / "scenarios"],
            cwd=out,
        )
        start(
            "vite",
            [
                NODE,
                ROOT / "web/node_modules/vite/bin/vite.js",
                "--host",
                "127.0.0.1",
                "--port",
                "5173",
                "--strictPort",
            ],
            cwd=ROOT / "web",
        )
        ready("http://127.0.0.1:8765/api/v1/health")
        ready("http://127.0.0.1:5173")
        with httpx.Client(trust_env=False, timeout=3) as client:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                rows = client.get(
                    "http://127.0.0.1:8080/v1/console/workers?limit=100&offset=0"
                ).json()["items"]
                active = {
                    x["capabilities"]["runtime"]
                    for x in rows
                    if x["status"] == "ACTIVE"
                }
                if {"rust", "python"} <= active:
                    report["results"]["active_worker_runtimes"] = sorted(active)
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("Both workers did not become ACTIVE")
        log_args = [
            arg for path in out.glob("*.log") for arg in ("--log-path", str(path))
        ]
        api_text = command(
            "m7-api",
            [
                PYTHON,
                ROOT / "scripts/run_m7_release_acceptance.py",
                "--coordinator-url",
                "http://127.0.0.1:8080",
                *log_args,
            ],
            acceptance_env,
        )
        api = json.loads(api_text)
        report["results"]["m7_api"] = api
        with httpx.Client(trust_env=False, timeout=5) as client:
            host_response = client.get(
                "http://127.0.0.1:8080/version", headers={"Host": "rebind.invalid"}
            )
            if host_response.status_code != 400:
                raise RuntimeError("Untrusted Host did not return HTTP 400")
            workflow_url = (
                "http://127.0.0.1:8080/v1/workflows/" + api["browser_workflow_id"]
            )
            before = client.get(workflow_url).json()
            before_steps = client.get(workflow_url + "/steps").json()
            origin_response = client.post(
                workflow_url + "/cancel", headers={"Origin": "https://attacker.invalid"}
            )
            if origin_response.status_code != 403:
                raise RuntimeError("Untrusted mutation Origin did not return HTTP 403")
            after = client.get(workflow_url).json()
            after_steps = client.get(workflow_url + "/steps").json()
            if (
                before != after
                or before_steps != after_steps
                or after_steps[0]["status"] != "WAITING_APPROVAL"
            ):
                raise RuntimeError(
                    "Cross-site cancellation changed the pending workflow"
                )
            report["results"]["local_boundary"] = {
                "untrusted_host_get_version_status": host_response.status_code,
                "unsafe_origin_cancel_status": origin_response.status_code,
                "workflow_unchanged": True,
                "step_status": after_steps[0]["status"],
                "no_origin_cli_mutations": "passed through M7 API harness",
            }
        browser_env = dict(
            acceptance_env,
            AGENTRIX_M7_BROWSER_APPROVAL_ID=api["browser_approval_id"],
            AGENTRIX_STUDIO_WORKFLOW_ID=api["approved_workflow_id"],
        )
        browser_text = command(
            "m7-browser",
            [NODE, ROOT / "scripts/run_m7_browser_acceptance.cjs"],
            browser_env,
        )
        report["results"]["m7_browser"] = json.loads(browser_text)
        studio_text = command(
            "studio-smoke",
            [NODE, ROOT / "scripts/run_m7_studio_smoke.cjs"],
            browser_env,
        )
        report["results"]["studio_smoke"] = json.loads(studio_text)
        security_env = dict(
            browser_env,
            AGENTRIX_M10_STUDIO_BASE_URL="http://127.0.0.1:5173",
            AGENTRIX_M10_STUDIO_API_URL="http://127.0.0.1:8765",
            AGENTRIX_M10_BROWSER_PATH=str(EDGE),
        )
        report["results"]["m10_studio"] = json.loads(
            command(
                "m10-studio",
                [NODE, ROOT / "scripts/run_m10_studio_security.cjs"],
                security_env,
            )
        )
        report["results"]["m10_http"] = json.loads(
            command("m10-http", [PYTHON, ROOT / "scripts/run_m10_http_boundary.py"])
        )
        # A real 256-node workflow remains active throughout this API/browser window.
        import statistics

        from agentrix.durable.models import DurableRetryPolicy, HandlerRetrySafety

        pure_retry = DurableRetryPolicy(
            handler_safety=HandlerRetrySafety.PURE
        ).model_dump(mode="json")
        with httpx.Client(trust_env=False, timeout=5) as local:
            created = local.post(
                "http://127.0.0.1:8080/v1/workflows",
                json={
                    "name": "m10b-large-active-graph",
                    "input": {},
                    "steps": [
                        {
                            "name": f"node-{i}",
                            "handler_id": "python.agent.delay",
                            "input": {"duration_ms": 200, "value": i},
                            "retry_policy": pure_retry,
                        }
                        for i in range(256)
                    ],
                },
            )
            if created.status_code != 201:
                raise RuntimeError("Large workflow submission failed")
            large_id = created.json()["id"]
            step_response = local.get(
                f"http://127.0.0.1:8080/v1/workflows/{large_id}/steps?limit=100&offset=0"
            )
            if step_response.status_code != 200:
                raise RuntimeError("Large workflow steps unavailable")
            first_step = step_response.json()[0]["id"]
            burst_ids = []
            for i in range(20):
                response = local.post(
                    "http://127.0.0.1:8080/v1/workflows",
                    json={
                        "name": f"m10b-queue-{i}",
                        "input": {},
                        "steps": [
                            {
                                "name": "delay",
                                "handler_id": "python.agent.delay",
                                "input": {"duration_ms": 1000, "value": i},
                                "retry_policy": pure_retry,
                            }
                        ],
                    },
                )
                if response.status_code != 201:
                    raise RuntimeError("Bounded burst submission failed")
                burst_ids.append(response.json()["id"])
            states = [
                local.get(f"http://127.0.0.1:8080/v1/workflows/{wid}").json()["status"]
                for wid in burst_ids
            ]
            pending_count = states.count("PENDING")
            target = burst_ids[-1]
            cancelled_queued = local.post(
                f"http://127.0.0.1:8080/v1/workflows/{target}/cancel"
            )
            if (
                cancelled_queued.status_code != 200
                or cancelled_queued.json()["status"] != "CANCELLED"
            ):
                raise RuntimeError("Queued cancellation failed")
            report["results"]["queue_cancel"] = {
                "submitted": 20,
                "pending_observed": pending_count,
                "state_before_cancel": states[-1],
                "final_status": "CANCELLED",
            }

            # Explicitly measure successful responses; never aggregate error
            # bodies as latency successes.
            endpoints = {
                "workflow_list": ("http://127.0.0.1:8080/v1/workflows?limit=50", False),
                "workflow_detail": (
                    f"http://127.0.0.1:8080/v1/workflows/{large_id}",
                    False,
                ),
                "graph": (
                    f"http://127.0.0.1:8080/v1/workflows/{large_id}/graph",
                    False,
                ),
                "steps_page": (
                    f"http://127.0.0.1:8080/v1/workflows/{large_id}/steps?limit=100&offset=0",
                    False,
                ),
                "trace_page": (
                    f"http://127.0.0.1:8080/v1/workflows/{large_id}/trace?limit=100&offset=0",
                    False,
                ),
                "attempts": (
                    f"http://127.0.0.1:8080/v1/workflows/{large_id}/steps/{first_step}/attempts?limit=100",
                    False,
                ),
                "workers": (
                    "http://127.0.0.1:8080/v1/console/workers?limit=100&offset=0",
                    False,
                ),
                "evaluations": (
                    "http://127.0.0.1:8080/v1/console/evaluations?limit=50",
                    False,
                ),
                "approvals": (
                    "http://127.0.0.1:8080/v1/approvals?limit=50&offset=0",
                    True,
                ),
                "simulation_artifacts": (
                    "http://127.0.0.1:8765/api/v1/runs/"
                    + report["results"]["studio_smoke"]["simulation"]["run_id"],
                    False,
                ),
            }
            api_metrics = {}
            for label, (url, protected) in endpoints.items():
                latencies, sizes = [], []
                for i in range(23):
                    begun = time.perf_counter()
                    response = local.get(
                        url,
                        headers={"Authorization": f"Bearer {token}"}
                        if protected
                        else {},
                    )
                    elapsed = (time.perf_counter() - begun) * 1000
                    if response.status_code != 200:
                        raise RuntimeError(
                            f"{label} API returned HTTP {response.status_code}"
                        )
                    if len(response.content) > 2 * 1024 * 1024:
                        raise RuntimeError("Oversized API response")
                    payload = response.json()
                    validate_page(label, payload)
                    if i >= 3:
                        latencies.append(elapsed)
                        sizes.append(len(response.content))
                ordered = sorted(latencies)

                def percentile(q, ordered=ordered):
                    at = (len(ordered) - 1) * q
                    lo = int(at)
                    hi = min(lo + 1, len(ordered) - 1)
                    return ordered[lo] + (ordered[hi] - ordered[lo]) * (at - lo)

                api_metrics[label] = {
                    "count": len(ordered),
                    "p50_ms": percentile(0.5),
                    "p95_ms": percentile(0.95),
                    "p99_ms": percentile(0.99),
                    "max_bytes": max(sizes),
                    "mean_ms": statistics.fmean(ordered),
                }
            report["results"]["m10b_api"] = {
                "origin": "actual APIs during active 256-node pure workflow",
                "warmups_per_endpoint": 3,
                "successful_samples_per_endpoint": 20,
                "metrics": api_metrics,
            }
            perf_env = dict(
                browser_env,
                AGENTRIX_M10_STUDIO_BASE_URL="http://127.0.0.1:5173",
                AGENTRIX_M10_BROWSER_PATH=str(EDGE),
                AGENTRIX_M10B_WORKFLOW_ID=large_id,
                AGENTRIX_M10B_DURATION_SECONDS="20",
            )
            report["results"]["m10b_browser"] = json.loads(
                command(
                    "m10b-browser",
                    [NODE, ROOT / "benchmarks/performance/studio_probe.cjs"],
                    perf_env,
                )
            )
            if (
                local.get(f"http://127.0.0.1:8080/v1/workflows/{target}").json()[
                    "status"
                ]
                != "CANCELLED"
            ):
                raise RuntimeError("Queued cancellation was reversed")
            before_cancel = local.get(
                f"http://127.0.0.1:8080/v1/workflows/{large_id}"
            ).json()
            cancelled = local.post(
                f"http://127.0.0.1:8080/v1/workflows/{large_id}/cancel"
            )
            if cancelled.status_code != 200:
                raise RuntimeError("Active large workflow cancel failed")
            if cancelled.json()["status"] != "CANCELLED":
                raise RuntimeError("Cancellation state not terminal")
            report["results"]["large_workflow"] = {
                "workflow_id": large_id,
                "node_count": 256,
                "status_during_probe": before_cancel["status"],
                "cancel_status": cancelled.json()["status"],
            }
        report["result"] = "passed"
    except Exception as error:
        report["result"] = "failed"
        report["error"] = safe(str(error))
    finally:
        stopped = []
        for label, proc in reversed(processes):
            if proc.poll() is None:
                killed = subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    creationflags=NO_WINDOW,
                )
                proc.wait(timeout=15)
                stopped.append(
                    {
                        "name": label,
                        "pid": proc.pid,
                        "taskkill_exit": killed.returncode,
                        "returncode": proc.returncode,
                    }
                )
            else:
                stopped.append(
                    {
                        "name": label,
                        "pid": proc.pid,
                        "returncode": proc.returncode,
                        "already_exited": True,
                    }
                )
        for handle in handles:
            handle.close()
        report["cleanup"] = stopped
        leaks = []
        for path in out.glob("*.log"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if any(value in text for value in secrets_to_scan) or re.search(
                r"agx_op_v1_[0-9a-f]{64}|m7_secret_", text
            ):
                leaks.append(path.name)
        report["secret_scan"] = {
            "patterns": [
                "generated operator token",
                "generated worker token",
                "agx_op_v1_<64 hex>",
                "m7_secret_",
            ],
            "matched_files": leaks,
            "file_count": len(list(out.glob("*.log"))),
        }
        if leaks:
            report["result"] = "failed"
        report["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    return 0 if report["result"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
