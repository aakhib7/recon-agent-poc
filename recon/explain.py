"""Classification (constrained to the fixed exception set) and plain-English
rationale drafting. Both are LLM calls with deterministic fallbacks; neither is
allowed to compute numbers — they only reference figures the engine produced."""
import json

from .engine import SIGNAL_TO_TYPE
from .llm import call_json
from .schema import EXCEPTION_SET, ROUTING

CLASSIFY_SYSTEM = (
    "You classify mortgage reconciliation exceptions. Choose exactly one label from: "
    + ", ".join(EXCEPTION_SET)
    + ". Return JSON {\"label\": <label>, \"confidence\": 0..1}. Use only the evidence given."
)

RATIONALE_SYSTEM = (
    "You write short, plain-English rationales for mortgage operations analysts. "
    "Use ONLY figures that appear in the evidence, copied exactly; do not calculate new numbers. "
    "Mention the loan id. 2-3 sentences: what was found, why it matters, what to do. "
    "Return JSON {\"rationale\": <text>}."
)


def _gbp(x):
    return f"£{x:,.2f}"


def template_rationale(ex: dict) -> str:
    e, lid, t = ex["evidence"], ex["loan_id"], ex["label"]
    action = ROUTING[t][2]
    if t == "MISSING_PAYMENT":
        s = (f"Loan {lid} had a scheduled instalment of {_gbp(e['scheduled_amount'])} due on {e['due_date']}, "
             f"but no collection was found in the payments file.")
    elif t == "DUPLICATE_DIRECT_DEBIT":
        s = (f"Loan {lid} was collected {e['collection_count']} times for {_gbp(e['amount_per_collection'])} "
             f"({', '.join(e['txn_ids'])}), against a scheduled instalment of {_gbp(e['scheduled_amount'])}, "
             f"over-collecting {_gbp(e['overcollected_amount'])}.")
    elif t == "RATE_MARGIN_BREACH":
        s = (f"Loan {lid} is being charged {e['charged_rate_pct']}% but its contract implies "
             f"{e['expected_rate_pct']}% (base {e['base_rate_pct']}% + {e['contract_margin_bps']} bps), "
             f"a difference of {e['rate_difference_pct']}% worth about {_gbp(e['estimated_monthly_impact_gbp'])} a month.")
    elif t == "AMOUNT_MISMATCH":
        s = (f"Loan {lid} collected {_gbp(e['collected_amount'])} against a scheduled {_gbp(e['scheduled_amount'])}, "
             f"a variance of {_gbp(e['variance'])}.")
    elif t == "INVESTOR_BALANCE_MISMATCH":
        s = (f"Loan {lid} in pool {e['pool_id']} is reported to the investor at {_gbp(e['investor_reported_principal'])} "
             f"but the servicing ledger shows {_gbp(e['servicing_principal'])}, a variance of {_gbp(e['variance'])}.")
    else:  # UNMATCHED_PAYMENT
        s = (f"Payment {e['txn_id']} of {_gbp(e['amount'])} on {e['value_date']} references {lid}, "
             f"which is not on the servicing book.")
    return f"{s} Suggested action: {action}"


def classify(dq, trace_id: str, ex: dict) -> dict:
    user = json.dumps({"signal": ex["signal"], "evidence": ex["evidence"]})
    out = call_json(dq, trace_id, f"classify:{ex['exception_id']}", CLASSIFY_SYSTEM, user,
                    lambda: {"label": SIGNAL_TO_TYPE[ex["signal"]], "confidence": 1.0})
    label = out.get("label") if isinstance(out, dict) else None
    if label not in EXCEPTION_SET:          # hard constraint: never leave the fixed set
        label = SIGNAL_TO_TYPE[ex["signal"]]
        out["coerced"] = True
    return {"label": label, "confidence": out.get("confidence"), "coerced": out.get("coerced", False)}


def draft_rationale(dq, trace_id: str, ex: dict) -> str:
    user = json.dumps({"loan_id": ex["loan_id"], "exception_type": ex["label"],
                       "evidence": ex["evidence"], "suggested_action": ROUTING[ex["label"]][2]})
    out = call_json(dq, trace_id, f"rationale:{ex['exception_id']}", RATIONALE_SYSTEM, user,
                    lambda: {"rationale": template_rationale(ex)})
    r = out.get("rationale") if isinstance(out, dict) else None
    return r if isinstance(r, str) and r.strip() else template_rationale(ex)
