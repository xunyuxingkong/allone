"""Trusted local/WSL bridge for existing Xugu operations; no model-written SQL."""
import json
import sys
import socket
from pathlib import Path
from typing import Literal
from pydantic import Field, model_validator
from xgtest.core.model_base import StrictModel
from xgtest.core.canonical import xgmj1_sha256
from xgtest.adapter.xugu import XuguConnectionConfig
from xgtest.core.contract_set import build_contract_descriptor
from xgtest.generator.lifecycle import validate_candidate_mutations, record_candidate_mutation_evidence, trial_candidate
from xgtest.generator.scope import resolve_scope
from xgtest.query.runner import run_query_cases
from xgtest.runtime.profile import load_profile, validate_profile, observe_database_build
from xgtest.application.worker_results import safe_worker_error, failure_projection


class WorkerRequest(StrictModel):
    operation: Literal["preflight", "regression", "mutation", "trial"]
    case_id: str | None = None
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    execution_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    feature: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    profile: str = Field(min_length=1)
    directory: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_operation_case(self):
        if (self.operation in {"mutation", "trial"}) != (self.case_id is not None):
            raise ValueError("DB_REQUEST_CASE_INVALID")
        return self


def validate_request_path(root: Path, path: Path, request: WorkerRequest) -> Path:
    root = root.resolve()
    expected = (root / "artifacts" / "jobs" / request.job_id / "executions" / request.execution_id).resolve()
    jobs_root = (root / "artifacts" / "jobs").resolve()
    if (not expected.is_relative_to(jobs_root) or path.resolve() != expected / "request.json"
            or (root / request.directory).resolve() != expected):
        raise ValueError("DB_REQUEST_PATH_INVALID")
    return expected


def _request_scope(root: Path, request: dict):
    from xgtest.ai.store import JobStore
    from xgtest.generator.plugins import FEATURE_PLUGINS

    job_id = request.get("job_id")
    feature = request.get("feature")
    model_id = request.get("model_id")
    scope_id = request.get("scope_id")
    if not all(isinstance(value, str) and value for value in (job_id, feature, model_id, scope_id)):
        raise ValueError("DB_REQUEST_SCOPE_REQUIRED")
    job = JobStore(root / "artifacts/jobs").load(job_id)
    if job.job_id != job_id:
        raise ValueError("DB_REQUEST_JOB_FEATURE_MISMATCH")
    if job.intent.intent == "module.discover_and_design":
        if job.intent.features and feature not in job.intent.features:
            raise ValueError("DB_REQUEST_JOB_FEATURE_MISMATCH")
        return job, None, None
    if job.intent.features != [feature]:
        raise ValueError("DB_REQUEST_JOB_FEATURE_MISMATCH")
    plugin = FEATURE_PLUGINS.for_model(model_id)
    if plugin.scope.feature != feature or plugin.scope.scope_id != scope_id:
        raise ValueError("DB_REQUEST_SCOPE_MISMATCH")
    scope = resolve_scope(manifest={"scope": scope_id})
    if scope.model_id != model_id:
        raise ValueError("DB_REQUEST_MODEL_MISMATCH")
    if job.intent.strategy == "FULL":
        scope = scope.model_copy(update={"coverage_strategy": "all_values"})
    return job, plugin, scope


def _candidate_for_request(root: Path, request: dict, job, plugin, scope):
    import re
    from xgtest.generator.plugins import FEATURE_PLUGINS
    from xgtest.query.loader import load_query_case

    case_id = request.get("case_id", "")
    if case_id not in job.candidate_scope_ids:
        raise ValueError("DB_REQUEST_CANDIDATE_OUTSIDE_JOB_SCOPE")
    if plugin is None or scope is None:
        module = job.intent.module
        feature = request["feature"]
        candidate_root = (root / "candidates" / module / feature).resolve()
        path = (candidate_root / f"{case_id}.yaml").resolve()
        if not path.is_relative_to(candidate_root):
            raise ValueError("CANDIDATE_PATH_INVALID")
        case = load_query_case(path)
        if case.metadata.id != case_id or case.generation is None or case.generation.source_kind != "agent_design":
            raise ValueError("DB_REQUEST_CANDIDATE_PROVENANCE_INVALID")
        if case.metadata.module != module or case.metadata.feature.value != feature:
            raise ValueError("DB_REQUEST_CASE_FEATURE_MISMATCH")
        return path, None
    if not re.fullmatch(rf"{re.escape(plugin.id_prefix)}\.[A-Z0-9]+", case_id):
        raise ValueError("DB_REQUEST_CASE_FEATURE_MISMATCH")
    path = (scope.path(root, "candidate_root") / f"{case_id}.yaml").resolve()
    if not path.is_relative_to(scope.path(root, "candidate_root")):
        raise ValueError("CANDIDATE_PATH_INVALID")
    case = load_query_case(path)
    model = scope.load_model(root)
    if case.metadata.id != case_id or case.generation is None:
        raise ValueError("DB_REQUEST_CANDIDATE_PROVENANCE_INVALID")
    if (case.generation.model_id != model.model_id or case.generation.model_version != model.model_version
        or case.generation.template_id != plugin.template_id
        or case.generation.template_version != plugin.template_version
        or any(claim.model_id != model.model_id or claim.model_version != model.model_version for claim in case.coverage)):
        raise ValueError("DB_REQUEST_CANDIDATE_MODEL_MISMATCH")
    if FEATURE_PLUGINS.for_case(case).model_id != model.model_id:
        raise ValueError("DB_REQUEST_CANDIDATE_FEATURE_MISMATCH")
    return path, model


def execute(root: Path, request: dict) -> dict:
    job, plugin, scope = _request_scope(root, request)
    operation = request["operation"]
    candidate = model = None
    if operation in {"mutation", "trial"}:
        candidate, model = _candidate_for_request(root, request, job, plugin, scope)
    import xgcondb
    config = XuguConnectionConfig.from_environment()
    profile_path = (root / request["profile"]).resolve()
    directory = (root / request["directory"]).resolve()
    if not directory.is_relative_to((root / "artifacts/jobs").resolve()) or not profile_path.is_relative_to(root):
        raise ValueError("DB_REQUEST_PATH_INVALID")
    directory.mkdir(parents=True, exist_ok=True)
    profile = load_profile(profile_path)
    validate_profile(profile, host=config.host, database=config.database, driver_version=tuple(xgcondb.version_info),
                     contract_set_id=build_contract_descriptor(root)["contract_set_id"])
    try:
        with socket.create_connection((config.host, int(config.port)), timeout=5):
            pass
    except OSError:
        return {"status": "BLOCKED", "error": "DATABASE_NETWORK_UNREACHABLE"}
    if operation == "preflight":
        observation = observe_database_build(config, profile)
        (directory / "database-build.json").write_text(json.dumps(observation, indent=2), encoding="utf-8")
        return {"status": "PASS", "observation": observation}
    if operation == "regression":
        before = observe_database_build(config, profile)
        report = run_query_cases(config, scope.path(root, "active_suite_root"), directory / "regression.json", runtime_profile=profile)
        after = observe_database_build(config, profile)
        (directory / "regression-build.json").write_text(json.dumps({"before": before, "after": after}, indent=2), encoding="utf-8")
        return {"status": report["status"], "case_count": len(report["cases"]),
                "sql_count": sum(len(case.get("steps", [])) for case in report["cases"]),
                "failures": failure_projection(report, (directory / "regression.json").relative_to(root).as_posix())}
    if operation == "mutation":
        checks = validate_candidate_mutations(candidate, model, config, profile)
        if any(check["status"] not in {"KILLED", "NOT_APPLICABLE"} for check in checks):
            return {"status": "FAIL", "checks": [{key: value for key, value in check.items() if key != "execution"} for check in checks]}
        evidence = record_candidate_mutation_evidence(candidate, checks, root / "artifacts/mutations", profile)
        return {"status": "PASS", "checks": [{key: value for key, value in check.items() if key != "execution"} for check in checks], "evidence": evidence}
    if operation == "trial":
        return {**trial_candidate(candidate, model, config, root / "artifacts/trial-runs", runtime_profile=profile), "status": "PASS"}
    raise ValueError("DB_OPERATION_UNSUPPORTED")


def main():
    root = Path(__file__).resolve().parents[3]
    path = (root / sys.argv[1]).resolve()
    if not path.is_relative_to((root / "artifacts/jobs").resolve()):
        raise ValueError("DB_REQUEST_PATH_INVALID")
    try:
        request = WorkerRequest.model_validate_json(path.read_bytes())
        validate_request_path(root, path, request)
        payload = request.model_dump(mode="json")
        result = execute(root, payload)
    except (ValueError, RuntimeError, ImportError, OSError) as error:
        result = safe_worker_error(error)
    except Exception as error:
        # DB-API driver exceptions need not inherit the standard runtime exceptions.
        result = safe_worker_error(error)
    if "request" in locals():
        result.update({"job_id": request.job_id, "execution_id": request.execution_id,
                       "request_hash": xgmj1_sha256(request.model_dump(mode="json"))})
    path.with_suffix(".result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
