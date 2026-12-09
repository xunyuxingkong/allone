"""Phase 1 tests: source snapshot, grounded behavior checklist, and module-level entrypoints."""

from __future__ import annotations

from pathlib import Path

import pytest

from xgtest.ai.models import TestIntent
from xgtest.design.behavior import (
    build_and_validate_checklist,
    build_source_snapshot,
    read_source_content,
    match_behavior_assets,
)
from xgtest.product.contracts import TestMission, strategy_estimate

ROOT = Path(__file__).resolve().parents[2]


def test_source_snapshot_rejects_changed_content(tmp_path: Path) -> None:
    source = tmp_path / "manual.md"
    source.write_text("original", encoding="utf-8")
    snapshot = build_source_snapshot(
        tmp_path, "query", "1",
        specs=[{"source_id": "manual", "source_type": "manual", "location": "manual.md"}],
    )
    source.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="SOURCE_CONTENT_CHANGED"):
        read_source_content(tmp_path, snapshot, "manual")


def test_asset_match_requires_asset_and_marks_proposals(tmp_path: Path) -> None:
    source = tmp_path / "manual.md"
    source.write_text("document", encoding="utf-8")
    snapshot = build_source_snapshot(
        tmp_path, "query", "1",
        specs=[{"source_id": "manual", "source_type": "manual", "location": "manual.md"}],
    )
    checklist, _ = build_and_validate_checklist(snapshot, [{
        "behavior_id": "QUERY.UNION.TEST",
        "feature": "union",
        "title": "union",
        "operation": "SELECT 1",
        "observable_promise": "one row",
        "version_applicability": "1",
        "source_refs": [{"source_id": "manual"}],
    }])
    with pytest.raises(ValueError, match="ASSET_MATCH_PATH_REQUIRED"):
        match_behavior_assets(tmp_path, checklist, [{
            "behavior_id": "QUERY.UNION.TEST",
            "status": "COVERED_BY_REUSED_ASSET",
        }])
    result = match_behavior_assets(tmp_path, checklist, [{
        "behavior_id": "QUERY.UNION.TEST",
        "status": "GAP",
    }])
    assert result["evidence_status"] == "AGENT_PROPOSED"
    assert result["uncovered_required_behaviors"] == ["QUERY.UNION.TEST"]


def test_query_source_snapshot_reads_repo_manifest() -> None:
    snapshot = build_source_snapshot(ROOT, "query", "v1.1")
    assert snapshot.module == "query"
    assert "query_baseline_doc" in snapshot.by_id
    assert snapshot.by_id["query_baseline_doc"].availability == "available"
    doc = read_source_content(ROOT, snapshot, "query_baseline_doc", max_chars=200)
    assert doc["availability"] == "available"
    assert doc["content"] is not None


def test_behavior_checklist_retains_unmodelled_required_items() -> None:
    snapshot = build_source_snapshot(ROOT, "query", "v1.1")
    checklist, report = build_and_validate_checklist(
        snapshot,
        [
            {
                "behavior_id": "QUERY.UNION.DEDUP_DEFAULT",
                "feature": "union",
                "title": "UNION removes duplicate rows by default",
                "preconditions": ["Two compatible SELECT inputs with overlapping duplicates"],
                "operation": "SELECT c FROM t1 UNION SELECT c FROM t2",
                "observable_promise": "Each distinct row appears once",
                "version_applicability": ">=v1.1",
                "source_refs": [{"source_id": "mvp_union_case", "quote": "UNION deduplicates"}],
                "priority": "P0",
                "required": True,
                "platform_availability": "not_modelled",
                "platform_reason": "No dedicated UNION TestModel yet",
            }
        ],
    )
    assert checklist.module == "query"
    assert report["required_behaviors"] == ["QUERY.UNION.DEDUP_DEFAULT"]
    assert report["testable_required_behaviors"] == []
    assert len(report["platform_gaps"]) == 1
    assert report["platform_gaps"][0]["behavior_id"] == "QUERY.UNION.DEDUP_DEFAULT"
    assert report["completeness_status"] == "HAS_GAPS"


def test_missing_required_source_exposes_scope_gap(tmp_path: Path) -> None:
    present = tmp_path / "doc.md"
    present.write_text("# Spec\nUNION ALL keeps duplicates.\n", encoding="utf-8")
    specs = [
        {"source_id": "present_doc", "source_type": "manual", "location": "doc.md", "required": True},
        {"source_id": "missing_doc", "source_type": "manual", "location": "missing.md", "required": True},
    ]
    snapshot = build_source_snapshot(tmp_path, "query", "v1.1", specs=specs)
    assert snapshot.by_id["missing_doc"].availability == "missing"

    _, report = build_and_validate_checklist(
        snapshot,
        [
            {
                "behavior_id": "QUERY.UNION.ALL_KEEP",
                "feature": "union",
                "title": "UNION ALL preserves duplicates",
                "operation": "SELECT c FROM t1 UNION ALL SELECT c FROM t2",
                "observable_promise": "Multiplicity is sum of inputs",
                "version_applicability": ">=v1.1",
                "source_refs": [{"source_id": "present_doc"}],
                "required": True,
            }
        ],
    )
    assert "missing_doc" in report["missing_sources"]
    assert any(gap["source_id"] == "missing_doc" for gap in report["source_gaps"])
    assert report["completeness_status"] == "HAS_GAPS"


def test_unknown_source_ref_and_path_traversal_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="SOURCE_PATH_OUTSIDE_ROOT"):
        build_source_snapshot(
            tmp_path,
            "query",
            "v1.1",
            specs=[{"source_id": "escape", "source_type": "manual", "location": "../secret.txt"}],
        )

    snapshot = build_source_snapshot(tmp_path, "query", "v1.1", specs=[])
    with pytest.raises(ValueError, match="BEHAVIOR_UNKNOWN_SOURCE_REF"):
        build_and_validate_checklist(
            snapshot,
            [
                {
                    "behavior_id": "QUERY.UNION.BAD_REF",
                    "feature": "union",
                    "title": "Bad ref",
                    "operation": "SELECT 1 UNION SELECT 1",
                    "observable_promise": "1 row",
                    "version_applicability": ">=v1.1",
                    "source_refs": [{"source_id": "nonexistent"}],
                }
            ],
        )


def test_module_discovery_entrypoints_allow_arbitrary_modules_while_preserving_legacy() -> None:
    mission = TestMission.model_validate(
        {
            "mission_id": "a" * 32,
            "name": "Transaction module discovery",
            "purpose": "Discover transaction behaviors from docs",
            "scope_mode": "module_discovery",
            "module": "transaction",
            "product_version": "v1.1",
            "features": [],
            "state": "READY",
        }
    )
    assert mission.module == "transaction"
    assert mission.features == []
    assert strategy_estimate("STANDARD", "union")["case_min"] == 150

    intent = TestIntent.model_validate(
        {
            "intent": "module.discover_and_design",
            "module": "transaction",
            "product_version": "v1.1",
            "features": ["isolation_read_committed"],
        }
    )
    assert intent.module == "transaction"

    with pytest.raises(ValueError, match="MISSION_FEATURE_UNAVAILABLE"):
        TestMission.model_validate(
            {
                "mission_id": "b" * 32,
                "name": "Legacy",
                "purpose": "Legacy check",
                "features": ["window"],
            }
        )
    with pytest.raises(ValueError, match="JOB_FEATURE_UNAVAILABLE"):
        TestIntent.model_validate({"intent": "query.full_test", "features": ["window"]})
