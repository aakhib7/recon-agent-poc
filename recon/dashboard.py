"""Analytics over the trace store — the local view of what the Disseqt dashboard shows:
trace timeline, per-validator scores, PASS/BLOCK rates, tokens and cost per run,
latency per step, and drift against the Week 1 baseline."""
import html
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from .evaluate import BASELINE


def _load(sink: Path) -> list[dict]:
    if not sink.exists():
        return []
    return [json.loads(l) for l in sink.read_text().splitlines() if l.strip()]


def metrics(sink: Path, runs_dir: Path, answer_key: Path | None = None) -> dict:
    spans = _load(sink)
    by_run = defaultdict(list)
    for s in spans:
        by_run[s["trace_id"]].append(s)
    base = json.loads(BASELINE.read_text())
    runs = []
    for rid, ss in by_run.items():
        ss.sort(key=lambda s: s["start"])
        model = [s for s in ss if s["type"] == "MODEL_EXEC"]
        val = [s for s in ss if s["type"] == "VALIDATION"]
        step_lat = defaultdict(float)
        for s in ss:
            if s["type"] in ("TOOL_EXEC", "MODEL_EXEC", "VALIDATION"):
                step_lat[s["name"].split(":")[0]] += s["duration_ms"]
        scores = defaultdict(list)
        for v in val:
            for k, x in v["attributes"].items():
                if k.startswith("score."):
                    scores[k[6:]].append(x)
        verdicts = [v["attributes"]["verdict"] for v in val]
        run = {
            "run_id": rid,
            "started": ss[0]["start"],
            "spans": len(ss),
            "llm_calls": len(model),
            "tokens": sum(m["attributes"].get("prompt_tokens", 0) + m["attributes"].get("completion_tokens", 0) for m in model),
            "cost_usd": round(sum(m["attributes"].get("cost_usd", 0) for m in model), 4),
            "models": sorted({m["attributes"].get("model", "?") for m in model}),
            "pass": verdicts.count("PASS"),
            "block": verdicts.count("BLOCK"),
            "validator_means": {k: round(mean(v), 3) for k, v in scores.items()},
            "latency_ms_by_step": {k: round(v, 1) for k, v in step_lat.items()},
            "human_events": [s["name"] for s in ss if s["type"] == "HUMAN_REVIEW"],
            "timeline": [{"type": s["type"], "name": s["name"], "ms": s["duration_ms"], "status": s["status"]} for s in ss],
        }
        log = runs_dir / rid / "remediation_log.json"
        if answer_key and answer_key.exists() and log.exists():
            from .evaluate import score
            run["accuracy"] = score(str(log), str(answer_key))
        runs.append(run)
    runs.sort(key=lambda r: r["started"], reverse=True)
    return {"baseline_week1": base, "runs": runs}


def render(m: dict) -> str:
    e = html.escape
    base = m["baseline_week1"]
    cards = []
    for r in m["runs"]:
        total = r["pass"] + r["block"]
        acc = r.get("accuracy", {})
        drift = acc.get("vs_week1_baseline", {})
        tl = "".join(
            f"<tr><td><span class='t t-{e(t['type'])}'>{e(t['type'])}</span></td><td>{e(t['name'])}</td>"
            f"<td class='n'>{t['ms']:.1f}</td><td>{e(t['status'])}</td></tr>" for t in r["timeline"])
        vs = "".join(f"<tr><td>{e(k)}</td><td class='n'>{v:.3f}</td></tr>" for k, v in r["validator_means"].items())
        lat = "".join(f"<tr><td>{e(k)}</td><td class='n'>{v:.1f}</td></tr>" for k, v in r["latency_ms_by_step"].items())
        cards.append(f"""
<section class='run'>
  <h2>{e(r['run_id'])}</h2>
  <div class='kpis'>
    <div><b>{r['pass']}</b><span>PASS</span></div>
    <div><b>{r['block']}</b><span>BLOCK (held for review)</span></div>
    <div><b>{(r['pass'] / total * 100 if total else 0):.0f}%</b><span>pass rate</span></div>
    <div><b>{r['tokens']:,}</b><span>tokens</span></div>
    <div><b>${r['cost_usd']:.4f}</b><span>LLM cost</span></div>
    <div><b>{acc.get('recall', '–')}</b><span>recall vs seeded errors</span></div>
    <div><b>{acc.get('precision', '–')}</b><span>precision</span></div>
    <div><b>{drift.get('recall_delta') if drift.get('recall_delta') is not None else '–'}</b><span>recall Δ vs Week 1</span></div>
  </div>
  <p class='muted'>Models: {e(', '.join(r['models']))} · Human oversight events: {e(', '.join(r['human_events']) or 'none')}</p>
  <div class='grid'>
    <div><h3>Validator scores (mean)</h3><table>{vs}</table></div>
    <div><h3>Latency by step (ms)</h3><table>{lat}</table></div>
  </div>
  <details><summary>Trace timeline ({r['spans']} spans)</summary>
  <table><tr><th>Type</th><th>Span</th><th class='n'>ms</th><th>Status</th></tr>{tl}</table></details>
</section>""")
    return f"""<!DOCTYPE html><html><head><meta charset='utf-8'><title>Reconciliation agent – runs</title>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<style>
body{{font:14px/1.45 system-ui,sans-serif;margin:0;background:#f6f7f9;color:#1d2430}}
header{{background:#14213d;color:#fff;padding:18px 24px}} header p{{margin:4px 0 0;opacity:.75}}
main{{padding:20px 24px;max-width:1100px}} .run{{background:#fff;border:1px solid #e3e6eb;border-radius:10px;padding:16px 20px;margin-bottom:18px}}
h2{{font-size:15px;margin:0 0 12px}} h3{{font-size:13px;margin:12px 0 6px;color:#4a5568}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}}
.kpis div{{background:#f3f5f8;border-radius:8px;padding:10px}} .kpis b{{display:block;font-size:20px}} .kpis span{{font-size:12px;color:#5b6575}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:20px}} table{{border-collapse:collapse;width:100%}}
td,th{{padding:4px 6px;border-bottom:1px solid #eef0f3;text-align:left}} .n{{text-align:right;font-variant-numeric:tabular-nums}}
.muted{{color:#5b6575;font-size:12px}} .t{{font-size:11px;padding:1px 6px;border-radius:4px;background:#e8ecf2}}
.t-MODEL_EXEC{{background:#e6f0ff}} .t-TOOL_EXEC{{background:#e9f7ef}} .t-HUMAN_REVIEW{{background:#fff4dd}} .t-VALIDATION{{background:#f3e8ff}}
summary{{cursor:pointer;margin-top:12px;font-weight:600}}
</style></head><body>
<header><h1 style='margin:0;font-size:18px'>Reconciliation agent</h1>
<p>Local view of traces from the Disseqt stand-in · Week 1 baseline: {f"recall {base['recall']}, precision {base['precision']}, {base['minutes_per_reconciliation']} min per reconciliation" if base.get('recall') is not None else 'not yet measured'}</p></header>
<main>{''.join(cards) or '<p>No runs yet.</p>'}</main></body></html>"""
