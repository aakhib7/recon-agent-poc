"""Deterministic reconciliation engine. No LLM in here: all matching, netting
and comparison is plain code so every number is reproducible and auditable."""
import pandas as pd

from .schema import (AMOUNT_TOLERANCE_GBP, BALANCE_TOLERANCE_GBP,
                     DUPLICATE_WINDOW_DAYS, RATE_TOLERANCE_PCT)

# Engine signal -> the only exception type it is allowed to become.
SIGNAL_TO_TYPE = {
    "no_collection": "MISSING_PAYMENT",
    "repeat_collection_same_amount": "DUPLICATE_DIRECT_DEBIT",
    "rate_vs_contract_variance": "RATE_MARGIN_BREACH",
    "collected_vs_scheduled_variance": "AMOUNT_MISMATCH",
    "investor_vs_servicing_balance_variance": "INVESTOR_BALANCE_MISMATCH",
    "collection_without_loan": "UNMATCHED_PAYMENT",
}


def apply_mapping(frames: dict[str, pd.DataFrame], mapping: dict) -> dict[str, pd.DataFrame]:
    out = {}
    for source, df in frames.items():
        m = {v: k for k, v in mapping[source].items() if v}
        out[source] = df[list(m)].rename(columns=m)
    return out


def reconcile(frames: dict[str, pd.DataFrame]) -> tuple[list[dict], dict]:
    sv, pm, iv = frames["servicing"].copy(), frames["payments"].copy(), frames["investor"].copy()
    pm["value_date"] = pd.to_datetime(pm["value_date"])
    found: list[dict] = []

    def add(loan_id, signal, evidence, rows):
        found.append({
            "exception_id": f"EX-{len(found) + 1:04d}",
            "loan_id": loan_id,
            "signal": signal,
            "evidence": evidence,
            "source_rows": rows,
        })

    book = set(sv["loan_id"])
    by_loan = {k: g for k, g in pm.groupby("loan_id")}

    for _, r in sv.iterrows():
        lid = r["loan_id"]
        sched = round(float(r["scheduled_amount"]), 2)

        # 1. Rate check: charged vs base + contractual margin
        expected_rate = round(float(r["base_rate_pct"]) + float(r["contract_margin_bps"]) / 100, 3)
        charged = round(float(r["charged_rate_pct"]), 3)
        diff = round(charged - expected_rate, 3)
        if abs(diff) > RATE_TOLERANCE_PCT:
            monthly_impact = round(float(r["principal_balance"]) * diff / 100 / 12, 2)
            add(lid, "rate_vs_contract_variance", {
                "base_rate_pct": float(r["base_rate_pct"]),
                "contract_margin_bps": int(r["contract_margin_bps"]),
                "expected_rate_pct": expected_rate,
                "charged_rate_pct": charged,
                "rate_difference_pct": diff,
                "principal_balance": round(float(r["principal_balance"]), 2),
                "estimated_monthly_impact_gbp": monthly_impact,
            }, {"servicing": lid})

        # 2. Collections vs schedule
        g = by_loan.get(lid)
        if g is None or g.empty:
            add(lid, "no_collection", {
                "due_date": str(r["due_date"]),
                "scheduled_amount": sched,
                "collected_amount": 0.0,
                "payments_found": 0,
            }, {"servicing": lid})
        else:
            g = g.sort_values("value_date")
            amounts = g["amount"].round(2).tolist()
            span_days = (g["value_date"].max() - g["value_date"].min()).days
            if len(g) > 1 and len(set(amounts)) == 1 and span_days <= DUPLICATE_WINDOW_DAYS:
                add(lid, "repeat_collection_same_amount", {
                    "scheduled_amount": sched,
                    "collection_count": len(g),
                    "amount_per_collection": amounts[0],
                    "total_collected": round(sum(amounts), 2),
                    "overcollected_amount": round(sum(amounts) - sched, 2),
                    "txn_ids": g["txn_id"].tolist(),
                    "value_dates": [d.date().isoformat() for d in g["value_date"]],
                }, {"servicing": lid, "payments": g["txn_id"].tolist()})
            else:
                collected = round(sum(amounts), 2)
                if abs(collected - sched) > AMOUNT_TOLERANCE_GBP:
                    add(lid, "collected_vs_scheduled_variance", {
                        "scheduled_amount": sched,
                        "collected_amount": collected,
                        "variance": round(collected - sched, 2),
                        "txn_ids": g["txn_id"].tolist(),
                    }, {"servicing": lid, "payments": g["txn_id"].tolist()})

    # 3. Collections with no loan on the book
    for _, p in pm[~pm["loan_id"].isin(book)].iterrows():
        add(p["loan_id"], "collection_without_loan", {
            "txn_id": p["txn_id"],
            "amount": round(float(p["amount"]), 2),
            "value_date": p["value_date"].date().isoformat(),
            "method": p.get("method"),
        }, {"payments": [p["txn_id"]]})

    # 4. Investor report vs servicing balance
    merged = sv.merge(iv, on="loan_id", how="left", suffixes=("", "_inv"))
    for _, r in merged.iterrows():
        if pd.isna(r.get("reported_principal")):
            continue
        var = round(float(r["reported_principal"]) - float(r["principal_balance"]), 2)
        if abs(var) > BALANCE_TOLERANCE_GBP:
            add(r["loan_id"], "investor_vs_servicing_balance_variance", {
                "pool_id": r["pool_id"],
                "servicing_principal": round(float(r["principal_balance"]), 2),
                "investor_reported_principal": round(float(r["reported_principal"]), 2),
                "variance": var,
            }, {"servicing": r["loan_id"], "investor": r["loan_id"]})

    stats = {
        "servicing_rows": len(sv),
        "payment_rows": len(pm),
        "investor_rows": len(iv),
        "matched_loans": int(sum(1 for l in book if l in by_loan)),
        "exceptions": len(found),
        "collected_total": round(float(pm["amount"].sum()), 2),
        "scheduled_total": round(float(sv["scheduled_amount"].sum()), 2),
    }
    return found, stats
