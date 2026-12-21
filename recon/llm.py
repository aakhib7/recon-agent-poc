"""Thin LLM wrapper. Every call is a MODEL_EXEC span.

Uses the client's OpenAI account when OPENAI_API_KEY is set; otherwise runs a
deterministic fallback so the PoC demos offline. The LLM is only ever asked to
map, classify (from a fixed set) or explain — never to do arithmetic.
"""
import json
import os

from disseqt_stub import SpanType

MODEL = os.getenv("RECON_MODEL", "gpt-4o-mini")
# USD per 1M tokens (input, output). Override via env for other models.
PRICE_IN = float(os.getenv("RECON_PRICE_IN", "0.15"))
PRICE_OUT = float(os.getenv("RECON_PRICE_OUT", "0.60"))

_client = None


def llm_enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY")) and os.getenv("RECON_OFFLINE") != "1"


def _openai():
    global _client
    if _client is None:
        from openai import OpenAI
        _client = OpenAI()
    return _client


def call_json(dq, trace_id: str, name: str, system: str, user: str, fallback):
    """Ask for a JSON object. `fallback()` returns the same shape offline or on error."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    with dq.span(SpanType.MODEL_EXEC, name, trace_id, input_messages=messages) as s:
        if llm_enabled():
            try:
                r = _openai().chat.completions.create(
                    model=MODEL, messages=messages, temperature=0,
                    response_format={"type": "json_object"},
                )
                text = r.choices[0].message.content
                u = r.usage
                cost = (u.prompt_tokens * PRICE_IN + u.completion_tokens * PRICE_OUT) / 1e6
                s.set(model=MODEL, prompt_tokens=u.prompt_tokens,
                      completion_tokens=u.completion_tokens, cost_usd=round(cost, 6),
                      output_messages=[{"role": "assistant", "content": text}])
                return json.loads(text)
            except Exception as e:  # fall through to deterministic path, but record it
                s.set(llm_error=repr(e))
        out = fallback()
        s.set(model="deterministic-fallback", prompt_tokens=0, completion_tokens=0,
              cost_usd=0.0, output_messages=[{"role": "assistant", "content": json.dumps(out)}])
        return out
