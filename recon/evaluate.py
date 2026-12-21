"""Score a run against the seeded answer key and the Week 1 baseline."""
import json
from pathlib import Path

BASELINE = Path(__file__).resolve().parent.parent / "config" / "baseline_week1.json"


def score(log_path: str, answer_key_path: str) -> dict:
    entries = json.loads(Path(log_path).read_text())["entries"]
    truth = {(k["loan_id"], k["type"]) for k in json.loads(Path(answer_key_path).read_text())}
    found = {(e["loan_id"], e["exception_type"]) for e in entries}
    tp = len(truth & found)
    precision = tp / len(found) if found else 0.0
    recall = tp / len(truth) if truth else 0.0
    base = json.loads(BASELINE.read_text())
    return {
        "seeded_errors": len(truth),
        "detected": len(found),
        "true_positives": tp,
        "missed": sorted(truth - found),
        "false_positives": sorted(found - truth),
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "vs_week1_baseline": {
            "precision_delta": None if base.get("precision") is None else round(precision - base["precision"], 3),
            "recall_delta": None if base.get("recall") is None else round(recall - base["recall"], 3),
            "baseline_measured": base.get("recall") is not None,
        },
    }
