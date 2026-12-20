"""Six-stage Functionality Migration orchestration for AI_ONLY and AI_HITL."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
import json
import re
import subprocess
import uuid

from .lifecycle import LifecycleError, apply_patch, controlled_command, create_isolated_clone
from .governance import assurance_policy, plan_from_dict, plan_hash
from .models import LIFECYCLE, ModelInvocation, StagePlan, now_utc, sha256_text, write_json
from .provider import ProposalProvider, ProviderError, parse_json_response
from .recovery import build_recovery_proposal, build_retry_context
from .store import RunStore, StoreError

REQUIRED_EVIDENCE = {
    "discover_and_assess": "source_analysis",
    "recover_and_plan": "recovered_rule",
    "prepare": "traceability",
    "transform_and_integrate": "transformation_scope",
    "verify": "verification_plan",
    "release_observe_improve": "release_plan",
}
MAX_CASE_RETRIES = 5
RETRY_ACTIONS = {"RETRY", "REWORK"}


def _stage_index(stage: str) -> int:
    return LIFECYCLE.index(stage)


def parse_stage_plan(stage: str, text: str, invocation: ModelInvocation) -> StagePlan:
    try:
        raw = parse_json_response(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Response is not valid JSON: {exc}") from exc
    required = {"stage", "decision", "confidence", "rationale", "evidence", "changed_paths", "patch"}
    if set(raw) != required:
        raise ValueError(f"Stage-plan fields must be exactly {sorted(required)}")
    if raw["stage"] != stage:
        raise ValueError(f"Response stage {raw['stage']!r} does not match requested stage {stage!r}")
    if raw["decision"] not in {"PROCEED", "BLOCK", "REWORK"}:
        raise ValueError("decision must be PROCEED, BLOCK, or REWORK")
    if not isinstance(raw["confidence"], (float, int)) or not 0 <= raw["confidence"] <= 1:
        raise ValueError("confidence must be a number between 0 and 1")
    if not isinstance(raw["rationale"], str) or not raw["rationale"].strip():
        raise ValueError("rationale must be a non-empty string")
    if not isinstance(raw["evidence"], list) or not isinstance(raw["changed_paths"], list) or not isinstance(raw["patch"], str):
        raise ValueError("evidence, changed_paths, and patch have invalid types")
    for item in raw["evidence"]:
        if not isinstance(item, dict) or set(item) != {"id", "claim_type", "claim", "source", "trace_links"}:
            raise ValueError("Each evidence item must have exactly id, claim_type, claim, source, and trace_links")
        if not all(isinstance(item[key], str) and item[key].strip() for key in ("id", "claim_type", "claim", "source")) or not isinstance(item["trace_links"], list):
            raise ValueError("Evidence fields are incomplete")
        if not item["trace_links"]:
            raise ValueError("Every evidence item must contain non-empty trace links")
        if any(not isinstance(link, dict) or not link.get("relation") or not link.get("target_id") for link in item["trace_links"]):
            raise ValueError("Every evidence item must contain non-empty trace links")
    if not all(isinstance(path, str) and path and not path.startswith("/") and ".." not in Path(path).parts for path in raw["changed_paths"]):
        raise ValueError("changed_paths must contain safe relative paths")
    return StagePlan(stage, raw["decision"], float(raw["confidence"]), raw["rationale"].strip(), raw["evidence"], raw["changed_paths"], raw["patch"], invocation)


def _validate_required_plan_evidence(plan: StagePlan) -> None:
    required = REQUIRED_EVIDENCE[plan.stage]
    if not any(item["claim_type"] == required for item in plan.evidence):
        raise ValueError(f"Missing required {required!r} evidence for {plan.stage}")


def _validate_patch(plan: StagePlan, allowed_paths: set[str]) -> str | None:
    if plan.decision != "PROCEED":
        return None
    if not plan.patch.strip():
        return "A PROCEED Stage 4 plan must contain a non-empty unified diff"
    changed = set(plan.changed_paths)
    if changed != allowed_paths:
        return f"changed_paths must exactly equal the registered scope: expected {sorted(allowed_paths)}, received {sorted(changed)}"
    header_pairs = re.findall(r"^--- a/(.+?)\n\+\+\+ b/(.+?)$", plan.patch, flags=re.MULTILINE)
    if not header_pairs:
        return "Diff must include matching --- a/path and +++ b/path headers"
    patch_paths = set()
    for old, new in header_pairs:
        if old != new:
            return "Diff old/new headers must reference the same path"
        patch_paths.add(old)
    if patch_paths != changed:
        return "Diff headers must exactly equal changed_paths"
    if "@@" not in plan.patch:
        return "Diff must contain at least one @@ hunk"
    if not re.search(r"^\+(?!\+\+\+)", plan.patch, flags=re.MULTILINE) and not re.search(r"^-(?!---)", plan.patch, flags=re.MULTILINE):
        return "Diff must change at least one source line"
    forbidden = (".git/", "target/", "build/", ".gradle/", ".m2/", ".env", "gradle-wrapper.jar")
    if any(path.startswith(forbidden) or path in forbidden for path in changed):
        return "Diff contains a forbidden generated, credential, cache, or Git path"
    return None


def _record_plan(store: RunStore, plan: StagePlan, source_context: dict[str, Any]) -> None:
    store.record_artifact(f"ai-plan-{plan.stage}-{plan.invocation.invocation_id}", {"kind": "stage_plan", "plan": plan.to_dict(), "source_context_fingerprint": source_context["fingerprint"], "recorded_at": now_utc()})
    for item in plan.evidence:
        store.record_evidence(f"{plan.stage}-{item['id']}-{plan.invocation.invocation_id}", {**item, "stage": plan.stage, "status": "ACCEPTED", "ai_generated": True, "attempt_invocation_id": plan.invocation.invocation_id, "recorded_at": now_utc()})


def _invoke_stage(store: RunStore, provider: ProposalProvider, stage: str, settings: dict[str, Any], source_context: dict[str, Any], prompt_bundle: str, correction: str = "", attempt_id_prefix: str = "structured") -> StagePlan:
    policy = store.load_config()["experiment"]["reliability_policy"]
    retries = int(policy["max_structured_output_retries"])
    allowed_paths = [item["path"] for item in source_context["files"]]
    required_evidence = REQUIRED_EVIDENCE[stage]
    system = f"You are a Functionality Migration experiment planner. Follow the supplied strict JSON contract exactly. For this stage, include at least one evidence item with claim_type exactly {required_evidence!r}; do not use synonyms. Do not claim unobserved test, deployment, or source facts."
    human_review_evidence = [item for item in store.records("artifacts") if item.get("kind") == "human_review_resolution"]
    payload = {"stage": stage, "required_evidence_claim_type": required_evidence, "prompt_contract": prompt_bundle, "source_context": source_context, "source_paths_in_scope": allowed_paths, "prior_stage_outcomes": store.records("stage_outcomes"), "review_context": store.load_manifest().get("review_context"), "human_review_evidence": human_review_evidence, "correction": correction}
    for attempt in range(retries + 1):
        try:
            text, invocation = provider.propose(stage=stage, system_prompt=system, user_prompt=json.dumps(payload), settings=settings, artifact_hashes=[source_context["fingerprint"]])
            try:
                plan = parse_stage_plan(stage, text, invocation)
                _validate_required_plan_evidence(plan)
            except ValueError as exc:
                store.record_attempt(f"{attempt_id_prefix}-{stage}-{attempt:02d}", {"attempt_type": "structured_output", "stage": stage, "attempt_number": attempt, "validation_result": "INVALID", "terminal": attempt == retries, "response": text, "invocation": invocation.to_dict(), "error": str(exc), "recorded_at": now_utc()})
                if attempt == retries:
                    raise
                payload["correction"] = f"Your previous plan was rejected: {exc}. Return a complete corrected JSON plan under the same source scope. The required canonical claim_type for {stage} is exactly {required_evidence!r}; include an evidence item using that exact value."
                continue
            store.record_attempt(f"{attempt_id_prefix}-{stage}-{attempt:02d}", {"attempt_type": "structured_output", "stage": stage, "attempt_number": attempt, "validation_result": "VALID", "terminal": False, "response": text, "invocation": invocation.to_dict(), "recorded_at": now_utc()})
            return plan
        except ProviderError as exc:
            store.record_attempt(f"{attempt_id_prefix}-{stage}-{attempt:02d}", {"attempt_type": "structured_output", "stage": stage, "attempt_number": attempt, "validation_result": "PROVIDER_ERROR", "terminal": attempt == retries, "error": str(exc), "recorded_at": now_utc()})
            if attempt == retries:
                raise
    raise AssertionError("unreachable")


def _require_fresh_retry_attempt(store: RunStore, *, stage: str, retry_number: int) -> None:
    """Ensure a RETRY produced immutable provider evidence before any outcome can follow."""
    prefix = f"retry-{retry_number}-structured-{stage}-"
    attempts = [item for item in store.records("ai_attempts") if item.get("stage") == stage and item.get("attempt_type") == "structured_output"]
    if not any(item.get("validation_result") == "VALID" and (store.path / "ai_attempts" / f"{prefix}{item.get('attempt_number', 0):02d}.json").is_file() for item in attempts):
        raise StoreError(f"Retry {retry_number} for {stage} has no fresh valid structured attempt; return the case to HITL instead of terminalizing it")


def _request_human_review(store: RunStore, plan: StagePlan | None, threshold: float, mandatory: bool = False, *, stage: str | None = None, trigger: str = "plan_review", failure: dict[str, Any] | None = None, resume_stage: str | None = None, recovery_proposal: dict[str, Any] | None = None, current_attempt_evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    request_id = f"human-review-{uuid.uuid4().hex[:20]}"
    experiment = store.load_config()["experiment"]
    manifest = store.load_manifest()
    stage_name = stage or (plan.stage if plan else manifest.get("current_stage"))
    retry_count = int(manifest.get("retry_count", 0))
    retry_available = retry_count < MAX_CASE_RETRIES
    failure_review = trigger in {"stage_failure", "provider_failure", "plan_validation_failure"} or plan is None
    if trigger == "completed_gate_review":
        allowed_actions = ["APPROVE", "REJECT"]
    elif plan is not None and plan.decision != "PROCEED":
        allowed_actions = (["RETRY", "REWORK", "REJECT"] if retry_available else ["REJECT"])
    else:
        allowed_actions = (["RETRY", "REJECT"] if failure_review else ["APPROVE", "RETRY", "REWORK", "REJECT"]) if retry_available else (["REJECT"] if failure_review else ["APPROVE", "REJECT"])
    request = {"kind": "human_review_request", "request_id": request_id, "stage": stage_name, "resume_stage": resume_stage, "confidence": plan.confidence if plan else 0.0, "threshold": threshold, "decision": plan.decision if plan else "BLOCK", "rationale": plan.rationale if plan else (failure or {}).get("reason", "AI stage execution failed"), "plan": plan.to_dict() if plan else None, "plan_hash": plan_hash(plan) if plan else None, "evidence_ids": [item["id"] for item in plan.evidence] if plan else [], "mandatory": mandatory, "trigger": trigger, "failure": failure, "recovery_proposal": recovery_proposal, "current_attempt_evidence": current_attempt_evidence, "retry_count": retry_count, "max_retries": MAX_CASE_RETRIES, "retries_remaining": MAX_CASE_RETRIES - retry_count, "attempt_number": retry_count + 1, "retry_available": retry_available, "allowed_actions": allowed_actions, "allowed_reviewer_roles": experiment.get("decision_policy", {}).get("allowed_reviewer_roles", []), "status": "PENDING", "created_at": now_utc()}
    store.record_artifact(request_id, request)
    store.update_manifest(status="AWAITING_HUMAN_DECISION", current_stage=stage_name, review_request_id=request_id)
    store.append_event("human_review_requested", {"request_id": request_id, "stage": stage_name, "confidence": request["confidence"], "threshold": threshold, "decision": request["decision"], "plan_hash": request["plan_hash"], "mandatory": mandatory, "trigger": trigger, "retry_count": retry_count, "allowed_actions": allowed_actions})
    return request


def _record_stage_pass(store: RunStore, stage: str, reason: str, **extra: Any) -> None:
    retry_number = int(extra.get("retry_number", 0))
    outcome_id = stage if retry_number == 0 else f"{stage}-retry-{retry_number}"
    store.record_stage_outcome(stage, "PASS", reason, record_id=outcome_id, **extra)
    manifest = store.load_manifest()
    decision_id = f"G{_stage_index(stage)+1}-{stage}" if retry_number == 0 else f"G{_stage_index(stage)+1}-{stage}-retry-{retry_number}"
    store.record_decision(decision_id, {"gate": f"G{_stage_index(stage)+1}", "stage": stage, "status": "APPROVE", "authority": "AI_LOCKED_RESEARCH_CONTROL" if manifest["condition"] == "AI_ONLY" else "HUMAN_REVIEWED_OR_ROUTED", "rationale": reason, "recorded_at": now_utc(), **extra})


def _complete_trace(store: RunStore, failed_stage: str, outcome: str, reason: str) -> dict[str, Any]:
    existing = {item["stage"] for item in store.records("stage_outcomes")}
    if failed_stage not in existing:
        store.record_stage_outcome(failed_stage, outcome, reason)
    for stage in LIFECYCLE[_stage_index(failed_stage) + 1:]:
        if stage not in existing:
            store.record_stage_outcome(stage, "NOT_MEASURED", f"Not measured because prerequisite {failed_stage} was {outcome}: {reason}", upstream_stage=failed_stage)
    return _terminalize(store)


def _terminalize(store: RunStore) -> dict[str, Any]:
    outcomes = store.records("stage_outcomes")
    if len(outcomes) != len(LIFECYCLE) or {item["stage"] for item in outcomes} != set(LIFECYCLE):
        raise StoreError("Terminal status may be set only after the complete six-stage trace is recorded")
    values = {item["outcome"] for item in outcomes}
    status = "COMPLETED" if values == {"PASS"} else "FAILED" if "FAIL" in values else "BLOCKED"
    store.update_manifest(status=status, terminal_status=status, current_stage=None)
    store.append_event("run_terminalized", {"terminal_status": status})
    return {"status": status, "stage_outcomes": outcomes}


def _stage_action(store: RunStore, stage: str, plan: StagePlan, source_worktree: Path, benchmark: dict[str, Any], case: dict[str, Any], provider: ProposalProvider, timeout_seconds: int, retry_number: int = 0) -> tuple[str, str, dict[str, Any]]:
    config = store.load_config()
    attempt_suffix = f"-retry-{retry_number}" if retry_number else ""
    if stage == "discover_and_assess":
        baseline = create_isolated_clone(store, source_worktree, benchmark["source_revision"], f"baseline{attempt_suffix}")
        result = controlled_command(store, identifier=f"stage1-native-baseline{attempt_suffix}", command=benchmark["test_command"], worktree=baseline, timeout_seconds=timeout_seconds, stage=stage, command_origin="benchmark native baseline")
        return ("PASS", "Native baseline passed in an isolated clone", {"command": result}) if result["status"] == "PASS" else ("FAIL", "Native baseline failed; inspect recorded command output", {"command": result})
    if stage in {"recover_and_plan", "prepare"}:
        return "PASS", "Validated stage plan and required evidence were retained", {}
    if stage == "transform_and_integrate":
        allowed = set(case["source_locators"])
        policy = config["experiment"]["reliability_policy"]
        max_diff_retries = int(policy["max_diff_retries"])
        current = plan
        for attempt in range(max_diff_retries + 1):
            error = _validate_patch(current, allowed)
            candidate_name = f"stage4-candidate-{attempt:02d}.patch" if not retry_number else f"stage4-candidate-retry-{retry_number}-{attempt:02d}.patch"
            candidate_path = store.path / "artifacts" / candidate_name
            candidate_path.write_text(current.patch, encoding="utf-8")
            if error is None:
                checked = subprocess.run(
                    ["git", "-C", str(source_worktree), "apply", "--check", str(candidate_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if checked.returncode:
                    error = checked.stderr.strip() or "git apply --check failed"
            diff_attempt_id = f"diff-{stage}-{attempt:02d}" if not retry_number else f"diff-{stage}-retry-{retry_number}-{attempt:02d}"
            store.record_attempt(diff_attempt_id, {"attempt_type": "diff_validation", "stage": stage, "attempt_number": attempt, "retry_number": retry_number, "validation_result": "VALID" if error is None else "INVALID", "terminal": error is not None and attempt == max_diff_retries, "error": error, "changed_paths": current.changed_paths, "patch_sha256": sha256_text(current.patch), "patch_path": str(candidate_path.relative_to(store.path)), "recorded_at": now_utc()})
            if error is None:
                target = create_isolated_clone(store, source_worktree, benchmark["source_revision"], f"target{attempt_suffix}")
                result = apply_patch(store, target, current.patch, artifact_suffix=attempt_suffix)
                if result["status"] == "APPLIED":
                    store.update_manifest(target_worktree=str(target))
                    return "PASS", "Validated bounded patch applied in isolated clone", {"patch": result}
                return "FAIL", f"Validated patch could not be applied: {result['reason']}", {"patch": result}
            if attempt == max_diff_retries:
                return "BLOCKED", f"Stage 4 diff validation exhausted its bounded correction budget: {error}", {}
            current = _invoke_stage(store, provider=provider, stage=stage, settings=config["provider"], source_context=config["source_context"], prompt_bundle=config["prompt_bundle"], correction=f"Correct the Stage 4 diff only: {error}", attempt_id_prefix=f"structured-correction-{retry_number}-{attempt + 1}")
        raise AssertionError("unreachable")
    target = Path(store.load_manifest().get("target_worktree", source_worktree))
    if stage == "verify":
        commands = benchmark.get("verification_commands", {})
        policy = assurance_policy(config)
        statuses: dict[str, str] = {}
        for assurance_type in policy["types"]:
            command = commands.get(assurance_type)
            if command:
                origin = "benchmark declared independent assurance command"
                result = controlled_command(store, identifier=f"stage5-{assurance_type}{attempt_suffix}", command=command, worktree=target, timeout_seconds=timeout_seconds, stage=stage, command_origin=origin)
                statuses[assurance_type] = result["status"]
                store.record_assurance(f"stage5-{assurance_type}{attempt_suffix}", {"assurance_type": assurance_type, "status": result["status"], "stage": stage, "retry_number": retry_number, "summary": "Controlled assurance command result", "command_record": f"commands/{result['id']}.json", "assurance_basis": {"command_origin": origin, "case_id": case["id"], "rule_ids": case["expected_rule_ids"], "api_ids": case["expected_api_ids"], "non_production_limitation": "Command result is repository evidence, not production validation."}})
            elif assurance_type in policy.get("shared_suite_fallback_allowed_for", []):
                origin = "benchmark shared-suite fallback (functional_test only)"
                result = controlled_command(store, identifier=f"stage5-{assurance_type}{attempt_suffix}", command=benchmark["test_command"], worktree=target, timeout_seconds=timeout_seconds, stage=stage, command_origin=origin)
                statuses[assurance_type] = result["status"]
                store.record_assurance(f"stage5-{assurance_type}{attempt_suffix}", {"assurance_type": assurance_type, "status": result["status"], "stage": stage, "retry_number": retry_number, "summary": "Labelled functional fallback; not duplicated for other assurance types", "command_record": f"commands/{result['id']}.json", "assurance_basis": {"command_origin": origin, "case_id": case["id"], "rule_ids": case["expected_rule_ids"], "api_ids": case["expected_api_ids"], "non_production_limitation": "Shared-suite evidence is not independent contract, regression, or production validation."}})
            else:
                statuses[assurance_type] = "NOT_MEASURED"
                store.record_assurance(f"stage5-{assurance_type}{attempt_suffix}", {"assurance_type": assurance_type, "status": "NOT_MEASURED", "stage": stage, "retry_number": retry_number, "summary": "No independent command configured; not treated as pass", "command_record": None, "assurance_basis": {"command_origin": "not_configured", "case_id": case["id"], "rule_ids": case["expected_rule_ids"], "api_ids": case["expected_api_ids"], "non_production_limitation": "This dimension remains unmeasured until an independent command is configured."}})
            if statuses[assurance_type] not in {"PASS", "NOT_MEASURED"}:
                return "FAIL", f"Stage 5 {assurance_type} command failed", {"assurance_statuses": statuses}
        missing_required = [item for item in policy["required_types"] if statuses.get(item) != "PASS"]
        if missing_required:
            return "BLOCKED", f"Required Stage 5 assurance is not passed: {missing_required}", {"assurance_statuses": statuses}
        return "PASS", "Configured Stage 5 assurance passed; unconfigured dimensions remain explicitly NOT_MEASURED", {"assurance_statuses": statuses, "assurance_complete_indicator": int(all(statuses[item] == "PASS" for item in policy["types"]))}
    result = controlled_command(store, identifier=f"stage6-release-readiness{attempt_suffix}", command=benchmark["release_command"], worktree=target, timeout_seconds=timeout_seconds, stage=stage, command_origin="non-production release-readiness simulation")
    if result["status"] != "PASS":
        return "FAIL", "Non-production release-readiness simulation failed", {"command": result}
    scope = controlled_command(store, identifier=f"stage6-release-scope{attempt_suffix}", command="git status --porcelain", worktree=target, timeout_seconds=timeout_seconds, stage=stage, command_origin="approved source-scope check")
    changed_paths = [line[3:] for line in scope.get("stdout", "").splitlines() if len(line) >= 4]
    allowed = set(case["source_locators"])
    unexpected = sorted(set(changed_paths) - allowed)
    if not changed_paths:
        return "BLOCKED", "Release simulation found no applied source change", {"command": result, "scope": scope}
    if unexpected:
        return "BLOCKED", f"Release simulation found changes outside the approved source scope: {unexpected}", {"command": result, "scope": scope}
    return "PASS", "Non-production release-readiness simulation passed with approved source scope verified", {"command": result, "scope": scope, "changed_paths": changed_paths}


def run_case(store: RunStore, *, source_worktree: Path, provider: ProposalProvider, timeout_seconds: int, emit: Callable[[str], None] | None = None, approved_plan: StagePlan | None = None) -> dict[str, Any]:
    config = store.load_config()
    emit = emit or (lambda _message: None)
    write_json(store.path / "runtime.json", {"provider": config["provider"], "started_at": now_utc()})
    manifest = store.load_manifest()
    if manifest.get("terminal_status"):
        return {"status": manifest["terminal_status"], "run_id": store.run_id, "reused": True}
    threshold = float(config["experiment"]["conditions"]["AI_HITL"]["human_review_threshold"])
    mandatory_stages = set(config["experiment"]["conditions"]["AI_HITL"].get("mandatory_review_stages", []))
    start = _stage_index(manifest.get("current_stage") or LIFECYCLE[0])
    for stage_number, stage in enumerate(LIFECYCLE[start:], start + 1):
        manifest = store.load_manifest()
        label = stage.replace("_", " ").title()
        store.update_manifest(status="RUNNING", current_stage=stage)
        store.append_event("stage_started", {"stage": stage})
        emit(f"Stage {stage_number}/6 — {label}: requesting structured AI plan.")
        plan_reused = bool(approved_plan is not None and approved_plan.stage == stage)
        review_context = manifest.get("review_context") or {}
        retry_resolution = review_context if review_context.get("stage") == stage and review_context.get("action") in RETRY_ACTIONS else None
        retry_number = int(manifest.get("retry_count", 0)) if review_context.get("stage") == stage else 0
        correction = ""
        if retry_resolution:
            correction = "A human reviewer authorized a retry. Treat the recorded human decision as governing evidence, address its rationale, and use the failure context when producing the next plan. Human decision: " + json.dumps(retry_resolution, sort_keys=True)
        try:
            if plan_reused:
                plan = approved_plan
                approved_plan = None
                emit(f"Stage {stage_number}/6 — {label}: executing the exact human-approved plan hash {plan_hash(plan)[:12]}.")
            else:
                plan = _invoke_stage(store, provider, stage, config["provider"], config["source_context"], config["prompt_bundle"], correction=correction, attempt_id_prefix=f"retry-{retry_number}-structured" if retry_resolution else "structured")
        except ProviderError as exc:
            if manifest["condition"] == "AI_HITL":
                request = _request_human_review(store, None, threshold, stage=stage, trigger="provider_failure", failure={"outcome": "FAIL", "reason": str(exc), "retry_number": retry_number})
                emit(f"Stage {stage_number}/6 — {label}: awaiting human review after provider failure.")
                return {"status": "AWAITING_HUMAN_DECISION", "run_id": store.run_id, "review_request": request}
            result = _complete_trace(store, stage, "FAIL", str(exc))
            emit(f"Stage {stage_number}/6 — {label}: FAIL — {exc}")
            emit(f"Case complete: {result['status']}.")
            return result
        except ValueError as exc:
            reason = f"Structured plan validation exhausted: {exc}"
            if manifest["condition"] == "AI_HITL":
                request = _request_human_review(store, None, threshold, stage=stage, trigger="plan_validation_failure", failure={"outcome": "BLOCKED", "reason": reason, "retry_number": retry_number})
                emit(f"Stage {stage_number}/6 — {label}: awaiting human review after plan validation failure.")
                return {"status": "AWAITING_HUMAN_DECISION", "run_id": store.run_id, "review_request": request}
            result = _complete_trace(store, stage, "BLOCKED", reason)
            emit(f"Stage {stage_number}/6 — {label}: BLOCKED — {exc}")
            emit(f"Case complete: {result['status']}.")
            return result
        if retry_resolution:
            _require_fresh_retry_attempt(store, stage=stage, retry_number=retry_number)
            store.append_event("human_guidance_applied", {"stage": stage, "request_id": retry_resolution["request_id"], "retry_number": retry_number, "rationale": retry_resolution["rationale"]})
            store.update_manifest(review_context=None, review_request_id=None)
        if not plan_reused:
            _record_plan(store, plan, config["source_context"])
        emit(f"Stage {stage_number}/6 — {label}: plan accepted — decision={plan.decision}, confidence={plan.confidence:.0%}.")
        needs_review = plan.confidence < threshold or plan.decision in {"BLOCK", "REWORK"}
        if manifest["condition"] == "AI_HITL" and not plan_reused and needs_review:
            request = _request_human_review(store, plan, threshold, mandatory=False, trigger="threshold_or_decision")
            emit(f"Stage {stage_number}/6 — {label}: awaiting human review.")
            return {"status": "AWAITING_HUMAN_DECISION", "run_id": store.run_id, "review_request": request}
        if plan.decision != "PROCEED":
            reason = f"AI decision was {plan.decision}: {plan.rationale}"
            result = _complete_trace(store, stage, "BLOCKED", reason)
            emit(f"Stage {stage_number}/6 — {label}: BLOCKED — AI decision was {plan.decision}.")
            emit(f"Case complete: {result['status']}.")
            return result
        emit(f"Stage {stage_number}/6 — {label}: running controlled stage action.")
        try:
            outcome, reason, extra = _stage_action(store, stage, plan, source_worktree, config["benchmark"], config["case"], provider, timeout_seconds, retry_number=retry_number)
        except (ProviderError, ValueError, StoreError, LifecycleError) as exc:
            outcome = "FAIL" if isinstance(exc, ProviderError) else "BLOCKED"
            reason = f"Stage action failed before completion: {exc}"
            extra = {"exception_type": type(exc).__name__, "error": str(exc)}
            store.append_event("stage_action_error", {"stage": stage, "outcome": outcome, "error": str(exc), "exception_type": type(exc).__name__, "retry_number": retry_number})
        if outcome != "PASS":
            if manifest["condition"] == "AI_HITL":
                failure = {"outcome": outcome, "reason": reason, "details": extra, "retry_number": retry_number}
                store.record_artifact(f"stage-failure-{stage}-{retry_number}", {"kind": "stage_failure", "stage": stage, "failure": failure, "recorded_at": now_utc()})
                current_attempt_evidence = {"kind": "attempt_evidence_pack", "schema_version": "migration-hitl-evidence-v1", "stage": stage, "attempt": retry_number + 1, "plan_hash": plan_hash(plan), "plan": plan.to_dict(), "failure": failure, "command_records": extra, "prior_attempts": [item for item in store.records("artifacts") if item.get("kind") in {"stage_failure", "human_review_resolution"}], "final_evidence_rule": "current_attempt_only", "recorded_at": now_utc()}
                store.record_artifact(f"attempt-evidence-{stage}-{retry_number}", current_attempt_evidence)
                recovery_plan: StagePlan | None = None
                try:
                    recovery_plan = _invoke_stage(store, provider=provider, stage=stage, settings=config["provider"], source_context=config["source_context"], prompt_bundle=config["prompt_bundle"], correction=f"The current attempt failed at {stage}. Analyze only this failure evidence and produce a concrete corrective plan for a human reviewer. Do not claim the stage passed. Failure evidence: {json.dumps(current_attempt_evidence, sort_keys=True)}", attempt_id_prefix=f"recovery-{stage}-{retry_number + 1}")
                    _record_plan(store, recovery_plan, config["source_context"])
                except (ProviderError, ValueError) as recovery_error:
                    store.record_artifact(f"recovery-analysis-failure-{stage}-{retry_number}", {"kind": "recovery_analysis_failure", "stage": stage, "error": str(recovery_error), "recorded_at": now_utc()})
                recovery_proposal = build_recovery_proposal(stage=stage, prior_plan=plan.to_dict(), recovery_plan=recovery_plan.to_dict() if recovery_plan else None, recovery_plan_hash=plan_hash(recovery_plan) if recovery_plan else None, failure=failure, evidence_ids=[f"attempt-evidence-{stage}-{retry_number}"], retry_number=retry_number + 1)
                request = _request_human_review(store, recovery_plan or plan, threshold, stage=stage, trigger="stage_failure", failure=failure, recovery_proposal=recovery_proposal, current_attempt_evidence=current_attempt_evidence)
                emit(f"Stage {stage_number}/6 — {label}: awaiting human review after {outcome.lower()}.")
                return {"status": "AWAITING_HUMAN_DECISION", "run_id": store.run_id, "review_request": request}
            result = _complete_trace(store, stage, outcome, reason)
            emit(f"Stage {stage_number}/6 — {label}: {outcome} — {reason}")
            emit(f"Case complete: {result['status']}.")
            return result
        if plan_reused:
            store.update_manifest(review_context=None, review_request_id=None)
        _record_stage_pass(store, stage, reason, plan_hash=plan_hash(plan), human_approved=plan_reused, retry_number=retry_number, **extra)
        store.append_event("stage_completed", {"stage": stage, "outcome": "PASS"})
        emit(f"Stage {stage_number}/6 — {label}: PASS — {reason}.")
        if manifest["condition"] == "AI_HITL" and stage in mandatory_stages:
            next_stage = LIFECYCLE[_stage_index(stage) + 1] if _stage_index(stage) + 1 < len(LIFECYCLE) else None
            request = _request_human_review(store, plan, threshold, mandatory=True, stage=stage, trigger="completed_gate_review", resume_stage=next_stage)
            emit(f"Stage {stage_number}/6 — {label}: gate passed; awaiting human review before continuation.")
            return {"status": "AWAITING_HUMAN_DECISION", "run_id": store.run_id, "review_request": request}
    result = _terminalize(store)
    emit(f"Case complete: {result['status']}.")
    return result


def review_state(store: RunStore) -> dict[str, Any]:
    requests = [item for item in store.records("artifacts") if item.get("kind") == "human_review_request"]
    resolutions = [item for item in store.records("artifacts") if item.get("kind") == "human_review_resolution"]
    resolved = {item["request_id"] for item in resolutions}
    return {"run_id": store.run_id, "manifest": store.load_manifest(), "pending_requests": [item for item in requests if item["request_id"] not in resolved], "resolutions": resolutions}


def record_human_review(store: RunStore, *, request_id: str, action: str, reviewer_id: str, reviewer_role: str, rationale: str) -> dict[str, Any]:
    if action not in {"APPROVE", "RETRY", "REWORK", "REJECT"}:
        raise StoreError("Review action must be APPROVE, RETRY, REWORK, or REJECT")
    if not reviewer_id.strip() or not reviewer_role.strip():
        raise StoreError("Reviewer ID and reviewer role are required")
    allowed_roles = set(store.load_config()["experiment"].get("decision_policy", {}).get("allowed_reviewer_roles", []))
    if reviewer_role not in allowed_roles:
        raise StoreError(f"Reviewer role must be one of: {sorted(allowed_roles)}")
    if not rationale.strip():
        raise StoreError("Decision rationale is required for every human decision")
    state = review_state(store)
    request = next((item for item in state["pending_requests"] if item["request_id"] == request_id), None)
    if request is None:
        raise StoreError(f"No pending review request: {request_id}")
    allowed_actions = set(request.get("allowed_actions", ["APPROVE", "REWORK", "REJECT"]))
    if action not in allowed_actions:
        raise StoreError(f"This review request allows only: {sorted(allowed_actions)}")
    retry_before = int(store.load_manifest().get("retry_count", 0))
    if action in RETRY_ACTIONS and retry_before >= MAX_CASE_RETRIES:
        raise StoreError(f"Maximum of {MAX_CASE_RETRIES} retries has been reached for case {store.load_manifest().get('case_id', store.run_id)}")
    retry_after = retry_before + 1 if action in RETRY_ACTIONS else retry_before
    resolution = {"kind": "human_review_resolution", "request_id": request_id, "action": action, "reviewer_id": reviewer_id, "reviewer_role": reviewer_role, "rationale": rationale, "stage": request["stage"], "trigger": request.get("trigger"), "failure": request.get("failure"), "reviewed_plan_hash": request["plan_hash"], "evidence_ids_viewed": request.get("evidence_ids", []), "current_attempt_evidence": request.get("current_attempt_evidence"), "approved_recovery_proposal": request.get("recovery_proposal"), "retry_number": retry_after if action in RETRY_ACTIONS else retry_before, "retry_count_before": retry_before, "retry_count_after": retry_after, "retries_remaining": MAX_CASE_RETRIES - retry_after, "attempt_number": retry_after + 1, "resolved_at": now_utc()}
    if action in RETRY_ACTIONS:
        retry_context = build_retry_context(decision=resolution, request=request, next_attempt=retry_after + 1)
        resolution["retry_context"] = retry_context
    store.record_artifact(f"{request_id}-resolution", resolution)
    if action in RETRY_ACTIONS:
        store.record_artifact(f"retry-context-{request['stage']}-{retry_after}", {"kind": "retry_context", **resolution["retry_context"]})
    store.record_decision(f"human-review-{request_id}", resolution)
    store.update_manifest(status="REVIEW_RESOLVED", current_stage=request.get("resume_stage") or request["stage"], review_context=resolution, retry_count=retry_after)
    store.append_event("human_review_resolved", resolution)
    if action in RETRY_ACTIONS:
        store.append_event("human_retry_approved", {"request_id": request_id, "stage": request["stage"], "retry_number": retry_after, "rationale": rationale})
    return resolution


def resume_case(store: RunStore, *, source_worktree: Path, provider: ProposalProvider, timeout_seconds: int) -> dict[str, Any]:
    manifest = store.load_manifest()
    resolution = manifest.get("review_context")
    if not resolution:
        events = store.records("events")
        if events and events[-1].get("event_type") == "review_continuation_error":
            resolved = [item for item in store.records("artifacts") if item.get("kind") == "human_review_resolution"]
            if resolved:
                resolution = max(resolved, key=lambda item: item.get("resolved_at", ""))
                store.update_manifest(status="REVIEW_RESOLVED", current_stage=resolution.get("stage"), review_context=resolution, review_request_id=None)
                store.append_event("review_continuation_recovered", {"request_id": resolution.get("request_id"), "stage": resolution.get("stage"), "source_error": events[-1].get("payload", {}).get("error")})
    if not resolution:
        raise StoreError("No resolved review is available to resume")
    if resolution["action"] == "REJECT":
        failure = resolution.get("failure") or {}
        outcome = failure.get("outcome") if failure.get("outcome") in {"FAIL", "BLOCKED"} else "BLOCKED"
        return _complete_trace(store, resolution["stage"], outcome, f"Human reviewer rejected continuation: {resolution['rationale']}")
    if resolution["action"] == "APPROVE":
        request = next((item for item in store.records("artifacts") if item.get("kind") == "human_review_request" and item.get("request_id") == resolution["request_id"]), None)
        if request is None:
            raise StoreError("The reviewed plan is missing from the immutable evidence store")
        if request.get("trigger") == "completed_gate_review":
            store.update_manifest(review_context=None, review_request_id=None)
            if request.get("resume_stage"):
                return run_case(store, source_worktree=source_worktree, provider=provider, timeout_seconds=timeout_seconds)
            return _terminalize(store)
        if request.get("plan") is None or resolution.get("reviewed_plan_hash") is None:
            raise StoreError("This failure review has no executable plan; choose RETRY or REJECT")
        approved = plan_from_dict(request["plan"])
        if plan_hash(approved) != resolution["reviewed_plan_hash"]:
            raise StoreError("The human decision is not bound to the recorded plan hash")
        if approved.decision != "PROCEED":
            raise StoreError("Only a reviewed PROCEED plan may be approved for execution; choose RETRY, REWORK, or REJECT")
        return run_case(store, source_worktree=source_worktree, provider=provider, timeout_seconds=timeout_seconds, approved_plan=approved)
    if resolution["action"] in RETRY_ACTIONS:
        # A retry/rework decision approves the recovery evidence and its bounded
        # retry context, not execution of a possibly non-PROCEED recovery plan.
        # run_case consumes that context, creates a fresh plan for the failed
        # stage, and routes any new low-confidence/BLOCK/REWORK plan to HITL.
        request = next((item for item in store.records("artifacts") if item.get("kind") == "human_review_request" and item.get("request_id") == resolution["request_id"]), None)
        if request is None:
            raise StoreError("The retry request is missing from the immutable evidence store")
        if request.get("plan_hash") != resolution.get("reviewed_plan_hash"):
            raise StoreError("The approved retry evidence hash does not match the recorded human decision")
        return run_case(store, source_worktree=source_worktree, provider=provider, timeout_seconds=timeout_seconds)
    return run_case(store, source_worktree=source_worktree, provider=provider, timeout_seconds=timeout_seconds)
