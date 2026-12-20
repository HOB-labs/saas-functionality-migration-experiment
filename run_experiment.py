#!/usr/bin/env python3
"""Single-command launcher for the Functionality Migration experiment."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from experiment.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
