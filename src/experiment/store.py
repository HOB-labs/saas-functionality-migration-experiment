"""Immutable per-run records with a hash-chained event ledger."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any
import json

from .models import ExperimentError, TERMINAL_STATUSES, canonical_json, now_utc, safe_name, write_json


class StoreError(ExperimentError):
    pass


class RunStore:
    """Append-only records for one case run.

    Existing evidence, decisions, plans, command outputs and event entries are never
    overwritten. A terminal manifest cannot be changed except by recomputing
    derived metrics outside the manifest.
    """

    def __init__(self, root: Path, run_id: str):
        self.root = root.resolve()
        self.run_id = run_id
        self.path = self.root / "results" / run_id
        self.events_path = self.path / "events.jsonl"

    @classmethod
    def create(cls, root: Path, run_id: str, manifest: dict[str, Any], run_config: dict[str, Any]) -> "RunStore":
        store = cls(root, run_id)
        if store.path.exists():
            raise StoreError(f"Run directory already exists and is immutable: {store.path}")
        for directory in ("artifacts", "evidence", "decisions", "assurance", "stage_outcomes", "ai_attempts", "commands", "metrics"):
            (store.path / directory).mkdir(parents=True, exist_ok=False) if directory == "artifacts" else (store.path / directory).mkdir(exist_ok=True)
        initial = {
            **manifest,
            "run_id": run_id,
            "status": "INITIALIZED",
            "terminal_status": None,
            "retry_count": int(manifest.get("retry_count") or 0),
            "created_at": now_utc(),
            "updated_at": now_utc(),
            "event_chain_head": None,
            "event_count": 0,
        }
        write_json(store.path / "manifest.json", initial)
        write_json(store.path / "run_config.json", run_config)
        store.append_event("run_initialized", {"run_id": run_id, "identity_digest": manifest.get("identity_digest")})
        return store

    @classmethod
    def open(cls, root: Path, run_id: str) -> "RunStore":
        store = cls(root, run_id)
        if not (store.path / "manifest.json").is_file():
            raise StoreError(f"Run does not exist: {run_id}")
        return store

    def load_manifest(self) -> dict[str, Any]:
        return json.loads((self.path / "manifest.json").read_text(encoding="utf-8"))

    def load_config(self) -> dict[str, Any]:
        return json.loads((self.path / "run_config.json").read_text(encoding="utf-8"))

    def update_manifest(self, **changes: Any) -> dict[str, Any]:
        manifest = self.load_manifest()
        if manifest.get("terminal_status") in TERMINAL_STATUSES:
            prohibited = set(changes) - {"metrics_last_computed_at"}
            if prohibited:
                raise StoreError(f"Terminal run is immutable: {self.run_id}")
        if "terminal_status" in changes and changes["terminal_status"] is not None:
            if changes["terminal_status"] not in TERMINAL_STATUSES:
                raise StoreError(f"Invalid terminal status: {changes['terminal_status']}")
        manifest.update(changes)
        manifest["updated_at"] = now_utc()
        write_json(self.path / "manifest.json", manifest)
        return manifest

    def append_event(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        manifest = self.load_manifest()
        previous = manifest.get("event_chain_head")
        event = {
            "sequence": int(manifest.get("event_count", 0)) + 1,
            "at": now_utc(),
            "event_type": event_type,
            "payload": payload,
            "previous_hash": previous,
        }
        event_hash = sha256(canonical_json(event).encode("utf-8")).hexdigest()
        event["event_hash"] = event_hash
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, sort_keys=True) + "\n")
        manifest["event_count"] = event["sequence"]
        manifest["event_chain_head"] = event_hash
        manifest["updated_at"] = now_utc()
        write_json(self.path / "manifest.json", manifest)
        return event

    def _record(self, category: str, identifier: str, payload: dict[str, Any]) -> Path:
        target = self.path / category / f"{safe_name(identifier)}.json"
        if target.exists():
            raise StoreError(f"Immutable record already exists: {target.relative_to(self.path)}")
        write_json(target, payload)
        self.append_event(f"{category}_recorded", {"path": str(target.relative_to(self.path)), "id": identifier})
        return target

    def record_artifact(self, identifier: str, payload: dict[str, Any]) -> Path:
        return self._record("artifacts", identifier, payload)

    def record_evidence(self, identifier: str, payload: dict[str, Any]) -> Path:
        return self._record("evidence", identifier, payload)

    def record_decision(self, identifier: str, payload: dict[str, Any]) -> Path:
        return self._record("decisions", identifier, payload)

    def record_assurance(self, identifier: str, payload: dict[str, Any]) -> Path:
        return self._record("assurance", identifier, payload)

    def record_attempt(self, identifier: str, payload: dict[str, Any]) -> Path:
        return self._record("ai_attempts", identifier, payload)

    def record_stage_outcome(self, stage: str, outcome: str, reason: str, *, record_id: str | None = None, **extra: Any) -> Path:
        if outcome not in {"PASS", "FAIL", "BLOCKED", "NOT_MEASURED"}:
            raise StoreError(f"Invalid stage outcome: {outcome}")
        ordinal = self.load_config()["experiment"]["lifecycle"].index(stage) + 1
        return self._record("stage_outcomes", record_id or f"{ordinal:02d}-{stage}", {"stage": stage, "outcome": outcome, "reason": reason, "recorded_at": now_utc(), **extra})

    def records(self, category: str) -> list[dict[str, Any]]:
        directory = self.path / category
        if category == "events":
            return [json.loads(line) for line in self.events_path.read_text(encoding="utf-8").splitlines() if line]
        if not directory.exists():
            return []
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.json"))]

    def verify_event_chain(self) -> tuple[bool, str]:
        previous = None
        count = 0
        for event in self.records("events"):
            digest_payload = {key: value for key, value in event.items() if key != "event_hash"}
            actual = sha256(canonical_json(digest_payload).encode("utf-8")).hexdigest()
            if event.get("previous_hash") != previous or event.get("event_hash") != actual:
                return False, f"Event chain mismatch at sequence {event.get('sequence')}"
            previous = actual
            count += 1
        manifest = self.load_manifest()
        if manifest.get("event_chain_head") != previous or manifest.get("event_count") != count:
            return False, "Manifest event-chain head or count does not match ledger"
        return True, "Event chain verified"
