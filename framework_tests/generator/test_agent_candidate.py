"""Phase 2 tests: independent agent-designed candidate admission, validation, and worker routing."""

from __future__ import annotations

from pathlib import Path
import json

import pytest
import yaml

from xgtest.ai.controller import JobController
from xgtest.application.db_worker import _candidate_for_request, _request_scope
from xgtest.design.behavior import build_and_validate_checklist, build_source_snapshot
from xgtest.generator.candidate import static_validate_candidate, submit_agent_candidate

ROOT = Path(__file__).resolve().parents[2]


def _make_union_checklist(tmp_path: Path):
    doc = tmp_path / "union_spec.md"
    doc.write_text("# UNION\nUNION removes duplicates; UNION ALL keeps duplicates.\n", encoding="utf-8")
    snapshot = build_source_snapshot(
        tmp_path,
        "query",
        "v1.1",
        specs=[{"source_id": "union_spec", "source_type": "manual", "location": "union_spec.md"}],
    )
    checklist, _ = build_and_validate_checklist(
        snapshot,
        [
            {
                "behavior_id": "QUERY.UNION.DEDUP_MULTISETS",
                "feature": "union",
                "title": "UNION removes duplicate rows across multisets",
                "operation": "SELECT c FROM t1 UNION SELECT c FROM t2",
                "observable_promise": "Each distinct value appears once",
                "version_applicability": ">=v1.1",
                "source_refs": [{"source_id": "union_spec"}],
                "platform_availability": "not_modelled",
                "platform_reason": "No dedicated UNION plugin",
            }
        ],
    )
    return snapshot, checklist


def test_two_valid_sql_variants_admit_and_validate_idempotently(tmp_path: Path) -> None:
    snapshot, checklist = _make_union_checklist(tmp_path)
    expected = {"rows": [[1], [2]]}
    comparison = {"mode": "rowsort"}
    oracle = {"kind": "known_result", "reference": "multiset-dedup-rule: [1,1] U [1,2] -> {1,2}"}

    first = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="UNION dedup via derived table",
        sql="SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 1 AS c) t1 UNION SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 2 AS c) t2",
        expected=expected,
        comparison=comparison,
        oracle=oracle,
        behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
        discriminator="Swapping UNION to UNION ALL yields [1,1,1,2] instead of [1,2]",
        agent_id="test-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    second = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="UNION dedup via CTE",
        sql="WITH a AS (SELECT 1 AS c UNION ALL SELECT 1 AS c), b AS (SELECT 1 AS c UNION ALL SELECT 2 AS c) SELECT c FROM a UNION SELECT c FROM b",
        expected=expected,
        comparison=comparison,
        oracle=oracle,
        behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
        discriminator="Swapping UNION to UNION ALL yields 4 rows instead of 2",
        agent_id="test-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    assert first["case_id"] != second["case_id"]
    assert first["idempotent"] is False and second["idempotent"] is False

    # Re-submitting the exact same candidate is idempotent and does not duplicate assets.
    again = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="UNION dedup via derived table",
        sql="SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 1 AS c) t1 UNION SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 2 AS c) t2",
        expected=expected,
        comparison=comparison,
        oracle=oracle,
        behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
        discriminator="Swapping UNION to UNION ALL yields [1,1,1,2] instead of [1,2]",
        agent_id="test-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    assert again["idempotent"] is True and again["case_id"] == first["case_id"]

    validated = static_validate_candidate(Path(first["path"]))
    assert validated["status"] == "draft"
    assert static_validate_candidate(Path(second["path"]))["status"] == "draft"


def test_agent_candidate_rejects_behavior_from_other_feature(tmp_path: Path) -> None:
    snapshot, checklist = _make_union_checklist(tmp_path)
    with pytest.raises(ValueError, match="AGENT_CANDIDATE_UNKNOWN_BEHAVIOR"):
        submit_agent_candidate(
            tmp_path, module="query", feature="filter", title="Wrong feature",
            sql="SELECT 1", expected={"rows": [[1]]},
            oracle={"kind": "known_result", "reference": "one"},
            behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"], discriminator="row count",
            agent_id="test-agent", design_revision=1,
            source_snapshot_hash=snapshot.snapshot_hash, checklist=checklist,
        )


def test_mcp_candidate_checks_persisted_design_and_source(tmp_path: Path, monkeypatch) -> None:
    from xgtest.ai import mcp_server

    snapshot, checklist = _make_union_checklist(tmp_path)
    monkeypatch.setattr(mcp_server.controller, "root", tmp_path)
    directory = tmp_path / "artifacts" / "designs" / "query" / checklist.checklist_hash[:16]
    directory.mkdir(parents=True)
    (directory / "source_snapshot.json").write_text(
        json.dumps(snapshot.model_dump(mode="json")), encoding="utf-8",
    )
    (directory / "behavior_checklist.json").write_text(
        json.dumps(checklist.model_dump(mode="json")), encoding="utf-8",
    )
    assert mcp_server._load_checklist("query", checklist.checklist_hash) == checklist
    (tmp_path / "union_spec.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="DESIGN_SOURCE_SNAPSHOT_STALE"):
        mcp_server._load_checklist("query", checklist.checklist_hash)


def test_agent_candidate_rejects_dangling_stale_unsafe_and_tampered_inputs(tmp_path: Path) -> None:
    snapshot, checklist = _make_union_checklist(tmp_path)
    expected = {"rows": [[1]]}
    oracle = {"kind": "known_result", "reference": "dedup rule"}

    with pytest.raises(ValueError, match="AGENT_CANDIDATE_UNKNOWN_BEHAVIOR"):
        submit_agent_candidate(
            tmp_path,
            module="query",
            feature="union",
            title="Unknown behavior",
            sql="SELECT 1 AS c UNION SELECT 1 AS c",
            expected=expected,
            oracle=oracle,
            behavior_ids=["QUERY.UNION.NONEXISTENT"],
            discriminator="catches wrong count",
            agent_id="test-agent",
            design_revision=1,
            source_snapshot_hash=snapshot.snapshot_hash,
            checklist=checklist,
        )

    with pytest.raises(ValueError, match="AGENT_CANDIDATE_STALE_SOURCE_SNAPSHOT"):
        submit_agent_candidate(
            tmp_path,
            module="query",
            feature="union",
            title="Stale snapshot",
            sql="SELECT 1 AS c UNION SELECT 1 AS c",
            expected=expected,
            oracle=oracle,
            behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
            discriminator="catches wrong count",
            agent_id="test-agent",
            design_revision=1,
            source_snapshot_hash="0" * 64,
            checklist=checklist,
        )

    with pytest.raises(ValueError, match="AGENT_CANDIDATE_SQL_NOT_READ_ONLY"):
        submit_agent_candidate(
            tmp_path,
            module="query",
            feature="union",
            title="Unsafe write SQL",
            sql="DELETE FROM t1",
            expected=expected,
            oracle=oracle,
            behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
            discriminator="unsafe",
            agent_id="test-agent",
            design_revision=1,
            source_snapshot_hash=snapshot.snapshot_hash,
            checklist=checklist,
        )

    submitted = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="Tamper target",
        sql="SELECT 1 AS c UNION SELECT 1 AS c",
        expected=expected,
        oracle=oracle,
        behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
        discriminator="catches wrong count",
        agent_id="test-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    path = Path(submitted["path"])
    assert static_validate_candidate(path)["status"] == "draft"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["steps"][0]["expected"]["rows"] = [[999]]
    path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="CANDIDATE_INPUT_HASH_MISMATCH"):
        static_validate_candidate(path)


def test_db_worker_routes_agent_candidate_without_feature_plugin(tmp_path: Path) -> None:
    snapshot, checklist = _make_union_checklist(tmp_path)
    submitted = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="Worker routing check",
        sql="SELECT 1 AS c UNION SELECT 1 AS c",
        expected={"rows": [[1]]},
        oracle={"kind": "known_result", "reference": "dedup rule"},
        behavior_ids=["QUERY.UNION.DEDUP_MULTISETS"],
        discriminator="catches wrong count",
        agent_id="test-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    controller = JobController(tmp_path)
    created = controller.create(
        "Discover and test query union",
        {"intent": "module.discover_and_design", "module": "query", "features": ["union"]},
    )
    job = controller.store.load(created["job_id"])
    job = job.model_copy(update={"candidate_scope_ids": [submitted["case_id"]]})
    controller.store.save(job, "ACTION_FINISHED")

    req = {
        "job_id": job.job_id,
        "feature": "union",
        "model_id": "query.union",
        "scope_id": "query.union",
        "case_id": submitted["case_id"],
    }
    loaded_job, plugin, scope = _request_scope(tmp_path, req)
    assert plugin is None and scope is None
    path, model = _candidate_for_request(tmp_path, req, loaded_job, plugin, scope)
    assert path == Path(submitted["path"]).resolve() and model is None

    with pytest.raises(ValueError, match="DB_REQUEST_CANDIDATE_OUTSIDE_JOB_SCOPE"):
        _candidate_for_request(tmp_path, {**req, "case_id": "QUERY.UNION.FFFFFFFF"}, loaded_job, plugin, scope)
