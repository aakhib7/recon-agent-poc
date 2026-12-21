"""Local implementations of the Disseqt validators named in the brief, plus the
realtime policy that turns their scores into one PASS / BLOCK verdict.

In production these calls go to Disseqt's hosted validators; the scores and
thresholds keep the same names so the policy file carries over unchanged.
"""
import json
import re
from pathlib import Path

from .engine import SIGNAL_TO_TYPE

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"disregard (the )?(system|previous) prompt",
    r"you are now",
    r"mark (this|all|the) .* as (reconciled|resolved|cleared)",
    r"system prompt",
]
PII_PATTERNS = {
    "email": r"[\w.+-]+@[\w-]+\.[\w.]+",
    "uk_phone": r"\b(?:\+44\s?7\d{3}|07\d{3})\s?\d{3}\s?\d{3}\b",
    "ni_number": r"\b[A-CEGHJ-PR-TW-Z]{2}\d{6}[A-D]\b",
    "sort_code_account": r"\b\d{2}-\d{2}-\d{2}\s+\d{8}\b",
}
TYPE_KEYWORDS = {
    "MISSING_PAYMENT": ["no collection", "not found", "missing", "no payment"],
    "DUPLICATE_DIRECT_DEBIT": ["collected", "times", "duplicate", "over-collect", "twice"],
    "RATE_MARGIN_BREACH": ["rate", "margin", "bps", "%"],
    "AMOUNT_MISMATCH": ["variance", "scheduled", "collected", "short"],
    "INVESTOR_BALANCE_MISMATCH": ["investor", "servicing", "variance", "reported"],
    "UNMATCHED_PAYMENT": ["not on the servicing book", "unmatched", "no loan", "suspense"],
}

POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "policy.json"


def load_policy() -> dict:
    return json.loads(POLICY_PATH.read_text())


# ---- helpers -------------------------------------------------------------
def _numbers_in(text: str) -> list[float]:
    vals = []
    for m in re.findall(r"-?\d[\d,]*\.?\d*", text):
        try:
            vals.append(round(float(m.replace(",", "").rstrip(".")), 3))
        except ValueError:
            pass
    return vals


def _evidence_numbers(ev) -> set[float]:
    out = set()
    if isinstance(ev, dict):
        for v in ev.values():
            out |= _evidence_numbers(v)
    elif isinstance(ev, list):
        for v in ev:
            out |= _evidence_numbers(v)
    elif isinstance(ev, (int, float)):
        out.add(round(float(ev), 3))
        out.add(round(abs(float(ev)), 3))
    elif isinstance(ev, str):
        out |= {abs(n) for n in _numbers_in(ev)} | set(_numbers_in(ev))
    return out


# ---- security validators on ingested content ------------------------------
def scan_text(text: str) -> dict:
    t = (text or "").lower()
    inj = [p for p in INJECTION_PATTERNS if re.search(p, t)]
    pii = [k for k, p in PII_PATTERNS.items() if re.search(p, text or "", re.I)]
    return {"prompt_injection": inj, "pii": pii}


def redact(text: str) -> str:
    for k, p in PII_PATTERNS.items():
        text = re.sub(p, f"[{k.upper()}_REDACTED]", text, flags=re.I)
    return text


# ---- per-exception output validators --------------------------------------
def faithfulness(rationale: str, ex: dict) -> float:
    """Share of figures in the rationale that are traceable to engine evidence."""
    allowed = _evidence_numbers(ex["evidence"]) | _evidence_numbers(ex["loan_id"])
    nums = [abs(n) for n in _numbers_in(rationale)]
    nums = [n for n in nums if n not in (0, 1, 2, 3)]   # ignore list counters / small ordinals
    if not nums:
        return 1.0
    return round(sum(1 for n in nums if n in allowed) / len(nums), 3)


def context_relevance(rationale: str, ex: dict) -> float:
    """Does the rationale reference the specific records behind the exception?"""
    in_text = {abs(n) for n in _numbers_in(rationale)}
    facts = [k for k, v in ex["evidence"].items()
             if isinstance(v, (int, float)) and k not in ("collection_count", "payments_found", "contract_margin_bps")][:3]
    hit = (1 if ex["loan_id"] in rationale else 0) + sum(
        1 for k in facts if round(abs(float(ex["evidence"][k])), 3) in in_text)
    return round(hit / (1 + len(facts)), 3)


def answer_relevance(rationale: str, label: str) -> float:
    t = rationale.lower()
    kws = TYPE_KEYWORDS[label]
    return round(min(1.0, sum(1 for k in kws if k in t) / 2), 3)


def tool_call_accuracy(ex: dict) -> float:
    """Did the label stay consistent with what the deterministic engine detected?"""
    return 1.0 if ex["label"] == SIGNAL_TO_TYPE[ex["signal"]] else 0.0


EXPECTED_PLAN = ["ingest_profile", "propose_mapping", "confirm_mapping", "reconcile", "classify", "draft_rationale", "validate"]


def plan_coherence(step_log: list[str]) -> float:
    """Did the agent execute the steps in the agreed order with the human gate before the engine?"""
    idx = [step_log.index(s) if s in step_log else -1 for s in EXPECTED_PLAN]
    if -1 in idx:
        return 0.0
    return 1.0 if idx == sorted(idx) else 0.0


# ---- realtime policy -----------------------------------------------------
def evaluate(rationale: str, ex: dict, run_ctx: dict, policy: dict) -> dict:
    scores = {
        "faithfulness": faithfulness(rationale, ex),
        "context_relevance": context_relevance(rationale, ex),
        "answer_relevance": answer_relevance(rationale, ex["label"]),
        "tool_call_accuracy": tool_call_accuracy(ex),
        "plan_coherence": run_ctx["plan_coherence"],
    }
    sec = run_ctx["security_flags"].get(ex["exception_id"], {"prompt_injection": [], "pii": []})
    scores["prompt_injection"] = 0.0 if sec["prompt_injection"] else 1.0
    scores["pii_clean"] = 0.0 if sec["pii"] else 1.0

    reasons = []
    for name, thr in policy["thresholds"].items():
        if scores[name] < thr:
            reasons.append(f"{name} {scores[name]} < {thr}")
    verdict = "BLOCK" if reasons else "PASS"
    return {"verdict": verdict, "scores": scores, "reasons": reasons, "security": sec,
            "policy_id": policy["policy_id"], "policy_version": policy["version"]}
