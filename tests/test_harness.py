from __future__ import annotations

import json
import inspect
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
import sys
import weakref
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from experiment.autonomy import _validate_required_plan_evidence, parse_stage_plan, record_human_review, resume_case, run_case
from experiment.metrics import compute_metrics
from experiment.models import ModelInvocation, now_utc
from experiment.pipeline import validate_study, wait_for_hitl_and_continue
from experiment.provider import LiveProvider, stage_plan_schema
from experiment.review_ui import Handler, _queue_refresh_script
from experiment.review_service import HEALTH_CONTRACT
from experiment.store import RunStore


class SequencedProvider:
    def propose(self, *, stage, system_prompt, user_prompt, settings, artifact_hashes):
        kinds = {"discover_and_assess": "source_analysis", "recover_and_plan": "recovered_rule", "prepare": "traceability", "transform_and_integrate": "transformation_scope", "verify": "verification_plan", "release_observe_improve": "release_plan"}
        patch = ""
        paths = []
        if stage == "transform_and_integrate":
            paths = ["src/Example.java"]
            patch = "--- a/src/Example.java\n+++ b/src/Example.java\n@@ -1 +1 @@\n-class Example {}\n+class Example { int migrated() { return 1; } }\n"
        value = {"stage": stage, "decision": "PROCEED", "confidence": .95, "rationale": "Synthetic valid plan.", "evidence": [{"id": f"E-{stage}", "claim_type": kinds[stage], "claim": "Synthetic evidence.", "source": "fixture", "trace_links": [{"relation": "supports", "target_id": "fixture"}]}], "changed_paths": paths, "patch": patch}
        now = now_utc()
        invocation_number = getattr(self, "_invocation_number", 0) + 1
        self._invocation_number = invocation_number
        return json.dumps(value), ModelInvocation(f"i-{stage}-{invocation_number}", stage, "test", "test", "test", "p", "o", now, now, "SUCCESS")


class LowConfidenceFirstProvider(SequencedProvider):
    def __init__(self):
        self.calls = []

    def propose(self, **kwargs):
        self.calls.append(kwargs["stage"])
        text, invocation = super().propose(**kwargs)
        if kwargs["stage"] == "discover_and_assess":
            value = json.loads(text)
            value["confidence"] = 0.5
            text = json.dumps(value)
        return text, invocation


class RetryReworkProvider:
    """Returns a fresh rework plan to verify it is routed back to HITL."""
    def __init__(self):
        self.calls = []
        self.prompts = []

    def propose(self, *, stage, system_prompt, user_prompt, settings, artifact_hashes):
        self.calls.append(stage)
        self.prompts.append(user_prompt)
        now = now_utc()
        plan = {
            "stage": stage,
            "decision": "REWORK",
            "confidence": 0.8,
            "rationale": "Fresh retry plan still requires review.",
            "evidence": [{"id": "E-retry", "claim_type": "verification_plan", "claim": "Retry evidence retained.", "source": "fixture", "trace_links": [{"relation": "supports", "target_id": "fixture"}]}],
            "changed_paths": [],
            "patch": "",
        }
        return json.dumps(plan), ModelInvocation("i-retry", stage, "test", "test", "test", "p", "o", now, now, "SUCCESS")


class HarnessTests(unittest.TestCase):
    def test_missing_required_evidence_is_rejected_before_persistence(self):
        now = now_utc()
        invoke = ModelInvocation("i", "discover_and_assess", "t", "t", "t", "p", "o", now, now, "SUCCESS")
        text = json.dumps({"stage": "discover_and_assess", "decision": "PROCEED", "confidence": .9, "rationale": "r", "evidence": [{"id": "E", "claim_type": "wrong", "claim": "c", "source": "s", "trace_links": [{"relation": "supports", "target_id": "s"}]}], "changed_paths": [], "patch": ""})
        plan = parse_stage_plan("discover_and_assess", text, invoke)
        with self.assertRaisesRegex(ValueError, "Missing required"):
            _validate_required_plan_evidence(plan)

    def test_empty_trace_links_are_rejected(self):
        now = now_utc()
        invoke = ModelInvocation("i", "discover_and_assess", "t", "t", "t", "p", "o", now, now, "SUCCESS")
        text = json.dumps({"stage": "discover_and_assess", "decision": "PROCEED", "confidence": .9, "rationale": "r", "evidence": [{"id": "E", "claim_type": "source_analysis", "claim": "c", "source": "s", "trace_links": []}], "changed_paths": [], "patch": ""})
        with self.assertRaisesRegex(ValueError, "trace links"):
            parse_stage_plan("discover_and_assess", text, invoke)

    def test_stage_plan_schema_is_strict(self):
        schema = stage_plan_schema()
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]), {"stage", "decision", "confidence", "rationale", "evidence", "changed_paths", "patch"})
        self.assertEqual(schema["properties"]["evidence"]["items"]["properties"]["trace_links"]["minItems"], 1)

    def test_gemini_request_retains_client_until_request_completes(self):
        events = {"close_calls": 0}

        class FakeModels:
            def __init__(self, owner):
                self.owner = weakref.ref(owner)

            def generate_content(self, **_kwargs):
                owner = self.owner()
                events["owner_available_during_request"] = owner is not None
                events["owner_closed_during_request"] = None if owner is None else owner.closed
                if owner is None or owner.closed:
                    raise RuntimeError("Cannot send a request, as the client has been closed.")
                return types.SimpleNamespace(text='{"stage":"discover_and_assess"}', response_id="response-1", usage_metadata=types.SimpleNamespace(prompt_token_count=1, candidates_token_count=2, thoughts_token_count=None))

        class FakeClient:
            def __init__(self, **_kwargs):
                self.closed = False
                self.models = FakeModels(self)

            def close(self):
                self.closed = True
                events["close_calls"] += 1

        fake_google = types.ModuleType("google")
        fake_genai = types.ModuleType("google.genai")
        fake_types = types.ModuleType("google.genai.types")
        fake_types.GenerateContentConfig = lambda **kwargs: kwargs
        fake_types.ThinkingConfig = lambda **kwargs: kwargs
        fake_genai.Client = FakeClient
        fake_genai.types = fake_types
        fake_google.genai = fake_genai
        with patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types}):
            text, response_id, usage = LiveProvider(Path("."))._gemini({"model_id": "gemini-test"}, "test-key", "system", "user")

        self.assertEqual(text, '{"stage":"discover_and_assess"}')
        self.assertEqual(response_id, "response-1")
        self.assertEqual(usage, {"prompt_token_count": 1, "candidates_token_count": 2})
        self.assertTrue(events["owner_available_during_request"])
        self.assertFalse(events["owner_closed_during_request"])
        self.assertEqual(events["close_calls"], 1)

    def test_validate_study_requires_all_locked_hitl_review_gates(self):
        experiment = {
            "lifecycle": ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"],
            "conditions": {"AI_HITL": {"human_review_threshold": 0.85, "mandatory_review_stages": ["discover_and_assess", "recover_and_plan"]}},
        }
        with patch("experiment.pipeline.load_controls", return_value=(experiment, {"benchmarks": []}, {"cases": []})):
            valid, message = validate_study(Path("."))
        self.assertFalse(valid)
        self.assertIn("mandatory review stages", message)

    def test_hitl_retry_creates_fresh_attempt_and_rereviews_rework(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            stages = ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"]
            context = {"case_id": "T", "source_revision": "revision", "fingerprint": "fingerprint", "files": [{"path": "src/Example.java", "full_sha256": "x", "excerpt_sha256": "y", "excerpt": "class Example {}"}]}
            config = {"experiment": {"lifecycle": stages, "reliability_policy": {"max_structured_output_retries": 2, "max_diff_retries": 2}, "conditions": {"AI_HITL": {"human_review_threshold": .85, "mandatory_review_stages": []}}, "decision_policy": {"allowed_reviewer_roles": ["migration-reviewer"]}}, "benchmark": {"id": "t"}, "case": {"id": "T"}, "provider": {"provider": "test"}, "source_context": context, "prompt_bundle": "contract"}
            store = RunStore.create(root, "run-hitl-retry", {"benchmark_id": "t", "case_id": "T", "condition": "AI_HITL", "replicate": 1, "seed": 1, "provider": {"provider": "test"}, "source_worktree": str(source), "identity_digest": "test"}, config)
            recovery_plan = {"stage": "verify", "decision": "REWORK", "confidence": .8, "rationale": "The failed verification needs correction.", "evidence": [{"id": "E-recovery", "claim_type": "verification_plan", "claim": "Recovery evidence retained.", "source": "fixture", "trace_links": [{"relation": "supports", "target_id": "fixture"}]}], "changed_paths": [], "patch": ""}
            request_id = "human-review-retry-fixture"
            store.record_artifact(request_id, {"kind": "human_review_request", "request_id": request_id, "stage": "verify", "resume_stage": None, "confidence": .8, "threshold": .85, "decision": "REWORK", "rationale": recovery_plan["rationale"], "plan": recovery_plan, "plan_hash": "recovery-plan-hash", "evidence_ids": ["E-recovery"], "mandatory": False, "trigger": "stage_failure", "failure": {"outcome": "FAIL", "reason": "Functional verification failed.", "retry_number": 0}, "recovery_proposal": {"failed_stage": "verify"}, "current_attempt_evidence": {"stage": "verify"}, "retry_count": 0, "max_retries": 5, "retries_remaining": 5, "attempt_number": 1, "retry_available": True, "allowed_actions": ["RETRY", "REJECT"], "allowed_reviewer_roles": ["migration-reviewer"], "status": "PENDING", "created_at": now_utc()})
            record_human_review(store, request_id=request_id, action="RETRY", reviewer_id="reviewer-1", reviewer_role="migration-reviewer", rationale="Authorize a bounded retry with the recorded evidence.")

            provider = RetryReworkProvider()
            resumed = resume_case(store, source_worktree=source, provider=provider, timeout_seconds=30)

            self.assertEqual(resumed["status"], "AWAITING_HUMAN_DECISION")
            self.assertEqual(provider.calls, ["verify"])
            self.assertIn("A human reviewer authorized a retry.", provider.prompts[0])
            self.assertIsNone(store.load_manifest()["terminal_status"])
            retry_attempts = list((store.path / "ai_attempts").glob("retry-1-structured-verify-*.json"))
            self.assertEqual(len(retry_attempts), 1)
            self.assertEqual(json.loads(retry_attempts[0].read_text())["invocation"]["invocation_id"], "i-retry")
            fresh_request = next(item for item in store.records("artifacts") if item.get("kind") == "human_review_request" and item["request_id"] != request_id)
            self.assertEqual(fresh_request["stage"], "verify")
            self.assertEqual(fresh_request["trigger"], "threshold_or_decision")
            self.assertEqual(fresh_request["retry_count"], 1)
            self.assertEqual(fresh_request["allowed_actions"], ["RETRY", "REWORK", "REJECT"])
            self.assertTrue(store.verify_event_chain()[0])

    def test_review_ui_records_decisions_without_executing_pipeline_code(self):
        self.assertNotIn("resume_case(", inspect.getsource(Handler.do_POST))

    def test_review_ui_refreshes_when_the_review_queue_changes(self):
        source = inspect.getsource(Handler.do_GET) + inspect.getsource(_queue_refresh_script)
        self.assertIn('self.path == "/api/queue"', source)
        self.assertIn("setInterval(refreshReviewQueue, 1500)", source)
        self.assertIn("cache: 'no-store'", source)
        self.assertIn("supervised-v1", HEALTH_CONTRACT["version"])

    def test_supervisor_restarts_review_ui_for_pending_decision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            config = {"experiment": {"lifecycle": ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"], "conditions": {"AI_HITL": {"human_review_threshold": .85, "mandatory_review_stages": []}}, "decision_policy": {"allowed_reviewer_roles": ["migration-reviewer"]}}, "provider": {}, "benchmark": {}, "case": {}, "source_context": {"files": []}, "prompt_bundle": ""}
            store = RunStore.create(root, "run-ui-supervisor", {"benchmark_id": "fixture", "case_id": "T", "condition": "AI_HITL", "replicate": 1, "seed": 1, "source_worktree": str(source), "identity_digest": "fixture"}, config)
            request = {"kind": "human_review_request", "request_id": "ui-supervisor-request", "stage": "discover_and_assess", "resume_stage": "recover_and_plan", "confidence": .9, "threshold": .85, "decision": "PROCEED", "rationale": "fixture", "plan": {"stage": "discover_and_assess", "decision": "PROCEED", "confidence": .9, "rationale": "fixture", "evidence": [], "changed_paths": [], "patch": ""}, "plan_hash": "fixture", "evidence_ids": [], "mandatory": True, "trigger": "completed_gate_review", "failure": None, "retry_count": 0, "max_retries": 5, "retries_remaining": 5, "attempt_number": 1, "retry_available": True, "allowed_actions": ["APPROVE", "REJECT"], "allowed_reviewer_roles": ["migration-reviewer"], "status": "PENDING", "created_at": now_utc()}
            store.record_artifact("ui-supervisor-request", request)
            resumed, messages = [], []
            def resolve_pending_review(_seconds):
                record_human_review(store, request_id="ui-supervisor-request", action="APPROVE", reviewer_id="reviewer", reviewer_role="migration-reviewer", rationale="Continue after the local UI restarted.")
            def fake_resume(case_store, **_kwargs):
                resumed.append(case_store.run_id)
                case_store.update_manifest(status="COMPLETED", terminal_status="COMPLETED", current_stage=None)
                return {"status": "COMPLETED"}
            ui = {"url": "http://127.0.0.1:8765/", "port": 8765, "pid": 12345, "started": True, "health": HEALTH_CONTRACT}
            with patch("experiment.pipeline.ensure_review_ui", return_value=ui) as ensure, patch("experiment.pipeline.time.sleep", side_effect=resolve_pending_review), patch("experiment.pipeline.resume_case", side_effect=fake_resume), patch("experiment.pipeline.execute_selected_benchmark", return_value=("COMPLETED", {"status": "COMPLETED", "runs": []})):
                status, _ = wait_for_hitl_and_continue(root, initial_status="AWAITING_HUMAN_DECISION", initial_report={"runs": [{"run_id": "run-ui-supervisor"}]}, benchmark={}, cases=[], condition="AI_HITL", replicate=1, seed=1, worktree=source, settings={}, provider=object(), timeout_seconds=1, emit=messages.append, poll_seconds=0)
            self.assertEqual(status, "COMPLETED")
            self.assertEqual(resumed, ["run-ui-supervisor"])
            ensure.assert_called_once_with(root, caller="foreground_hitl_supervisor", open_browser=True)
            self.assertTrue(any("review UI was restarted" in message for message in messages))
            self.assertIn("review_ui_restarted", [event["event_type"] for event in store.records("events")])
            self.assertTrue(store.verify_event_chain()[0])

    def test_foreground_supervisor_resumes_record_only_review_decision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            config = {"experiment": {"lifecycle": ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"], "conditions": {"AI_HITL": {"human_review_threshold": .85, "mandatory_review_stages": []}}, "decision_policy": {"allowed_reviewer_roles": ["migration-reviewer"]}}, "provider": {}, "benchmark": {}, "case": {}, "source_context": {"files": []}, "prompt_bundle": ""}
            store = RunStore.create(root, "run-supervisor", {"benchmark_id": "fixture", "case_id": "T", "condition": "AI_HITL", "replicate": 1, "seed": 1, "source_worktree": str(source), "identity_digest": "fixture"}, config)
            request = {"kind": "human_review_request", "request_id": "fixture-request", "stage": "discover_and_assess", "resume_stage": "recover_and_plan", "confidence": .9, "threshold": .85, "decision": "PROCEED", "rationale": "fixture", "plan": {"stage": "discover_and_assess", "decision": "PROCEED", "confidence": .9, "rationale": "fixture", "evidence": [], "changed_paths": [], "patch": ""}, "plan_hash": "fixture", "evidence_ids": [], "mandatory": True, "trigger": "completed_gate_review", "failure": None, "retry_count": 0, "max_retries": 5, "retries_remaining": 5, "attempt_number": 1, "retry_available": True, "allowed_actions": ["APPROVE", "REJECT"], "allowed_reviewer_roles": ["migration-reviewer"], "status": "PENDING", "created_at": now_utc()}
            store.record_artifact("fixture-request", request)
            record_human_review(store, request_id="fixture-request", action="APPROVE", reviewer_id="reviewer", reviewer_role="migration-reviewer", rationale="Continue under supervisor control.")
            resumed = []
            def fake_resume(case_store, **_kwargs):
                resumed.append(case_store.run_id)
                case_store.update_manifest(status="COMPLETED", terminal_status="COMPLETED", current_stage=None)
                return {"status": "COMPLETED"}
            with patch("experiment.pipeline.resume_case", side_effect=fake_resume), patch("experiment.pipeline.execute_selected_benchmark", return_value=("COMPLETED", {"status": "COMPLETED", "runs": []})):
                status, _ = wait_for_hitl_and_continue(root, initial_status="AWAITING_HUMAN_DECISION", initial_report={"runs": [{"run_id": "run-supervisor"}]}, benchmark={}, cases=[], condition="AI_HITL", replicate=1, seed=1, worktree=source, settings={}, provider=object(), timeout_seconds=1, poll_seconds=0)
            self.assertEqual(status, "COMPLETED")
            self.assertEqual(resumed, ["run-supervisor"])

    def test_hitl_routes_stale_clone_conflict_to_human_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            stages = ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"]
            context = {"case_id": "T", "source_revision": "revision", "fingerprint": "fingerprint", "files": [{"path": "src/Example.java", "full_sha256": "x", "excerpt_sha256": "y", "excerpt": "class Example {}"}]}
            config = {"experiment": {"lifecycle": stages, "reliability_policy": {"max_structured_output_retries": 2, "max_diff_retries": 2}, "conditions": {"AI_HITL": {"human_review_threshold": .85, "mandatory_review_stages": []}}, "decision_policy": {"allowed_reviewer_roles": ["migration-reviewer"]}}, "benchmark": {"id": "t", "source_revision": "revision"}, "case": {"id": "T", "source_locators": ["src/Example.java"]}, "provider": {"provider": "test"}, "source_context": context, "prompt_bundle": "contract"}
            store = RunStore.create(root, "run-hitl-clone-conflict", {"benchmark_id": "t", "case_id": "T", "condition": "AI_HITL", "replicate": 1, "seed": 1, "provider": {"provider": "test"}, "source_worktree": str(source), "identity_digest": "test"}, config)
            (source.parent / ".fmexp-baseline-targets" / store.run_id).mkdir(parents=True)

            result = run_case(store, source_worktree=source, provider=SequencedProvider(), timeout_seconds=30)

            self.assertEqual(result["status"], "AWAITING_HUMAN_DECISION")
            self.assertIsNone(store.load_manifest()["terminal_status"])
            request = next(item for item in store.records("artifacts") if item.get("kind") == "human_review_request")
            self.assertEqual(request["stage"], "discover_and_assess")
            self.assertEqual(request["trigger"], "stage_failure")
            self.assertEqual(request["failure"]["outcome"], "BLOCKED")
            self.assertIn("Run-owned target clone path already exists", request["failure"]["reason"])
            self.assertTrue(store.verify_event_chain()[0])

    def test_full_six_stage_trace_and_hash_ledger(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "src").mkdir(parents=True)
            (source / "src/Example.java").write_text("class Example {}\n")
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(["git", "-C", str(source), "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "source"], check=True)
            rev = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
            context = {"case_id": "T", "source_revision": rev, "fingerprint": "fingerprint", "files": [{"path": "src/Example.java", "full_sha256": "x", "excerpt_sha256": "y", "excerpt": "class Example {}"}]}
            stages = ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"]
            config = {"experiment": {"lifecycle": stages, "reliability_policy": {"max_structured_output_retries": 2, "max_diff_retries": 2}, "conditions": {"AI_HITL": {"human_review_threshold": .85}}, "assurance_policy": {"types": ["functional_test"], "required_types": ["functional_test"], "shared_suite_fallback_allowed_for": ["functional_test"], "full_lifecycle_requires_all_types": True}}, "benchmark": {"id": "t", "source_revision": rev, "test_command": "true", "release_command": "git diff --check", "verification_commands": {}}, "case": {"id": "T", "source_locators": ["src/Example.java"], "expected_rule_ids": ["R"], "expected_api_ids": ["A"]}, "provider": {"provider": "deterministic"}, "source_context": context, "prompt_bundle": "contract"}
            store = RunStore.create(root, "run-test", {"benchmark_id": "t", "case_id": "T", "condition": "AI_ONLY", "replicate": 1, "seed": 1, "provider": {"provider": "test"}, "source_worktree": str(source), "identity_digest": "test"}, config)
            result = run_case(store, source_worktree=source, provider=SequencedProvider(), timeout_seconds=30)
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual([item["outcome"] for item in store.records("stage_outcomes")], ["PASS"] * 6)
            self.assertTrue(store.verify_event_chain()[0])
            self.assertEqual(compute_metrics(store)["full_lifecycle_success_indicator"], 1)

    def test_not_measured_is_not_failed_measurement(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stages = ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"]
            store = RunStore.create(root, "run-test", {"benchmark_id": "t", "case_id": "T", "condition": "AI_ONLY", "replicate": 1, "seed": 1, "provider": {"provider": "test"}, "identity_digest": "test"}, {"experiment": {"lifecycle": stages}})
            for stage in stages:
                store.record_stage_outcome(stage, "NOT_MEASURED", "upstream failure")
            self.assertIsNone(compute_metrics(store)["stages"]["verify"]["pass_indicator"])

    def test_human_approval_reuses_exact_reviewed_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "src").mkdir(parents=True)
            (source / "src/Example.java").write_text("class Example {}\n")
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(["git", "-C", str(source), "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "source"], check=True)
            rev = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
            context = {"case_id": "T", "source_revision": rev, "fingerprint": "fingerprint", "files": [{"path": "src/Example.java", "full_sha256": "x", "excerpt_sha256": "y", "excerpt": "class Example {}"}]}
            stages = ["discover_and_assess", "recover_and_plan", "prepare", "transform_and_integrate", "verify", "release_observe_improve"]
            config = {"experiment": {"lifecycle": stages, "reliability_policy": {"max_structured_output_retries": 2, "max_diff_retries": 2}, "conditions": {"AI_HITL": {"human_review_threshold": .85, "mandatory_review_stages": []}}, "decision_policy": {"allowed_reviewer_roles": ["migration-reviewer"]}, "assurance_policy": {"types": ["functional_test"], "required_types": ["functional_test"], "shared_suite_fallback_allowed_for": ["functional_test"], "full_lifecycle_requires_all_types": True}}, "benchmark": {"id": "t", "source_revision": rev, "test_command": "true", "release_command": "git diff --check", "verification_commands": {}}, "case": {"id": "T", "source_locators": ["src/Example.java"], "expected_rule_ids": ["R"], "expected_api_ids": ["A"]}, "provider": {"provider": "deterministic"}, "source_context": context, "prompt_bundle": "contract"}
            store = RunStore.create(root, "run-hitl", {"benchmark_id": "t", "case_id": "T", "condition": "AI_HITL", "replicate": 1, "seed": 1, "provider": {"provider": "test"}, "source_worktree": str(source), "identity_digest": "test"}, config)
            provider = LowConfidenceFirstProvider()
            first = run_case(store, source_worktree=source, provider=provider, timeout_seconds=30)
            self.assertEqual(first["status"], "AWAITING_HUMAN_DECISION")
            request = next(item for item in store.records("artifacts") if item.get("kind") == "human_review_request")
            record_human_review(store, request_id=request["request_id"], action="APPROVE", reviewer_id="reviewer-1", reviewer_role="migration-reviewer", rationale="Approved the recorded plan.")
            resumed = resume_case(store, source_worktree=source, provider=provider, timeout_seconds=30)
            self.assertEqual(resumed["status"], "COMPLETED")
            self.assertEqual(provider.calls.count("discover_and_assess"), 1)


if __name__ == "__main__":
    unittest.main()
