"""Builds the static GitHub Pages walkthrough.

Runs the agent twice (standard, and with one hallucinated figure injected), then
renders a single self-contained page from the real run outputs and traces.

    RECON_OFFLINE=1 python -m recon.site --out site --repo aakhib7/recon-agent-poc
"""
import argparse
import json
import os
import shutil
from pathlib import Path

from . import dashboard, graph, mapping as mapping_mod
from .llm import model_name, llm_enabled
from .data_gen import generate
from .evaluate import score

PATHS = {"servicing": "data/servicing_extract.csv", "payments": "data/payments_file.csv",
         "investor": "data/investor_report.csv"}


def _run(chaos: bool) -> dict:
    r = graph.start_run(PATHS, chaos=chaos)
    proposed = r["proposed_mapping"]
    # The demo analyst reviews the AI's proposal and corrects it where it is wrong
    # (the reviewed mapping for these files). Corrections are recorded as edits on the HUMAN_REVIEW span.
    profile = graph.run_state(r["run_id"])["profile"]
    m = {src: mapping_mod._heuristic(src, [c["column"] for c in p["columns"]])["mapping"] for src, p in profile.items()}
    out = graph.resume_run(r["run_id"], m, "demo.analyst")
    log = json.loads(Path(out["log_path"]).read_text())
    met = dashboard.metrics(graph.DQ.sink, graph.RUNS_DIR, Path("data/answer_key.json"))
    run_m = next(x for x in met["runs"] if x["run_id"] == r["run_id"])
    trace = graph.DQ.read_trace(r["run_id"])
    t0 = trace[0]["start"]
    spans = [{"type": s["type"], "name": s["name"], "start_ms": round((s["start"] - t0) * 1000, 2),
              "ms": s["duration_ms"], "status": s["status"],
              "attrs": {k: v for k, v in s["attributes"].items() if k not in ("input_messages", "output_messages")}}
             for s in trace]
    return {
        "run_id": r["run_id"], "chaos": chaos, "proposed": proposed, "stats": log["stats"],
        "entries": log["entries"], "score": score(out["log_path"], "data/answer_key.json"),
        "metrics": {k: run_m[k] for k in ("tokens", "cost_usd", "models", "pass", "block",
                                           "validator_means", "latency_ms_by_step", "human_events")},
        "spans": spans,
    }


def _preview(path: str, n: int = 6) -> dict:
    lines = Path(path).read_text().splitlines()
    import csv
    rows = list(csv.reader(lines[: n + 1]))
    return {"columns": rows[0], "rows": rows[1:], "total": len(lines) - 1, "file": Path(path).name}


def build(out_dir: str, repo: str):
    generate("data")
    payload = {
        "repo": repo,
        "live_model": model_name() if llm_enabled() else None,
        "runs": [_run(False), _run(True)],
        "inputs": {k: _preview(p) for k, p in PATHS.items()},
        "baseline": json.loads(Path("config/baseline_week1.json").read_text()),
        "policy": json.loads(Path("config/policy.json").read_text()),
        "answer_key": json.loads(Path("data/answer_key.json").read_text()),
    }
    out = Path(out_dir)
    (out / "data").mkdir(parents=True, exist_ok=True)
    for p in list(PATHS.values()) + ["data/answer_key.json"]:
        shutil.copy(p, out / "data" / Path(p).name)
    for r in payload["runs"]:
        shutil.copy(graph.RUNS_DIR / r["run_id"] / "remediation_log.csv",
                    out / "data" / f"remediation_log_{'chaos' if r['chaos'] else 'standard'}.csv")
    tpl = (Path(__file__).parent / "site_template.html").read_text()
    html = tpl.replace("__PAYLOAD__", json.dumps(payload, default=str).replace("</", "<\\/"))
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")
    for r in payload["runs"]:
        m, s = r["metrics"], r["score"]
        print(f"{'chaos' if r['chaos'] else 'standard'}: found {s['true_positives']}/{s['seeded_errors']} "
              f"precision {s['precision']} recall {s['recall']} labels {s['label_accuracy']} pass {m['pass']} block {m['block']} "
              f"tokens {m['tokens']} models {m['models']}")
    print(f"Built {out / 'index.html'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--repo", default="aakhib7/recon-agent-poc")
    a = ap.parse_args()
    build(a.out, a.repo)
