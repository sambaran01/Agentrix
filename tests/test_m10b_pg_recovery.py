"""Fail closed before any Docker fault against an unowned container."""

from copy import deepcopy

import pytest
from benchmarks.performance.run_pg_recovery import validate_container


def metadata() -> dict:
    return {
        "Name": "/agentrix-m46-m10b-test",
        "Config": {"Labels": {"com.agentrix.m10b-run": "campaign"}},
        "State": {"Status": "running"},
        "NetworkSettings": {
            "Ports": {
                "5432/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "33559"},
                ]
            }
        },
    }


def test_owned_loopback_container_is_eligible() -> None:
    validate_container(metadata(), "agentrix-m46-m10b-test", "campaign")


@pytest.mark.parametrize("case", ["name", "label", "public", "stopped"])
def test_unowned_or_public_container_is_rejected(case: str) -> None:
    value = deepcopy(metadata())
    if case == "name":
        value["Name"] = "/unrelated"
    elif case == "label":
        value["Config"]["Labels"]["com.agentrix.m10b-run"] = "unrelated"
    elif case == "public":
        value["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
    else:
        value["State"]["Status"] = "exited"
    with pytest.raises(ValueError):
        validate_container(value, "agentrix-m46-m10b-test", "campaign")
