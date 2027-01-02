"""JSON numbers compare by value, while booleans are a distinct JSON type."""

import pytest
from jsonschema import Draft202012Validator

from toolschema_doctor import diff_schemas, generate_witness_for_change


@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"const": 1}, {"const": 1.0}),
        ({"const": 0}, {"const": -0.0}),
        ({"const": 100}, {"const": 1e2}),
        ({"enum": [1, 2]}, {"enum": [1.0, 2.0]}),
    ],
)
def test_equivalent_json_numbers(old, new, direction):
    assert diff_schemas(old, new, direction=direction) == []


@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize(("boolean", "integer"), [(True, 1), (False, 0)])
def test_boolean_and_integer_consts_have_distinct_witnesses(boolean, integer, direction):
    old, new = {"const": boolean}, {"const": integer}
    changes = diff_schemas(old, new, direction=direction)
    # An inferred type change alone would not exercise const comparison.
    assert any(c.json_path == "$.const" and c.severity == "breaking" for c in changes)

    for change in changes:
        if change.severity != "breaking":
            continue
        report = generate_witness_for_change(old, new, change, direction=direction)
        assert report.verification == "confirmed"
        assert report.baseline_valid is Draft202012Validator(old).is_valid(report.witness)
        assert report.candidate_valid is Draft202012Validator(new).is_valid(report.witness)
        assert report.baseline_valid is (direction == "input")
        assert report.candidate_valid is (direction == "output")
