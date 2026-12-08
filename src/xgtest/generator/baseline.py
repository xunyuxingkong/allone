"""Read-only inventory of a feature's candidate baseline.

A promotion decision needs to know which candidates still carry current evidence.
This answers that from local artifacts alone: it verifies file presence, artifact
hashes, Contract Set, Runtime Profile and model/template versions, and it names
what cannot be proved without a live target. It never writes, promotes or re-runs.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from xgtest.ai.identity import git_output
from xgtest.core.contract_set import build_contract_descriptor
from xgtest.design.model import load_test_model
from xgtest.generator.plugins import FEATURE_PLUGINS
from xgtest.query.loader import load_query_case
from xgtest.runtime.profile import load_profile

# Unverifiable locally; listed in the report so nobody reads a count as proof.
LIVE_ONLY_CHECKS = (
    "双跑的行值与行数未重放：本次只校验制品存在、哈希、Contract Set 与 Runtime Profile",
    "数据库 build 未重新探测：只对比制品记录与 Runtime Profile 声明",
    "变异结果未重新执行：只校验变异证据的绑定关系与哈希",
)


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _artifact(root: Path, stores: list[Path], reference: str | None) -> tuple[dict[str, Any] | None, str | None, Path | None]:
    """Load a referenced artifact from the content store that actually holds it.

    Evidence does not record which store it was written to, so every known store
    is tried. A hit in a non-default store is reported, not hidden: the hash and
    Contract Set still bind it, but the location is a traceability gap.
    """
    if not reference:
        return None, None, None
    for base in stores:
        path = (base / reference).resolve()
        if path.is_relative_to(root) and path.is_file():
            return _read_json(path), _sha256(path), base
    return None, None, None


def _check_evidence(root: Path, case: Any, *, contract_set_id: str, profile: dict[str, Any],
                    profile_id: str, project: dict[str, Any], trial_stores: list[Path],
                    mutation_stores: list[Path], default_mutation_store: Path) -> tuple[list[str], list[str]]:
    reasons: list[str] = []
    notes: list[str] = []
    validation, mutation = case.validation_evidence, case.mutation_evidence
    if validation is not None:
        payload, digest, _ = _artifact(root, trial_stores, validation.trial_run_ref)
        if payload is None or digest is None:
            reasons.append("TRIAL_ARTIFACT_MISSING")
        else:
            if validation.trial_artifact_sha256 and digest != validation.trial_artifact_sha256:
                reasons.append("TRIAL_ARTIFACT_SHA_MISMATCH")
            if payload.get("contract_set_id") != contract_set_id:
                reasons.append("TRIAL_CONTRACT_SET_STALE")
            if payload.get("runtime_profile_id") != profile_id:
                reasons.append("TRIAL_RUNTIME_PROFILE_STALE")
            target = (profile.get("identity") or {}).get("target") or {}
            version, build = target.get("database_version"), target.get("db_build")
            observed_version, observed_build = payload.get("database_version"), payload.get("database_build_time")
            if not version or not build:
                notes.append("PROFILE_DATABASE_BUILD_UNRECORDED")
            elif not observed_version or not observed_build:
                notes.append("TRIAL_DATABASE_BUILD_UNRECORDED")
            elif (version, build) != (observed_version, observed_build):
                reasons.append("TRIAL_DATABASE_BUILD_DRIFT")
    if mutation is not None:
        payload, digest, store = _artifact(root, mutation_stores, mutation.artifact_ref)
        if store is not None and store != default_mutation_store:
            notes.append(f"MUTATION_EVIDENCE_STORE_NON_DEFAULT: {_relative(root, store)}")
        if payload is None or digest is None:
            reasons.append("MUTATION_ARTIFACT_MISSING")
        elif mutation.artifact_sha256 and digest != mutation.artifact_sha256:
            reasons.append("MUTATION_ARTIFACT_SHA_MISMATCH")
        if mutation.contract_set_id != contract_set_id:
            reasons.append("MUTATION_CONTRACT_SET_STALE")
        if mutation.runtime_profile_id != profile_id:
            reasons.append("MUTATION_RUNTIME_PROFILE_STALE")
    if case.generation is not None:
        if case.generation.model_version != project["model_version"]:
            reasons.append("MODEL_VERSION_STALE")
        if case.generation.template_version != project["template_version"]:
            reasons.append("TEMPLATE_VERSION_STALE")
    return reasons, notes


def inspect_feature(root: Path, feature: str, *, profile_path: Path,
                    trial_root: Path | None = None, mutation_root: Path | None = None,
                    mutation_fallback_roots: list[Path] | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    profile = load_profile(Path(profile_path))
    profile_id = profile["sql_runtime_profile_id"]
    contract_set_id = build_contract_descriptor(root)["contract_set_id"]
    plugin = FEATURE_PLUGINS.for_model(f"query.{feature}")
    scope = plugin.scope
    model = load_test_model(root / scope.model_ref)
    project = {"model_version": model.model_version, "template_version": plugin.template_version}

    trial_root = Path(trial_root) if trial_root else root / "artifacts" / "trial-runs"
    mutation_root = Path(mutation_root) if mutation_root else root / "artifacts" / "mutations"
    trial_stores = [trial_root, root]
    mutation_stores = [mutation_root, *(mutation_fallback_roots or [root / "artifacts" / "mutation-runs"]), root]
    candidate_dir = root / scope.candidate_root
    active_ids = {path.stem for path in (root / scope.active_root).glob("*.yaml")}
    records: list[dict[str, Any]] = []
    for path in sorted(candidate_dir.glob("*.yaml")):
        record: dict[str, Any] = {"case_id": path.stem, "path": _relative(root, path), "reasons": [], "notes": []}
        try:
            case = load_query_case(path)
        except (OSError, ValueError) as error:
            records.append({**record, "status": "unreadable", "reasons": [str(error)]})
            continue
        if path.stem in active_ids:
            records.append({**record, "status": "promoted"})
            continue
        if case.metadata.status.value != "review" or case.validation_evidence is None or case.mutation_evidence is None:
            records.append({**record, "status": "missing_evidence",
                            "reasons": [f"CANDIDATE_STATUS_{case.metadata.status.value.upper()}"]})
            continue
        reasons, notes = _check_evidence(root, case, contract_set_id=contract_set_id, profile=profile,
                                         profile_id=profile_id, project=project,
                                         trial_stores=trial_stores, mutation_stores=mutation_stores,
                                         default_mutation_store=mutation_root)
        records.append({**record, "status": "stale" if reasons else "reusable", "reasons": reasons, "notes": notes})

    counts: dict[str, int] = {}
    for item in records:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    commit = git_output(root, ["rev-parse", "HEAD"]).decode("ascii", errors="ignore").strip() or None
    target = (profile.get("identity") or {}).get("target") or {}
    return {
        "schema_version": "1",
        "generated_at": datetime.now(UTC).isoformat(),
        "feature": feature,
        "scope": scope.scope_id,
        "source": {"commit": commit, "contract_set_id": contract_set_id,
                   "model_id": model.model_id, "model_version": model.model_version,
                   "template_id": plugin.template_id, "template_version": plugin.template_version},
        "runtime_profile": {"id": profile_id, "database_version": target.get("database_version"),
                            "database_build_time": target.get("db_build")},
        "counts": counts,
        "candidates": records,
        "unverifiable_without_live_db": list(LIVE_ONLY_CHECKS),
    }
