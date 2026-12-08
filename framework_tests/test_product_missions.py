"""Test Product Layer: mission contract, mission<->job composition, and job_logic identity."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from xgtest.ai.controller import JobController
from xgtest.product.contracts import TestMission, strategy_estimate
from xgtest.product.mission_service import MissionService


@pytest.fixture
def service(tmp_path):
    return MissionService(tmp_path, JobController(tmp_path))


DEFINITION = {"name": "Query 语义正确性标准测试", "purpose": "验证 Query 模块核心语义正确性",
    "features": ["join"], "strategy": "STANDARD", "data_scale": "SMALL",
    "risk_focus": ["null", "duplicate"], "excluded_scope": ["performance", "concurrency"]}


def test_mission_contract_validates_and_estimates():
    mission = TestMission.model_validate({**DEFINITION, "mission_id": "0" * 32, "state": "READY"})
    assert mission.state == "READY" and mission.module == "query" and mission.features == ["join"]
    # Filter is now a modelled feature and is accepted.
    assert TestMission.model_validate({**DEFINITION, "mission_id": "0" * 32, "features": ["filter"]}).features == ["filter"]
    assert strategy_estimate("STANDARD") == {"strategy": "STANDARD", "case_min": 150, "case_max": 300,
        "sql_min": 150, "sql_max": 600, "unit": "cases"}
    # A feature the Core cannot model yet is still rejected; the fail-closed rule stays live.
    with pytest.raises(ValueError, match="MISSION_FEATURE_UNAVAILABLE"):
        TestMission.model_validate({**DEFINITION, "mission_id": "0" * 32, "features": ["window"]})
    with pytest.raises(ValueError, match="MISSION_FEATURE_DUPLICATE"):
        TestMission.model_validate({**DEFINITION, "mission_id": "0" * 32, "features": ["join", "join"]})


def test_mission_create_start_links_a_job_and_maps_state(service):
    created = service.create(DEFINITION)
    mission_id = created["mission"]["mission_id"]
    assert created["state"] == "READY" and created["mission"]["job_id"] is None
    assert created["requested_scope"] == ["join"] and created["executed_scope"] == []
    assert created["excluded_scope"] == ["performance", "concurrency"]
    started = service.start(mission_id)
    assert started["state"] == "RUNNING"
    job_id = started["mission"]["job_id"]
    assert job_id is not None
    # The mission links to a real durable job; the product layer adds no new truth.
    assert service.controller.store.load(job_id).intent.intent == "query.full_test"
    assert [item["mission_id"] for item in service.store.list()] == [mission_id]


def test_ai_summary_presents_only_recorded_ai_output(service):
    created = service.create(DEFINITION)
    mission_id = created["mission"]["mission_id"]
    # Before a job exists there is no AI output, and the view says so rather than inventing one.
    empty = service.ai_summary(mission_id)
    assert empty["available"] is False and empty["note"]
    started = service.start(mission_id)
    job_id = started["mission"]["job_id"]
    # With a job but no AI artifacts recorded yet, the counts are honestly zero.
    summary = service.view(mission_id)["ai_summary"]
    assert summary["available"] is True and summary["job_id"] == job_id
    assert summary["advisory_only"] is True and summary["does_not_change_core"] is True
    assert summary["generated_candidate_count"] == 0 and summary["technical_review_count"] == 0
    assert summary["summary"] is None and summary["failure_analysis"] is None


def test_smoke_completion_is_budget_limited_and_distinct_from_pairwise():
    from xgtest.ai.models import ActionResult
    candidate_id = "QUERY.JOIN.ABCDEF12"
    job = SimpleNamespace(state="WAITING_APPROVAL", action_results=[
        ActionResult(action="candidate.generate", status="PASS", outputs={"candidate_ids": [candidate_id]}),
        ActionResult(action="module.regression", status="PASS"),
    ])
    module = SimpleNamespace(
        regression_valid=lambda result: result.status == "PASS",
        inspect_coverage=lambda: SimpleNamespace(outputs={"active_missing": 20, "provisional_missing": 4}),
    )
    candidates = SimpleNamespace(readiness=lambda: [{
        "case_id": candidate_id, "static_valid": True, "mutation_valid": True,
        "trial_verified": True, "technical_review_accepted": True,
    }])

    complete = MissionService.smoke_completion(
        "SMOKE", job, module, candidates,
        {"budget": 30, "generated_total": 30, "remaining_budget": 0, "stalled": False},
    )
    incomplete = MissionService.smoke_completion(
        "SMOKE", job, module, candidates,
        {"budget": 30, "generated_total": 29, "remaining_budget": 1, "stalled": False},
    )

    assert complete["smoke_complete"] is True
    assert complete["regression_pass"] is True and complete["generated_cases_valid"] is True
    assert incomplete["smoke_complete"] is False
    assert module.inspect_coverage().outputs["active_missing"] > 0


def test_smoke_completion_uses_frozen_evidence_after_candidate_promotion():
    from xgtest.ai.models import ActionResult
    candidate_id = "QUERY.JOIN.ABCDEF12"
    job = SimpleNamespace(state="COMPLETED", action_results=[
        ActionResult(action="module.regression", status="PASS"),
    ], strategy_completion={
        "schema_version": "1", "candidate_scope_ids": [candidate_id],
        "generated_cases_valid": True, "regression_pass": True,
        "no_blocking_failure": True, "budget_or_no_gap": True, "smoke_complete": True,
    })
    module = SimpleNamespace(regression_valid=lambda result: result.status == "PASS")
    candidates = SimpleNamespace(readiness=lambda *_: (_ for _ in ()).throw(AssertionError("promotion removed candidate")))

    completion = MissionService.smoke_completion(
        "SMOKE", job, module, candidates,
        {"budget": 30, "generated_total": 30, "remaining_budget": 0, "stalled": False},
    )

    assert completion["smoke_complete"] is True
    assert completion["strategy_completion_frozen"] is True


def test_smoke_completion_ignores_superseded_blocked_action_results():
    from xgtest.ai.models import ActionResult
    candidate_id = "QUERY.JOIN.ABCDEF12"
    job = SimpleNamespace(state="WAITING_APPROVAL", action_results=[
        ActionResult(action="candidate.generate", status="PASS", outputs={"candidate_ids": [candidate_id]}),
        ActionResult(action="module.regression", status="BLOCKED"),
        ActionResult(action="module.regression", status="PASS"),
    ])
    module = SimpleNamespace(
        regression_valid=lambda result: result.status == "PASS",
        inspect_coverage=lambda: SimpleNamespace(outputs={"active_missing": 20, "provisional_missing": 0}),
    )
    candidates = SimpleNamespace(readiness=lambda *_: [{
        "case_id": candidate_id, "static_valid": True, "mutation_valid": True,
        "trial_verified": True, "technical_review_accepted": True,
    }])

    completion = MissionService.smoke_completion(
        "SMOKE", job, module, candidates,
        {"budget": 30, "generated_total": 1, "remaining_budget": 29, "stalled": False},
    )

    assert completion["no_blocking_failure"] is True
    assert completion["smoke_complete"] is True


def test_ai_summary_reflects_recorded_explanation_and_failure(service):
    from xgtest.ai.models import ActionResult, FailureAnalysis
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    job_id = service.start(mission_id)["mission"]["job_id"]
    # A failure analysis is only recorded after a real blocked/failed result (Core invariant).
    controller = service.controller
    job = controller.store.load(job_id)
    blocked = ActionResult(action="project.preflight", status="BLOCKED", blockers=["DATABASE_NETWORK_UNREACHABLE"])
    with controller.store.lock(job_id):
        controller.store.save(job.model_copy(update={"state": "BLOCKED", "action_results": [blocked]}), "ACTION_FINISHED")
    controller.annotate(job_id, controller.store.load(job_id).revision, "本轮只做了环境预检，数据库不可达。",
        {"category": "RUNTIME_ENVIRONMENT", "failure_summary": "数据库端口连接超时",
         "likely_area": "目标数据库主机不可达", "recommended_action": "确认端口连通后 resume", "confidence": 0.9})
    summary = service.ai_summary(mission_id)
    assert summary["summary"] == "join: 本轮只做了环境预检，数据库不可达。"
    assert summary["failure_analysis"]["category"] == "RUNTIME_ENVIRONMENT"
    assert summary["failure_analysis"]["confidence"] == 0.9
    # Presentation is a copy of the recorded artifact; it does not alter the job.
    stored = controller.store.load(job_id)
    assert stored.failure_analysis == FailureAnalysis.model_validate(
        {key: value for key, value in summary["failure_analysis"].items() if key != "feature"}
    )


def test_filter_mission_starts_a_job_scoped_to_filter(service):
    created = service.create({**DEFINITION, "features": ["filter"]})
    mission_id = created["mission"]["mission_id"]
    assert created["requested_scope"] == ["filter"] and created["executed_scope"] == []
    started = service.start(mission_id)
    job_id = started["mission"]["job_id"]
    job = service.controller.store.load(job_id)
    # The intent stays query.full_test, but the feature selects the job scope.
    assert job.intent.intent == "query.full_test" and job.intent.features == ["filter"]
    assert service.controller.services(job_id)[0].ctx.scope.feature == "filter"
    # The JOIN default is untouched: a default job still scopes to join.
    join_job = service.controller.create("default", {"intent": "query.status"})["job_id"]
    assert service.controller.services(join_job)[0].ctx.scope.feature == "join"


def test_db_worker_resolves_and_rejects_mismatched_feature_scope(service):
    from xgtest.application.db_worker import _request_scope
    job = service.controller.create("filter worker", {"intent": "query.full_test", "features": ["filter"]})
    request = {"job_id": job["job_id"], "feature": "filter", "model_id": "query.filter",
               "scope_id": "query.filter.review"}
    loaded, plugin, scope = _request_scope(service.root, request)
    assert loaded.job_id == job["job_id"] and plugin.scope.feature == "filter"
    assert scope.feature == "filter" and scope.model_id == "query.filter"
    with pytest.raises(ValueError, match="DB_REQUEST_SCOPE_MISMATCH"):
        _request_scope(service.root, {**request, "scope_id": "query.join.review"})
    with pytest.raises(ValueError, match="DB_REQUEST_JOB_FEATURE_MISMATCH"):
        _request_scope(service.root, {**request, "feature": "join", "model_id": "query.join",
                                      "scope_id": "query.join.review"})


def test_db_worker_request_binds_job_and_execution_directory(service):
    from xgtest.application.db_worker import WorkerRequest, validate_request_path
    job_id, execution_id = "a" * 32, "b" * 32
    directory = service.root / "artifacts/jobs" / job_id / "executions" / execution_id
    payload = {"operation": "preflight", "case_id": None, "job_id": job_id,
               "execution_id": execution_id, "feature": "join", "model_id": "query.join",
               "scope_id": "query.join.review", "profile": "profile.json",
               "directory": directory.relative_to(service.root).as_posix()}
    request = WorkerRequest.model_validate(payload)
    assert validate_request_path(service.root, directory / "request.json", request) == directory
    with pytest.raises(ValueError, match="DB_REQUEST_PATH_INVALID"):
        validate_request_path(service.root, directory.parent / ("c" * 32) / "request.json", request)
    with pytest.raises(ValueError, match="DB_REQUEST_PATH_INVALID"):
        validate_request_path(service.root, directory / "request.json",
                              request.model_copy(update={"job_id": "c" * 32}))
    with pytest.raises(ValueError, match="DB_REQUEST_CASE_INVALID"):
        WorkerRequest.model_validate({**payload, "operation": "trial"})


def test_aggregate_mission_starts_a_job_scoped_to_aggregate(service):
    created = service.create({**DEFINITION, "features": ["aggregate"]})
    mission_id = created["mission"]["mission_id"]
    assert created["requested_scope"] == ["aggregate"] and created["executed_scope"] == []
    job_id = service.start(mission_id)["mission"]["job_id"]
    assert service.controller.store.load(job_id).intent.features == ["aggregate"]
    assert service.controller.services(job_id)[0].ctx.scope.feature == "aggregate"


def test_subquery_mission_starts_a_job_scoped_to_subquery(service):
    created = service.create({**DEFINITION, "features": ["subquery"]})
    mission_id = created["mission"]["mission_id"]
    assert created["requested_scope"] == ["subquery"] and created["executed_scope"] == []
    job_id = service.start(mission_id)["mission"]["job_id"]
    assert service.controller.store.load(job_id).intent.features == ["subquery"]
    assert service.controller.services(job_id)[0].ctx.scope.feature == "subquery"


def test_sort_limit_mission_starts_a_job_scoped_to_sort_limit(service):
    created = service.create({**DEFINITION, "features": ["sort_limit"]})
    job_id = service.start(created["mission"]["mission_id"])["mission"]["job_id"]
    assert service.controller.store.load(job_id).intent.features == ["sort_limit"]
    assert service.controller.services(job_id)[0].ctx.scope.feature == "sort_limit"


def test_multi_feature_mission_creates_one_child_job_per_feature(service):
    mission = service.create({**DEFINITION, "features": ["filter", "aggregate", "subquery"]})
    started = service.start(mission["mission"]["mission_id"])
    children = started["feature_jobs"]
    assert {item["feature"] for item in children} == {"filter", "aggregate", "subquery"}
    assert len({item["job_id"] for item in children}) == 3
    for child in children:
        job = service.controller.store.load(child["job_id"])
        assert job.intent.mission_id == mission["mission"]["mission_id"]
        assert job.intent.features == [child["feature"]]
        assert service.controller.services(child["job_id"])[0].ctx.scope.feature == child["feature"]


def test_multi_feature_mission_exposes_approval_evidence_by_feature(service):
    mission = service.create({**DEFINITION, "features": ["filter", "aggregate"]})
    view = service.start(mission["mission"]["mission_id"])
    approvals = view["approval_review"]["approval_reviews_by_feature"]
    assert set(approvals) == {"filter", "aggregate"}
    assert all(item["status"] == "NOT_READY" for item in approvals.values())
    assert "manifest_id" not in view["approval_review"]


def test_retry_supersedes_old_attempt_for_resume_and_execute(service):
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    first = service.start(mission_id)["feature_jobs"][0]
    old = service.controller.store.load(first["job_id"])
    with service.controller.store.lock(old.job_id):
        old = service.controller.store.save(old.model_copy(update={"state": "BLOCKED"}), "ACTION_FINISHED")
    retried = service.retry_feature(mission_id, "join")
    latest = next(item for item in retried["feature_jobs"] if item["is_latest"])
    assert latest["attempt"] == 2 and latest["job_id"] != old.job_id
    old_status = service.controller.status(old.job_id)
    assert "MISSION_CHILD_ATTEMPT_SUPERSEDED" in old_status["blockers"]
    assert old_status["eligible_actions"] == []
    with pytest.raises(ValueError, match="MISSION_CHILD_ATTEMPT_SUPERSEDED"):
        service.controller.resume(old.job_id, old.revision)
    with pytest.raises(ValueError, match="MISSION_CHILD_ATTEMPT_SUPERSEDED"):
        service.controller.execute(old.job_id, {"request_id": "old-attempt", "expected_revision": old.revision,
                                                "action": {"action": "project.inspect", "reason": "检查当前项目状态"}})


def test_parent_mission_remains_running_until_every_latest_child_completes(service):
    mission_id = service.create({**DEFINITION, "features": ["filter", "aggregate"]})["mission"]["mission_id"]
    started = service.start(mission_id)
    first, second = [service.controller.store.load(item["job_id"]) for item in started["feature_jobs"]]
    with service.controller.store.lock(first.job_id):
        service.controller.store.save(first.model_copy(update={"state": "COMPLETED"}), "FINISHED")
    assert service.view(mission_id)["state"] == "RUNNING"
    with service.controller.store.lock(second.job_id):
        service.controller.store.save(second.model_copy(update={"state": "COMPLETED"}), "FINISHED")
    assert service.view(mission_id)["state"] == "COMPLETED"


def test_multi_feature_summary_aggregates_latest_child_counts(service):
    from xgtest.ai.models import ActionResult
    mission_id = service.create({**DEFINITION, "features": ["filter", "aggregate"]})["mission"]["mission_id"]
    started = service.start(mission_id)
    for index, child in enumerate(started["feature_jobs"], start=1):
        job = service.controller.store.load(child["job_id"])
        regression = ActionResult(action="module.regression", status="PASS",
            outputs={"case_count": index * 10, "sql_count": index * 25,
                     "failures": [{}] * (index - 1)})
        with service.controller.store.lock(job.job_id):
            service.controller.store.save(job.model_copy(update={"action_results": [regression]}), "ACTION_FINISHED")
    summary = service.view(mission_id)["feature_summary"]
    assert summary["case_count"] == 30
    assert summary["sql_count"] == 75
    assert summary["failure_count"] == 1


def test_exploration_briefing_classifies_gaps_and_stays_advisory():
    from xgtest.product.exploration import brief, classify_risk, gap_by_risk
    assert classify_risk({"null_side": "both"}) == ["null"]
    assert classify_risk({"datatype": "date"}) == ["type_conversion"]
    assert classify_risk({"join_type": "left"}) == ["structure"]
    coverage = {"required": 10, "active_covered": 4, "active_missing": 6, "missing_requirements": [
        {"selections": {"null_side": "both", "datatype": "date"}},
        {"selections": {"datatype": "date", "interaction": "where"}},
    ]}
    b = brief(coverage, [{"case_id": "C.1", "status": "FAIL", "failure_type": "DATABASE_ERROR"}], 2)
    assert b["coverage_ratio"] == 0.4 and b["exploration_rounds"] == 2
    assert b["advisory_only"] is True and b["does_not_change_core"] is True
    assert {item["risk"] for item in b["risk_areas"]} >= {"null", "type_conversion"}
    kinds = {item["kind"] for item in b["suggestions"]}
    assert "coverage" in kinds and "failure" in kinds
    # A complete scope yields an explicit "nothing to explore" suggestion, not a fabricated gap.
    done = brief({"required": 3, "active_covered": 3, "active_missing": 0, "missing_requirements": []}, [], 0)
    assert done["suggestions"][0]["kind"] == "complete"
    assert gap_by_risk([{"selections": {"null_side": "both"}}])[0]["risk"] == "null"


def test_exploration_before_a_job_is_empty_but_honest(service):
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    # No job yet: there is no Core coverage to read, so the briefing is empty and says so.
    empty = service.exploration(mission_id)
    assert empty["required"] == 0 and empty["missing"] is None and empty["exploration_rounds"] == 0
    assert empty["advisory_only"] is True
    assert empty["suggestions"][0]["kind"] == "unavailable"


@pytest.mark.parametrize("failure_point", ["before_create", "after_create"])
def test_start_recovers_pending_child_without_duplicate(service, monkeypatch, failure_point):
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    original = service._create_feature_job
    def interrupted(mission, feature, job_id):
        if failure_point == "after_create":
            original(mission, feature, job_id)
        raise RuntimeError("simulated interruption")
    monkeypatch.setattr(service, "_create_feature_job", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        service.start(mission_id)
    pending = service.store.load(mission_id).pending_child
    assert pending is not None
    monkeypatch.setattr(service, "_create_feature_job", original)
    view = service.start(mission_id)
    assert [item["job_id"] for item in view["feature_jobs"]] == [pending.job_id]
    assert service.store.load(mission_id).pending_child is None


def test_retry_recovers_pending_child(service, monkeypatch):
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    old_id = service.start(mission_id)["feature_jobs"][0]["job_id"]
    job = service.controller.store.load(old_id)
    with service.controller.store.lock(old_id):
        service.controller.store.save(job.model_copy(update={"state": "BLOCKED"}), "PAUSED")
    original = service._create_feature_job
    def interrupted(mission, feature, job_id):
        original(mission, feature, job_id)
        raise RuntimeError("simulated interruption")
    monkeypatch.setattr(service, "_create_feature_job", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        service.retry_feature(mission_id, "join")
    pending = service.store.load(mission_id).pending_child
    assert "MISSION_CHILD_CREATION_PENDING" in service.controller.status(old_id)["blockers"]
    monkeypatch.setattr(service, "_create_feature_job", original)
    view = service.retry_feature(mission_id, "join")
    assert [item["job_id"] for item in view["feature_jobs"]] == [old_id, pending.job_id]
    assert service.store.load(mission_id).pending_child is None


def test_mission_start_requires_ready(service):
    mission_id = service.create(DEFINITION)["mission"]["mission_id"]
    service.start(mission_id)
    with pytest.raises(ValueError, match="MISSION_NOT_READY"):
        service.start(mission_id)


def test_mission_cannot_bypass_single_mutable_job_policy(service):
    service.start(service.create(DEFINITION)["mission"]["mission_id"])
    second = service.create({**DEFINITION, "name": "第二个任务"})["mission"]["mission_id"]
    # A second full_test is refused by the same durable-job policy, not by the product layer.
    with pytest.raises(ValueError, match="MUTABLE_JOB_ALREADY_EXISTS"):
        service.start(second)


def test_missions_web_api_create_list_get_start(tmp_path):
    from fastapi.testclient import TestClient
    from xgtest.web.app import create_app
    client = TestClient(create_app(SimpleNamespace(project_root=tmp_path)))
    created = client.post("/api/missions", json=DEFINITION)
    assert created.status_code == 200, created.text
    mission_id = created.json()["mission"]["mission_id"]
    assert client.get("/api/missions").json()["items"][0]["mission_id"] == mission_id
    assert client.get(f"/api/missions/{mission_id}").json()["state"] == "READY"
    assert client.post(f"/api/missions/{mission_id}/start").json()["state"] == "RUNNING"
    assert client.get("/api/missions/invalid").status_code == 400
    assert client.post("/api/missions", json={**DEFINITION, "features": ["window"]}).status_code == 400


def test_scope_matrix_separates_requirement_case_and_execution_counts():
    from xgtest.web.service import QueryReadService
    matrix = QueryReadService.from_environment().scope_matrix("pairwise")
    totals = matrix["totals"]
    # Same Core numbers as coverage(): the product view must not recompute them.
    coverage = QueryReadService.from_environment().coverage("pairwise")
    assert totals["requirements"] == coverage["required"]
    assert totals["covered"] == coverage["active_covered"]
    assert totals["missing"] == coverage["active_missing"]
    # Requirement, case and execution counts are distinct scales and must not be conflated.
    assert totals["cases"] < totals["requirements"]
    assert totals["executions"] >= totals["cases"]
    assert set(matrix["count_semantics"]) == {"requirements", "cases", "executions"}
    assert matrix["rows"] and all(row["status"] in {"covered", "partial", "missing"} for row in matrix["rows"])
    # Row coverage never exceeds its requirements, and a fully covered row is marked covered.
    assert all(0 <= row["covered"] <= row["required"] for row in matrix["rows"])
    # Tested / untested scope partitions the modelled space: a value is in exactly one side.
    tested_keys = {(item["dimension"], item["value"]) for item in matrix["tested_scope"]}
    untested_keys = {(item["dimension"], item["value"]) for item in matrix["untested_scope"]}
    assert not (tested_keys & untested_keys)
    assert tested_keys | untested_keys == {(row["dimension"], row["value"]) for row in matrix["rows"]}
    assert all(item["label"] for item in (*matrix["tested_scope"], *matrix["untested_scope"]))
    # The verdict keeps "defined scope" and "module" separate so PASS is never misread.
    assert set(matrix["scope_verdict"]) == {"defined_scope", "module"}
    assert matrix["scope_verdict"]["module"] == "模块全量：未完整（MODULE_FULL_INCOMPLETE）"
    with pytest.raises(ValueError, match="COVERAGE_STRATEGY_UNSUPPORTED"):
        QueryReadService.from_environment().scope_matrix("nope")


def test_scope_matrix_is_exposed_over_http():
    from fastapi.testclient import TestClient
    from xgtest.web.app import create_app
    client = TestClient(create_app())
    response = client.get("/api/scope-matrix?strategy=pairwise")
    assert response.status_code == 200
    body = response.json()
    assert set(body["totals"]) == {"requirements", "covered", "missing", "cases", "executions"}
    assert body["strategy"] == "pairwise"
    assert client.get("/api/scope-matrix?strategy=nope").status_code == 400


def test_case_origin_explains_why_and_where_a_case_came_from():
    from xgtest.web.service import QueryReadService
    service = QueryReadService.from_environment()
    items = service.list_candidates()["items"]
    if not items:
        pytest.skip("no candidates in the active workspace")
    # The list leads with the semantic path and a source label, not a bare id.
    assert all(item["path_summary"] and item["source_label"] in {"AI 生成", "人工定义"} for item in items)
    detail = service.get_candidate(items[0]["case_id"])
    origin = detail["origin"]
    assert origin["reason"] and origin["source"]
    assert origin["path"] and all(step["label"] and step["dimension"] for step in origin["path"])
    # A template-generated case must expose its provenance and be labelled as AI generated.
    if origin["source_detail"]:
        assert origin["source"] == "AI 生成"
        assert {"generator", "template_id", "strategy"} <= set(origin["source_detail"])


def test_job_logic_identity_is_narrower_than_ui_and_covers_workflow():
    from xgtest.core.contract_set import build_contract_descriptor
    with __import__("tempfile").TemporaryDirectory() as temporary:
        root = Path(temporary)
        for relative, content in {
            "webui/src/views/JobDetailView.vue": "display = 1\n",
            "src/xgtest/web/app.py": "route = 1\n",
            "src/xgtest/product/contracts.py": "mission = 1\n",
            "src/xgtest/generator/package.py": "gate = 1\n",
            "src/xgtest/ai/controller.py": "loop = 1\n",
        }.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        baseline = build_contract_descriptor(root)
        (root / "webui/src/views/JobDetailView.vue").write_text("display = 2\n")
        (root / "src/xgtest/web/app.py").write_text("route = 2\n")
        after_ui = build_contract_descriptor(root)
        # Display-only changes must not touch job logic, but do move the broad control plane.
        assert after_ui["layers"]["mission_logic"]["id"] == baseline["layers"]["mission_logic"]["id"]
        assert after_ui["layers"]["control_plane"]["id"] != baseline["layers"]["control_plane"]["id"]
        (root / "src/xgtest/product/contracts.py").write_text("mission = 2\n")
        (root / "src/xgtest/generator/package.py").write_text("gate = 2\n")
        after_logic = build_contract_descriptor(root)
        # Workflow changes (product layer and governance) must move job logic.
        assert after_logic["layers"]["mission_logic"]["id"] != baseline["layers"]["mission_logic"]["id"]


def test_job_identity_tracks_workflow_but_preserves_legacy(service):
    root = service.root
    ui = root / "webui/src/view.vue"
    workflow = root / "src/xgtest/product/workflow.py"
    ui.parent.mkdir(parents=True)
    workflow.parent.mkdir(parents=True)
    ui.write_text("one", encoding="utf-8")
    workflow.write_text("one", encoding="utf-8")
    job_id = service.controller.create("status", {"intent": "query.status"})["job_id"]
    job = service.controller.store.load(job_id)
    legacy = job.model_copy(update={"mission_logic_layer_id": None})
    ui.write_text("two", encoding="utf-8")
    assert service.controller.identity_error(job) is None
    assert service.controller.identity_error(legacy) == "JOB_CONTROL_PLANE_CHANGED"
    workflow.write_text("two", encoding="utf-8")
    assert service.controller.status(job_id)["state"] == "BLOCKED"
    with pytest.raises(ValueError, match="JOB_MISSION_LOGIC_CHANGED"):
        service.controller.resume(job_id, job.revision)


MANIFEST_ROOT = Path(__file__).resolve().parents[1]


def _repo_capabilities():
    from xgtest.product.capabilities import load_module_capabilities
    return load_module_capabilities(MANIFEST_ROOT)


def test_missing_manifest_reports_unknown_scope(service):
    """A repository without a manifest must not look like a complete module."""
    created = service.create(DEFINITION)
    view = service.view(created["mission"]["mission_id"])
    assert view["module_scope"]["manifest_status"] == "INVALID"
    assert view["completeness_note"] == "MODULE_SCOPE_UNKNOWN"


def test_mission_scope_comes_from_the_capability_manifest(service, monkeypatch):
    from xgtest.product import mission_service
    capabilities = _repo_capabilities()
    monkeypatch.setattr(mission_service, "load_module_capabilities", lambda root, module: capabilities)
    created = service.create({**DEFINITION, "features": ["join", "filter"]})
    view = service.view(created["mission"]["mission_id"])
    assert view["scope_classes"]["testable"] == ["join", "filter"]
    assert view["scope_classes"]["excluded"] == ["concurrency", "performance"]
    assert view["module_scope"]["required"] == ["join", "filter", "aggregate", "subquery", "sort_limit"]
    assert view["module_scope"]["capability_complete"] is True
    assert view["unmodelled_scope"] == []
    # Nothing has run yet: capability is complete, coverage is not, so the module is not.
    assert view["completeness_note"] == "MODULE_FULL_INCOMPLETE"
    assert view["coverage_by_strategy"]["pairwise"]["status"] == "NOT_COMPUTED"


def test_required_unmodelled_feature_keeps_the_module_incomplete(service, monkeypatch):
    from xgtest.product import mission_service
    capabilities = _repo_capabilities()
    items = [item.model_copy(update={"availability": "not_modelled", "model": None, "template": None,
                                     "strategies": [], "reason": "synthetic"}) if item.id == "join" else item
             for item in capabilities.items]
    monkeypatch.setattr(mission_service, "load_module_capabilities",
                        lambda root, module: capabilities.model_copy(update={"items": items}))
    created = service.create(DEFINITION)
    view = service.view(created["mission"]["mission_id"])
    assert view["unmodelled_scope"] == ["join"]
    assert view["scope_classes"]["testable"] == []
    assert view["scope_classes"]["unmodelled"] == ["join"]
    assert view["module_scope"]["capability_complete"] is False
    assert view["completeness_note"] == "MODULE_FULL_INCOMPLETE"


def test_full_strategy_does_not_reuse_the_pairwise_denominator(service, monkeypatch):
    from xgtest.product import mission_service
    capabilities = _repo_capabilities()
    monkeypatch.setattr(mission_service, "load_module_capabilities", lambda root, module: capabilities)
    created = service.create({**DEFINITION, "strategy": "FULL"})
    view = service.view(created["mission"]["mission_id"])
    assert view["execution_policy"]["coverage_strategy"] == "all_values"
    assert "all_values" in view["coverage_by_strategy"]["pairwise"]["reason"]
    assert view["generation_progress"]["pairwise_complete"] is False
    assert view["generation_progress"]["strategy_complete"] is False


def _achieved_feature_view(feature: str, **overrides) -> dict:
    view = {"feature": feature, "attempt": 1, "job_id": f"{feature:0<32}"[:32], "state": "COMPLETED",
            "mission_state": "COMPLETED", "is_latest": True, "candidate_count": 1,
            "generated_candidate_count": 1, "case_count": 1, "sql_count": 1, "failure_count": 0,
            "coverage": {"status": "PASS", "active_missing": 0}, "approval_status": "READY",
            "approval_review": {}, "ai_findings_count": 0, "blockers": []}
    view.update(overrides)
    return view


def test_join_only_mission_reports_join_achieved_but_module_incomplete(service, monkeypatch):
    """A covered JOIN proves JOIN, never the Query module.

    This is the roadmap stage-1 acceptance point: `仅选择 JOIN 时可以报告 JOIN 达标，
    Query 全模块仍按实际未完成能力展示`.
    """
    from xgtest.product import mission_service
    monkeypatch.setattr(mission_service, "load_module_capabilities",
                        lambda root, module: _repo_capabilities())
    monkeypatch.setattr(service, "_feature_job_views", lambda mission: [_achieved_feature_view("join")])
    created = service.create(DEFINITION)
    view = service.view(created["mission"]["mission_id"])
    assert view["coverage_by_strategy"]["pairwise"]["status"] == "ACHIEVED"
    assert view["generation_progress"]["strategy_complete"] is True
    assert view["module_scope"]["coverage"]["status"] == "NOT_ACHIEVED"
    assert view["module_scope"]["coverage"]["missing"] == ["filter", "aggregate", "subquery", "sort_limit"]
    assert view["module_scope"]["coverage"]["not_run_in_this_mission"] == ["filter", "aggregate", "subquery", "sort_limit"]
    assert view["generation_progress"]["module_complete"] is False
    assert view["completeness_note"] == "MODULE_FULL_INCOMPLETE"


def test_selected_feature_without_coverage_remains_in_missing(service, monkeypatch):
    from xgtest.product import mission_service
    monkeypatch.setattr(mission_service, "load_module_capabilities", lambda root, module: _repo_capabilities())
    monkeypatch.setattr(service, "_feature_job_views", lambda mission: [_achieved_feature_view("join")])
    mission_id = service.create({**DEFINITION, "features": ["join", "filter"]})["mission"]["mission_id"]
    coverage = service.view(mission_id)["coverage_by_strategy"]["pairwise"]
    assert coverage["status"] == "NOT_ACHIEVED"
    assert coverage["missing"] == ["filter"]


def test_module_is_complete_only_when_every_required_feature_is_covered(service, monkeypatch):
    from xgtest.product import mission_service
    monkeypatch.setattr(mission_service, "load_module_capabilities",
                        lambda root, module: _repo_capabilities())
    required = ["join", "filter", "aggregate", "subquery", "sort_limit"]
    monkeypatch.setattr(service, "_feature_job_views",
                        lambda mission: [_achieved_feature_view(feature) for feature in required])
    created = service.create({**DEFINITION, "features": required})
    view = service.view(created["mission"]["mission_id"])
    assert view["module_scope"]["coverage"]["status"] == "ACHIEVED"
    assert view["module_scope"]["coverage"]["missing"] == []
    assert view["generation_progress"]["module_complete"] is True
    assert view["completeness_note"] == "MODULE_FULL_COMPLETE"


def test_a_requested_feature_missing_from_the_manifest_cannot_leave_the_denominator(service, monkeypatch):
    from xgtest.product import mission_service
    capabilities = _repo_capabilities()
    items = [item for item in capabilities.items if item.id != "filter"]
    monkeypatch.setattr(mission_service, "load_module_capabilities",
                        lambda root, module: capabilities.model_copy(update={"items": items}))
    monkeypatch.setattr(service, "_feature_job_views", lambda mission: [_achieved_feature_view("join")])
    created = service.create({**DEFINITION, "features": ["join", "filter"]})
    view = service.view(created["mission"]["mission_id"])
    assert view["scope_classes"]["unknown"] == ["filter"]
    assert view["coverage_by_strategy"]["pairwise"]["status"] == "NOT_ACHIEVED"
    assert "filter" in view["coverage_by_strategy"]["pairwise"]["missing"]


def test_mcp_exposes_the_same_mission_view_fields(service, monkeypatch):
    """The Agent adapter must read the same scope/completeness fields as the web API."""
    pytest.importorskip("mcp")
    from xgtest.ai import mcp_server
    monkeypatch.setattr(mcp_server, "missions", service)
    created = service.create(DEFINITION)
    view = mcp_server.inspect_mission(created["mission"]["mission_id"])
    assert {"scope_classes", "module_scope", "coverage_by_strategy", "completeness_note"} <= set(view)
    assert view["completeness_note"] == "MODULE_SCOPE_UNKNOWN"  # no manifest under tmp_path
