"""Loopback-only AI_HITL review UI."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import html
import json
import webbrowser

from .autonomy import record_human_review, review_state
from .review_service import HEALTH_CONTRACT, SERVICE_MODE, SERVICE_NAME
from .store import RunStore

STYLE = """
:root{--ink:#14213d;--muted:#64748b;--line:#dce4ef;--canvas:#f5f7fb;--panel:#fff;--navy:#14213d;--blue:#2563eb;--blue-soft:#edf3ff;--amber:#a16207;--amber-soft:#fff8df;--red:#b42318;--red-soft:#fff1ef;--green:#147a4b;--green-soft:#eaf8f0}
*{box-sizing:border-box}body{margin:0;background:var(--canvas);color:var(--ink);font:15px/1.55 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}.shell{max-width:1180px;margin:auto;padding:26px 24px 60px}.nav{display:flex;align-items:center;justify-content:space-between;margin-bottom:42px}.brand{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:-.02em}.brand-mark{display:grid;place-items:center;width:30px;height:30px;border-radius:9px;color:#fff;background:var(--blue);font-size:14px}.nav-link{font-size:13px;color:var(--muted)}.eyebrow{color:var(--blue);font-size:11px;font-weight:800;letter-spacing:.13em;text-transform:uppercase}h1{margin:7px 0 8px;font-size:32px;line-height:1.12;letter-spacing:-.04em}h2{margin:0;font-size:21px;line-height:1.2;letter-spacing:-.025em}h3{margin:0 0 10px;font-size:13px;color:var(--muted);font-weight:800;letter-spacing:.08em;text-transform:uppercase}.lede{max-width:720px;margin:0;color:var(--muted)}.hero{display:flex;align-items:flex-end;justify-content:space-between;gap:24px;margin-bottom:26px}.counter{padding:10px 14px;border:1px solid var(--line);border-radius:12px;background:#fff;color:var(--blue);font-weight:800;white-space:nowrap}.panel{border:1px solid var(--line);border-radius:17px;background:var(--panel);box-shadow:0 10px 30px rgba(20,33,61,.06)}.queue{display:grid;gap:12px;padding:14px}.queue-item{display:grid;grid-template-columns:1fr auto;gap:22px;align-items:center;padding:20px;border:1px solid var(--line);border-radius:13px;background:#fff}.queue-item:hover{border-color:#b7c9e8;box-shadow:0 5px 15px rgba(37,99,235,.08)}.case-line{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.case-line h2{font-size:18px}.meta{display:flex;gap:9px 18px;flex-wrap:wrap;margin-top:10px;color:var(--muted);font-size:13px}.meta strong{color:var(--ink);font-weight:700}.pill{display:inline-flex;align-items:center;padding:4px 9px;border-radius:999px;font-size:11px;font-weight:800;white-space:nowrap}.pill.warn{color:var(--amber);background:var(--amber-soft)}.pill.fail{color:var(--red);background:var(--red-soft)}.pill.ok{color:var(--green);background:var(--green-soft)}.pill.info{color:#234b9b;background:var(--blue-soft)}.open{padding:10px 13px;border-radius:9px;background:var(--blue);color:#fff;font-size:13px;font-weight:800}.open:hover{color:#fff;text-decoration:none;background:#1d4ed8}.empty{text-align:center;padding:70px 20px;color:var(--muted)}.back{display:inline-block;margin-bottom:22px;font-size:13px;color:var(--muted)}.review-head{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;margin-bottom:24px}.review-grid{display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:18px;align-items:start}.section{padding:24px}.section+.section{border-top:1px solid var(--line)}.decision{position:sticky;top:18px}.summary{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:20px}.metric{padding:12px;border:1px solid var(--line);border-radius:10px;background:#fbfcfe}.metric-label{display:block;color:var(--muted);font-size:11px;font-weight:750;text-transform:uppercase;letter-spacing:.06em}.metric-value{display:block;margin-top:3px;font-size:16px;font-weight:800}.notice,.failure{padding:14px 16px;border-radius:11px}.notice{border:1px solid #f1d67b;background:var(--amber-soft);color:#684600}.failure{border:1px solid #f0b9b3;background:var(--red-soft);color:#7f1d1d}.notice strong,.failure strong{display:block;margin-bottom:3px}.detail{border-top:1px solid var(--line);padding-top:16px;margin-top:18px}.detail summary{cursor:pointer;color:var(--ink);font-weight:800}.detail summary::marker{color:var(--blue)}pre{margin:12px 0 0;max-height:360px;overflow:auto;padding:14px;border-radius:10px;background:#101b2d;color:#e8effa;white-space:pre-wrap;word-break:break-word;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}.small{color:var(--muted);font-size:13px}.decision-panel{padding:22px}.decision-panel h2{font-size:18px}.decision-copy{margin:7px 0 20px;color:var(--muted);font-size:13px}label{display:block;margin-top:14px;font-size:13px;font-weight:800}input,select,textarea{display:block;width:100%;margin-top:6px;border:1px solid #cbd5e1;border-radius:9px;padding:10px 11px;background:#fff;color:var(--ink);font:inherit}textarea{min-height:122px;resize:vertical}.actions{display:grid;gap:9px;margin-top:18px}button{width:100%;border:0;border-radius:9px;padding:11px 14px;color:#fff;background:var(--blue);font:800 13px/1.2 inherit;cursor:pointer}button:hover{filter:brightness(.94)}button.retry{background:#a16207}button.secondary{color:#23416f;background:#e8eef8}button.danger{background:var(--red)}button:disabled{opacity:.6;cursor:wait}.result{min-height:22px;margin:12px 0 0;color:var(--muted);font-size:12px}.footer-note{margin-top:22px;color:var(--muted);font-size:12px}@media(max-width:820px){.review-grid{grid-template-columns:1fr}.decision{position:static}.hero,.review-head{display:block}.counter{display:inline-block;margin-top:16px}.summary{grid-template-columns:1fr 1fr}}@media(max-width:560px){.shell{padding:20px 14px 40px}.nav{margin-bottom:30px}.queue-item{display:block}.open{display:inline-block;margin-top:16px}.summary{grid-template-columns:1fr}h1{font-size:27px}}
"""


def _document(body: str) -> bytes:
    page = f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>AI+HITL Review</title><style>{STYLE}</style></head><body><main class='shell'>{body}</main></body></html>"
    return page.encode("utf-8")


def _json_block(value: object) -> str:
    return html.escape(json.dumps(value, indent=2, sort_keys=True))


def _nav() -> str:
    return "<nav class='nav'><a class='brand' href='/'><span class='brand-mark'>FM</span><span>Functionality Migration</span></a><span class='nav-link'>Human review workspace</span></nav>"


def _queue_refresh_script(expected: list[tuple[str, str]], *, redirect_to: str | None = None) -> str:
    """Reload a rendered page only when the immutable review queue changes."""
    expected_json = json.dumps([[run_id, request_id] for run_id, request_id in expected])
    redirect_json = json.dumps(redirect_to)
    return f"""<script>
const expectedReviewQueue = {expected_json};
const resolvedRedirect = {redirect_json};
async function refreshReviewQueue() {{
  try {{
    const response = await fetch('/api/queue', {{cache: 'no-store'}});
    if (!response.ok) return;
    const payload = await response.json();
    const nextQueue = (payload.pending || []).map(item => [item.run_id, item.request_id]);
    if (JSON.stringify(nextQueue) !== JSON.stringify(expectedReviewQueue)) {{
      window.location.href = resolvedRedirect || window.location.href;
    }}
  }} catch (_error) {{}}
}}
setInterval(refreshReviewQueue, 1500);
document.addEventListener('visibilitychange', () => {{ if (!document.hidden) refreshReviewQueue(); }});
</script>"""


class ReviewServer(ThreadingHTTPServer):
    def __init__(self, address, handler, root: Path, timeout_seconds: int):
        super().__init__(address, handler)
        self.root = root
        self.timeout_seconds = timeout_seconds


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    @property
    def app(self) -> ReviewServer:
        return self.server  # type: ignore[return-value]

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.end_headers()
        self.wfile.write(body)

    def _pending(self):
        items = []
        for manifest_path in sorted((self.app.root / "results").glob("run-*/manifest.json")):
            try:
                store = RunStore.open(self.app.root, manifest_path.parent.name)
                state = review_state(store)
            except Exception:
                continue
            items.extend((store, request) for request in state["pending_requests"])
        return items

    def do_GET(self):
        if self.path == "/api/health":
            return self._send(200, json.dumps(HEALTH_CONTRACT).encode("utf-8"), "application/json")
        if self.path == "/api/queue":
            pending = self._pending()
            payload = {"pending": [{"run_id": store.run_id, "request_id": request["request_id"], "stage": request.get("stage"), "trigger": request.get("trigger")} for store, request in pending]}
            return self._send(200, json.dumps(payload).encode("utf-8"), "application/json")
        if self.path == "/":
            pending = self._pending()
            refresh_script = _queue_refresh_script([(store.run_id, request["request_id"]) for store, request in pending])
            cards = []
            for store, request in pending:
                manifest = store.load_manifest()
                trigger = request.get("trigger", "plan_review").replace("_", " ").title()
                tone = "fail" if request.get("failure") else "warn"
                cards.append(f"<article class='queue-item'><div><div class='eyebrow'>{html.escape(manifest.get('benchmark_id','benchmark'))}</div><div class='case-line'><h2>{html.escape(manifest.get('case_id','case'))}</h2><span class='pill {tone}'>{html.escape(trigger)}</span></div><div class='meta'><span>Stage <strong>{html.escape(request.get('stage','unknown'))}</strong></span><span>Attempt <strong>{request.get('attempt_number',request.get('retry_count',0)+1)}</strong></span><span>Retries used <strong>{request.get('retry_count',0)}/{request.get('max_retries',5)}</strong></span><span>Remaining <strong>{request.get('retries_remaining',request.get('max_retries',5)-request.get('retry_count',0))}</strong></span><span>Confidence <strong>{request.get('confidence',0):.0%}</strong></span></div></div><a class='open' href='/run/{html.escape(store.run_id)}'>Review case</a></article>")
            body = _nav() + f"<header class='hero'><div><div class='eyebrow'>Live case queue</div><h1>AI + HITL review</h1><p class='lede'>The pipeline stays active while a decision is pending. Each decision is recorded and fed into the next stage attempt.</p></div><div class='counter'>{len(pending)} pending</div></header><section class='panel'><div class='queue'>{''.join(cards) if cards else '<div class=\'empty\'>No cases are waiting for a human decision.</div>'}</div></section>"
            return self._send(200, _document(body + refresh_script))

        if self.path.startswith("/run/"):
            run_id = self.path.removeprefix("/run/").split("?", 1)[0]
            try:
                store = RunStore.open(self.app.root, run_id)
                state = review_state(store)
            except Exception as exc:
                return self._send(404, _document(_nav() + f"<section class='panel section'><h2>Review unavailable</h2><p class='small'>{html.escape(str(exc))}</p></section>"))
            if not state["pending_requests"]:
                return self._send(200, _document(_nav() + "<a class='back' href='/'>← Back to queue</a><section class='panel section'><span class='pill ok'>Resolved</span><h2>No pending decision</h2><p class='small'>This review has already been recorded.</p></section>"))
            request = state["pending_requests"][0]
            refresh_script = _queue_refresh_script([(store.run_id, request["request_id"])], redirect_to="/")
            manifest = state["manifest"]
            trigger = request.get("trigger", "plan_review").replace("_", " ").title()
            roles = request.get("allowed_reviewer_roles", ["migration-reviewer"])
            role_options = "".join(f"<option value='{html.escape(role)}'>{html.escape(role)}</option>" for role in roles)
            allowed = request.get("allowed_actions", ["APPROVE", "REWORK", "REJECT"])
            labels = {"APPROVE": ("Approve and continue", ""), "RETRY": ("Retry this stage with AI guidance", "retry"), "REWORK": ("Request AI rework", "secondary"), "REJECT": ("Stop this case", "danger")}
            buttons = "".join(f"<button class='{labels.get(action,(action,''))[1]}' onclick=submitDecision('{action}')>{html.escape(labels.get(action,(action,''))[0])}</button>" for action in allowed)
            failure = f"<div class='failure'><strong>Why review was triggered</strong><span>{html.escape(request.get('failure',{}).get('reason','Stage execution failed'))}</span><pre>{_json_block(request.get('failure'))}</pre></div>" if request.get("failure") else ""
            plan = "<p class='small'>No executable plan was produced. Retry asks the AI to create a new plan using the recorded failure and human guidance.</p>" if request.get("plan") is None else f"<details class='detail'><summary>View structured AI plan</summary><pre>{_json_block(request['plan'])}</pre></details>"
            proposal = request.get("recovery_proposal") or {}
            proposal_actions = "".join(f"<li><strong>{html.escape(str(item.get('action','unknown')))}</strong> — {html.escape(str(item.get('reason','')))}</li>" for item in proposal.get('repair_actions', []) if isinstance(item, dict))
            proposal_chain = "".join(f"<li>{html.escape(str(item))}</li>" for item in proposal.get('evidence_chain', []))
            recovery_html = f"<section class='detail'><h3>Evidence-based recovery proposal</h3><p><strong>Root cause:</strong> {html.escape(str(proposal.get('root_cause','')))}</p><p><strong>Proposed changes:</strong> {html.escape('; '.join(str(item) for item in proposal.get('proposed_changes', [])))}</p><h3>Approved repair actions</h3><ul>{proposal_actions or '<li>No executable repair action was produced; retry is fail-closed.</li>'}</ul><h3>Evidence chain</h3><ul>{proposal_chain or '<li>No evidence chain recorded.</li>'}</ul><p><strong>Validation:</strong> {html.escape(str(proposal.get('validation','')))}</p><p><strong>Rollback:</strong> {html.escape(str(proposal.get('rollback','')))}</p></section>" if proposal else ""
            history = state.get("resolutions", [])
            history_block = f"<details class='detail'><summary>View prior human decisions ({len(history)})</summary><pre>{_json_block(history)}</pre></details>" if history else "<p class='small'>No earlier human decisions for this case.</p>"
            body = _nav() + f"<a class='back' href='/'>← Back to queue</a><header class='review-head'><div><div class='eyebrow'>{html.escape(manifest.get('benchmark_id','benchmark'))} · {html.escape(manifest.get('case_id','case'))}</div><h1>Decision required</h1><p class='lede'>Stage <strong>{html.escape(request.get('stage','unknown'))}</strong> · {html.escape(trigger)}</p></div><span class='pill warn'>Attempt {request.get('attempt_number',request.get('retry_count',0)+1)} · {request.get('retry_count',0)}/{request.get('max_retries',5)} retries used · {request.get('retries_remaining',request.get('max_retries',5)-request.get('retry_count',0))} remaining</span></header><div class='review-grid'><section class='panel'><div class='section'><div class='summary'><div class='metric'><span class='metric-label'>AI decision</span><span class='metric-value'>{html.escape(request.get('decision','BLOCK'))}</span></div><div class='metric'><span class='metric-label'>Confidence</span><span class='metric-value'>{request.get('confidence',0):.0%}</span></div><div class='metric'><span class='metric-label'>Threshold</span><span class='metric-value'>{request.get('threshold',0):.0%}</span></div></div><div class='notice' style='margin-top:18px'><strong>AI rationale</strong><span>{html.escape(request.get('rationale',''))}</span></div>{failure}{recovery_html}<h3 style='margin-top:24px'>Evidence and plan</h3>{plan}{history_block}</div></section><aside class='panel decision'><div class='decision-panel'><div class='eyebrow'>Recorded decision</div><h2>Review this case</h2><p class='decision-copy'>Your rationale becomes evidence for the next AI attempt. Only the actions allowed for this review are shown.</p><label>Reviewer ID<input id='reviewer' value='human-reviewer' required></label><label>Reviewer role<select id='reviewer_role'>{role_options}</select></label><label>Decision rationale<textarea id='rationale' placeholder='Explain the decision and any constraints for the AI retry.' required></textarea></label><div class='actions'>{buttons}</div><p id='result' class='result'></p><p class='footer-note'>Run {html.escape(run_id)}</p></div></aside></div><script>async function submitDecision(action){{const rationale=document.getElementById('rationale').value.trim();const result=document.getElementById('result');if(!rationale){{result.textContent='A rationale is required.';return}}result.textContent='Recording decision and resuming the pipeline…';document.querySelectorAll('button').forEach(b=>b.disabled=true);const response=await fetch('/api/decision',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{run_id:{json.dumps(run_id)},request_id:{json.dumps(request['request_id'])},action,reviewer_id:document.getElementById('reviewer').value.trim()||'human-reviewer',reviewer_role:document.getElementById('reviewer_role').value,rationale}})}});const payload=await response.json();result.textContent=response.ok?'Decision recorded. The pipeline is resuming.':(payload.reason||'Unable to record decision.');if(response.ok)setTimeout(()=>window.location.href='/',1000)}}</script>"
            return self._send(200, _document(body + refresh_script))

        return self._send(404, _document(_nav() + "<section class='panel section'><h2>Not found</h2></section>"))

    def do_POST(self):
        if self.path != "/api/decision":
            return self._send(404, b"not found", "text/plain")
        store = None
        resolution = None
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
            store = RunStore.open(self.app.root, payload["run_id"])
            resolution = record_human_review(store, request_id=payload["request_id"], action=payload["action"], reviewer_id=payload["reviewer_id"], reviewer_role=payload["reviewer_role"], rationale=payload.get("rationale", ""))

            self._send(200, json.dumps({"status": "DECISION_RECORDED_AWAITING_SUPERVISOR", "resolution": resolution, "note": "The foreground AI_HITL supervisor resumes the case using current pipeline code."}).encode(), "application/json")
        except Exception as exc:
            if store is not None and resolution is not None:
                try:
                    store.append_event("review_continuation_error", {"request_id": payload.get("request_id") if isinstance(payload, dict) else None, "error": str(exc), "exception_type": type(exc).__name__})
                except Exception:
                    pass
            self._send(400, json.dumps({"status": "ERROR", "reason": str(exc)}).encode(), "application/json")


def serve(root: Path, port: int = 8765, timeout_seconds: int = 1800, launch_browser: bool = True) -> None:
    server = ReviewServer(("127.0.0.1", port), Handler, root.resolve(), timeout_seconds)
    url = f"http://127.0.0.1:{port}/"
    print(f"[review-ui] Listening on {url}", flush=True)
    if launch_browser:
        webbrowser.open(url)
    server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--timeout-seconds", type=int, default=1800)
    args = parser.parse_args()
    serve(Path(args.root), args.port, args.timeout_seconds, not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
