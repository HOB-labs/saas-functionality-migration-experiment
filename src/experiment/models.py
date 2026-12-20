"""Shared types and deterministic helpers for the recovered experiment harness."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any
import json
import re

LIFECYCLE = (
    "discover_and_assess",
    "recover_and_plan",
    "prepare",
    "transform_and_integrate",
    "verify",
    "release_observe_improve",
)
STAGE_OUTCOMES = {"PASS", "FAIL", "BLOCKED", "NOT_MEASURED"}
TERMINAL_STATUSES = {"COMPLETED", "FAILED", "BLOCKED", "INCOMPLETE", "CANCELLED"}


class ExperimentError(RuntimeError):
    """Raised for a controlled, user-actionable harness failure."""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-.") or "item"


def load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExperimentError(f"Missing required file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ExperimentError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ExperimentError(f"JSON root must be an object: {path}")
    return payload


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


@dataclass(frozen=True)
class ModelInvocation:
    invocation_id: str
    stage: str
    provider: str
    model_id: str
    model_snapshot: str
    prompt_digest: str
    output_hash: str
    started_at: str
    ended_at: str
    status: str
    response_id: str | None = None
    token_usage: dict[str, int] | None = None
    retry_count: int = 0
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class StagePlan:
    stage: str
    decision: str
    confidence: float
    rationale: str
    evidence: list[dict[str, Any]]
    changed_paths: list[str]
    patch: str
    invocation: ModelInvocation

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["invocation"] = self.invocation.to_dict()
        return value
