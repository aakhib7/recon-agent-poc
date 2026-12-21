"""One-command demo: generate data, run the agent, confirm mapping, print results.

    python -m recon.demo            # clean run
    python -m recon.demo --chaos    # also shows a hallucinated figure being BLOCKed
"""
import argparse
import json
from pathlib import Path

from . import dashboard, graph, mapping as mapping_mod
from .data_gen import generate
from .evaluate import score


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chaos", action="store_true")
    ap.add_argument("--approver", default="demo.analyst")
    a = ap.parse_args()

    generate("data")
    paths = {"servicing": "data/servicing_extract.csv", "payments": "data/payments_file.csv",
             "investor": "data/investor_report.csv"}

    r = graph.start_run(paths, chaos=a.chaos)
    print(f"\n▶ {r['run_id']} paused for human mapping confirmation. Proposed mapping:")
    for src, p in r["proposed_mapping"].items():
        for field, col in p["mapping"].items():
            print(f"   {src:9} {field:22} ← {col}")
    # The analyst reviews the proposal and corrects anything wrong before the engine runs.
    profile = graph.run_state(r["run_id"])["profile"]
    mapping = {s: mapping_mod._heuristic(s, [c["column"] for c in p["columns"]])["mapping"] for s, p in profile.items()}
    edits = sum(1 for s in mapping for f in mapping[s] if mapping[s][f] != r["proposed_mapping"][s]["mapping"].get(f))
    out = graph.resume_run(r["run_id"], mapping, a.approver)
    print(f"   analyst corrected {edits} field(s) before approving")
    print(f"\n✔ Mapping confirmed by {a.approver}. Run {out['status']}.")

    log = json.loads(Path(out["log_path"]).read_text())
    print(f"\n{'ID':8} {'LOAN':9} {'TYPE':26} {'OWNER':19} {'PRI':3} VERDICT")
    for e in log["entries"]:
        print(f"{e['exception_id']:8} {e['loan_id']:9} {e['exception_type']:26} {e['owner']:19} {e['priority']:3} "
              f"{e['verdict']}{'  ← ' + '; '.join(e['block_reasons']) if e['block_reasons'] else ''}")

    s = score(out["log_path"], "data/answer_key.json")
    print(f"\nDetection vs seeded errors: {s['true_positives']}/{s['seeded_errors']} "
          f"(precision {s['precision']}, recall {s['recall']})")
    m = dashboard.metrics(graph.DQ.sink, graph.RUNS_DIR, Path("data/answer_key.json"))
    Path("runs/dashboard.html").write_text(dashboard.render(m))
    print(f"Remediation log: {out['log_path']} (+ .csv)\nDashboard: runs/dashboard.html\n")


if __name__ == "__main__":
    main()
