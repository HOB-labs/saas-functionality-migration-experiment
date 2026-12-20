#!/usr/bin/env bash
# Rebuild the local Python environment and identify required Java toolchains.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
"$PYTHON" -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.lock
python -m pip install -e .
printf '\nPython environment ready: %s\n' "$ROOT/.venv"
printf '%s\n' 'Required benchmark JDK majors: Shopizer=11, Spring PetClinic=17, Apache OFBiz=17, JPetStore=21.'
if [[ "$(uname)" == "Darwin" ]]; then
  if command -v brew >/dev/null 2>&1; then
    printf '%s\n' 'Install any missing Temurin JDKs with: brew install --cask temurin11 temurin17 temurin21'
    printf '%s\n' 'Select a run-specific JDK before environment-check, for example: export JAVA_HOME="$(/usr/libexec/java_home -v 17)"'
  else
    printf '%s\n' 'Homebrew was not found. Install matching JDK 11, 17, and 21 distributions, then set JAVA_HOME with /usr/libexec/java_home -v <major>.'
  fi
else
  printf '%s\n' 'Install matching JDK 11, 17, and 21 distributions, then set JAVA_HOME before each environment-check.'
fi
printf '%s\n' 'Run python3 run_experiment.py validate after cloning benchmark worktrees.'
