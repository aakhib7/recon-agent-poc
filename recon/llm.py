"""Thin LLM wrapper. Every call is a MODEL_EXEC span.

Provider-agnostic: uses Claude when ANTHROPIC_API_KEY is set, OpenAI when
OPENAI_API_KEY is set (RECON_PROVIDER=anthropic|openai picks if both are), and a
deterministic fallback otherwise so the PoC demos offline. The LLM is only ever
asked to map, classify (from a fixed set) or explain — never to do arithmetic.
"""
import json
import os
import re

from disseqt_stub import SpanType

# provider -> (default model, USD per 1M input tokens, USD per 1M output tokens)
DEFAULTS = {
    "anthropic": ("claude-haiku-5-5", 0.10, 0.50),   # Haiku 5.5, prompts under 100K tokens
    "openai": ("gpt-4o-mini", 0.15, 0.60),
}

_clients = {}


def provider() -> str | None:
    if os.getenv("RECON_OFFLINE") == "1":
        return None
    want = os.getenv("RECON_PROVIDER", "").lower()
    has = {"anthropic": bool(os.getenv("ANTHROPIC_API_KEY")), "openai": bool(os.getenv("OPENAI_API_KEY"))}
    if want in has:
        return want if has[want] else None
    return "anthropic" if has["anthropic"] else ("openai" if has["openai"] else None)


def llm_enabled() -> bool:
    return provider() is not None


def model_name() -> str:
    p = provider()
    return os.getenv("RECON_MODEL") or (DEFAULTS[p][0] if p else "deterministic-fallback")


def _prices(p):
    _, pin, pout = DEFAULTS[p]
    if p == "openai" and os.getenv("OPENAI_BASE_URL"):
        pin = pout = 0.0   # another OpenAI-compatible service (Ollama, Groq, Gemini...): set RECON_PRICE_* if it charges
    return float(os.getenv("RECON_PRICE_IN", pin)), float(os.getenv("RECON_PRICE_OUT", pout))


def _client(p):
    if p not in _clients:
        if p == "anthropic":
            import anthropic
            _clients[p] = anthropic.Anthropic()
        else:
            from openai import OpenAI
            _clients[p] = OpenAI()
    return _clients[p]


def _parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def _call(p, system, user):
    model = model_name()
    if p == "anthropic":
        r = _client(p).messages.create(
            model=model, max_tokens=800,
            system=system + " Respond with a single JSON object and nothing else.",
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        return text, r.usage.input_tokens, r.usage.output_tokens
    r = _client(p).chat.completions.create(
        model=model, temperature=0, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    return r.choices[0].message.content, r.usage.prompt_tokens, r.usage.completion_tokens


def call_json(dq, trace_id: str, name: str, system: str, user: str, fallback):
    """Ask for a JSON object. `fallback()` returns the same shape offline or on error."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    with dq.span(SpanType.MODEL_EXEC, name, trace_id, input_messages=messages) as s:
        p = provider()
        if p:
            try:
                text, tin, tout = _call(p, system, user)
                pin, pout = _prices(p)
                s.set(provider=p, model=model_name(), prompt_tokens=tin, completion_tokens=tout,
                      cost_usd=round((tin * pin + tout * pout) / 1e6, 6),
                      output_messages=[{"role": "assistant", "content": text}])
                return _parse_json(text)
            except Exception as e:  # fall through to deterministic path, but record it
                s.set(llm_error=repr(e))
        out = fallback()
        s.set(model="deterministic-fallback", prompt_tokens=0, completion_tokens=0,
              cost_usd=0.0, output_messages=[{"role": "assistant", "content": json.dumps(out)}])
        return out
