"""Canonical schema, the fixed exception set, and remediation routing.

Everything downstream of the analyst-confirmed mapping works on these canonical
names, so the engine never depends on how a counterparty labels its columns.
"""
from enum import Enum

# Canonical fields per source. The LLM proposes source-column -> canonical-field;
# the analyst confirms before anything runs.
CANONICAL = {
    "servicing": {
        "loan_id": "Unique loan identifier",
        "due_date": "Scheduled instalment due date",
        "scheduled_amount": "Scheduled instalment amount (GBP)",
        "base_rate_pct": "Reference/base rate in percent",
        "contract_margin_bps": "Contractual margin over base in basis points",
        "charged_rate_pct": "Interest rate actually charged in percent",
        "principal_balance": "Outstanding principal balance (GBP)",
        "pool_id": "Investor pool / securitisation the loan sits in",
    },
    "payments": {
        "txn_id": "Bank transaction reference",
        "loan_id": "Loan identifier the payment is collected for",
        "value_date": "Date funds were collected",
        "amount": "Collected amount (GBP)",
        "method": "Collection method, e.g. DIRECT_DEBIT",
        "narrative": "Free-text payment narrative from the bank",
    },
    "investor": {
        "loan_id": "Loan identifier as reported to the investor",
        "pool_id": "Investor pool",
        "reported_principal": "Principal balance reported to the investor (GBP)",
        "reported_rate_pct": "Rate reported to the investor in percent",
    },
}


class ExceptionType(str, Enum):
    MISSING_PAYMENT = "MISSING_PAYMENT"
    DUPLICATE_DIRECT_DEBIT = "DUPLICATE_DIRECT_DEBIT"
    RATE_MARGIN_BREACH = "RATE_MARGIN_BREACH"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
    INVESTOR_BALANCE_MISMATCH = "INVESTOR_BALANCE_MISMATCH"
    UNMATCHED_PAYMENT = "UNMATCHED_PAYMENT"


EXCEPTION_SET = [e.value for e in ExceptionType]

# Routing used in the remediation log (owner, priority, suggested action).
ROUTING = {
    "MISSING_PAYMENT": ("Collections", "P2", "Contact borrower; confirm mandate status; start arrears workflow if unpaid after grace period."),
    "DUPLICATE_DIRECT_DEBIT": ("Payments Ops", "P1", "Refund duplicate collection to borrower; raise incident with DD bureau / originator."),
    "RATE_MARGIN_BREACH": ("Product & Pricing", "P1", "Correct charged rate to base + contractual margin; compute and refund/charge the difference; check for conduct-risk impact."),
    "AMOUNT_MISMATCH": ("Collections", "P2", "Confirm whether short/over payment is a partial payment or a collection error; update arrears balance."),
    "INVESTOR_BALANCE_MISMATCH": ("Investor Reporting", "P1", "Restate principal in investor report; reconcile against servicing ledger before next reporting date."),
    "UNMATCHED_PAYMENT": ("Payments Ops", "P2", "Place funds in suspense; trace remitter and allocate or return."),
}

# Tolerances for the deterministic engine.
AMOUNT_TOLERANCE_GBP = 0.01
RATE_TOLERANCE_PCT = 0.005          # 0.5 bp
BALANCE_TOLERANCE_GBP = 1.00
DUPLICATE_WINDOW_DAYS = 5
