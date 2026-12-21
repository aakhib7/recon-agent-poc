"""FastAPI service.

    uvicorn recon.api:app --reload
    open http://localhost:8000/docs  and  http://localhost:8000/dashboard
"""
import json
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from disseqt_stub import SpanType

from . import dashboard, graph
from .data_gen import generate
from .evaluate import score

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SAMPLE = {"servicing": DATA / "servicing_extract.csv",
          "payments": DATA / "payments_file.csv",
          "investor": DATA / "investor_report.csv"}

app = FastAPI(title="Reconciliation Agent (PoC)", version="0.1.0")


class StartRun(BaseModel):
    chaos: bool = False            # inject one hallucinated figure to demo a BLOCK


class ConfirmMapping(BaseModel):
    approver: str
    mapping: dict | None = None    # omit to accept the proposal as-is


class Decision(BaseModel):
    analyst: str
    decision: str                  # approve | reject | escalate
    note: str = ""


def _ensure_sample():
    if not SAMPLE["servicing"].exists():
        generate(str(DATA))


def _log(run_id: str) -> Path:
    p = graph.RUNS_DIR / run_id / "remediation_log.json"
    if not p.exists():
        raise HTTPException(404, "Run not complete or not found")
    return p


@app.post("/runs")
def start_sample_run(body: StartRun):
    """Start a run on the bundled mock data. Stops at the human mapping checkpoint."""
    _ensure_sample()
    return graph.start_run({k: str(v) for k, v in SAMPLE.items()}, chaos=body.chaos)


@app.post("/runs/upload")
def start_upload_run(servicing: UploadFile = File(...), payments: UploadFile = File(...),
                     investor: UploadFile = File(...)):
    d = graph.RUNS_DIR / "uploads" / uuid.uuid4().hex[:8]
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, f in {"servicing": servicing, "payments": payments, "investor": investor}.items():
        p = d / f"{name}.csv"
        with p.open("wb") as out:
            shutil.copyfileobj(f.file, out)
        paths[name] = str(p)
    return graph.start_run(paths)


@app.get("/runs/{run_id}/mapping")
def get_mapping(run_id: str):
    st = graph.run_state(run_id)
    if not st:
        raise HTTPException(404, "Unknown run")
    return {"proposed": st.get("proposed_mapping"), "confirmed": st.get("mapping"),
            "errors": st.get("mapping_errors", [])}


@app.post("/runs/{run_id}/mapping/confirm")
def confirm(run_id: str, body: ConfirmMapping):
    """Human-in-the-loop gate: nothing reconciles until an analyst confirms the mapping."""
    st = graph.run_state(run_id)
    if not st:
        raise HTTPException(404, "Unknown run")
    mapping = body.mapping or {k: v["mapping"] for k, v in st["proposed_mapping"].items()}
    return graph.resume_run(run_id, mapping, body.approver)


@app.get("/runs/{run_id}/exceptions")
def exceptions(run_id: str, status: str | None = None):
    entries = json.loads(_log(run_id).read_text())["entries"]
    if status:
        entries = [e for e in entries if e["status"] == status]
    return entries


@app.post("/runs/{run_id}/exceptions/{exception_id}/decision")
def decide(run_id: str, exception_id: str, body: Decision):
    """Analyst approval/rejection — recorded as oversight evidence (EU AI Act Art 14)."""
    p = _log(run_id)
    doc = json.loads(p.read_text())
    for e in doc["entries"]:
        if e["exception_id"] == exception_id:
            e.setdefault("decisions", []).append(body.model_dump())
            e["status"] = {"approve": "APPROVED", "reject": "REJECTED"}.get(body.decision, "ESCALATED")
            with graph.DQ.span(SpanType.HUMAN_REVIEW, "exception_decision", run_id,
                               exception_id=exception_id, analyst=body.analyst,
                               decision=body.decision, verdict_at_review=e["verdict"]):
                pass
            p.write_text(json.dumps(doc, indent=2, default=str))
            return e
    raise HTTPException(404, "Unknown exception")


@app.get("/runs/{run_id}/trace")
def trace(run_id: str):
    return graph.DQ.read_trace(run_id)


@app.get("/runs/{run_id}/score")
def run_score(run_id: str):
    return score(str(_log(run_id)), str(DATA / "answer_key.json"))


LANDING = """<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Reconciliation agent · live</title><style>
body{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f7f8fa;color:#14181f}header{background:#102a43;color:#fff;padding:22px}
main{max-width:980px;margin:0 auto;padding:20px}button{font:inherit;padding:9px 14px;border-radius:8px;border:0;background:#1f6feb;color:#fff;cursor:pointer;font-weight:600}
button.sec{background:#fff;color:#14181f;border:1px solid #d0d5dd}a{color:#1f6feb}.card{background:#fff;border:1px solid #e4e7ec;border-radius:12px;padding:16px;margin:14px 0}
table{border-collapse:collapse;width:100%;font-size:13.5px}td,th{padding:6px 8px;border-bottom:1px solid #eef0f3;text-align:left}
.PASS{color:#15803d;font-weight:700}.BLOCK{color:#b91c1c;font-weight:700}code{font-size:.9em}.muted{color:#5d6674}</style></head><body>
<header><b style='font-size:18px'>Reconciliation agent · live API</b><div class='muted' style='color:#c7d2fe'>Running in this container · <a style='color:#fff' href='/docs'>API docs</a> · <a style='color:#fff' href='/dashboard'>Dashboard</a></div></header>
<main><div class='card'><b>1. Start a run</b> on the bundled mock data. It pauses at the human mapping checkpoint.<br><br>
<button onclick='start(false)'>Start run</button> <button class='sec' onclick='start(true)'>Start run with a hallucinated figure injected</button></div>
<div id='out'></div></main><script>
let RID=null;const $=s=>document.querySelector(s);
async function start(chaos){$('#out').innerHTML='<p class=muted>Running…</p>';const r=await (await fetch('/runs',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({chaos})})).json();RID=r.run_id;
let h=`<div class=card><b>2. Confirm the field mapping</b> <span class=muted>(run <code>${RID}</code> is paused)</span><table><tr><th>File</th><th>Canonical field</th><th>Proposed source column</th></tr>`;
for(const[f,p]of Object.entries(r.proposed_mapping))for(const[k,v]of Object.entries(p.mapping))h+=`<tr><td>${f}</td><td><code>${k}</code></td><td>${v??'—'}</td></tr>`;
$('#out').innerHTML=h+`</table><br>Approver: <input id=ap value='panel.reviewer'> <button onclick='confirmMap()'>Confirm mapping and reconcile</button></div>`}
async function confirmMap(){const done=await (await fetch(`/runs/${RID}/mapping/confirm`,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({approver:$('#ap').value})})).json();
const ex=await (await fetch(`/runs/${RID}/exceptions`)).json();const sc=await (await fetch(`/runs/${RID}/score`)).json();
let h=`<div class=card><b>3. Results:</b> ${sc.true_positives}/${sc.seeded_errors} seeded errors found · precision ${sc.precision} · recall ${sc.recall} · <a href='/dashboard'>open dashboard</a> · <a href='/runs/${RID}/trace'>raw trace</a><table><tr><th>ID</th><th>Loan</th><th>Type</th><th>Owner</th><th>Verdict</th><th>Rationale / reasons</th></tr>`;
for(const e of ex)h+=`<tr><td>${e.exception_id}</td><td>${e.loan_id}</td><td>${e.exception_type}</td><td>${e.owner}</td><td class=${e.verdict}>${e.verdict}</td><td style='white-space:normal'>${e.block_reasons.length?'<b>Held:</b> '+e.block_reasons.join('; ')+'<br>':''}${e.rationale}</td></tr>`;
$('#out').innerHTML+=h+'</table></div>'}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def landing():
    return LANDING


@app.get("/metrics")
def get_metrics():
    return dashboard.metrics(graph.DQ.sink, graph.RUNS_DIR, DATA / "answer_key.json")


@app.get("/dashboard", response_class=HTMLResponse)
def get_dashboard():
    return dashboard.render(get_metrics())
