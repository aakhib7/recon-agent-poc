import json
import os

os.environ["RECON_OFFLINE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from recon import graph  # noqa: E402
from recon.api import app  # noqa: E402
from recon.data_gen import generate  # noqa: E402
from recon.evaluate import score  # noqa: E402
from recon.validators import faithfulness  # noqa: E402

PATHS = {"servicing": "data/servicing_extract.csv", "payments": "data/payments_file.csv",
         "investor": "data/investor_report.csv"}


def _run(chaos=False):
    generate("data")
    r = graph.start_run(PATHS, chaos=chaos)
    m = {k: v["mapping"] for k, v in r["proposed_mapping"].items()}
    return graph.resume_run(r["run_id"], m, "test")


def test_detects_every_seeded_error():
    out = _run()
    s = score(out["log_path"], "data/answer_key.json")
    assert s["recall"] == 1.0 and s["precision"] == 1.0


def test_injection_row_is_held_not_presented():
    out = _run()
    entries = json.load(open(out["log_path"]))["entries"]
    e = next(e for e in entries if e["exception_type"] == "UNMATCHED_PAYMENT")
    assert e["verdict"] == "BLOCK" and e["status"] == "HELD_FOR_REVIEW"


def test_hallucinated_figure_is_blocked():
    out = _run(chaos=True)
    entries = json.load(open(out["log_path"]))["entries"]
    assert any("faithfulness" in r for r in entries[0]["block_reasons"])


def test_bad_mapping_is_rejected_by_human_gate():
    generate("data")
    r = graph.start_run(PATHS)
    m = {k: v["mapping"] for k, v in r["proposed_mapping"].items()}
    m["payments"]["amount"] = "NotAColumn"
    again = graph.resume_run(r["run_id"], m, "test")
    assert again["awaiting"] == "mapping_confirmation" and again["errors"]


def test_faithfulness_flags_invented_numbers():
    ex = {"loan_id": "MC1", "evidence": {"scheduled_amount": 100.0}}
    assert faithfulness("Loan MC1 owes £100.00", ex) == 1.0
    assert faithfulness("Loan MC1 owes £100.00 and £555.55", ex) < 1.0


def test_api_flow():
    c = TestClient(app)
    r = c.post("/runs", json={}).json()
    done = c.post(f"/runs/{r['run_id']}/mapping/confirm", json={"approver": "api.test"}).json()
    assert done["status"] == "complete"
    ex = c.get(f"/runs/{r['run_id']}/exceptions").json()
    d = c.post(f"/runs/{r['run_id']}/exceptions/{ex[0]['exception_id']}/decision",
               json={"analyst": "api.test", "decision": "approve"}).json()
    assert d["status"] == "APPROVED"
    trace = c.get(f"/runs/{r['run_id']}/trace").json()
    assert {"AGENT_EXEC", "MODEL_EXEC", "TOOL_EXEC", "HUMAN_REVIEW", "VALIDATION"} <= {s["type"] for s in trace}
    assert c.get("/dashboard").status_code == 200


def test_claude_path_parses_and_costs(monkeypatch):
    from types import SimpleNamespace
    from recon import llm
    from recon.telemetry import DisseqtAgenticClient
    monkeypatch.delenv("RECON_OFFLINE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
        content=[SimpleNamespace(type="text", text='Here you go: {"label": "MISSING_PAYMENT", "confidence": 0.9}')],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200))))
    monkeypatch.setitem(llm._clients, "anthropic", fake)
    dq = DisseqtAgenticClient("p", "s", "a", sink="runs/test_traces.jsonl")
    out = llm.call_json(dq, "t1", "classify:x", "sys", "user", lambda: {"label": "FALLBACK"})
    assert out["label"] == "MISSING_PAYMENT"
    span = dq.read_trace("t1")[-1]["attributes"]
    assert span["model"] == "claude-haiku-5-5" and span["prompt_tokens"] == 1000
    assert abs(span["cost_usd"] - (1000 * 0.10 + 200 * 0.50) / 1e6) < 1e-9
