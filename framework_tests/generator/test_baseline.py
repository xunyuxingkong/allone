"""Baseline inventory: a candidate is only reusable if its evidence still binds."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from xgtest.core.evidence_models import MutationCheck, MutationEvidence, ValidationEvidence
from xgtest.generator.baseline import inspect_feature, _check_evidence

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = "a" * 64
PROFILE = "b" * 64


def evidence_case(trial_ref: str, mutation_ref: str, *, contract: str = CONTRACT, profile: str = PROFILE,
                  trial_sha: str | None = None, mutation_sha: str | None = None,
                  model_version: str = "2", template_version: str = "4"):
    return SimpleNamespace(
        generation=SimpleNamespace(model_version=model_version, template_version=template_version),
        validation_evidence=ValidationEvidence(semantic_hash="c" * 64, trial_run_ref=trial_ref,
                                               trial_artifact_sha256=trial_sha),
        mutation_evidence=MutationEvidence(policy_version="1", semantic_hash="c" * 64, contract_set_id=contract,
                                           runtime_profile_id=profile, artifact_ref=mutation_ref,
                                           artifact_sha256=mutation_sha or "0" * 64,
                                           checks=(MutationCheck(mutation_id="replace_le_with_lt", status="NOT_APPLICABLE"),)),
    )


@pytest.fixture
def stores(tmp_path):
    trial = tmp_path / "artifacts" / "trial-runs"
    mutation = tmp_path / "artifacts" / "mutations"
    payload = {"contract_set_id": CONTRACT, "runtime_profile_id": PROFILE, "database_version": "12.0", "database_build_time": "build-a"}
    for store, digest in ((trial, "1" * 64), (mutation, "2" * 64)):
        path = store / "objects" / digest[:2] / f"{digest}.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    return tmp_path, trial, mutation, "objects/" + "1" * 2 + "/" + "1" * 64 + ".json", "objects/" + "2" * 2 + "/" + "2" * 64 + ".json"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(root, trial, mutation, case, *, profile=None):
    return _check_evidence(root, case, contract_set_id=CONTRACT, profile={"identity": {"target": profile or {}}},
                           profile_id=PROFILE, project={"model_version": "2", "template_version": "4"},
                           trial_stores=[trial, root], mutation_stores=[mutation, root],
                           default_mutation_store=mutation)


def test_current_evidence_is_reusable(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    trial_sha = sha(trial / trial_ref)
    mutation_sha = sha(mutation / mutation_ref)
    case = evidence_case(trial_ref, mutation_ref, trial_sha=trial_sha, mutation_sha=mutation_sha)
    reasons, notes = run(root, trial, mutation, case, profile={"database_version": "12.0", "db_build": "build-a"})
    assert reasons == []
    assert notes == []


def test_missing_artifacts_are_reported(stores):
    root, trial, mutation, _, _ = stores
    case = evidence_case("objects/ff/missing.json", "objects/ee/missing.json")
    reasons, _ = run(root, trial, mutation, case)
    assert "TRIAL_ARTIFACT_MISSING" in reasons and "MUTATION_ARTIFACT_MISSING" in reasons


def test_contract_drift_makes_evidence_stale(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    case = evidence_case(trial_ref, mutation_ref, contract="d" * 64)
    reasons, _ = run(root, trial, mutation, case)
    assert "MUTATION_CONTRACT_SET_STALE" in reasons


def test_profile_drift_makes_evidence_stale(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    case = evidence_case(trial_ref, mutation_ref, profile="e" * 64)
    reasons, _ = run(root, trial, mutation, case)
    assert "MUTATION_RUNTIME_PROFILE_STALE" in reasons


def test_hash_mismatch_is_reported(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    case = evidence_case(trial_ref, mutation_ref, trial_sha="f" * 64, mutation_sha="f" * 64)
    reasons, _ = run(root, trial, mutation, case)
    assert "TRIAL_ARTIFACT_SHA_MISMATCH" in reasons
    assert "MUTATION_ARTIFACT_SHA_MISMATCH" in reasons


def test_version_drift_is_reported(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    case = evidence_case(trial_ref, mutation_ref, model_version="1", template_version="3")
    reasons, _ = run(root, trial, mutation, case)
    assert {"MODEL_VERSION_STALE", "TEMPLATE_VERSION_STALE"} <= set(reasons)


def test_build_unrecorded_in_profile_is_a_note_not_a_failure(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    trial_sha = sha(trial / trial_ref)
    mutation_sha = sha(mutation / mutation_ref)
    case = evidence_case(trial_ref, mutation_ref, trial_sha=trial_sha, mutation_sha=mutation_sha)
    reasons, notes = run(root, trial, mutation, case, profile={})
    assert reasons == []
    assert "PROFILE_DATABASE_BUILD_UNRECORDED" in notes


def test_same_version_different_build_is_stale(stores):
    root, trial, mutation, trial_ref, mutation_ref = stores
    case = evidence_case(trial_ref, mutation_ref, trial_sha=sha(trial / trial_ref),
                         mutation_sha=sha(mutation / mutation_ref))
    reasons, _ = run(root, trial, mutation, case, profile={"database_version": "12.0", "db_build": "build-b"})
    assert "TRIAL_DATABASE_BUILD_DRIFT" in reasons


def test_evidence_found_in_a_legacy_store_is_flagged(tmp_path):
    trial = tmp_path / "artifacts" / "trial-runs"
    default_mutation = tmp_path / "artifacts" / "mutations"
    legacy = tmp_path / "artifacts" / "mutation-runs"
    payload = {"contract_set_id": CONTRACT, "runtime_profile_id": PROFILE, "database_version": None}
    for store, digest in ((trial, "1" * 64), (legacy, "2" * 64)):
        path = store / "objects" / digest[:2] / f"{digest}.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    trial_ref = "objects/" + "1" * 2 + "/" + "1" * 64 + ".json"
    mutation_ref = "objects/" + "2" * 2 + "/" + "2" * 64 + ".json"
    case = evidence_case(trial_ref, mutation_ref, trial_sha=sha(trial / trial_ref),
                         mutation_sha=sha(legacy / mutation_ref))
    reasons, notes = _check_evidence(tmp_path, case, contract_set_id=CONTRACT, profile={"target": {}},
                                     profile_id=PROFILE, project={"model_version": "2", "template_version": "4"},
                                     trial_stores=[trial, tmp_path],
                                     mutation_stores=[default_mutation, legacy, tmp_path],
                                     default_mutation_store=default_mutation)
    assert reasons == []
    assert any(note.startswith("MUTATION_EVIDENCE_STORE_NON_DEFAULT") for note in notes)


def test_repository_join_baseline_is_classified() -> None:
    """The live JOIN baseline must classify every candidate into a known class."""
    report = inspect_feature(ROOT, "join", profile_path=ROOT / "artifacts" / "runtime-profile-v15.json")
    candidates = report["candidates"]
    assert candidates
    assert sum(report["counts"].values()) == len(candidates)
    assert {item["status"] for item in candidates} <= {"reusable", "stale", "missing_evidence", "promoted", "unreadable"}
    assert report["unverifiable_without_live_db"]
