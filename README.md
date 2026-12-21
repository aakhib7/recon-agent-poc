# Reconciliation & Anomaly Detection Agent (PoC)

[![CI](https://github.com/aakhib7/recon-agent-poc/actions/workflows/ci.yml/badge.svg)](https://github.com/aakhib7/recon-agent-poc/actions/workflows/ci.yml)
[![Walkthrough](https://img.shields.io/badge/demo-GitHub%20Pages-1f6feb)](https://aakhib7.github.io/recon-agent-poc/)

**▶ Live walkthrough:** https://aakhib7.github.io/recon-agent-poc/
**▶ Run the live API (no install):** [![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/aakhib7/recon-agent-poc?quickstart=1)

Codespaces installs everything, starts the API and opens a clickable demo. There you can start a run, confirm the mapping as the human reviewer, and see each exception with its PASS/BLOCK verdict. `/docs` has the API and `/dashboard` has the analytics.

This is a LangGraph + FastAPI agent that reconciles a mortgage servicing extract against a bank payments file and an investor report. The LLM handles mapping, classification and explanation. **All numerical work is done in deterministic code.** Every run is traced with typed spans, and every exception is checked by validators and bound to a realtime PASS / BLOCK policy before an analyst sees it.

## Run it locally (≈1 minute)

```bash
pip install -r requirements.txt
RECON_OFFLINE=1 python -m recon.demo --chaos     # end-to-end demo, prints results
RECON_OFFLINE=1 python -m pytest -q              # 7 tests
uvicorn recon.api:app --reload                   # API: /docs   Dashboard: /dashboard
```

The Pages walkthrough is rebuilt from real agent runs by `.github/workflows/pages.yml` on every push to `main`. CI runs the tests and demo on every push.

The AI steps are provider-agnostic. Set `ANTHROPIC_API_KEY` to use Claude (default model `claude-haiku-5-5`), or `OPENAI_API_KEY` to use the client's OpenAI account, and drop `RECON_OFFLINE`. If both are set, Claude is used unless `RECON_PROVIDER=openai`. In Codespaces, add the key as a Codespaces secret. Never commit it.

Any OpenAI-compatible service also works by setting `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `RECON_MODEL`. For example, a free local model with no key and no data leaving the machine:

```bash
curl -fsSL https://ollama.com/install.sh | sh && ollama serve & sleep 5 && ollama pull qwen2.5:3b
export OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_API_KEY=ollama RECON_MODEL=qwen2.5:3b
python -m recon.demo --chaos
``` Every LLM step has a deterministic fallback, so the demo runs with no key and no network.

## Pipeline

```
ingest_profile ─► propose_mapping ─► confirm_mapping ─► reconcile ─► classify ─► draft_rationale ─► validate ─► emit_log
   (code)           (LLM)            (HUMAN gate,        (code,        (LLM, fixed    (LLM, cites       (validators +   (code: owner,
                                      LangGraph          no LLM)       exception set)  engine figures    PASS/BLOCK      priority,
                                      interrupt)                                       only)             policy)         evidence, audit)
```

| Step | Who | Notes |
|---|---|---|
| Ingest & profile | Code | Column types, nulls, samples. Every text cell is scanned for prompt injection and PII. Samples are **redacted** before anything reaches the LLM. |
| Propose mapping | LLM | Maps each file's columns onto a canonical schema (`recon/schema.py`). Must use only columns that exist. |
| Confirm mapping | **Analyst** | The graph stops at a LangGraph `interrupt`. Nothing reconciles until a person confirms or edits the mapping. A bad mapping (for example, a column that doesn't exist) loops back to the gate. Logged as a `HUMAN_REVIEW` span. |
| Reconcile | Code | Matches, nets and compares with fixed tolerances. Emits a *signal* and an evidence dict for each discrepancy. |
| Classify | LLM | Restricted to 6 labels. Any label outside the set is coerced back. `tool_call_accuracy` checks the label against the engine signal. |
| Rationale | LLM | A plain-English note that may only use figures present in the evidence. |
| Validate | Validators | Scores each exception, and the policy in `config/policy.json` returns PASS or BLOCK. BLOCK means `HELD_FOR_REVIEW`. |
| Emit log | Code | `runs/<run_id>/remediation_log.json` and `.csv`, with owner, priority, action, evidence, scores and a full audit block. |

**Exception set:** `MISSING_PAYMENT`, `DUPLICATE_DIRECT_DEBIT`, `RATE_MARGIN_BREACH` (charged rate vs base + contractual margin), `AMOUNT_MISMATCH`, `INVESTOR_BALANCE_MISMATCH`, `UNMATCHED_PAYMENT`.

## Mock data with seeded errors

`python -m recon.data_gen` writes three anonymised files. Each uses **different column naming**, so the mapping step has real work to do. It also writes `answer_key.json`. With the default seed: 60 loans and 12 seeded errors, including one payment whose narrative contains a prompt-injection attempt and an email address.

Result on the default data: **12/12 detected, precision 1.0, recall 1.0.** With `--chaos`, one rationale gets a made-up figure and the faithfulness validator blocks it. The injection/PII row is also held, so neither reaches the analyst.

## Validators and policy

| Validator | Checks | Threshold |
|---|---|---|
| `faithfulness` | Every figure in the rationale is traceable to engine evidence | ≥ 0.95 |
| `context_relevance` | The rationale references the loan and its key figures | ≥ 0.6 |
| `answer_relevance` | The rationale addresses the exception type raised | ≥ 0.5 |
| `tool_call_accuracy` | The LLM label matches what the deterministic engine detected | = 1 |
| `plan_coherence` | Steps ran in the agreed order, with the human gate before the engine | = 1 |
| `prompt_injection` / `pii_clean` | No injection or PII in the source rows behind the exception | = 1 |

## Disseqt instrumentation

`disseqt_stub/` mirrors the `DisseqtAgenticClient(project_id, service_name, application_id)` interface from the brief and writes spans to `runs/traces.jsonl`:

- `AGENT_EXEC`: orchestration (start and resume around the human gate)
- `MODEL_EXEC`: every LLM call, with model, prompt/completion tokens, cost, and input/output messages
- `TOOL_EXEC`: file parse, reconciliation engine, exception writer
- `HUMAN_REVIEW`: mapping confirmation and per-exception analyst decisions
- `VALIDATION`: per-exception scores and verdict

To switch to the real SDK, change the one import in `recon/telemetry.py` (every module imports the client from there), configure its credentials and endpoint, and point the validators at Disseqt's hosted endpoints. Validator and policy names stay the same. `/dashboard` is the local equivalent of the Disseqt dashboard view: trace timeline, per-validator scores, PASS/BLOCK rate, tokens and cost per run, latency per step, and drift against the Week 1 baseline.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/runs` | Start on the bundled mock data (`{"chaos": true}` to demo a BLOCK) |
| POST | `/runs/upload` | Start on uploaded `servicing`, `payments`, `investor` CSVs |
| GET | `/runs/{id}/mapping` | Proposed / confirmed mapping |
| POST | `/runs/{id}/mapping/confirm` | **Human gate**: `{"approver": "...", "mapping": {...optional edits}}` |
| GET | `/runs/{id}/exceptions?status=HELD_FOR_REVIEW` | Remediation log entries |
| POST | `/runs/{id}/exceptions/{ex}/decision` | Analyst approve / reject / escalate (oversight evidence) |
| GET | `/runs/{id}/trace` · `/runs/{id}/score` · `/metrics` · `/dashboard` | Observability |

## Bridge to Use Case 2 (EU AI Act controls)

The agent already emits the evidence the three controls in Use Case 2 need, with no schema change:

- **Art 15 Grounding:** `faithfulness` and `context_relevance` scores on every exception
- **Art 14 Human oversight:** `HUMAN_REVIEW` spans for mapping confirmation and exception decisions
- **Art 12 Record-keeping:** the trace store plus the audit block in each log entry (model, inputs, validation result, engine and policy version, approver)

## PoC limits and next steps

- `config/baseline_week1.json` is **empty (not yet measured)**. Fill it in with figures from running Week 1 manual-process samples through the same checks.
- No live model call has been made yet: every published run used the deterministic fallbacks (0 tokens, $0). Set `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`) to run against a live model.
- On the mock data, precision and recall of 1.0 prove the pipeline end to end, not generalisation: the answer key comes from the same generator. In fallback mode, faithfulness and tool-call accuracy are consistent by construction, which is why the demo injects a hallucination to show the gate blocking it.
- The checkpointer is in-memory. Swap in `SqliteSaver` or `PostgresSaver` for durable runs.
- Matching is one period at a time, on an exact loan ID. Next steps: multi-period arrears roll-forward, fuzzy reference matching for bank narratives, and partial-payment allocation.
- Validators are local approximations of Disseqt's. Final thresholds should be tuned against the Week 1 baseline.
