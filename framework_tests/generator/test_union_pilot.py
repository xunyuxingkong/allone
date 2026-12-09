"""Phase 3 public pilot: UNION via generic design, asset matching, and model-free trial."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from xgtest.core.execution_models import CaseExecutionStatus, QueryCaseReport, QueryStepReport
from xgtest.core.row_codec import encode_rows
from xgtest.generated.registry_enums import StepStatus
from xgtest.runtime.comparator import rows_sha256
from xgtest.design.behavior import build_and_validate_checklist, build_source_snapshot, match_behavior_assets
from xgtest.generator.candidate import static_validate_candidate, submit_agent_candidate
from xgtest.generator.lifecycle import trial_candidate
from xgtest.generator.plugins import FEATURE_PLUGINS

ROOT = Path(__file__).resolve().parents[2]


def test_union_pilot_end_to_end_without_dedicated_plugin(tmp_path: Path) -> None:
    # 1. Verify no UNION-specific plugin exists in FEATURE_PLUGINS.
    with pytest.raises(ValueError):
        FEATURE_PLUGINS.for_model("query.union")

    # 2. Build real Query source snapshot from repository manifest.
    snapshot = build_source_snapshot(ROOT, "query", "v1.1")
    items = [
        {
            "behavior_id": "QUERY.UNION.DEDUP_SINGLE_SIDE",
            "feature": "union",
            "title": "UNION deduplicates repeated values from one input",
            "operation": "SELECT v FROM t WHERE v=1 UNION SELECT v FROM t WHERE v=2",
            "observable_promise": "Repeated 2 is deduplicated to a single 2",
            "version_applicability": ">=v1.1",
            "source_refs": [{"source_id": "mvp_union_case"}],
            "platform_availability": "not_modelled",
            "platform_reason": "No dedicated UNION TestModel; runnable via generic Query Runner",
        },
        {
            "behavior_id": "QUERY.UNION.DEDUP_CROSS_INPUTS",
            "feature": "union",
            "title": "UNION deduplicates overlapping multisets [1,1] U [1,2]",
            "operation": "SELECT 1 AS c ... UNION SELECT ...",
            "observable_promise": "Result contains {1, 2} with multiplicity 1 each",
            "version_applicability": ">=v1.1",
            "source_refs": [{"source_id": "query_union_case_distinct"}],
            "platform_availability": "not_modelled",
            "platform_reason": "No dedicated UNION TestModel; runnable via generic Query Runner",
        },
        {
            "behavior_id": "QUERY.UNION.ALL_KEEP_MULTIPLICITY",
            "feature": "union",
            "title": "UNION ALL preserves multiplicity [1,1] U+ [1,2]",
            "operation": "SELECT 1 AS c ... UNION ALL SELECT ...",
            "observable_promise": "Result contains three 1s and one 2",
            "version_applicability": ">=v1.1",
            "source_refs": [{"source_id": "query_union_case_all"}],
            "platform_availability": "not_modelled",
            "platform_reason": "No dedicated UNION TestModel; runnable via generic Query Runner",
        },
    ]
    checklist, scope_report = build_and_validate_checklist(snapshot, items)
    assert len(scope_report["required_behaviors"]) == 3

    # 3. Match existing repository assets and expose weak discriminators.
    pre_match = match_behavior_assets(
        ROOT,
        checklist,
        [
            {
                "behavior_id": "QUERY.UNION.DEDUP_SINGLE_SIDE",
                "status": "COVERED_BY_REUSED_ASSET",
                "asset_path": "cases/mvp/union.yaml",
                "rationale": "Inserts (1), (2), (2) and asserts deduplicated [1], [2]",
            },
            {
                "behavior_id": "QUERY.UNION.DEDUP_CROSS_INPUTS",
                "status": "WEAK_DISCRIMINATOR",
                "asset_path": "cases/query/set_01_union.yaml",
                "rationale": "Disjoint inputs [1] and [2] cannot distinguish UNION from UNION ALL",
            },
            {
                "behavior_id": "QUERY.UNION.ALL_KEEP_MULTIPLICITY",
                "status": "WEAK_DISCRIMINATOR",
                "asset_path": "cases/query/set_02_union_all.yaml",
                "rationale": "Disjoint inputs [2] and [1] cannot distinguish UNION ALL from UNION",
            },
        ],
    )
    assert pre_match["reused_asset_count"] == 1
    assert pre_match["weak_asset_count"] == 2
    assert pre_match["ai_generated_count"] == 0
    assert pre_match["proposed_uncovered_required_behaviors"] == [
        "QUERY.UNION.DEDUP_CROSS_INPUTS",
        "QUERY.UNION.ALL_KEEP_MULTIPLICITY",
    ]

    # 4. Submit & validate independent AI candidates for the two true gaps.
    dedup_cand = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="UNION multiset deduplication [1,1] vs [1,2]",
        sql="SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 1 AS c) l UNION SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 2 AS c) r",
        expected={"rows": [[1], [2]]},
        comparison={"mode": "rowsort"},
        oracle={"kind": "known_result", "reference": "multiset-union-dedup: {1,1} U {1,2} = {1,2}"},
        behavior_ids=["QUERY.UNION.DEDUP_CROSS_INPUTS"],
        discriminator="Swapping UNION to UNION ALL produces [1,1,1,2] (4 rows) instead of [1,2] (2 rows)",
        agent_id="pilot-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    all_cand = submit_agent_candidate(
        tmp_path,
        module="query",
        feature="union",
        title="UNION ALL multiset multiplicity [1,1] vs [1,2]",
        sql="SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 1 AS c) l UNION ALL SELECT c FROM (SELECT 1 AS c UNION ALL SELECT 2 AS c) r",
        expected={"rows": [[1], [1], [1], [2]]},
        comparison={"mode": "rowsort"},
        oracle={"kind": "known_result", "reference": "multiset-union-all: {1,1} U+ {1,2} = {1,1,1,2}"},
        behavior_ids=["QUERY.UNION.ALL_KEEP_MULTIPLICITY"],
        discriminator="Swapping UNION ALL to UNION produces [1,2] (2 rows) instead of [1,1,1,2] (4 rows)",
        agent_id="pilot-agent",
        design_revision=1,
        source_snapshot_hash=snapshot.snapshot_hash,
        checklist=checklist,
    )
    assert static_validate_candidate(Path(dedup_cand["path"]))["status"] == "draft"
    assert static_validate_candidate(Path(all_cand["path"]))["status"] == "draft"

    # 5. Trial the AI-designed candidate without a TestModel via generic runner.
    def fake_runner(case, _config, _profile):
        rows = [[1], [2]] if "DEDUP" in case.generation.behavior_ids[0] else [[1], [1], [1], [2]]
        typed_rows = tuple(tuple(r) for r in rows)
        return QueryCaseReport(
            case_id=case.metadata.id,
            status=CaseExecutionStatus.PASS,
            duration_ms=1,
            steps=(
                QueryStepReport(
                    id="q1",
                    status=StepStatus.PASS,
                    duration_ms=1,
                    columns=("c",),
                    column_types=("INTEGER",),
                    logical_types=("int",),
                    row_count=len(rows),
                    result_rows=encode_rows(typed_rows),
                    result_sha256=rows_sha256(typed_rows, ("INTEGER",), 1),
                ),
            ),
        )

    trial_result = trial_candidate(
        Path(dedup_cand["path"]),
        None,
        SimpleNamespace(host="127.0.0.1", database="SYSTEM"),
        tmp_path / "artifacts" / "trial-runs",
        runner=fake_runner,
    )
    assert trial_result["status"] == "review"

    # 6. Post-match counts reused assets separately from AI-generated candidates.
    reused_copy = tmp_path / "cases" / "mvp" / "union.yaml"
    reused_copy.parent.mkdir(parents=True, exist_ok=True)
    reused_copy.write_text((ROOT / "cases/mvp/union.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    post_match = match_behavior_assets(
        tmp_path,
        checklist,
        [
            {
                "behavior_id": "QUERY.UNION.DEDUP_SINGLE_SIDE",
                "status": "COVERED_BY_REUSED_ASSET",
                "asset_path": "cases/mvp/union.yaml",
                "rationale": "Reused existing asset",
            },
            {
                "behavior_id": "QUERY.UNION.DEDUP_CROSS_INPUTS",
                "status": "COVERED_BY_AI_CANDIDATE",
                "asset_path": f"candidates/query/union/{dedup_cand['case_id']}.yaml",
                "rationale": "AI candidate verified via double-run",
            },
            {
                "behavior_id": "QUERY.UNION.ALL_KEEP_MULTIPLICITY",
                "status": "COVERED_BY_AI_CANDIDATE",
                "asset_path": f"candidates/query/union/{all_cand['case_id']}.yaml",
                "rationale": "AI candidate admitted & validated",
            },
        ],
    )
    assert post_match["reused_asset_count"] == 1
    assert post_match["ai_generated_count"] == 2
    assert post_match["proposed_uncovered_required_behaviors"] == []
    assert len(post_match["uncovered_required_behaviors"]) == 3
    assert post_match["evidence_status"] == "AGENT_PROPOSED"
