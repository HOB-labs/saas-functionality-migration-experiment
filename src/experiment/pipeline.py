"""Benchmark selection, run identity, source provenance, and six-stage execution."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
from hashlib import sha256
import json
import time

from .autonomy import resume_case, review_state, run_case
from .environment import preflight_benchmark_environment, source_context
from .models import ExperimentError, canonical_json, load_json, now_utc, write_json
from .provider import ProposalProvider
from .review_service import ReviewServiceError, ensure_review_ui
from .store import RunStore


def load_controls(root: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    return load_json(root / "config" / "experiment.json"), load_json(root / "config" / "benchmarks.json"), load_json(root / "config" / "functionality_cases.json")


def find_benchmark(registry: dict[str, Any], benchmark_id: str) -> dict[str, Any]:
    item = next((entry for entry in registry["benchmarks"] if entry["id"] == benchmark_id), None)
    if not item:
        raise ExperimentError(f"Unknown benchmark: {benchmark_id}")
    return item


def selected_cases(catalogue: dict[str, Any], benchmark_id: str) -> list[dict[str, Any]]:
    cases = [item for item in catalogue["cases"] if item["benchmark_id"] == benchmark_id]
    if len(cases) != 3:
        raise ExperimentError(f"Benchmark {benchmark_id} must have exactly three registered cases")
    return cases


def validate_study(root: Path) -> tuple[bool, str]:
    try:
        experiment, registry, catalogue = load_controls(root)
        if tuple(experiment["lifecycle"]) != ("discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"):
            return False, "Experiment lifecycle must contain the controlled six Functionality Migration stages in order"
        if float(experiment["conditions"]["AI_HITL"]["human_review_threshold"]) != 0.85:
            return False, "AI_HITL human review threshold must be locked at 0.85"
        mandatory_reviews = set(experiment["conditions"]["AI_HITL"].get("mandatory_review_stages", []))
        required_mandatory_reviews = {"discover_and_assess", "recover_and_plan", "verify", "release_observe_improve"}
        if mandatory_reviews != required_mandatory_reviews:
            return False, f"AI_HITL mandatory review stages must be exactly {sorted(required_mandatory_reviews)}"
        if int(experiment["reliability_policy"].get("max_case_retries", 0)) != 5:
            return False, "Each case must allow exactly five HITL retries"
        assurance = experiment["assurance_policy"]
        assurance_types = set(assurance["types"])
        if not assurance_types or not set(assurance["required_types"]).issubset(assurance_types):
            return False, "Assurance required_types must be a non-empty subset of assurance types"
        if not set(assurance["shared_suite_fallback_allowed_for"]).issubset({"functional_test"}):
            return False, "The shared-suite fallback is allowed only for functional_test"
        decision_policy = experiment["decision_policy"]
        if not decision_policy["allowed_reviewer_roles"] or not decision_policy.get("approval_binds_exact_plan"):
            return False, "Decision policy must define reviewer roles and exact-plan approval binding"
        for benchmark in registry["benchmarks"]:
            if len(str(benchmark["source_revision"])) != 40:
                return False, f"Benchmark {benchmark['id']} has an invalid source revision"
            if not set(benchmark.get("verification_commands", {})).issubset(assurance_types):
                return False, f"Benchmark {benchmark['id']} has an unsupported verification command type"
            members = selected_cases(catalogue, benchmark["id"])
            for case in members:
                manifest = root / case["ground_truth_manifest"]
                if not manifest.is_file():
                    return False, f"Missing ground-truth manifest: {manifest}"
                if load_json(manifest).get("status") != "STUDY_AUTHORIZED":
                    return False, f"Case {case['id']} is not STUDY_AUTHORIZED"
        return True, "Structural controls validated. AI_ONLY is a locked research control; AI_HITL requires review after discover_and_assess, recover_and_plan, verify, and release_observe_improve, and on low-confidence, blocked, or failed actions. It uses exact-plan approval binding, five retries per case, explicit NOT_MEASURED assurance dimensions, pinned sources, isolated clones, command logs, and an immutable event chain."
    except (ExperimentError, KeyError, TypeError, ValueError) as exc:
        return False, str(exc)


def _run_identity(benchmark: dict[str, Any], case: dict[str, Any], condition: str, replicate: int, seed: int, settings: dict[str, Any], context: dict[str, Any], experiment: dict[str, Any]) -> tuple[str, str]:
    payload = {"benchmark_id": benchmark["id"], "case_id": case["id"], "source_revision": benchmark["source_revision"], "condition": condition, "replicate": replicate, "seed": seed, "provider": {key: value for key, value in settings.items() if "key" not in key.lower()}, "source_context_fingerprint": context["fingerprint"], "experiment_schema_version": experiment["schema_version"], "prompt_bundle_sha256": sha256((Path(__file__).resolve().parents[2] / "config" / "prompt_bundle.md").read_bytes()).hexdigest()}
    digest = sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return f"run-{digest[:20]}", digest


def execute_selected_benchmark(root: Path, *, benchmark: dict[str, Any], cases: list[dict[str, Any]], condition: str, replicate: int, seed: int, worktree: Path, settings: dict[str, Any], provider: ProposalProvider, timeout_seconds: int, emit: Callable[[str], None] | None = None) -> tuple[str, dict[str, Any]]:
    if condition not in {"AI_ONLY", "AI_HITL"}:
        raise ExperimentError("condition must be AI_ONLY or AI_HITL")
    experiment, _, _ = load_controls(root)
    emit = emit or (lambda message: None)
    preflight = preflight_benchmark_environment(worktree, benchmark, cases)
    if preflight["status"] != "READY":
        report = {"selection": {"benchmark_id": benchmark["id"], "condition": condition, "replicate": replicate, "seed": seed}, "status": "BLOCKED", "reason": "Local execution environment is not ready. No provider inference, frozen proposal, or case-run record was created.", "preflight": preflight}
        reports = root / "results" / "execution-reports"; reports.mkdir(parents=True, exist_ok=True)
        path = reports / f"execute-{now_utc().replace(':','-')}.json"; write_json(path, report)
        report["report"] = str(path.relative_to(root))
        return "BLOCKED", report
    runs: list[dict[str, Any]] = []
    for ordinal, case in enumerate(cases, 1):
        emit(f"Case {ordinal}/{len(cases)} — {case['id']}: collecting source-pinned context and running six lifecycle stages.")
        context = source_context(worktree, case, int(experiment["source_context_policy"]["max_excerpt_bytes"]))
        run_id, identity = _run_identity(benchmark, case, condition, replicate, seed + ordinal - 1, settings, context, experiment)
        case_emit = lambda message, ordinal=ordinal, case_id=case["id"]: emit(f"Case {ordinal}/{len(cases)} — {case_id}: {message}")
        if (root / "results" / run_id / "manifest.json").is_file():
            store = RunStore.open(root, run_id)
            manifest = store.load_manifest()
            if manifest.get("terminal_status"):
                runs.append({"case_id": case["id"], "run_id": run_id, "status": manifest["terminal_status"], "reused": True})
                recorded = {item["stage"]: item["outcome"] for item in store.records("stage_outcomes")}
                for stage_number, stage in enumerate(experiment["lifecycle"], 1):
                    emit(f"Case {ordinal}/{len(cases)} — {case['id']}: Stage {stage_number}/6 — {stage.replace('_', ' ').title()}: recorded outcome {recorded.get(stage, 'NOT_MEASURED')} (reused run).")
                emit(f"Case {ordinal}/{len(cases)} — {case['id']}: reusing immutable matching run {run_id}.")
                continue
            emit(f"Case {ordinal}/{len(cases)} — {case['id']}: resuming non-terminal run {run_id} from {manifest.get('current_stage') or 'the current lifecycle stage'}.")
            outcome = run_case(store, source_worktree=worktree.resolve(), provider=provider, timeout_seconds=timeout_seconds, emit=case_emit)
            runs.append({"case_id": case["id"], "run_id": run_id, **outcome})
            if outcome.get("status") == "AWAITING_HUMAN_DECISION":
                break
            continue
        snapshot = {"experiment": experiment, "benchmark": benchmark, "case": case, "provider": {**settings, "provider_transport_attempts": int(experiment["reliability_policy"]["provider_transport_attempts"])}, "source_context": context, "prompt_bundle": (root / "config" / "prompt_bundle.md").read_text(encoding="utf-8")}
        manifest = {"benchmark_id": benchmark["id"], "case_id": case["id"], "condition": condition, "replicate": replicate, "seed": seed + ordinal - 1, "source_revision": benchmark["source_revision"], "source_worktree": str(worktree.resolve()), "source_context_fingerprint": context["fingerprint"], "provider": {key: value for key, value in settings.items() if "key" not in key.lower()}, "identity_digest": identity}
        store = RunStore.create(root, run_id, manifest, snapshot)
        store.record_artifact("source-context", context)
        outcome = run_case(store, source_worktree=worktree.resolve(), provider=provider, timeout_seconds=timeout_seconds, emit=case_emit)
        runs.append({"case_id": case["id"], "run_id": run_id, **outcome})
        if outcome.get("status") == "AWAITING_HUMAN_DECISION":
            break
    statuses = [item["status"] for item in runs]
    overall = "COMPLETED" if statuses and all(value == "COMPLETED" for value in statuses) else "AWAITING_HUMAN_DECISION" if any(value == "AWAITING_HUMAN_DECISION" for value in statuses) else "PARTIAL_FAILURE" if any(value in {"FAILED", "BLOCKED"} for value in statuses) else "INCOMPLETE"
    report = {"selection": {"benchmark_id": benchmark["id"], "case_count": len(cases), "condition": condition, "replicate": replicate, "seed": seed}, "preflight": preflight, "runs": runs, "status": overall}
    reports = root / "results" / "execution-reports"; reports.mkdir(parents=True, exist_ok=True)
    path = reports / f"execute-{now_utc().replace(':','-')}.json"; write_json(path, report); report["report"] = str(path.relative_to(root))
    return overall, report


def continue_benchmark_after_case(root: Path, *, run_id: str, provider: ProposalProvider, timeout_seconds: int, emit: Callable[[str], None] | None = None) -> tuple[str, dict[str, Any]]:
    """Resume the selected benchmark after a reviewed case reaches a terminal outcome."""
    store = RunStore.open(root, run_id)
    manifest = store.load_manifest()
    if not manifest.get("terminal_status"):
        return "AWAITING_HUMAN_DECISION", {"status": "AWAITING_HUMAN_DECISION", "runs": [{"case_id": manifest.get("case_id"), "run_id": run_id, "status": manifest.get("status")}]}
    experiment, registry, catalogue = load_controls(root)
    benchmark = find_benchmark(registry, manifest["benchmark_id"])
    cases = selected_cases(catalogue, manifest["benchmark_id"])
    ordinal = next(index for index, case in enumerate(cases) if case["id"] == manifest["case_id"])
    base_seed = int(manifest["seed"]) - ordinal
    return execute_selected_benchmark(root, benchmark=benchmark, cases=cases, condition=manifest["condition"], replicate=int(manifest["replicate"]), seed=base_seed, worktree=Path(manifest["source_worktree"]), settings=store.load_config()["provider"], provider=provider, timeout_seconds=timeout_seconds, emit=emit)


def wait_for_hitl_and_continue(root: Path, *, initial_status: str, initial_report: dict[str, Any], benchmark: dict[str, Any], cases: list[dict[str, Any]], condition: str, replicate: int, seed: int, worktree: Path, settings: dict[str, Any], provider: ProposalProvider, timeout_seconds: int, emit: Callable[[str], None] | None = None, poll_seconds: float = 1.0) -> tuple[str, dict[str, Any]]:
    """Keep the AI_HITL execution alive while reviews are pending and continue case-by-case."""
    if condition != "AI_HITL":
        return initial_status, initial_report
    emit = emit or (lambda message: None)
    status, report = initial_status, initial_report
    last_review_ui_state: tuple[str, str] | None = None
    while status == "AWAITING_HUMAN_DECISION":
        run_ids = [item["run_id"] for item in report.get("runs", []) if item.get("run_id")]
        emit("AI_HITL is waiting for a human decision; the pipeline remains active.")
        while True:
            all_terminal = True
            pending = False
            pending_run_ids: list[str] = []
            for run_id in run_ids:
                try:
                    store = RunStore.open(root, run_id)
                    manifest = store.load_manifest()
                    events = store.records("events")
                    if events and events[-1].get("event_type") == "review_continuation_error":
                        emit(f"Run {run_id} had a continuation error; recovering the recorded human decision.")
                        try:
                            resume_case(store, source_worktree=Path(manifest["source_worktree"]), provider=provider, timeout_seconds=timeout_seconds)
                            manifest = store.load_manifest()
                        except Exception as exc:
                            report["status"] = "PARTIAL_FAILURE"
                            report["continuation_error"] = {"run_id": run_id, "error": str(exc)}
                            return "PARTIAL_FAILURE", report
                    state = review_state(store)
                    if not manifest.get("terminal_status") and not state["pending_requests"] and manifest.get("status") == "REVIEW_RESOLVED":
                        emit(f"Run {run_id} has a recorded human decision; resuming it in the foreground supervisor.")
                        try:
                            resume_case(store, source_worktree=Path(manifest["source_worktree"]), provider=provider, timeout_seconds=timeout_seconds)
                            manifest = store.load_manifest()
                            state = review_state(store)
                        except Exception as exc:
                            store.append_event("review_continuation_error", {"run_id": run_id, "error": str(exc), "exception_type": type(exc).__name__})
                            report["status"] = "PARTIAL_FAILURE"
                            report["continuation_error"] = {"run_id": run_id, "error": str(exc)}
                            return "PARTIAL_FAILURE", report
                    all_terminal = all_terminal and bool(manifest.get("terminal_status"))
                    if state["pending_requests"]:
                        pending = True
                        pending_run_ids.append(run_id)
                except Exception:
                    all_terminal = False
            if all_terminal:
                break
            if pending:
                try:
                    ui = ensure_review_ui(root, caller="foreground_hitl_supervisor", open_browser=True)
                    ready_state = ("ready", ui["url"])
                    if ui["started"]:
                        for pending_run_id in pending_run_ids:
                            RunStore.open(root, pending_run_id).append_event("review_ui_restarted", {"url": ui["url"], "port": ui["port"], "pid": ui["pid"], "mode": "record-only"})
                        emit(f"The local AI_HITL review UI was restarted at {ui['url']}.")
                    last_review_ui_state = ready_state
                except ReviewServiceError as exc:
                    unavailable_state = ("unavailable", str(exc))
                    if last_review_ui_state != unavailable_state:
                        for pending_run_id in pending_run_ids:
                            RunStore.open(root, pending_run_id).append_event("review_ui_unavailable", {"error": str(exc), "mode": "record-only"})
                        emit(f"The local AI_HITL review UI is unavailable; the supervisor will retry automatically: {exc}")
                    last_review_ui_state = unavailable_state
                emit("Human review is pending; recorded rationale and evidence will drive resumption.")
            else:
                emit("The reviewed case is resuming its current stage.")
            time.sleep(poll_seconds)
        status, report = execute_selected_benchmark(root, benchmark=benchmark, cases=cases, condition=condition, replicate=replicate, seed=seed, worktree=worktree, settings=settings, provider=provider, timeout_seconds=timeout_seconds, emit=emit)
    return status, report
