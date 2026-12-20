"""Reference-style AI_HITL recovery evidence and retry-context helpers."""
from __future__ import annotations

from typing import Any

from .models import LIFECYCLE, now_utc


RECOVERY_ACTIONS = {
    "discover_and_assess": "refresh_source_profile",
    "recover_and_plan": "rebuild_recovery_plan",
    "prepare": "rebuild_preparation_plan",
    "transform_and_integrate": "rebuild_transform_and_integrate",
    "verify": "rerun_target_validation",
    "release_observe_improve": "rerun_release_readiness",
}


def build_recovery_proposal(*, stage: str, prior_plan: dict[str, Any] | None, recovery_plan: dict[str, Any] | None, recovery_plan_hash: str | None, failure: dict[str, Any], evidence_ids: list[str], retry_number: int) -> dict[str, Any]:
    """Build an explicit, stage-targeted proposal without executing any repair."""
    reason = str(failure.get("reason") or "The current attempt did not pass the stage action.")
    action = RECOVERY_ACTIONS.get(stage, "stop_and_escalate")
    executable = stage in LIFECYCLE
    plan_hash = recovery_plan_hash
    if recovery_plan and not plan_hash:
        invocation = recovery_plan.get("invocation") or {}
        plan_hash = recovery_plan.get("plan_hash") or invocation.get("output_hash")
    return {
        "schema_version": "migration-hitl-recovery-v1",
        "action": "apply_evidence_based_corrections_and_retry" if executable else "stop_and_escalate",
        "failed_stage": stage,
        "retry_number": retry_number,
        "root_cause": reason,
        "evidence_chain": evidence_ids,
        "issue_diagnosis": [{"issue_id": f"{stage}-current-attempt-failure", "severity": "blocking", "observed": [reason], "evidence_source": "current_attempt_evidence"}],
        "proposed_changes": [f"Apply only the approved recovery plan for {stage}; do not run later stages until this stage passes.", "Use fresh output from the retry attempt as the final evidence."],
        "repair_actions": [{"action": action, "stage": stage, "issue_id": f"{stage}-current-attempt-failure", "reason": f"Rerun only {stage} using the human-approved recovery plan.", "target_field": None, "source_field": None, "human_approval_required": True}],
        "recovery_plan": recovery_plan,
        "prior_plan": prior_plan,
        "recovery_plan_hash": plan_hash,
        "validation": f"Re-run {stage} and require a fresh PASS before continuing forward.",
        "rollback": "If the retry fails, preserve both attempt records and open the next bounded HITL decision; never treat prior evidence as the retry result.",
        "created_at": now_utc(),
    }


def build_retry_context(*, decision: dict[str, Any], request: dict[str, Any], next_attempt: int) -> dict[str, Any]:
    """Create the immutable input contract consumed by the next failed-stage attempt."""
    proposal = request.get("recovery_proposal") or {}
    decision_snapshot = dict(decision)
    decision_snapshot.pop("retry_context", None)
    return {
        "schema_version": "migration-hitl-retry-context-v1",
        "retry_attempt": next_attempt,
        "failed_stage": request.get("stage"),
        "decision": decision_snapshot,
        "approved_proposal": proposal,
        "approved_plan_hash": decision.get("reviewed_plan_hash"),
        "current_attempt_evidence": request.get("current_attempt_evidence"),
        "prior_evidence_ids": request.get("evidence_ids", []),
        "rules": {
            "rerun_failed_stage_only": True,
            "continue_forward_only_after_stage_pass": True,
            "final_validation_must_use_current_retry_attempt": True,
            "prior_attempt_is_reference_only": True,
        },
        "created_at": now_utc(),
    }
