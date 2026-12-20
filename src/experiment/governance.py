"""Shared governance and assurance helpers for the fresh functionality experiment."""
from __future__ import annotations

from typing import Any

from .models import ModelInvocation, StagePlan, canonical_json, sha256_text

REVIEWER_ROLES = {
    "business-stakeholder",
    "product-owner",
    "architecture-authority",
    "security-risk-authority",
    "operations-release-authority",
    "migration-reviewer",
}
ASSURANCE_TYPES = ("functional_test", "contract_test", "regression_test", "release_readiness")


def plan_hash(plan: StagePlan) -> str:
    """Return the content hash of the exact plan shown to a reviewer."""
    return sha256_text(canonical_json(plan.to_dict()))


def plan_from_dict(payload: dict[str, Any]) -> StagePlan:
    """Rehydrate a previously recorded plan for exact approved-plan execution."""
    invocation = ModelInvocation(**payload["invocation"])
    return StagePlan(
        stage=payload["stage"],
        decision=payload["decision"],
        confidence=float(payload["confidence"]),
        rationale=payload["rationale"],
        evidence=list(payload["evidence"]),
        changed_paths=list(payload["changed_paths"]),
        patch=payload["patch"],
        invocation=invocation,
    )


def assurance_policy(config: dict[str, Any]) -> dict[str, Any]:
    """Return the configured assurance policy with safe defaults."""
    return {
        "types": list(ASSURANCE_TYPES),
        "required_types": ["functional_test"],
        "shared_suite_fallback_allowed_for": ["functional_test"],
        "full_lifecycle_requires_all_types": True,
        **config.get("experiment", {}).get("assurance_policy", {}),
    }
