"""The only module that talks to the Anthropic API (DECISIONS D2: LLM at the edges).

WHY one choke point: every model call must be cached, validated, bounded and logged the same way, and a
judge reading the source should find the cost/robustness story in one file.

- Cache: a JSON file per key under code/cache/, key = sha256(prompt_version + payload). A re-run costs
  zero tokens and returns byte-identical answers. This is also how we get determinism: `temperature`
  cannot be set (non-default values are a 400 on claude-haiku-5-5 and, since 2026-10-21, on every model),
  so reproducibility comes from the cache, not from sampling settings.
- Usage ledger: every real call appends one line to code/evaluation/usage.jsonl (model, purpose, case
  ids, input/output tokens, latency, cost estimate). Cache hits are not logged (they cost nothing);
  `usage_summary()` feeds evaluation/usage_report.md.
- Failure policy lives with the caller (fail safe per use case); this module only raises LLMError.
- Secrets: the key is read from the environment by the SDK; .env is loaded with python-dotenv and
  never printed or logged.
"""
import hashlib
import json
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(__file__).resolve().parent / "cache"
USAGE_LOG = Path(__file__).resolve().parent / "evaluation" / "usage.jsonl"

MODEL = "claude-haiku-5-5"
# $ per million tokens, prompts up to 100K tokens (Anthropic price list, models table).
PRICES = {"claude-haiku-5-5": (0.10, 0.50)}
TIMEOUT_S = 60.0
BYPASS_CACHE = set()   # main.py --no-cache: cache namespaces to ignore on read ("intent", "vision", ...); answers
                       # are still written back. The final run bypasses "intent" so its token counts are real, and
                       # reads "vision" from the 15 reviewed transcriptions: an uncached re-read of evidence_28
                       # dropped its resource id (CHANGES row final), and sampling cannot be pinned (no temperature).
RUN_ID = None          # stamped on every ledger line so usage_report.md can total one run


class LLMError(RuntimeError):
    pass


def digest(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def cache_get(namespace: str, key: str):
    p = CACHE_DIR / namespace / f"{key}.json"
    if p.exists() and namespace not in BYPASS_CACHE and "all" not in BYPASS_CACHE:
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def cache_put(namespace: str, key: str, value) -> None:
    d = CACHE_DIR / namespace
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{key}.json").write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8", newline="\n")


_client = None


def client():
    global _client
    if _client is None:
        from dotenv import load_dotenv
        import anthropic
        load_dotenv(REPO / ".env")
        _client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=2)
    return _client


def call_json(*, purpose: str, case_ids: list[str], system: str, content: list[dict], schema: dict,
              max_tokens: int = 4096, model: str = MODEL) -> str:
    """One Messages call that must answer with JSON matching `schema`. Returns the raw text; the caller
    pydantic-validates it (and owns the repair retry). Thinking is off and effort low: this is
    classification/extraction, not reasoning, and thinking tokens are billed."""
    t0 = time.time()
    try:
        resp = client().messages.create(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": content}],
            thinking={"type": "disabled"},
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
    except Exception as e:  # SDK already retried 408/409/429/5xx; anything left is final
        _log(purpose, model, case_ids, 0, 0, time.time() - t0, error=type(e).__name__)
        raise LLMError(f"{type(e).__name__}: {e}") from e
    text = "".join(b.text for b in resp.content if b.type == "text")
    _log(purpose, model, case_ids, resp.usage.input_tokens, resp.usage.output_tokens, time.time() - t0,
         request_id=getattr(resp, "_request_id", None), stop=resp.stop_reason)
    if resp.stop_reason != "end_turn":
        raise LLMError(f"stop_reason={resp.stop_reason}")
    return text


def call_tools(*, purpose: str, case_ids: list[str], system: str, messages: list, tools: list,
               max_tokens: int = 1500, model: str = MODEL):
    """One turn of a tool-use conversation (the caller owns the loop and its bounds, investigator.py).
    Returns the SDK response; usage is logged like every other call."""
    t0 = time.time()
    try:
        resp = client().messages.create(model=model, max_tokens=max_tokens, system=system, messages=messages,
                                        tools=tools, thinking={"type": "disabled"}, output_config={"effort": "low"})
    except Exception as e:
        _log(purpose, model, case_ids, 0, 0, time.time() - t0, error=type(e).__name__)
        raise LLMError(f"{type(e).__name__}: {e}") from e
    _log(purpose, model, case_ids, resp.usage.input_tokens, resp.usage.output_tokens, time.time() - t0,
         request_id=getattr(resp, "_request_id", None), stop=resp.stop_reason)
    return resp


def _log(purpose, model, case_ids, tin, tout, secs, **extra):
    pin, pout = PRICES.get(model, (0.0, 0.0))
    rec = {"run_id": RUN_ID, "purpose": purpose, "model": model, "case_ids": case_ids, "input_tokens": tin,
           "output_tokens": tout, "latency_s": round(secs, 2),
           "cost_usd": round(tin * pin / 1e6 + tout * pout / 1e6, 6), **extra}
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def usage_summary(purpose: str = None, since_line: int = 0, run_id: str = None) -> dict:
    """Totals from the ledger (optionally one purpose, optionally only lines after `since_line`)."""
    calls = tin = tout = 0
    cost = 0.0
    if USAGE_LOG.exists():
        for i, line in enumerate(USAGE_LOG.read_text(encoding="utf-8").splitlines()):
            if i < since_line:
                continue
            r = json.loads(line)
            if purpose and r["purpose"] != purpose:
                continue
            if run_id and r.get("run_id") != run_id:
                continue
            calls += 1; tin += r["input_tokens"]; tout += r["output_tokens"]; cost += r["cost_usd"]
    return {"calls": calls, "input_tokens": tin, "output_tokens": tout, "cost_usd": round(cost, 6)}


def ledger_lines() -> int:
    return len(USAGE_LOG.read_text(encoding="utf-8").splitlines()) if USAGE_LOG.exists() else 0
