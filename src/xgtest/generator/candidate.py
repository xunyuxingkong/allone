"""Coverage-gap driven deterministic JOIN candidate generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from xgtest.core.canonical import xgmj1_sha256
from xgtest.design.coverage import assignment_requirements, coverage_gap, valid_assignments
from xgtest.design.model import TestModel
from xgtest.design.signature import candidate_signature, coverage_signature, model_signature
from xgtest.generator.template import semantic_hash
from xgtest.query.loader import load_query_case


def _plugin(model: TestModel):
    from xgtest.generator.plugins import FEATURE_PLUGINS
    return FEATURE_PLUGINS.for_model(model.model_id)


def case_payload(model: TestModel, assignment: dict[str, str], strategy: str) -> dict[str, Any]:
    plugin = _plugin(model)
    rendered = plugin.render(model, assignment)
    signature = coverage_signature(model, assignment)
    input_hash = xgmj1_sha256({
        "model_hash": model_signature(model),
        "template_id": plugin.template_id,
        "template_version": plugin.template_version,
        "strategy": strategy,
        "assignment": assignment,
    })
    return {
        "metadata": {
            "id": plugin.expected_id(model, assignment),
            "title": f"Generated {plugin.scope.feature.upper()} {signature[:8]}",
            "module": "query",
            "feature": model.feature,
            "subfeature": model.subfeature,
            "level": "P1",
            "status": "generated",
            "timeout": "30s",
            "isolation": "session",
            "tags": [plugin.scope.feature, "generated"],
        },
        "coverage": [{
            "claim_id": f"{plugin.scope.feature}_{signature[:12]}",
            "model_id": model.model_id,
            "model_version": model.model_version,
            "assignment": dict(assignment),
            "assertion_refs": ["q1"],
        }],
        "generation": {
            "generator": plugin.generator_id,
            "generator_version": plugin.generator_version,
            "model_id": model.model_id,
            "model_version": model.model_version,
            "template_id": plugin.template_id,
            "template_version": plugin.template_version,
            "strategy": strategy,
            "seed": None,
            "input_hash": input_hash,
        },
        "oracle": {"kind": "known_result", "reference": f"{plugin.scope.feature}-template-v{plugin.template_version}"},
        "steps": [{
            "id": "q1",
            "kind": "query",
            **rendered,
        }],
    }


def _select_gap_assignments(
    model: TestModel,
    strategy: str,
    existing_cases: tuple[Any, ...],
    limit: int | None,
    excluded_case_ids: set[str] | None = None,
) -> tuple[dict[str, str], ...]:
    # Caller includes active coverage plus unpromoted candidates already
    # reserved by earlier generation rounds. This prevents repeat rounds from
    # creating redundant copies while keeping provisional cases out of formal
    # active coverage.
    claims = [claim for case in existing_cases for claim in case.coverage]
    gap = coverage_gap(model, claims, strategy)
    uncovered = {req.requirement_id for req in gap["missing_requirements"]}
    plugin = _plugin(model)
    excluded_case_ids = excluded_case_ids or set()
    candidates = []
    for assignment in valid_assignments(model):
        if plugin.expected_id(model, assignment) in excluded_case_ids:
            continue
        claims_for_assignment = assignment_requirements(model, assignment, strategy)
        gain = claims_for_assignment & uncovered
        if gain:
            candidates.append((assignment, gain))
    chosen: list[dict[str, str]] = []
    while uncovered and candidates and (limit is None or len(chosen) < limit):
        best = min(
            candidates,
            key=lambda pair: (-len(pair[1] & uncovered), tuple(sorted(pair[0].items()))),
        )
        if not best[1] & uncovered:
            break
        chosen.append(best[0])
        uncovered -= best[1]
        candidates = [pair for pair in candidates if pair[0] != best[0]]
    return tuple(chosen)


def generate_candidates(
    model: TestModel,
    strategy: str,
    existing_cases: tuple[Any, ...],
    output_dir: Path,
    *,
    limit: int | None = None,
    reserved_case_ids: set[str] | None = None,
) -> tuple[Path, ...]:
    if limit is not None and limit < 1:
        raise ValueError("GENERATOR_LIMIT_INVALID")
    # Resolve the plugin before creating any directory, so an unregistered model
    # fails closed without leaving artifacts behind.
    _plugin(model)
    output_dir.mkdir(parents=True, exist_ok=True)
    # A generation round must make forward progress. Existing candidates are
    # not treated as coverage, but their deterministic IDs are excluded so a
    # later round cannot return the same first batch indefinitely.
    candidate_paths = sorted(path for path in output_dir.glob("*.yaml") if path.is_file())
    reserved_cases = tuple(load_query_case(path) for path in candidate_paths
        if reserved_case_ids is None or path.stem in reserved_case_ids)
    # In Job-scoped mode, unowned deterministic candidates remain selectable
    # when they cover a gap; returning their existing paths adopts them into
    # this Job's selected set without counting unrelated files as coverage.
    excluded_case_ids = ({path.stem for path in candidate_paths}
        if reserved_case_ids is None else set(reserved_case_ids))
    generation_cases = (*existing_cases, *reserved_cases)
    written: list[Path] = []
    for assignment in _select_gap_assignments(model, strategy, generation_cases, limit, excluded_case_ids):
        payload = case_payload(model, assignment, strategy)
        path = output_dir / f"{payload['metadata']['id']}.yaml"
        if path.exists():
            existing = load_query_case(path)
            existing_payload = yaml.safe_load(path.read_text(encoding="utf-8"))
            if (
                existing.metadata.id != payload["metadata"]["id"]
                or existing.generation is None
                or existing.generation.input_hash != payload["generation"]["input_hash"]
                or semantic_hash(existing_payload) != semantic_hash(payload)
            ):
                raise ValueError(f"CANDIDATE_ID_CONTENT_CONFLICT: {path}")
            written.append(path)
            continue
        path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
        written.append(path)
    return tuple(written)


def static_validate_candidate(path: Path, model: TestModel | None = None) -> dict[str, Any]:
    case = load_query_case(path)
    if case.generation is not None and case.generation.source_kind == "agent_design":
        return static_validate_agent_candidate(path)
    if model is None:
        raise ValueError("CANDIDATE_MODEL_REQUIRED")
    plugin = _plugin(model)
    current_status = case.metadata.status.value
    if current_status not in {"generated", "draft", "review"}:
        raise ValueError("CANDIDATE_STATUS_INVALID: static validation expects generated status")
    if case.generation is None or case.oracle is None:
        raise ValueError("CANDIDATE_PROVENANCE_REQUIRED")
    if case.generation.strategy not in {"all_values", "pairwise"}:
        raise ValueError("CANDIDATE_STRATEGY_NOT_IMPLEMENTED")
    if (
        case.generation.generator != plugin.generator_id
        or case.generation.generator_version != plugin.generator_version
        or case.generation.template_id != plugin.template_id
        or case.generation.template_version != plugin.template_version
    ):
        raise ValueError("CANDIDATE_PROVENANCE_MISMATCH")
    if case.oracle.kind != "known_result" or case.oracle.reference != f"{plugin.scope.feature}-template-v{plugin.template_version}":
        raise ValueError("CANDIDATE_ORACLE_PROVENANCE_INVALID")
    if case.generation.model_id != model.model_id or case.generation.model_version != model.model_version:
        raise ValueError("CANDIDATE_MODEL_MISMATCH")
    if len(case.coverage) != 1:
        raise ValueError("CANDIDATE_COVERAGE_REQUIRED")
    claim = case.coverage[0]
    if claim.model_id != model.model_id or claim.model_version != model.model_version:
        raise ValueError("CANDIDATE_COVERAGE_MODEL_MISMATCH")
    from xgtest.design.constraint import validate_assignment

    validate_assignment(model, claim.assignment)
    expected_id = plugin.expected_id(model, claim.assignment)
    if case.metadata.id != expected_id:
        raise ValueError("CANDIDATE_ID_MISMATCH")
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    expected_step = {"id": "q1", "kind": "query", **plugin.render(model, claim.assignment)}
    if payload.get("steps") != [expected_step]:
        raise ValueError("CANDIDATE_COVERAGE_SQL_EXPECTED_MISMATCH")
    expected_input_hash = xgmj1_sha256({
        "model_hash": model_signature(model),
        "template_id": plugin.template_id,
        "template_version": plugin.template_version,
        "strategy": case.generation.strategy,
        "assignment": claim.assignment,
    })
    if case.generation.input_hash != expected_input_hash:
        raise ValueError("CANDIDATE_INPUT_HASH_MISMATCH")
    semantic = semantic_hash(payload)
    static_hash = xgmj1_sha256({"case_id": case.metadata.id, "semantic_hash": semantic, "assignment": claim.assignment})
    if current_status in {"draft", "review"}:
        if (
            case.validation_evidence is None
            or case.validation_evidence.semantic_hash != semantic
            or case.validation_evidence.static_validation_hash != static_hash
        ):
            raise ValueError("CANDIDATE_STATIC_EVIDENCE_STALE")
        return {"case_id": case.metadata.id, "status": current_status, "semantic_hash": semantic, "static_validation_hash": static_hash}
    payload["metadata"]["status"] = "draft"
    payload["validation_evidence"] = {"semantic_hash": semantic, "static_validation_hash": static_hash}
    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"case_id": case.metadata.id, "status": "draft", "semantic_hash": semantic, "static_validation_hash": static_hash}


_READ_ONLY_SQL_START = ("SELECT", "WITH")
_FORBIDDEN_SQL_TOKENS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE",
    "MERGE", "REPLACE", "GRANT", "REVOKE", "EXEC", "CALL", "COMMIT", "ROLLBACK",
)


def _assert_read_only_sql(sql: str) -> str:
    stripped = sql.strip()
    if not stripped:
        raise ValueError("AGENT_CANDIDATE_SQL_EMPTY")
    without_trailing = stripped.rstrip(";").strip()
    if ";" in without_trailing:
        raise ValueError("AGENT_CANDIDATE_MULTI_STATEMENT_UNSUPPORTED")
    upper = without_trailing.upper()
    if not any(upper.startswith(prefix) for prefix in _READ_ONLY_SQL_START):
        raise ValueError("AGENT_CANDIDATE_SQL_NOT_READ_ONLY")
    import re
    for keyword in _FORBIDDEN_SQL_TOKENS:
        if re.search(rf"\b{keyword}\b", upper):
            raise ValueError(f"AGENT_CANDIDATE_SQL_FORBIDDEN_KEYWORD:{keyword}")
    return without_trailing


def _agent_candidate_input_hash(
    *,
    module: str,
    feature: str,
    steps: list[dict[str, Any]],
    oracle: dict[str, Any],
    behavior_ids: tuple[str, ...],
    discriminator: str,
    source_snapshot_hash: str,
    design_revision: int,
    agent_id: str,
) -> str:
    return xgmj1_sha256({
        "source_kind": "agent_design",
        "module": module,
        "feature": feature,
        "steps": steps,
        "oracle": oracle,
        "behavior_ids": list(behavior_ids),
        "discriminator": discriminator,
        "source_snapshot_hash": source_snapshot_hash,
        "design_revision": design_revision,
        "agent_id": agent_id,
    })


def submit_agent_candidate(
    root: Path,
    *,
    module: str,
    feature: str,
    title: str,
    sql: str,
    expected: dict[str, Any],
    oracle: dict[str, Any],
    behavior_ids: list[str],
    discriminator: str,
    agent_id: str,
    design_revision: int,
    source_snapshot_hash: str,
    comparison: dict[str, Any] | None = None,
    checklist: Any = None,
    output_dir: Path | None = None,
    strategy: str = "agent_design",
) -> dict[str, Any]:
    """Admit an AI-designed read-only SQL candidate without requiring a feature plugin."""
    clean_sql = _assert_read_only_sql(sql)
    behavior_tuple = tuple(behavior_ids)
    if not behavior_tuple:
        raise ValueError("AGENT_CANDIDATE_BEHAVIOR_IDS_REQUIRED")
    if len(set(behavior_tuple)) != len(behavior_tuple):
        raise ValueError("AGENT_CANDIDATE_DUPLICATE_BEHAVIOR")
    if checklist is not None:
        if checklist.snapshot_hash != source_snapshot_hash:
            raise ValueError("AGENT_CANDIDATE_STALE_SOURCE_SNAPSHOT")
        if checklist.module != module:
            raise ValueError("AGENT_CANDIDATE_MODULE_MISMATCH")
        known_behaviors = {item.behavior_id for item in checklist.items if item.feature == feature}
        unknown = [bid for bid in behavior_tuple if bid not in known_behaviors]
        if unknown:
            raise ValueError(f"AGENT_CANDIDATE_UNKNOWN_BEHAVIOR:{','.join(sorted(unknown))}")
    if not isinstance(oracle, dict) or not oracle.get("reference"):
        raise ValueError("AGENT_CANDIDATE_ORACLE_REFERENCE_REQUIRED")

    step_payload: dict[str, Any] = {
        "id": "q1",
        "kind": "query",
        "sql": clean_sql,
        "expected": expected,
        "comparison": comparison or {"mode": "exact"},
    }
    input_hash = _agent_candidate_input_hash(
        module=module,
        feature=feature,
        steps=[step_payload],
        oracle=oracle,
        behavior_ids=behavior_tuple,
        discriminator=discriminator,
        source_snapshot_hash=source_snapshot_hash,
        design_revision=design_revision,
        agent_id=agent_id,
    )
    case_id = f"{module.upper()}.{feature.upper()}.{input_hash[:8].upper()}"
    model_id = f"{module}.{feature}"
    payload: dict[str, Any] = {
        "metadata": {
            "id": case_id,
            "title": title,
            "module": module,
            "feature": feature,
            "level": "P1",
            "status": "generated",
            "timeout": "30s",
            "isolation": "session",
            "tags": [feature, "agent_design"],
        },
        "coverage": [{
            "claim_id": f"{feature}_{input_hash[:12]}",
            "model_id": model_id,
            "model_version": f"design-r{design_revision}",
            "assignment": {"behavior_id": behavior_tuple[0], "design_revision": str(design_revision)},
            "assertion_refs": ["q1"],
        }],
        "generation": {
            "source_kind": "agent_design",
            "generator": f"agent:{agent_id}",
            "generator_version": str(design_revision),
            "model_id": model_id,
            "model_version": f"design-r{design_revision}",
            "template_id": "agent_design.sql_readonly",
            "template_version": "1",
            "strategy": strategy,
            "seed": None,
            "input_hash": input_hash,
            "agent_id": agent_id,
            "design_revision": design_revision,
            "source_snapshot_hash": source_snapshot_hash,
            "behavior_ids": list(behavior_tuple),
            "discriminator": discriminator,
        },
        "oracle": oracle,
        "steps": [step_payload],
    }

    target_dir = output_dir or (Path(root) / "candidates" / module / feature)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{case_id}.yaml"
    if path.exists():
        existing = load_query_case(path)
        existing_payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        if (
            existing.metadata.id != case_id
            or existing.generation is None
            or existing.generation.input_hash != input_hash
            or semantic_hash(existing_payload) != semantic_hash(payload)
        ):
            raise ValueError(f"CANDIDATE_ID_CONTENT_CONFLICT: {path}")
        return {"case_id": case_id, "path": path.as_posix(), "idempotent": True, "input_hash": input_hash}

    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    load_query_case(path)
    return {"case_id": case_id, "path": path.as_posix(), "idempotent": False, "input_hash": input_hash}


def static_validate_agent_candidate(path: Path, *, checklist: Any = None) -> dict[str, Any]:
    """Static validation for agent-designed candidates (no feature plugin required)."""
    case = load_query_case(path)
    current_status = case.metadata.status.value
    if current_status not in {"generated", "draft", "review"}:
        raise ValueError("CANDIDATE_STATUS_INVALID: static validation expects generated status")
    if case.generation is None or case.oracle is None:
        raise ValueError("CANDIDATE_PROVENANCE_REQUIRED")
    if case.generation.source_kind != "agent_design":
        raise ValueError("CANDIDATE_SOURCE_KIND_MISMATCH")
    if not case.oracle.reference:
        raise ValueError("CANDIDATE_ORACLE_PROVENANCE_INVALID")
    if not case.coverage:
        raise ValueError("CANDIDATE_COVERAGE_REQUIRED")
    for step in case.steps:
        _assert_read_only_sql(step.sql)
    if checklist is not None:
        if checklist.snapshot_hash != case.generation.source_snapshot_hash:
            raise ValueError("AGENT_CANDIDATE_STALE_SOURCE_SNAPSHOT")
        if checklist.module != case.metadata.module:
            raise ValueError("AGENT_CANDIDATE_MODULE_MISMATCH")
        known_behaviors = {item.behavior_id for item in checklist.items if item.feature == case.metadata.feature.value}
        unknown = [bid for bid in case.generation.behavior_ids if bid not in known_behaviors]
        if unknown:
            raise ValueError(f"AGENT_CANDIDATE_UNKNOWN_BEHAVIOR:{','.join(sorted(unknown))}")

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    expected_input_hash = _agent_candidate_input_hash(
        module=case.metadata.module,
        feature=case.metadata.feature.value,
        steps=payload.get("steps", []),
        oracle=payload.get("oracle", {}),
        behavior_ids=case.generation.behavior_ids,
        discriminator=case.generation.discriminator or "",
        source_snapshot_hash=case.generation.source_snapshot_hash or "",
        design_revision=case.generation.design_revision or 0,
        agent_id=case.generation.agent_id or "",
    )
    if case.generation.input_hash != expected_input_hash:
        raise ValueError("CANDIDATE_INPUT_HASH_MISMATCH")

    semantic = semantic_hash(payload)
    assignment = case.coverage[0].assignment
    static_hash = xgmj1_sha256({"case_id": case.metadata.id, "semantic_hash": semantic, "assignment": assignment})
    if current_status in {"draft", "review"}:
        if (
            case.validation_evidence is None
            or case.validation_evidence.semantic_hash != semantic
            or case.validation_evidence.static_validation_hash != static_hash
        ):
            raise ValueError("CANDIDATE_STATIC_EVIDENCE_STALE")
        return {"case_id": case.metadata.id, "status": current_status, "semantic_hash": semantic, "static_validation_hash": static_hash}
    payload["metadata"]["status"] = "draft"
    payload["validation_evidence"] = {"semantic_hash": semantic, "static_validation_hash": static_hash}
    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"case_id": case.metadata.id, "status": "draft", "semantic_hash": semantic, "static_validation_hash": static_hash}
