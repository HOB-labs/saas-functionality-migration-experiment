"""Descriptive grouped summaries that preserve unmeasured denominators."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from typing import Any
from .metrics import compute_metrics
from .models import LIFECYCLE, now_utc, write_json
from .store import RunStore

def aggregate(root: Path) -> dict[str, Any]:
    runs = [compute_metrics(RunStore.open(root, path.parent.name)) for path in sorted((root / "results").glob("run-*/manifest.json"))]
    grouped: dict[tuple[str,str,str],list[dict[str,Any]]] = defaultdict(list)
    for run in runs: grouped[(run["benchmark_id"],str(run["provider"]),run["condition"])].append(run)
    groups = []
    for key, members in sorted(grouped.items()):
        stages = {}
        for stage in LIFECYCLE:
            measured = [item["stages"][stage]["pass_indicator"] for item in members if item["stages"][stage]["pass_indicator"] is not None]
            stages[stage] = {"n_total":len(members),"n_measured":len(measured),"n_not_measured":len(members)-len(measured),"n_pass":sum(value == 1 for value in measured),"pass_rate_among_measured":sum(value == 1 for value in measured)/len(measured) if measured else None}
        groups.append({"benchmark_id":key[0],"provider":key[1],"condition":key[2],"n_runs":len(members),"n_trace_complete":sum(item["stage_trace_complete_indicator"] for item in members),"n_full_lifecycle_success":sum(item["full_lifecycle_success_indicator"] for item in members),"stages":stages})
    result = {"aggregation_schema_version":"2.0.0-recovered","computed_at":now_utc(),"run_count":len(runs),"runs":runs,"groups":groups,"interpretation":"Descriptive only. NOT_MEASURED outcomes are retained and excluded from measured-only stage rates; they are never imputed as pass or fail."}
    directory = root / "results" / "aggregate"; directory.mkdir(parents=True, exist_ok=True); write_json(directory / "aggregate.json", result); return result
