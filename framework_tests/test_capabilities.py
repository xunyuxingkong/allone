"""The module capability manifest must match the models it claims, and the
module status must come from the manifest instead of a hardcoded note."""

from pathlib import Path

import pytest
import yaml

from xgtest.product.capabilities import load_module_capabilities, scope_summary, verify

ROOT = Path(__file__).resolve().parents[1]


def manifest_text() -> str:
    return (ROOT / "models/query/capabilities.yaml").read_text(encoding="utf-8")


def write_manifest(tmp_path: Path, mutate) -> Path:
    payload = yaml.safe_load(manifest_text())
    mutate(payload)
    path = tmp_path / "capabilities.yaml"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def test_committed_manifest_matches_the_repository() -> None:
    assert verify(ROOT) == []


def test_required_scope_is_the_query_module_denominator() -> None:
    capabilities = load_module_capabilities(ROOT)
    assert [item.id for item in capabilities.required] == ["join", "filter", "aggregate", "subquery", "sort_limit"]
    assert all(item.availability == "available" for item in capabilities.required)


def test_missing_strategies_are_rejected(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, lambda payload: payload["items"][0].update({"strategies": []}))
    assert "CAPABILITY_STRATEGY_MISSING: join" in verify(ROOT, path=path)


def test_declared_strategy_must_match_the_model(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, lambda payload: payload["items"][0].update({"strategies": ["pairwise"]}))
    assert "CAPABILITY_STRATEGY_DRIFT: join: model=['all_values', 'pairwise'] manifest=['pairwise']" in verify(ROOT, path=path)


def test_template_must_belong_to_the_declared_model(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, lambda payload: payload["items"][0].update(
        {"template": "generators/query/templates/filter.yaml"}))
    assert any(item.startswith("CAPABILITY_TEMPLATE_MISMATCH: join") for item in verify(ROOT, path=path))


def test_unmodelled_entry_cannot_claim_assets(tmp_path: Path) -> None:
    path = write_manifest(tmp_path, lambda payload: payload["items"][-1].update(
        {"model": "models/query/join.yaml"}))
    assert "CAPABILITY_UNAVAILABLE_WITH_ASSETS: union" in verify(ROOT, path=path)


def test_unknown_feature_is_rejected(tmp_path: Path) -> None:
    def mutate(payload):
        payload["items"].append({"id": "not_a_feature", "required": False,
                                 "availability": "not_modelled", "reason": "synthetic"})
    path = write_manifest(tmp_path, mutate)
    assert "CAPABILITY_FEATURE_UNKNOWN: not_a_feature" in verify(ROOT, path=path)


def test_scope_keeps_the_five_classes_separate() -> None:
    capabilities = load_module_capabilities(ROOT)
    summary = scope_summary(capabilities, ["join", "union", "concurrency"], excluded=["concurrency"])
    classes = summary["scope_classes"]
    assert classes["requested"] == ["join", "union", "concurrency"]
    assert classes["testable"] == ["join"]
    assert classes["unmodelled"] == ["union"]
    assert classes["excluded"] == ["concurrency"]
    # A required feature that is not modelled keeps the module incomplete; a
    # tracked optional one never enters the denominator.
    assert summary["unmodelled_scope"] == []
    assert summary["tracked_unmodelled_scope"] == ["union"]
    assert summary["completeness_note"] == "MODULE_FULL_COMPLETE"


def test_required_unmodelled_feature_keeps_the_module_incomplete(tmp_path: Path) -> None:
    def mutate(payload):
        payload["items"][0].update({"availability": "not_modelled", "model": None,
                                    "template": None, "strategies": [], "reason": "synthetic"})
    path = write_manifest(tmp_path, mutate)
    summary = scope_summary(load_module_capabilities(ROOT, path=path), ["join"], excluded=[])
    assert summary["unmodelled_scope"] == ["join"]
    assert summary["completeness_note"] == "MODULE_FULL_INCOMPLETE"
    assert summary["module_complete_capability"] is False
