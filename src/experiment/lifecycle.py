"""Isolated Git-clone lifecycle actions and controlled command capture."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import os
import shutil
import subprocess
import tempfile

from .models import ExperimentError, now_utc, safe_name, write_json
from .store import RunStore

class LifecycleError(ExperimentError):
    pass

def _clone_path(source: Path, run_id: str, kind: str) -> Path:
    return source.parent / f".fmexp-{kind}-targets" / safe_name(run_id)

def create_isolated_clone(store: RunStore, source: Path, revision: str, kind: str) -> Path:
    target = _clone_path(source, store.run_id, kind)
    if target.exists():
        raise LifecycleError(f"Run-owned target clone path already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(["git", "clone", "--no-local", "--no-checkout", str(source), str(target)], capture_output=True, text=True, check=False)
    if result.returncode:
        raise LifecycleError(f"Could not create isolated clone: {result.stderr.strip()}")
    result = subprocess.run(["git", "-C", str(target), "checkout", "--detach", revision], capture_output=True, text=True, check=False)
    if result.returncode:
        shutil.rmtree(target, ignore_errors=True)
        raise LifecycleError(f"Could not checkout source pin in isolated clone: {result.stderr.strip()}")
    local_support_files: list[str] = []
    # Some benchmark repositories ignore their wrapper JARs. Git therefore
    # omits them from a standalone clone even though the checked-out wrapper
    # script requires them to run. Copy only local build support, not source.
    for relative in (Path("gradle/wrapper/gradle-wrapper.jar"), Path(".mvn/wrapper/maven-wrapper.jar")):
        source_file = source / relative
        target_file = target / relative
        if source_file.is_file() and not target_file.exists():
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target_file)
            local_support_files.append(str(relative))
        elif relative == Path("gradle/wrapper/gradle-wrapper.jar") and not target_file.exists():
            bootstrap = target / "gradle/init-gradle-wrapper.sh"
            properties = target / relative.parent / "gradle-wrapper.properties"
            if bootstrap.is_file() and properties.is_file():
                bootstrap_result = subprocess.run(
                    ["sh", str(bootstrap.relative_to(target))],
                    cwd=target,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if bootstrap_result.returncode or not target_file.is_file():
                    shutil.rmtree(target, ignore_errors=True)
                    detail = (bootstrap_result.stderr or bootstrap_result.stdout).strip()
                    raise LifecycleError(
                        "Could not bootstrap Gradle wrapper in isolated clone: "
                        f"{detail or 'gradle-wrapper.jar was not created'}"
                    )
                local_support_files.append(f"{relative} (bootstrapped by {bootstrap.relative_to(target)})")
    store.record_artifact(f"{kind}-worktree", {"kind": kind, "source_worktree": str(source), "source_revision": revision, "isolated_worktree": str(target), "created_at": now_utc(), "clone_type": "standalone_detached_git_clone", "local_build_support_files": local_support_files})
    return target

def controlled_command(store: RunStore, *, identifier: str, command: str, worktree: Path, timeout_seconds: int, stage: str, command_origin: str, environment: dict[str, str] | None = None) -> dict[str, Any]:
    command_path = store.path / "commands" / f"{safe_name(identifier)}.json"
    if command_path.exists():
        raise LifecycleError(f"Command record already exists: {identifier}")
    env = os.environ.copy(); env.update(environment or {})
    cache = Path(tempfile.gettempdir()) / f"fmexp-build-cache-{safe_name(store.run_id)}"; cache.mkdir(parents=True, exist_ok=True)
    env["MAVEN_OPTS"] = f"-Dmaven.repo.local={cache / 'm2'}"; env["GRADLE_USER_HOME"] = str(cache / "gradle")
    started = now_utc()
    try:
        result = subprocess.run(command, shell=True, cwd=worktree, capture_output=True, text=True, timeout=timeout_seconds, env=env, check=False)
        payload = {"id":identifier,"stage":stage,"command":command,"worktree":str(worktree),"command_origin":command_origin,"status":"PASS" if result.returncode == 0 else "FAIL","returncode":result.returncode,"stdout":result.stdout[-200000:],"stderr":result.stderr[-200000:],"started_at":started,"ended_at":now_utc(),"timeout_seconds":timeout_seconds,"cache_scope":str(cache)}
    except subprocess.TimeoutExpired as exc:
        payload = {"id":identifier,"stage":stage,"command":command,"worktree":str(worktree),"command_origin":command_origin,"status":"FAIL","returncode":None,"stdout":(exc.stdout or "")[-200000:],"stderr":(exc.stderr or "")[-200000:],"started_at":started,"ended_at":now_utc(),"timeout_seconds":timeout_seconds,"reason":"command timed out","cache_scope":str(cache)}
    write_json(command_path, payload)
    store.append_event("controlled_command_completed", {"id":identifier,"stage":stage,"status":payload["status"],"path":str(command_path.relative_to(store.path))})
    return payload

def apply_patch(store: RunStore, target: Path, patch: str, artifact_suffix: str = "") -> dict[str, Any]:
    patch_file = store.path / "artifacts" / f"stage4{artifact_suffix}.patch"
    if patch_file.exists():
        raise LifecycleError("Stage 4 patch artifact already exists")
    patch_file.write_text(patch, encoding="utf-8")
    checked = subprocess.run(["git", "-C", str(target), "apply", "--check", str(patch_file)], capture_output=True, text=True, check=False)
    if checked.returncode:
        return {"status":"FAIL","reason":checked.stderr.strip() or "git apply --check failed","patch_path":str(patch_file)}
    applied = subprocess.run(["git", "-C", str(target), "apply", str(patch_file)], capture_output=True, text=True, check=False)
    if applied.returncode:
        return {"status":"FAIL","reason":applied.stderr.strip() or "git apply failed","patch_path":str(patch_file)}
    store.append_event("approved_action_applied", {"patch_path":str(patch_file.relative_to(store.path)),"target_worktree":str(target)})
    return {"status":"APPLIED","patch_path":str(patch_file),"reason":"Patch applied in isolated clone"}
