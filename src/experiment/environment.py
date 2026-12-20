"""Pinned source-worktree and local toolchain preflight controls."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import os
import platform
import re
import subprocess

from .models import ExperimentError, sha256_file


class EnvironmentError(ExperimentError):
    pass


def git_output(worktree: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True, check=False)
    if result.returncode:
        raise EnvironmentError((result.stderr or result.stdout).strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def java_major() -> int | None:
    executable = os.environ.get("JAVA_HOME", "")
    command = [str(Path(executable) / "bin" / "java"), "-version"] if executable else ["java", "-version"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return None
    match = re.search(r'(?:version|openjdk)\s+"?([0-9]+)', result.stderr + result.stdout)
    return int(match.group(1)) if result.returncode == 0 and match else None


def preflight_benchmark_environment(worktree: Path, benchmark: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, Any]:
    worktree = worktree.expanduser().resolve()
    errors: list[str] = []
    if not (worktree / ".git").exists():
        errors.append(f"Worktree is absent or not a Git checkout: {worktree}")
        return {"status": "BLOCKED", "worktree": str(worktree), "errors": errors}
    if benchmark["id"] == "apache-ofbiz" and " " in str(worktree):
        errors.append("Apache OFBiz must use a source path without spaces; use $HOME/fmexp-benchmarks/ofbiz-framework")
    try:
        revision = git_output(worktree, "rev-parse", "HEAD")
        if revision != benchmark["source_revision"]:
            errors.append(f"Pinned revision mismatch: found {revision}, expected {benchmark['source_revision']}")
        dirty = git_output(worktree, "status", "--porcelain=v1")
        if dirty:
            preview = ", ".join(dirty.splitlines()[:4])
            errors.append(f"Source worktree is not clean: {preview}")
    except EnvironmentError as exc:
        errors.append(str(exc))
        revision = None
    required_major = int(benchmark["toolchain"]["jdk"])
    actual_major = java_major()
    if actual_major != required_major:
        errors.append(f"Required JDK {required_major} is unavailable; detected {actual_major!r}. Set JAVA_HOME to the matching managed JDK, then retry.")
    locator_records: list[dict[str, Any]] = []
    for case in cases:
        for locator in case["source_locators"]:
            path = (worktree / locator).resolve()
            if not str(path).startswith(str(worktree)) or not path.is_file():
                errors.append(f"Case source locator does not exist at pinned revision: {locator}")
            else:
                locator_records.append({"case_id": case["id"], "path": locator, "sha256": sha256_file(path), "bytes": path.stat().st_size})
    wrapper = "./mvnw" if "maven" in benchmark["toolchain"]["build_tool"] else "./gradlew"
    if benchmark["id"] != "apache-ofbiz" and not (worktree / wrapper[2:]).is_file():
        errors.append(f"Required build wrapper is missing: {wrapper}")
    return {"status": "READY" if not errors else "BLOCKED", "worktree": str(worktree), "source_revision": revision, "required_jdk": required_major, "detected_jdk": actual_major, "locators": locator_records, "errors": errors, "platform": f"{platform.system()}-{platform.machine()}"}


def source_context(worktree: Path, case: dict[str, Any], max_excerpt_bytes: int) -> dict[str, Any]:
    paths = [worktree / locator for locator in case["source_locators"]]
    share = max(1, max_excerpt_bytes // max(1, len(paths)))
    files = []
    for path in paths:
        raw = path.read_bytes()
        excerpt = raw[:share]
        files.append({"path": str(path.relative_to(worktree)), "full_sha256": sha256_file(path), "excerpt_sha256": __import__("hashlib").sha256(excerpt).hexdigest(), "bytes": len(raw), "excerpt_bytes": len(excerpt), "truncated": len(raw) > len(excerpt), "excerpt": excerpt.decode("utf-8", errors="replace")})
    fingerprint = __import__("hashlib").sha256("\n".join(f"{item['path']}:{item['full_sha256']}:{item['excerpt_sha256']}" for item in files).encode("utf-8")).hexdigest()
    return {"case_id": case["id"], "source_revision": git_output(worktree, "rev-parse", "HEAD"), "max_excerpt_bytes": max_excerpt_bytes, "files": files, "fingerprint": fingerprint}
