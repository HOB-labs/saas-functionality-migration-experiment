"""Provider profiles, secret-safe readiness checks, and strict stage-plan adapters."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import json
import os
import re
import time
import uuid

from .models import ExperimentError, ModelInvocation, now_utc, sha256_text, write_json


class ProviderError(ExperimentError):
    pass


BUILTIN_PROFILES = {
    "gemini": {"profile": "gemini", "display_name": "Google Gemini", "provider": "gemini", "api_key_env": "GEMINI_API_KEY", "model_id": "gemini-2.5-flash", "model_snapshot": "Default Gemini profile: gemini-2.5-flash via native google-genai", "request_timeout_seconds": 90, "max_output_tokens": 12000, "structured_output_thinking_budget": 0, "configuration_approval_id": "DEFAULT_GEMINI_PROFILE"},
    "openai": {"profile": "openai", "display_name": "OpenAI", "provider": "openai", "api_key_env": "OPENAI_API_KEY", "api_base_env": "OPENAI_API_BASE", "model_id": "gpt-5-mini", "model_snapshot": "Default OpenAI profile: gpt-5-mini via Chat Completions", "request_timeout_seconds": 90, "max_output_tokens": 12000, "reasoning_effort": "low", "configuration_approval_id": "DEFAULT_OPENAI_PROFILE"},
}

REQUIRED_EVIDENCE_TYPES = {
    "discover_and_assess": "source_analysis",
    "recover_and_plan": "recovered_rule",
    "prepare": "traceability",
    "transform_and_integrate": "transformation_scope",
    "verify": "verification_plan",
    "release_observe_improve": "release_plan",
}


def _load_dotenv(root: Path) -> None:
    path = root / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line[7:].strip() if line.startswith("export ") else line
        if "=" in line:
            key, value = line.split("=", 1)
            if key.strip() and key.strip() not in os.environ:
                os.environ[key.strip()] = value.strip().strip("'\"")


def parse_json_response(text: str) -> Any:
    """Parse structured provider output, tolerating a Markdown JSON fence."""
    candidate = text.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        lines = lines[1:] if lines and lines[0].strip().startswith("```") else lines
        lines = lines[:-1] if lines and lines[-1].strip() == "```" else lines
        candidate = "\n".join(lines).strip()
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        return parsed
    except json.JSONDecodeError as original:
        decoder = json.JSONDecoder()
        for start in (index for index, char in enumerate(candidate) if char == "{"):
            try:
                parsed, _ = decoder.raw_decode(candidate[start:])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
        raise original


def profile_path(root: Path) -> Path:
    return root / "config" / "provider.json"


def active_settings(root: Path) -> dict[str, Any]:
    _load_dotenv(root)
    path = profile_path(root)
    if not path.is_file():
        raise ProviderError("No provider profile is active. Run: python3 run_experiment.py provider use --profile gemini")
    settings = json.loads(path.read_text(encoding="utf-8"))
    if settings.get("provider") not in {"openai", "gemini"}:
        raise ProviderError("Active provider profile is invalid")
    return settings


def use_profile(root: Path, profile: str) -> dict[str, Any]:
    if profile not in BUILTIN_PROFILES:
        raise ProviderError(f"Unsupported profile {profile!r}; choose gemini or openai")
    settings = {**BUILTIN_PROFILES[profile], "locked_at": now_utc(), "schema_version": "2.0.0-recovered"}
    write_json(profile_path(root), settings)
    snapshots = root / "config" / "provider-profiles"
    snapshots.mkdir(parents=True, exist_ok=True)
    write_json(snapshots / f"{profile}-{settings['locked_at'].replace(':', '-')}.json", settings)
    return settings


def save_key(root: Path, profile: str, key: str) -> dict[str, Any]:
    if profile not in BUILTIN_PROFILES or not key.strip():
        raise ProviderError("A supported profile and non-empty key are required")
    env_name = BUILTIN_PROFILES[profile]["api_key_env"]
    path = root / ".env"
    prior = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = [line for line in prior.splitlines() if not re.match(rf"\s*(?:export\s+)?{re.escape(env_name)}=", line)]
    lines.append(f"export {env_name}='{key.strip()}'")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    os.environ[env_name] = key.strip()
    return {"status": "KEY_STORED_LOCALLY", "profile": profile, "api_key_env": env_name, "storage": ".env (mode 0600, ignored by Git)"}


def stage_plan_schema() -> dict[str, Any]:
    trace = {"type": "object", "additionalProperties": False, "required": ["relation", "target_id"], "properties": {"relation": {"type": "string"}, "target_id": {"type": "string"}}}
    evidence = {"type": "object", "additionalProperties": False, "required": ["id", "claim_type", "claim", "source", "trace_links"], "properties": {"id": {"type": "string"}, "claim_type": {"type": "string", "enum": sorted(set(REQUIRED_EVIDENCE_TYPES.values()))}, "claim": {"type": "string"}, "source": {"type": "string"}, "trace_links": {"type": "array", "minItems": 1, "items": trace}}}
    return {"type": "object", "additionalProperties": False, "required": ["stage", "decision", "confidence", "rationale", "evidence", "changed_paths", "patch"], "properties": {"stage": {"type": "string"}, "decision": {"type": "string", "enum": ["PROCEED", "BLOCK", "REWORK"]}, "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "rationale": {"type": "string"}, "evidence": {"type": "array", "items": evidence}, "changed_paths": {"type": "array", "items": {"type": "string"}}, "patch": {"type": "string"}}}


class ProposalProvider(Protocol):
    def propose(self, *, stage: str, system_prompt: str, user_prompt: str, settings: dict[str, Any], artifact_hashes: list[str]) -> tuple[str, ModelInvocation]: ...


class DeterministicProvider:
    """Test-only provider; never offered as a study treatment profile."""
    def __init__(self, confidence: float = 0.95, decision: str = "PROCEED", patch: str = ""):
        self.confidence, self.decision, self.patch = confidence, decision, patch

    def propose(self, *, stage: str, system_prompt: str, user_prompt: str, settings: dict[str, Any], artifact_hashes: list[str]) -> tuple[str, ModelInvocation]:
        text = json.dumps({"stage": stage, "decision": self.decision, "confidence": self.confidence, "rationale": "Deterministic test plan.", "evidence": [{"id": f"E-{stage}", "claim_type": "source_analysis", "claim": "Test evidence retained.", "source": "test fixture", "trace_links": [{"relation": "supports", "target_id": "test-fixture"}]}], "changed_paths": [], "patch": self.patch})
        now = now_utc()
        return text, ModelInvocation(str(uuid.uuid4()), stage, "deterministic", "test", "test-only", sha256_text(system_prompt + user_prompt), sha256_text(text), now, now, "SUCCESS")


class LiveProvider:
    def __init__(self, root: Path):
        self.root = root

    def _openai(self, settings: dict[str, Any], key: str, system_prompt: str, user_prompt: str) -> tuple[str, str | None, dict[str, int] | None]:
        base = os.environ.get(settings.get("api_base_env", "OPENAI_API_BASE"), "https://api.openai.com/v1").rstrip("/")
        payload: dict[str, Any] = {"model": settings["model_id"], "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}], "max_completion_tokens": int(settings.get("max_output_tokens", 12000)), "response_format": {"type": "json_schema", "json_schema": {"name": "functionality_migration_stage_plan_v1", "strict": True, "schema": stage_plan_schema()}}}
        if str(settings["model_id"]).startswith("gpt-5"):
            payload["reasoning_effort"] = settings.get("reasoning_effort", "low")
        else:
            payload["temperature"] = 0
        request = Request(base + "/chat/completions", data=json.dumps(payload).encode("utf-8"), headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=int(settings.get("request_timeout_seconds", 90))) as response:
                data = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise ProviderError(f"Provider returned HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1000]}") from exc
        except URLError as exc:
            raise ProviderError(f"Provider connection failed: {exc.reason}") from exc
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content"))
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("Provider completion content was empty")
        usage = {key: int(value) for key, value in (data.get("usage") or {}).items() if isinstance(value, int)} or None
        return content, data.get("id"), usage

    def _gemini(self, settings: dict[str, Any], key: str, system_prompt: str, user_prompt: str) -> tuple[str, str | None, dict[str, int] | None]:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise ProviderError("google-genai is unavailable. Run ./scripts/setup-environment.sh") from exc
        # Keep a strong reference for the full request. google-genai 2.x closes
        # temporary Client instances in __del__, which can otherwise close the
        # transport while its Models helper is still issuing this request.
        client = genai.Client(api_key=key)
        try:
            response = client.models.generate_content(model=settings["model_id"], contents=user_prompt, config=types.GenerateContentConfig(system_instruction=system_prompt, response_mime_type="application/json", response_json_schema=stage_plan_schema(), max_output_tokens=int(settings.get("max_output_tokens", 12000)), thinking_config=types.ThinkingConfig(thinking_budget=int(settings.get("structured_output_thinking_budget", 0)))))
        except Exception as exc:
            raise ProviderError(f"Gemini provider request failed: {str(exc)[:1000]}") from exc
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("Provider completion content was empty")
        metadata = getattr(response, "usage_metadata", None)
        usage = {name: int(getattr(metadata, name)) for name in ("prompt_token_count", "candidates_token_count", "thoughts_token_count") if isinstance(getattr(metadata, name, None), int)} if metadata else None
        return text, getattr(response, "response_id", None), usage or None

    def propose(self, *, stage: str, system_prompt: str, user_prompt: str, settings: dict[str, Any], artifact_hashes: list[str]) -> tuple[str, ModelInvocation]:
        key = os.environ.get(settings["api_key_env"], "")
        if not key:
            raise ProviderError(f"{settings['api_key_env']} is not set. Export it or save it with provider set-key.")
        attempts = int(settings.get("provider_transport_attempts", 3))
        started, last_error = now_utc(), None
        for attempt in range(attempts):
            try:
                text, response_id, usage = self._openai(settings, key, system_prompt, user_prompt) if settings["provider"] == "openai" else self._gemini(settings, key, system_prompt, user_prompt)
                return text, ModelInvocation(str(uuid.uuid4()), stage, settings["provider"], settings["model_id"], settings["model_snapshot"], sha256_text(system_prompt + user_prompt), sha256_text(text), started, now_utc(), "SUCCESS", response_id, usage, attempt)
            except ProviderError as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(min(2 ** attempt, 4))
        raise ProviderError(f"Provider failed after {attempts} transport attempt(s): {last_error}")


def test_connection(root: Path, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = settings or active_settings(root)
    provider = LiveProvider(root)
    text, invocation = provider.propose(stage="discover_and_assess", system_prompt="Return strict JSON only. Include at least one evidence item with claim_type exactly 'source_analysis'. Do not use synonyms or additional claim_type values.", user_prompt="Create a readiness plan for discover_and_assess; do not claim source access. Use the canonical evidence claim_type 'source_analysis'.", settings={**settings, "max_output_tokens": 1024, "reasoning_effort": "minimal", "provider_transport_attempts": 3}, artifact_hashes=[])
    try:
        plan = parse_json_response(text)
    except json.JSONDecodeError as exc:
        preview = " ".join(text.strip().split())[:240]
        raise ProviderError(f"Provider readiness response was not JSON; preview: {preview!r}") from exc
    required = {"stage", "decision", "confidence", "rationale", "evidence", "changed_paths", "patch"}
    if not isinstance(plan, dict):
        raise ProviderError(f"Provider readiness response was JSON {type(plan).__name__}, not an object")
    missing, extra = sorted(required - set(plan)), sorted(set(plan) - required)
    if missing or extra:
        raise ProviderError(f"Provider readiness fields mismatch; missing={missing}; extra={extra}")
    required_claim_type = REQUIRED_EVIDENCE_TYPES["discover_and_assess"]
    if not any(item.get("claim_type") == required_claim_type for item in plan.get("evidence", []) if isinstance(item, dict)):
        raise ProviderError(f"Provider readiness missing canonical evidence claim_type {required_claim_type!r}")
    report = {"status": "CONNECTED", "connection": {"provider": settings["provider"], "model_id": settings["model_id"], "tested_at": now_utc(), "inference_verified": True, "response_id": invocation.response_id}}
    reports = root / "results" / "execution-reports"; reports.mkdir(parents=True, exist_ok=True)
    path = reports / f"provider-connection-{now_utc().replace(':', '-')}.json"
    write_json(path, report)
    return {**report, "report": str(path.relative_to(root))}
