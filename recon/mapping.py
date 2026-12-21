"""Field mapping: LLM proposes, analyst confirms, code validates."""
import json
import re

from .llm import call_json
from .schema import CANONICAL

SYSTEM = (
    "You map columns from mortgage servicing, bank payment and investor report files "
    "to a canonical schema. Return JSON {\"mapping\": {canonical_field: source_column_or_null}, "
    "\"confidence\": {canonical_field: 0..1}}. Only use source column names that exist. "
    "Never invent columns. Do not perform calculations."
)

# Offline heuristic: keyword hints per canonical field.
HINTS = {
    "loan_id": ["loan", "ref", "loan_no", "mandate"],
    "due_date": ["due", "instal"],
    "scheduled_amount": ["sched", "instal", "amount"],
    "base_rate_pct": ["base", "boe"],
    "contract_margin_bps": ["margin", "bps"],
    "charged_rate_pct": ["charged", "rate"],
    "principal_balance": ["principal", "o/s", "balance", "bal"],
    "pool_id": ["pool", "securitis", "deal"],
    "txn_id": ["txn", "transaction", "reference"],
    "value_date": ["value", "dt", "date"],
    "amount": ["amt", "amount"],
    "method": ["channel", "method", "type"],
    "narrative": ["narrative", "description", "memo"],
    "reported_principal": ["bal", "principal", "balance"],
    "reported_rate_pct": ["rate"],
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z/]+", " ", s.lower())


def _heuristic(source: str, columns: list[str]) -> dict:
    mapping, conf, used = {}, {}, set()
    for field in CANONICAL[source]:
        best, score = None, 0
        for c in columns:
            if c in used:
                continue
            n = _norm(c)
            sc = sum(1 for h in HINTS.get(field, []) if h in n)
            if field == "loan_id" and "loan" in n:
                sc += 2
            if field == "charged_rate_pct" and "charged" in n:
                sc += 2
            if field == "scheduled_amount" and "sched" in n:
                sc += 2
            if sc > score:
                best, score = c, sc
        mapping[field] = best
        conf[field] = min(1.0, 0.4 + 0.3 * score) if best else 0.0
        if best:
            used.add(best)
    return {"mapping": mapping, "confidence": conf}


def propose(dq, trace_id: str, profile: dict) -> dict:
    proposals = {}
    for source, prof in profile.items():
        cols = [c["column"] for c in prof["columns"]]
        user = json.dumps({
            "source_file": source,
            "canonical_fields": CANONICAL[source],
            "source_columns": [{k: c[k] for k in ("column", "dtype", "samples")} for c in prof["columns"]],
        })
        out = call_json(dq, trace_id, f"propose_mapping:{source}", SYSTEM, user,
                        lambda s=source, c=cols: _heuristic(s, c))
        m = out.get("mapping") if isinstance(out, dict) else None
        if not isinstance(m, dict):
            m = {}
        # keep only canonical fields; anything not a real column name is shown as unmapped
        clean = {f: (m.get(f) if isinstance(m.get(f), str) else None) for f in CANONICAL[source]}
        conf = out.get("confidence") if isinstance(out, dict) and isinstance(out.get("confidence"), dict) else {}
        conf = {f: (float(conf[f]) if isinstance(conf.get(f), (int, float)) else 0.0) for f in CANONICAL[source]}
        proposals[source] = {"mapping": clean, "confidence": conf}
    return proposals


def validate_mapping(mapping: dict, profile: dict) -> list[str]:
    """Deterministic guardrail: every mapped column must exist and required fields must be set."""
    errors = []
    for source, fields in CANONICAL.items():
        m = mapping.get(source, {})
        cols = {c["column"] for c in profile[source]["columns"]}
        for f in fields:
            col = m.get(f)
            if f == "narrative" and not col:
                continue
            if not col:
                errors.append(f"{source}.{f} is unmapped")
            elif col not in cols:
                errors.append(f"{source}.{f} -> '{col}' does not exist in file")
    return errors
