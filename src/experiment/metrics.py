"""Stage-aware no-imputation metrics for Functionality Migration runs."""
from __future__ import annotations

from collections import Counter
from typing import Any

from .governance import assurance_policy
from .models import LIFECYCLE, now_utc, write_json
from .store import RunStore


def compute_metrics(store: RunStore) -> dict[str, Any]:
    manifest = store.load_manifest()
    config = store.load_config()
    outcomes = {item["stage"]: item for item in store.records("stage_outcomes")}
    attempts = store.records("ai_attempts")
    assurances = {item["assurance_type"]: item for item in store.records("assurance")}
    policy = assurance_policy(config)
    stages = {}
    for stage in LIFECYCLE:
        outcome = outcomes.get(stage, {}).get("outcome", "NOT_RECORDED")
        stages[stage] = {
            "outcome": outcome,
            "measured": outcome in {"PASS", "FAIL", "BLOCKED"},
            "pass_indicator": 1 if outcome == "PASS" else 0 if outcome in {"FAIL", "BLOCKED"} else None,
            "reason": outcomes.get(stage, {}).get("reason"),
        }
    assurance_statuses = {assurance_type: assurances.get(assurance_type, {}).get("status", "NOT_MEASURED") for assurance_type in policy["types"]}
    assurance_complete = all(assurance_statuses[item] == "PASS" for item in policy["types"])
    required_assurance_passed = all(assurance_statuses[item] == "PASS" for item in policy["required_types"])
    complete = set(outcomes) == set(LIFECYCLE)
    structured = [item for item in attempts if item.get("attempt_type") == "structured_output"]
    diffs = [item for item in attempts if item.get("attempt_type") == "diff_validation"]
    lifecycle_passed = complete and all(item["outcome"] == "PASS" for item in stages.values())
    full_success = lifecycle_passed and required_assurance_passed and (assurance_complete if policy.get("full_lifecycle_requires_all_types", True) else True)
    return {
        "metric_schema_version": "2.1.0-governed",
        "computed_at": now_utc(),
        "run_id": store.run_id,
        "benchmark_id": manifest["benchmark_id"],
        "case_id": manifest["case_id"],
        "condition": manifest["condition"],
        "provider": manifest["provider"].get("provider"),
        "model_id": manifest["provider"].get("model_id"),
        "terminal_status": manifest.get("terminal_status"),
        "stage_trace_complete_indicator": int(complete),
        "full_lifecycle_success_indicator": int(full_success),
        "blocked_migration_case_indicator": int(any(item["outcome"] == "BLOCKED" for item in stages.values())),
        "failed_migration_case_indicator": int(any(item["outcome"] == "FAIL" for item in stages.values())),
        "stage_outcome_counts": dict(Counter(item["outcome"] for item in outcomes.values())),
        "stages": stages,
        "assurance_policy": policy,
        "assurance_statuses": assurance_statuses,
        "assurance_complete_indicator": int(assurance_complete),
        "required_assurance_passed_indicator": int(required_assurance_passed),
        "assurance_measured_count": sum(status != "NOT_MEASURED" for status in assurance_statuses.values()),
        "assurance_not_measured_count": sum(status == "NOT_MEASURED" for status in assurance_statuses.values()),
        "structured_attempt_count": len(structured),
        "structured_invalid_attempt_count": sum(item.get("validation_result") == "INVALID" for item in structured),
        "diff_attempt_count": len(diffs),
        "diff_invalid_attempt_count": sum(item.get("validation_result") == "INVALID" for item in diffs),
        "human_review_request_count": sum(item.get("kind") == "human_review_request" for item in store.records("artifacts")),
        "human_review_resolution_count": sum(item.get("kind") == "human_review_resolution" for item in store.records("artifacts")),
        "human_reviewer_roles": sorted({item.get("reviewer_role") for item in store.records("artifacts") if item.get("kind") == "human_review_resolution" and item.get("reviewer_role")}),
    }


def persist_metrics(store: RunStore) -> dict[str, Any]:
    metric = compute_metrics(store)
    write_json(store.path / "metrics" / "metrics.json", metric)
    store.update_manifest(metrics_last_computed_at=metric["computed_at"])
    return metric
