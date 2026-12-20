"""Friendly CLI for the recovered Functionality Migration experiment."""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path
from typing import Any
from .aggregate import aggregate
from .autonomy import record_human_review, resume_case, review_state
from .environment import preflight_benchmark_environment
from .metrics import persist_metrics
from .models import ExperimentError, now_utc
from .pipeline import execute_selected_benchmark, find_benchmark, load_controls, selected_cases, validate_study, wait_for_hitl_and_continue
from .provider import LiveProvider, ProviderError, active_settings, save_key, test_connection, use_profile
from .review_service import ensure_review_ui, open_review_browser
from .store import RunStore

def root_from(start: Path) -> Path:
    for path in (start,*start.parents):
        if (path/"config"/"experiment.json").is_file(): return path
    raise ExperimentError("Run this command from the Functionality Migration project directory")
def show(value: Any, as_json: bool) -> None:
    print(json.dumps(value,indent=2,sort_keys=True) if as_json else ("\n".join(f"{key}: {item}" for key,item in value.items()) if isinstance(value,dict) else value))
def progress(text: str) -> None: print(f"[progress] {text}",flush=True)
def launch_review(root: Path) -> str:
    url = ensure_review_ui(root, caller="initial_review_launch")["url"]
    open_review_browser(url)
    return url

def do_validate(root: Path,args: argparse.Namespace)->int:
    ok,reason=validate_study(root); show({"status":"VALID" if ok else "INVALID","message":reason},args.json); return 0 if ok else 2
def do_environment(root: Path,args: argparse.Namespace)->int:
    _,benchmarks,catalogue=load_controls(root); result=preflight_benchmark_environment(Path(args.worktree),find_benchmark(benchmarks,args.benchmark),selected_cases(catalogue,args.benchmark)); show(result,args.json); return 0 if result["status"] == "READY" else 2
def do_provider(root: Path,args: argparse.Namespace)->int:
    if args.provider_command == "use":
        value=use_profile(root,args.profile); show({"status":"CONFIGURED_DEFAULT_PROFILE","profile":args.profile,"display_name":value["display_name"],"provider":value,"next_step":f"Export {value['api_key_env']} in this shell, then run: python3 run_experiment.py provider test"},args.json); return 0
    if args.provider_command == "set-key":
        import os
        current=use_profile(root,args.profile) if not (root/"config"/"provider.json").is_file() else active_settings(root)
        if current["profile"] != args.profile: current=use_profile(root,args.profile)
        show(save_key(root,args.profile,os.environ.get(current["api_key_env"],"")),args.json); return 0
    show(test_connection(root),args.json); return 0
def do_execute(root: Path,args: argparse.Namespace)->int:
    _,benchmarks,catalogue=load_controls(root); benchmark=find_benchmark(benchmarks,args.benchmark); cases=selected_cases(catalogue,args.benchmark); settings=active_settings(root)
    progress(f"Selected {args.benchmark}: {len(cases)} cases, {args.condition}, replicate {args.replicate}, seed {args.seed}."); progress("Checking the pinned source worktree, local JDK, build wrapper, and source locators before contacting the AI provider.")
    preflight=preflight_benchmark_environment(Path(args.worktree),benchmark,cases)
    if preflight["status"] != "READY":
        report={"selection":{"benchmark_id":args.benchmark,"case_count":len(cases),"condition":args.condition,"replicate":args.replicate,"seed":args.seed},"status":"BLOCKED","reason":"Local execution environment is not ready. No provider inference, frozen proposal, or case-run record was created.","preflight":preflight}; path=root/"results"/"execution-reports"/f"execute-{now_utc().replace(':','-')}.json"; path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(report,indent=2)+"\n"); report["report"]=str(path.relative_to(root)); print("\nExecution summary\n================="); print(f"Benchmark: {args.benchmark}  |  Condition: {args.condition}  |  Replicate: {args.replicate}  |  Seed: {args.seed}\nResult: BLOCKED\nReason: {report['reason']}\nDetailed report: {report['report']}"); return 0
    if not args.skip_provider_test:
        progress(f"Testing {settings['provider']} / {settings['model_id']} AI provider connection."); test_connection(root,settings); progress(f"Provider connection confirmed: {settings['provider']} / {settings['model_id']}.")
    provider=LiveProvider(root); worktree=Path(args.worktree)
    status,report=execute_selected_benchmark(root,benchmark=benchmark,cases=cases,condition=args.condition,replicate=args.replicate,seed=args.seed,worktree=worktree,settings=settings,provider=provider,timeout_seconds=args.timeout_seconds,emit=progress)
    for item in report["runs"]:
        manifest=root/"results"/item["run_id"] / "manifest.json"
        if manifest.is_file() and RunStore.open(root,item["run_id"]).load_manifest().get("terminal_status"): persist_metrics(RunStore.open(root,item["run_id"]))
    if status == "AWAITING_HUMAN_DECISION":
        progress(f"AI_HITL review is required. The local reviewer has been launched at {launch_review(root)}.")
        status,report=wait_for_hitl_and_continue(root,initial_status=status,initial_report=report,benchmark=benchmark,cases=cases,condition=args.condition,replicate=args.replicate,seed=args.seed,worktree=worktree,settings=settings,provider=provider,timeout_seconds=args.timeout_seconds,emit=progress)
    print("\nExecution summary\n================="); print(f"Benchmark: {args.benchmark}  |  Condition: {args.condition}  |  Replicate: {args.replicate}  |  Seed: {args.seed}\nProvider: {settings['provider']} / {settings['model_id']}\nResult: {status}")
    for item in report["runs"]: print(f"  {item['case_id']}: {item['status']} — {item['run_id']}")
    print(f"Detailed report: {report['report']}\nUse --json to print the full machine-readable report in the terminal.")
    if args.json: show(report,True)
    return 0
def do_status(root: Path,args: argparse.Namespace)->int:
    store=RunStore.open(root,args.run_id); valid,message=store.verify_event_chain(); show({"manifest":store.load_manifest(),"stage_outcomes":store.records("stage_outcomes"),"review":review_state(store),"event_chain":{"valid":valid,"message":message}},args.json); return 0
def do_metrics(root: Path,args: argparse.Namespace)->int:
    value=persist_metrics(RunStore.open(root,args.run_id)) if args.run_id else [persist_metrics(RunStore.open(root,p.parent.name)) for p in sorted((root/"results").glob("run-*/manifest.json"))]; show(value,args.json); return 0
def do_review(root: Path,args: argparse.Namespace)->int:
    if args.review_command == "serve":
        from .review_ui import serve; serve(root,args.port,args.timeout_seconds,not args.no_browser); return 0
    store=RunStore.open(root,args.run_id); resolution=record_human_review(store,request_id=args.request_id,action=args.action,reviewer_id=args.reviewer_id,reviewer_role=args.reviewer_role,rationale=args.rationale or "")
    try:
        result=resume_case(store,source_worktree=Path(store.load_manifest()["source_worktree"]),provider=LiveProvider(root),timeout_seconds=args.timeout_seconds)
    except Exception as exc:
        store.append_event("review_continuation_error", {"request_id": args.request_id, "error": str(exc), "exception_type": type(exc).__name__})
        raise
    show({"resolution":resolution,"continuation":result,"note":"The foreground AI_HITL supervisor, when active, will advance to the next case."},args.json); return 0

def build_parser()->argparse.ArgumentParser:
    parser=argparse.ArgumentParser(description="Evidence-governed Functionality Migration experiment"); parser.add_argument("--json",action="store_true",help="Print machine-readable JSON instead of concise terminal output."); sub=parser.add_subparsers(dest="command",required=True); sub.add_parser("validate")
    e=sub.add_parser("environment-check"); e.add_argument("--benchmark",required=True); e.add_argument("--worktree",required=True)
    p=sub.add_parser("provider"); ps=p.add_subparsers(dest="provider_command",required=True); u=ps.add_parser("use"); u.add_argument("--profile",choices=["gemini","openai"],required=True); k=ps.add_parser("set-key"); k.add_argument("--profile",choices=["gemini","openai"],required=True); ps.add_parser("test")
    x=sub.add_parser("execute"); x.add_argument("--benchmark",required=True); x.add_argument("--condition",choices=["AI_ONLY","AI_HITL"],required=True); x.add_argument("--replicate",type=int,required=True); x.add_argument("--seed",type=int,required=True); x.add_argument("--worktree",required=True); x.add_argument("--timeout-seconds",type=int,default=1800); x.add_argument("--skip-provider-test",action="store_true")
    s=sub.add_parser("status"); s.add_argument("--run-id",required=True); m=sub.add_parser("metrics"); m.add_argument("--run-id"); sub.add_parser("aggregate")
    r=sub.add_parser("review"); rs=r.add_subparsers(dest="review_command",required=True); serve=rs.add_parser("serve"); serve.add_argument("--port",type=int,default=8765); serve.add_argument("--timeout-seconds",type=int,default=1800); serve.add_argument("--no-browser",action="store_true"); decision=rs.add_parser("decide"); decision.add_argument("--run-id",required=True); decision.add_argument("--request-id",required=True); decision.add_argument("--action",choices=["APPROVE","RETRY","REWORK","REJECT"],required=True); decision.add_argument("--reviewer-id",default="human-reviewer"); decision.add_argument("--reviewer-role",choices=["migration-reviewer"],required=True); decision.add_argument("--rationale",required=True); decision.add_argument("--timeout-seconds",type=int,default=1800)
    return parser
def main(argv:list[str]|None=None)->int:
    args=build_parser().parse_args(argv)
    try:
        root=root_from(Path.cwd())
        if args.command == "validate": return do_validate(root,args)
        if args.command == "environment-check": return do_environment(root,args)
        if args.command == "provider": return do_provider(root,args)
        if args.command == "execute": return do_execute(root,args)
        if args.command == "status": return do_status(root,args)
        if args.command == "metrics": return do_metrics(root,args)
        if args.command == "aggregate": show(aggregate(root),args.json); return 0
        if args.command == "review": return do_review(root,args)
    except (ExperimentError,ProviderError,KeyError,ValueError) as exc: print(f"ERROR: {exc}",file=sys.stderr); return 2
    return 2

if __name__ == "__main__":
    raise SystemExit(main())
