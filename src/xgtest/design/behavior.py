"""Versioned source-snapshot and grounded behavior-checklist contracts (Phase 1)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, field_validator, model_validator

from xgtest.core.canonical import xgmj1_sha256
from xgtest.core.model_base import StrictModel

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_-]*$")
_BEHAVIOR_ID = re.compile(r"^[A-Z][A-Z0-9_.]+$")

SourceType = Literal["manual", "design_doc", "case_asset", "release_note", "kernel_code", "defect_note"]
SourceAvailability = Literal["available", "missing", "unreadable"]
PlatformAvailability = Literal["available", "not_modelled", "runner_missing", "environment_unsupported"]


class SourceEntry(StrictModel):
    source_id: str = Field(min_length=1, max_length=120)
    source_type: SourceType
    location: str = Field(min_length=1, max_length=500)
    section: str | None = None
    required: bool = True
    availability: SourceAvailability
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    reason: str | None = None


class SourceSnapshot(StrictModel):
    schema_version: Literal["1"] = "1"
    module: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    product_version: str = Field(min_length=1, max_length=100)
    sources: list[SourceEntry] = Field(default_factory=list)
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def by_id(self) -> dict[str, SourceEntry]:
        return {entry.source_id: entry for entry in self.sources}


class SourceRef(StrictModel):
    source_id: str = Field(min_length=1, max_length=120)
    section: str | None = None
    quote: str | None = None


class BehaviorItem(StrictModel):
    behavior_id: str = Field(pattern=r"^[A-Z][A-Z0-9_.]+$")
    revision: int = Field(default=1, ge=1)
    module: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    feature: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    title: str = Field(min_length=1, max_length=300)
    preconditions: list[str] = Field(default_factory=list)
    operation: str = Field(min_length=1, max_length=2000)
    observable_promise: str = Field(min_length=1, max_length=2000)
    version_applicability: str = Field(min_length=1, max_length=200)
    source_refs: list[SourceRef] = Field(default_factory=list)
    source_status: Literal["GROUNDED", "PARTIAL", "MISSING"] = "GROUNDED"
    priority: Literal["P0", "P1", "P2"] = "P1"
    required: bool = True
    uncertainties: list[str] = Field(default_factory=list)
    platform_availability: PlatformAvailability = "available"
    platform_reason: str | None = None

    @field_validator("behavior_id")
    @classmethod
    def valid_behavior_id(cls, value: str) -> str:
        if not _BEHAVIOR_ID.fullmatch(value):
            raise ValueError("BEHAVIOR_ID_INVALID")
        return value

    @model_validator(mode="after")
    def validate_grounding_and_platform(self) -> "BehaviorItem":
        if self.source_status != "MISSING" and not self.source_refs:
            raise ValueError(f"BEHAVIOR_SOURCE_REF_REQUIRED: {self.behavior_id}")
        if self.source_status == "MISSING" and not self.uncertainties:
            raise ValueError(f"BEHAVIOR_UNCERTAINTY_REQUIRED_FOR_MISSING_SOURCE: {self.behavior_id}")
        if self.platform_availability != "available" and not (self.platform_reason or "").strip():
            raise ValueError(f"BEHAVIOR_PLATFORM_REASON_REQUIRED: {self.behavior_id}")
        return self


class BehaviorChecklist(StrictModel):
    schema_version: Literal["1"] = "1"
    module: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    product_version: str = Field(min_length=1, max_length=100)
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    items: list[BehaviorItem] = Field(default_factory=list)
    checklist_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _safe_resolve_under_root(root: Path, relative_location: str) -> Path:
    root_resolved = root.resolve()
    target = (root_resolved / relative_location).resolve()
    if not target.is_relative_to(root_resolved):
        raise ValueError(f"SOURCE_PATH_OUTSIDE_ROOT: {relative_location}")
    return target


def load_source_manifest(root: Path, module: str, manifest_path: Path | None = None) -> list[dict[str, Any]]:
    if not _IDENTIFIER.fullmatch(module):
        raise ValueError("SOURCE_MODULE_INVALID")
    path = manifest_path or (root / "models" / module / "sources.yaml")
    if not path.is_file():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("module") != module:
        raise ValueError(f"SOURCE_MANIFEST_INVALID: {path}")
    sources = raw.get("sources")
    if not isinstance(sources, list):
        raise ValueError(f"SOURCE_MANIFEST_ENTRIES_INVALID: {path}")
    return sources


def build_source_snapshot(
    root: Path,
    module: str,
    product_version: str,
    *,
    manifest_path: Path | None = None,
    specs: list[dict[str, Any]] | None = None,
) -> SourceSnapshot:
    root = Path(root).resolve()
    raw_specs = specs if specs is not None else load_source_manifest(root, module, manifest_path)
    entries: list[SourceEntry] = []
    seen_ids: set[str] = set()
    for spec in raw_specs:
        source_id = str(spec.get("source_id", "")).strip()
        if not source_id or source_id in seen_ids:
            raise ValueError(f"SOURCE_ID_INVALID_OR_DUPLICATE: {source_id}")
        seen_ids.add(source_id)
        location = str(spec.get("location", "")).strip()
        target = _safe_resolve_under_root(root, location)
        if not target.exists() or not target.is_file():
            entries.append(SourceEntry(
                source_id=source_id,
                source_type=spec["source_type"],
                location=location,
                section=spec.get("section"),
                required=bool(spec.get("required", True)),
                availability="missing",
                content_hash=None,
                reason="SOURCE_FILE_MISSING",
            ))
            continue
        try:
            content = target.read_bytes().replace(b"\r\n", b"\n")
            digest = hashlib.sha256(content).hexdigest()
            entries.append(SourceEntry(
                source_id=source_id,
                source_type=spec["source_type"],
                location=location,
                section=spec.get("section"),
                required=bool(spec.get("required", True)),
                availability="available",
                content_hash=digest,
                reason=None,
            ))
        except OSError as error:
            entries.append(SourceEntry(
                source_id=source_id,
                source_type=spec["source_type"],
                location=location,
                section=spec.get("section"),
                required=bool(spec.get("required", True)),
                availability="unreadable",
                content_hash=None,
                reason=f"SOURCE_FILE_UNREADABLE: {error}",
            ))
    payload = {
        "schema_version": "1",
        "module": module,
        "product_version": product_version,
        "sources": [entry.model_dump(mode="json") for entry in entries],
    }
    return SourceSnapshot(**payload, snapshot_hash=xgmj1_sha256(payload))


def read_source_content(root: Path, snapshot: SourceSnapshot, source_id: str, max_chars: int = 16000) -> dict[str, Any]:
    entry = snapshot.by_id.get(source_id)
    if entry is None:
        raise ValueError(f"SOURCE_UNKNOWN: {source_id}")
    if entry.availability != "available":
        return {
            "source_id": entry.source_id,
            "availability": entry.availability,
            "reason": entry.reason or "SOURCE_UNAVAILABLE",
            "content": None,
        }
    target = _safe_resolve_under_root(Path(root), entry.location)
    content = target.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(content).hexdigest() != entry.content_hash:
        raise ValueError(f"SOURCE_CONTENT_CHANGED: {source_id}")
    text = content.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars
    return {
        "source_id": entry.source_id,
        "source_type": entry.source_type,
        "location": entry.location,
        "section": entry.section,
        "availability": entry.availability,
        "content_hash": entry.content_hash,
        "truncated": truncated,
        "content": text[:max_chars],
    }


def build_and_validate_checklist(
    snapshot: SourceSnapshot,
    raw_items: list[dict[str, Any]],
) -> tuple[BehaviorChecklist, dict[str, Any]]:
    by_source = snapshot.by_id
    items: list[BehaviorItem] = []
    seen_behaviors: set[str] = set()
    source_gaps: list[dict[str, str]] = []

    for raw in raw_items:
        item = BehaviorItem.model_validate({
            **raw,
            "module": raw.get("module", snapshot.module),
        })
        if item.module != snapshot.module:
            raise ValueError(f"BEHAVIOR_MODULE_MISMATCH: {item.behavior_id}: {item.module} != {snapshot.module}")
        if item.behavior_id in seen_behaviors:
            raise ValueError(f"BEHAVIOR_DUPLICATE: {item.behavior_id}")
        seen_behaviors.add(item.behavior_id)

        for ref in item.source_refs:
            source_entry = by_source.get(ref.source_id)
            if source_entry is None:
                raise ValueError(f"BEHAVIOR_UNKNOWN_SOURCE_REF: {item.behavior_id}: {ref.source_id}")
            if source_entry.availability != "available":
                source_gaps.append({
                    "behavior_id": item.behavior_id,
                    "source_id": ref.source_id,
                    "reason": source_entry.reason or source_entry.availability.upper(),
                })

        if item.source_status == "MISSING":
            source_gaps.append({
                "behavior_id": item.behavior_id,
                "source_id": "NONE",
                "reason": "; ".join(item.uncertainties) or "SOURCE_MISSING",
            })
        items.append(item)

    for entry in snapshot.sources:
        if entry.required and entry.availability != "available":
            source_gaps.append({
                "behavior_id": "*",
                "source_id": entry.source_id,
                "reason": entry.reason or entry.availability.upper(),
            })

    payload = {
        "schema_version": "1",
        "module": snapshot.module,
        "product_version": snapshot.product_version,
        "snapshot_hash": snapshot.snapshot_hash,
        "items": [item.model_dump(mode="json") for item in items],
    }
    checklist = BehaviorChecklist(**payload, checklist_hash=xgmj1_sha256(payload))
    report = summarize_behavior_scope(checklist, snapshot, source_gaps=source_gaps)
    return checklist, report


def summarize_behavior_scope(
    checklist: BehaviorChecklist,
    snapshot: SourceSnapshot,
    *,
    source_gaps: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    required_items = [item for item in checklist.items if item.required]
    platform_gaps = [
        {
            "behavior_id": item.behavior_id,
            "feature": item.feature,
            "platform_availability": item.platform_availability,
            "reason": item.platform_reason,
        }
        for item in required_items
        if item.platform_availability != "available"
    ]
    testable_required = [
        item.behavior_id
        for item in required_items
        if item.platform_availability == "available"
    ]
    uncertain = [
        {
            "behavior_id": item.behavior_id,
            "uncertainties": list(item.uncertainties),
        }
        for item in checklist.items
        if item.uncertainties
    ]
    gaps = source_gaps if source_gaps is not None else []
    missing_sources = [entry.source_id for entry in snapshot.sources if entry.availability != "available"]
    has_gaps = bool(gaps or platform_gaps or missing_sources or not checklist.items)
    return {
        "module": checklist.module,
        "product_version": checklist.product_version,
        "snapshot_hash": snapshot.snapshot_hash,
        "checklist_hash": checklist.checklist_hash,
        "total_behaviors": len(checklist.items),
        "required_behaviors": [item.behavior_id for item in required_items],
        "testable_required_behaviors": testable_required,
        "platform_gaps": platform_gaps,
        "source_gaps": gaps,
        "missing_sources": missing_sources,
        "uncertain_behaviors": uncertain,
        "completeness_status": "HAS_GAPS" if has_gaps else "COMPLETE",
    }


AssetMatchStatus = Literal["COVERED_BY_REUSED_ASSET", "WEAK_DISCRIMINATOR", "COVERED_BY_AI_CANDIDATE", "GAP"]


def match_behavior_assets(
    root: Path,
    checklist: BehaviorChecklist,
    mappings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Match behaviors against existing assets and AI candidates with separate counts."""
    root = Path(root).resolve()
    by_behavior = {item.behavior_id: item for item in checklist.items}
    results: list[dict[str, Any]] = []
    reused_ids: set[str] = set()
    weak_ids: set[str] = set()
    ai_candidate_ids: set[str] = set()
    covered_behaviors: set[str] = set()

    for entry in mappings:
        behavior_id = str(entry.get("behavior_id", "")).strip()
        if behavior_id not in by_behavior:
            raise ValueError(f"ASSET_MATCH_UNKNOWN_BEHAVIOR: {behavior_id}")
        status: AssetMatchStatus = entry["status"]
        if status not in {"COVERED_BY_REUSED_ASSET", "WEAK_DISCRIMINATOR", "COVERED_BY_AI_CANDIDATE", "GAP"}:
            raise ValueError(f"ASSET_MATCH_STATUS_INVALID: {status}")
        asset_path_str = entry.get("asset_path")
        if status != "GAP" and not asset_path_str:
            raise ValueError(f"ASSET_MATCH_PATH_REQUIRED: {behavior_id}")
        asset_sha256: str | None = None
        if asset_path_str:
            target = _safe_resolve_under_root(root, str(asset_path_str))
            if not target.is_file():
                raise ValueError(f"ASSET_MATCH_FILE_MISSING: {asset_path_str}")
            asset_sha256 = hashlib.sha256(target.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            asset_id = str(entry.get("asset_id") or target.stem)
            if status == "COVERED_BY_REUSED_ASSET":
                reused_ids.add(asset_id)
            elif status == "WEAK_DISCRIMINATOR":
                weak_ids.add(asset_id)
            elif status == "COVERED_BY_AI_CANDIDATE":
                ai_candidate_ids.add(asset_id)
        if status in {"COVERED_BY_REUSED_ASSET", "COVERED_BY_AI_CANDIDATE"}:
            covered_behaviors.add(behavior_id)
        results.append({
            "behavior_id": behavior_id,
            "status": status,
            "asset_path": asset_path_str,
            "asset_sha256": asset_sha256,
            "rationale": str(entry.get("rationale", "")),
        })

    proposed_uncovered = [
        item.behavior_id
        for item in checklist.items
        if item.required and item.behavior_id not in covered_behaviors
    ]
    return {
        "module": checklist.module,
        "product_version": checklist.product_version,
        "checklist_hash": checklist.checklist_hash,
        "evidence_status": "AGENT_PROPOSED",
        "reused_asset_count": len(reused_ids),
        "weak_asset_count": len(weak_ids),
        "ai_generated_count": len(ai_candidate_ids),
        "reused_assets": sorted(reused_ids),
        "ai_candidates": sorted(ai_candidate_ids),
        "matches": results,
        "proposed_uncovered_required_behaviors": proposed_uncovered,
        "uncovered_required_behaviors": [
            item.behavior_id for item in checklist.items if item.required
        ],
    }
