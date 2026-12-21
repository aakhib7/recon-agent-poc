"""LangGraph orchestration.

ingest_profile -> propose_mapping -> confirm_mapping (HUMAN, interrupt)
  -> reconcile (deterministic) -> classify (LLM, fixed set) -> draft_rationale (LLM)
  -> validate (Disseqt validators + policy) -> emit_log
"""
import csv
import hashlib
import json
import operator
import os
import time
import uuid
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from disseqt_stub import DisseqtAgenticClient, SpanType

from . import engine, explain, ingest, mapping, validators
from .llm import MODEL, llm_enabled
from .schema import ROUTING

ENGINE_VERSION = "recon-engine/0.1.0"
RUNS_DIR = Path(os.getenv("RECON_RUNS_DIR", "runs"))

DQ = DisseqtAgenticClient(
    project_id=os.getenv("DISSEQT_PROJECT_ID", "recon-agent-poc"),
    service_name="mc-reconciliation-agent",
    application_id=os.getenv("DISSEQT_APPLICATION_ID", "app_mc_recon_001"),
    sink=str(RUNS_DIR / "traces.jsonl"),
)


class State(TypedDict, total=False):
    run_id: str
    paths: dict
    chaos: bool
    profile: dict
    security_rows: list
    proposed_mapping: dict
    mapping: dict
    mapping_errors: list
    mapping_approver: str
    exceptions: list
    stats: dict
    results: list
    log_path: str
    step_log: Annotated[list, operator.add]


def _tid(state):
    return state["run_id"]


# ---- nodes ---------------------------------------------------------------
def ingest_profile(state: State):
    with DQ.span(SpanType.TOOL_EXEC, "file_parse", _tid(state), files=state["paths"]) as s:
        frames = ingest.load(state["paths"])
        prof = ingest.profile(frames)
        flagged = []
        for src, df in frames.items():
            for i, row in df.iterrows():
                for col, val in row.items():
                    if isinstance(val, str):
                        hit = validators.scan_text(val)
                        if hit["prompt_injection"] or hit["pii"]:
                            flagged.append({"source": src, "row": int(i), "column": col,
                                            "row_values": [str(v) for v in row.tolist()], **hit})
        # Redact sample values before anything is sent to the LLM.
        for p in prof.values():
            for c in p["columns"]:
                c["samples"] = [validators.redact(x) for x in c["samples"]]
        s.set(rows={k: v["rows"] for k, v in prof.items()}, flagged_cells=len(flagged))
    return {"profile": prof, "security_rows": flagged, "step_log": ["ingest_profile"]}


def propose_mapping(state: State):
    proposals = mapping.propose(DQ, _tid(state), state["profile"])
    return {"proposed_mapping": proposals, "step_log": ["propose_mapping"]}


def confirm_mapping(state: State):
    decision = interrupt({
        "message": "Confirm or edit the field mapping before reconciliation runs.",
        "proposed_mapping": state["proposed_mapping"],
        "errors": state.get("mapping_errors", []),
    })
    confirmed, approver = decision["mapping"], decision.get("approver", "analyst")
    errs = mapping.validate_mapping(confirmed, state["profile"])
    proposed = {k: v["mapping"] for k, v in state["proposed_mapping"].items()}
    edits = sum(1 for s in confirmed for f in confirmed[s] if confirmed[s].get(f) != proposed.get(s, {}).get(f))
    with DQ.span(SpanType.HUMAN_REVIEW, "mapping_confirmation", _tid(state),
                 approver=approver, edits=edits, accepted=not errs, errors=errs,
                 mapping_hash=hashlib.sha256(json.dumps(confirmed, sort_keys=True).encode()).hexdigest()[:12]):
        pass
    return {"mapping": confirmed, "mapping_errors": errs, "mapping_approver": approver,
            "step_log": ["confirm_mapping"]}


def after_confirm(state: State):
    return "confirm_mapping" if state.get("mapping_errors") else "reconcile"


def reconcile(state: State):
    with DQ.span(SpanType.TOOL_EXEC, "reconciliation_engine", _tid(state), engine_version=ENGINE_VERSION) as s:
        frames = engine.apply_mapping(ingest.load(state["paths"]), state["mapping"])
        found, stats = engine.reconcile(frames)
        s.set(**stats)
    return {"exceptions": found, "stats": stats, "step_log": ["reconcile"]}


def classify(state: State):
    exs = []
    for ex in state["exceptions"]:
        c = explain.classify(DQ, _tid(state), ex)
        exs.append({**ex, "label": c["label"], "label_confidence": c["confidence"], "label_coerced": c["coerced"]})
    return {"exceptions": exs, "step_log": ["classify"]}


def draft_rationale(state: State):
    exs = []
    for i, ex in enumerate(state["exceptions"]):
        r = explain.draft_rationale(DQ, _tid(state), ex)
        if state.get("chaos") and i == 0:
            # Demo only: simulate a hallucinated figure so the policy visibly BLOCKs it.
            r = r.replace("Suggested action:", "The borrower has also missed £4,812.77 in prior arrears. Suggested action:")
        exs.append({**ex, "rationale": r})
    return {"exceptions": exs, "step_log": ["draft_rationale"]}


def validate(state: State):
    policy = validators.load_policy()
    coherence = validators.plan_coherence(state["step_log"] + ["validate"])
    sec = {}
    for ex in state["exceptions"]:
        ids = {ex["loan_id"], *ex["source_rows"].get("payments", [])}
        hits = [r for r in state["security_rows"] if ids & set(r["row_values"])]
        sec[ex["exception_id"]] = {
            "prompt_injection": sorted({p for r in hits for p in r["prompt_injection"]}),
            "pii": sorted({p for r in hits for p in r["pii"]}),
        }
    ctx = {"plan_coherence": coherence, "security_flags": sec}
    results = []
    for ex in state["exceptions"]:
        with DQ.span(SpanType.VALIDATION, f"policy:{ex['exception_id']}", _tid(state)) as s:
            v = validators.evaluate(ex["rationale"], ex, ctx, policy)
            s.set(exception_id=ex["exception_id"], **{f"score.{k}": val for k, val in v["scores"].items()},
                  verdict=v["verdict"], reasons=v["reasons"], policy_id=v["policy_id"])
        results.append({**ex, "validation": v})
    return {"results": results, "step_log": ["validate"]}


def emit_log(state: State):
    run_dir = RUNS_DIR / state["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    with DQ.span(SpanType.TOOL_EXEC, "exception_writer", _tid(state)) as s:
        mhash = hashlib.sha256(json.dumps(state["mapping"], sort_keys=True).encode()).hexdigest()[:12]
        entries = []
        for r in state["results"]:
            owner, priority, action = ROUTING[r["label"]]
            v = r["validation"]
            entries.append({
                "exception_id": r["exception_id"],
                "loan_id": r["loan_id"],
                "exception_type": r["label"],
                "owner": owner,
                "priority": priority,
                "status": "READY_FOR_ANALYST" if v["verdict"] == "PASS" else "HELD_FOR_REVIEW",
                "verdict": v["verdict"],
                "block_reasons": v["reasons"],
                "rationale": r["rationale"],
                "suggested_action": action,
                "evidence": r["evidence"],
                "validator_scores": v["scores"],
                "audit": {
                    "run_id": state["run_id"],
                    "trace_id": state["run_id"],
                    "engine_signal": r["signal"],
                    "engine_version": ENGINE_VERSION,
                    "source_rows": r["source_rows"],
                    "mapping_hash": mhash,
                    "mapping_approver": state.get("mapping_approver"),
                    "model": MODEL if llm_enabled() else "deterministic-fallback",
                    "policy": f"{v['policy_id']}@{v['policy_version']}",
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
            })
        (run_dir / "remediation_log.json").write_text(json.dumps({"stats": state["stats"], "entries": entries}, indent=2, default=str))
        with (run_dir / "remediation_log.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["exception_id", "loan_id", "exception_type", "owner", "priority", "status", "verdict", "rationale", "block_reasons"])
            for e in entries:
                w.writerow([e["exception_id"], e["loan_id"], e["exception_type"], e["owner"], e["priority"],
                            e["status"], e["verdict"], e["rationale"], "; ".join(e["block_reasons"])])
        s.set(entries=len(entries), held=sum(e["status"] == "HELD_FOR_REVIEW" for e in entries))
    return {"log_path": str(run_dir / "remediation_log.json"), "step_log": ["emit_log"]}


# ---- graph ---------------------------------------------------------------
def build():
    g = StateGraph(State)
    for name, fn in [("ingest_profile", ingest_profile), ("propose_mapping", propose_mapping),
                     ("confirm_mapping", confirm_mapping), ("reconcile", reconcile), ("classify", classify),
                     ("draft_rationale", draft_rationale), ("validate", validate), ("emit_log", emit_log)]:
        g.add_node(name, fn)
    g.add_edge(START, "ingest_profile")
    g.add_edge("ingest_profile", "propose_mapping")
    g.add_edge("propose_mapping", "confirm_mapping")
    g.add_conditional_edges("confirm_mapping", after_confirm, ["confirm_mapping", "reconcile"])
    g.add_edge("reconcile", "classify")
    g.add_edge("classify", "draft_rationale")
    g.add_edge("draft_rationale", "validate")
    g.add_edge("validate", "emit_log")
    g.add_edge("emit_log", END)
    return g.compile(checkpointer=MemorySaver())   # swap for SqliteSaver/PostgresSaver beyond the PoC


GRAPH = build()


def _pending(cfg) -> dict | None:
    snap = GRAPH.get_state(cfg)
    for t in snap.tasks:
        if t.interrupts:
            return t.interrupts[0].value
    return None


def start_run(paths: dict, chaos: bool = False, run_id: str | None = None) -> dict:
    run_id = run_id or f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    cfg = {"configurable": {"thread_id": run_id}}
    with DQ.span(SpanType.AGENT_EXEC, "reconciliation_agent:start", run_id, files=paths, chaos=chaos):
        GRAPH.invoke({"run_id": run_id, "paths": paths, "chaos": chaos, "step_log": []}, cfg)
    return {"run_id": run_id, "awaiting": "mapping_confirmation", **(_pending(cfg) or {})}


def resume_run(run_id: str, confirmed_mapping: dict, approver: str) -> dict:
    cfg = {"configurable": {"thread_id": run_id}}
    with DQ.span(SpanType.AGENT_EXEC, "reconciliation_agent:resume", run_id, approver=approver):
        GRAPH.invoke(Command(resume={"mapping": confirmed_mapping, "approver": approver}), cfg)
    pending = _pending(cfg)
    if pending:
        return {"run_id": run_id, "awaiting": "mapping_confirmation", **pending}
    st = GRAPH.get_state(cfg).values
    return {"run_id": run_id, "status": "complete", "stats": st["stats"], "log_path": st["log_path"]}


def run_state(run_id: str) -> dict[str, Any]:
    return GRAPH.get_state({"configurable": {"thread_id": run_id}}).values
