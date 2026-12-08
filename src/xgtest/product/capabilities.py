"""The Query module capability manifest: required features and what Core can deliver.

The manifest is the single source for module scope. It never claims a capability
the Core cannot deliver: an entry marked ``available`` must point at a loadable
model and template whose declared strategies agree, and an entry that is not
modelled must carry a reason. Downstream product views compute the module status
from here instead of hardcoding a note.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import Field

import yaml

from xgtest.core.model_base import StrictModel
from xgtest.core.registry import load_registry
from xgtest.design.model import load_test_model

MANIFEST_PATH = Path("models/query/capabilities.yaml")
SUPPORTED_STRATEGIES = ("all_values", "pairwise")

Availability = Literal["available", "not_modelled", "environment_unsupported"]


class CapabilityItem(StrictModel):
    id: str
    required: bool
    availability: Availability
    model: str | None = None
    template: str | None = None
    strategies: list[str] = Field(default_factory=list)
    reason: str | None = None
    acceptance_note: str | None = None


class ModuleCapabilities(StrictModel):
    schema_version: str
    module: str
    description: str | None = None
    items: list[CapabilityItem]

    @property
    def by_id(self) -> dict[str, CapabilityItem]:
        return {item.id: item for item in self.items}

    @property
    def required(self) -> list[CapabilityItem]:
        return [item for item in self.items if item.required]


def _load_manifest(root: Path, module: str, path: Path | None = None) -> ModuleCapabilities:
    path = path or root / MANIFEST_PATH
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"CAPABILITY_MANIFEST_UNREADABLE: {error}") from error
    if not isinstance(payload, dict):
        raise ValueError("CAPABILITY_MANIFEST_INVALID: not a mapping")
    capabilities = ModuleCapabilities.model_validate(payload)
    if capabilities.module != module:
        raise ValueError(f"CAPABILITY_MODULE_MISMATCH: {capabilities.module} != {module}")
    return capabilities


def verify(root: Path, module: str = "query", path: Path | None = None) -> list[str]:
    """Check the manifest against the code and data it claims. Returns error codes."""
    errors: list[str] = []
    try:
        capabilities = _load_manifest(root, module, path)
    except ValueError as error:
        return [str(error)]
    known = {entry.key for entry in load_registry(root / "registry").entries.get("features", [])}
    seen: set[str] = set()
    for item in capabilities.items:
        if item.id in seen:
            errors.append(f"CAPABILITY_DUPLICATE: {item.id}")
        seen.add(item.id)
        if item.id not in known:
            errors.append(f"CAPABILITY_FEATURE_UNKNOWN: {item.id}")
        if item.availability == "available":
            errors.extend(_verify_available(root, item))
        else:
            if item.model or item.template:
                errors.append(f"CAPABILITY_UNAVAILABLE_WITH_ASSETS: {item.id}")
            if not (item.reason or "").strip():
                errors.append(f"CAPABILITY_REASON_MISSING: {item.id}")
    return errors


def _verify_available(root: Path, item: CapabilityItem) -> list[str]:
    errors: list[str] = []
    if not item.model or not (root / item.model).is_file():
        return [f"CAPABILITY_MODEL_FILE_MISSING: {item.id}"]
    if not item.template or not (root / item.template).is_file():
        return [f"CAPABILITY_TEMPLATE_FILE_MISSING: {item.id}"]
    try:
        model = load_test_model(root / item.model)
    except (OSError, ValueError) as error:
        return [f"CAPABILITY_MODEL_UNLOADABLE: {item.id}: {error}"]
    declared = tuple(strategy.type for strategy in (model.coverage or {}).get("strategies", ()))
    template = yaml.safe_load((root / item.template).read_text(encoding="utf-8")) or {}
    if template.get("feature") != model.model_id:
        errors.append(f"CAPABILITY_TEMPLATE_MISMATCH: {item.id}: {template.get('feature')} != {model.model_id}")
    if not item.strategies:
        errors.append(f"CAPABILITY_STRATEGY_MISSING: {item.id}")
    for strategy in item.strategies:
        if strategy not in SUPPORTED_STRATEGIES:
            errors.append(f"CAPABILITY_STRATEGY_UNSUPPORTED: {item.id}: {strategy}")
        elif strategy not in declared:
            errors.append(f"CAPABILITY_STRATEGY_UNDECLARED: {item.id}: {strategy}")
    # The manifest mirrors what Core supports for the feature; narrowing
    # acceptance is a strategy policy decision, not a capability claim, so a
    # missing entry is drift in the same way an extra one is.
    if set(item.strategies) != set(declared):
        errors.append(f"CAPABILITY_STRATEGY_DRIFT: {item.id}: model={sorted(declared)} manifest={sorted(item.strategies)}")
    return errors


def load_module_capabilities(root: Path, module: str = "query", path: Path | None = None) -> ModuleCapabilities:
    errors = verify(root, module, path)
    if errors:
        raise ValueError("CAPABILITY_MANIFEST_INVALID: " + "; ".join(errors))
    return _load_manifest(root, module, path)


def scope_summary(capabilities: ModuleCapabilities, requested: list[str], excluded: list[str]) -> dict[str, Any]:
    """Split a requested scope into the five classes the product must not merge.

    Requested, testable, not modelled, environment-unsupported and user-excluded
    stay separate: only ``testable`` may enter coverage, and a required feature
    that is not modelled keeps the module incomplete instead of vanishing.
    """
    by_id = capabilities.by_id
    excluded_set = set(excluded)
    unknown = [feature for feature in requested if feature not in by_id and feature not in excluded_set]
    requested_items = [by_id[feature] for feature in requested if feature in by_id]
    module_unmodelled = [item.id for item in capabilities.required if item.availability != "available"]
    return {
        "module": capabilities.module,
        "manifest": MANIFEST_PATH.as_posix(),
        "scope_classes": {
            "requested": list(requested),
            "testable": [item.id for item in requested_items
                         if item.availability == "available" and item.id not in excluded_set],
            "unmodelled": [item.id for item in requested_items
                           if item.availability == "not_modelled" and item.id not in excluded_set],
            "environment_unsupported": [item.id for item in requested_items
                                        if item.availability == "environment_unsupported" and item.id not in excluded_set],
            "excluded": sorted(excluded_set),
            "unknown": unknown,
        },
        "unmodelled_scope": [feature for feature in module_unmodelled if feature not in excluded_set],
        "tracked_unmodelled_scope": [item.id for item in capabilities.items
                                     if not item.required and item.availability == "not_modelled"],
        "required_scope": [item.id for item in capabilities.required],
        "module_complete_capability": not module_unmodelled,
        "completeness_note": "MODULE_FULL_COMPLETE" if not module_unmodelled else "MODULE_FULL_INCOMPLETE",
    }
