from __future__ import annotations

from benchmarks.performance.run_m11_byok import (
    _cpu_percent_from_delta,
    build_workflow_request,
    percentile,
)


def test_benchmark_workflow_is_a_fixed_four_step_dataflow() -> None:
    request = build_workflow_request(
        run_name="m11-test",
        credential_id="bf2c7511-e49f-44bc-89e5-88b544502605",
        seed=1143,
    )

    assert request["dataflow_version"] == 1
    assert [step["handler_id"] for step in request["steps"]] == [
        "python.agentrix.workflow_input",
        "python.agentrix.prompt_template",
        "python.agentrix.llm_model_call",
        "python.agentrix.workflow_output",
    ]
    steps = request["steps"]
    assert steps[0]["depends_on"] == []
    assert steps[1]["depends_on"] == [steps[0]["id"]]
    assert steps[2]["depends_on"] == [steps[1]["id"]]
    assert steps[3]["depends_on"] == [steps[2]["id"]]
    assert steps[0]["input"]["question"]["$agentrix_ref"]["source"] == {
        "kind": "workflow_input",
        "path": ["question"],
    }
    assert steps[1]["input"]["values"]["$agentrix_ref"]["source"] == {
        "kind": "step_output",
        "step_id": steps[0]["id"],
        "path": [],
    }
    assert steps[2]["input"]["user_prompt"]["$agentrix_ref"]["source"] == {
        "kind": "step_output",
        "step_id": steps[1]["id"],
        "path": ["prompt"],
    }
    assert steps[3]["input"]["value"]["$agentrix_ref"]["source"] == {
        "kind": "step_output",
        "step_id": steps[2]["id"],
        "path": ["text"],
    }


def test_percentile_uses_nearest_rank_without_interpolation() -> None:
    assert percentile([8.0, 2.0, 6.0, 4.0], 0.50) == 4.0
    assert percentile([8.0, 2.0, 6.0, 4.0], 0.95) == 8.0


def test_cpu_usage_uses_process_and_wall_time_deltas() -> None:
    assert _cpu_percent_from_delta(0.05, 0.1) == 50.0
    assert _cpu_percent_from_delta(0.05, 0.0) == 0.0
    assert _cpu_percent_from_delta(-0.01, 0.1) == 0.0
