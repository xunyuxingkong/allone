"""Every legal Subquery assignment must render well-formed, discriminating SQL."""

from pathlib import Path

import pytest
import yaml

from xgtest.core.models import CaseExecutionStatus, QueryCaseReport, QueryStepReport, StepStatus
from xgtest.design.coverage import valid_assignments
from xgtest.design.model import load_test_model
from xgtest.generator.candidate import case_payload, static_validate_candidate
from xgtest.generator.subquery_template import _OUTER, flipped_assignment, is_mutation_observable, render_subquery
from xgtest.generator.lifecycle import validate_candidate_mutation


ROOT = Path(__file__).resolve().parents[2]


def test_every_valid_assignment_renders_a_read_only_subquery() -> None:
    model = load_test_model(ROOT / "models/query/subquery.yaml")
    assignments = valid_assignments(model)
    assert assignments
    for assignment in assignments:
        rendered = render_subquery(model, assignment)
        sql, rows = rendered["sql"], rendered["expected"]["rows"]
        assert sql.startswith("SELECT o.label AS label FROM (")
        assert " WHERE " in sql
        assert rendered["comparison"] == {"mode": "rowsort"}
        # Every rendered row labels a real outer row, and no row repeats.
        labels = [row[0] for row in rows]
        assert len(labels) == len(set(labels))
        assert set(labels) <= {label for label, _ in _OUTER}


def test_mutation_observability_matches_flipped_results() -> None:
    """The plugin's flip applies exactly where it changes the expected rows."""
    model = load_test_model(ROOT / "models/query/subquery.yaml")
    for assignment in valid_assignments(model):
        flipped = flipped_assignment(assignment)
        if flipped is None:
            continue
        original = render_subquery(model, assignment)["expected"]["rows"]
        mutated = render_subquery(model, flipped)["expected"]["rows"]
        # The plugin's predicate is keyed on IN/NOT IN shapes only.
        applies = (assignment["predicate"] == "in" and assignment["subquery_result"] in {"matching", "with_null"}) or (
            assignment["predicate"] == "not_in" and assignment["subquery_result"] == "matching")
        if applies:
            assert mutated != original, assignment
            assert is_mutation_observable(model, assignment), assignment
        assert is_mutation_observable(model, assignment) == (mutated != original), assignment


def test_correlated_in_over_null_probe_is_empty_yet_flippable() -> None:
    """IN sees only NULL (UNKNOWN) per row; NOT IN keeps the non-decoy rows.

    The original result is empty, so a partial-result rule would wrongly call this
    case un-mutable. The flip still changes the rows, so the mutation is killable.
    """
    model = load_test_model(ROOT / "models/query/subquery.yaml")
    assignment = next(row for row in valid_assignments(model)
                      if row["predicate"] == "in" and row["correlation"] == "correlated"
                      and row["subquery_result"] == "with_null")
    assert render_subquery(model, assignment)["expected"]["rows"] == []
    flipped_rows = render_subquery(model, flipped_assignment(assignment))["expected"]["rows"]
    assert flipped_rows
    assert is_mutation_observable(model, assignment)


def test_in_flip_mutation_must_change_trial_result(tmp_path: Path) -> None:
    model = load_test_model(ROOT / "models/query/subquery.yaml")
    assignment = next(row for row in valid_assignments(model)
                      if row["predicate"] == "in" and row["subquery_result"] == "matching")
    payload = case_payload(model, assignment, "pairwise")
    candidate = tmp_path / f"{payload['metadata']['id']}.yaml"
    candidate.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    static_validate_candidate(candidate, model)

    def runner(case, _config, _profile):
        flipped = " NOT IN " in case.steps[0].sql
        digest = "b" * 64 if flipped else "a" * 64
        return QueryCaseReport(
            case_id=case.metadata.id, status=CaseExecutionStatus.PASS, duration_ms=1.0,
            steps=(QueryStepReport(id="q1", status=StepStatus.PASS, duration_ms=1.0, row_count=1, result_sha256=digest),),
        )

    result = validate_candidate_mutation(candidate, model, object(), {}, runner=runner)
    assert result["status"] == "KILLED"
    assert result["original_hash"] != result["mutated_hash"]


def test_static_validation_rejects_expected_that_disagrees_with_claim(tmp_path: Path) -> None:
    model = load_test_model(ROOT / "models/query/subquery.yaml")
    assignment = next(iter(valid_assignments(model)))
    payload = case_payload(model, assignment, "pairwise")
    candidate = tmp_path / f"{payload['metadata']['id']}.yaml"
    candidate.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    payload = yaml.safe_load(candidate.read_text(encoding="utf-8"))
    payload["steps"][0]["expected"]["rows"] = []
    candidate.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    with pytest.raises(ValueError, match="CANDIDATE_COVERAGE_SQL_EXPECTED_MISMATCH"):
        static_validate_candidate(candidate, model)
