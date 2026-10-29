"""The performance probe must enforce pagination on the actual API envelope."""

import pytest
from benchmarks.performance.run_studio import validate_page


@pytest.mark.parametrize(
    ("label", "payload"),
    [
        ("workflow_list", {"items": [{}] * 50}),
        ("steps_page", [{}] * 100),
        ("trace_page", {"spans": [{}] * 100}),
    ],
)
def test_real_page_shapes_are_accepted(label: str, payload: object) -> None:
    validate_page(label, payload)


@pytest.mark.parametrize(
    ("label", "payload"),
    [
        ("workflow_list", {"items": [{}] * 51}),
        ("workflow_list", []),
        ("steps_page", [{}] * 101),
        ("steps_page", {}),
        ("trace_page", {"spans": [{}] * 101}),
        ("trace_page", {}),
    ],
)
def test_oversized_or_wrong_envelopes_fail(label: str, payload: object) -> None:
    with pytest.raises(RuntimeError):
        validate_page(label, payload)
