"""test_inference — call an OpenAI-compatible inference endpoint.

Two modes, same tool (no new tool added — still 7 tools total):

- Single endpoint (default, backward compatible):
  `test_inference(prompt=...)` calls the dev backend
  (LLM_BASE_URL / LLM_MODEL / LLM_API_KEY) and returns
  {answer, latency_ms, tokens, estimated_cost_usd} — exactly like before.

- Multi-endpoint compare:
  `test_inference(prompt=..., endpoints=[...])` sends the SAME prompt to
  every endpoint IN PARALLEL (httpx AsyncClient) and returns a structured
  comparison: per-endpoint answer / latency / tokens / cost, plus
  `fastest` (lowest latency) and `cheapest` (lowest known cost).

Endpoints can also come from the INFERENCE_ENDPOINTS env var (JSON list),
so switching to Chutes/Targon later needs no code change:
  INFERENCE_ENDPOINTS='[{"name":"chutes-qwen",'
  '"base_url":"https://llm.chutes.ai/v1","model":"Qwen/Qwen3-32B",'
  '"api_key":"..."}]'

Each endpoint entry: {"name"?, "base_url"?, "model"?, "api_key"?}.
Missing fields fall back to LLM_BASE_URL / LLM_MODEL / LLM_API_KEY.
A plain string entry is treated as a model id (base_url from env).

Prices: see tools/_common.py (KNOWN_PRICES + PRICE_PATTERNS). Unknown
models report cost as "unknown" — never invent a price. Prices are
research prices (Dec 2026) and can change; verify before submit.

Honest limitation: a real Chutes-vs-Targon comparison needs inference
access (signup + key), which is deferred by the user — until then, the
compare path is proven with a local mock server + the dev DeepSeek
endpoint (see tests/test_compare.py).
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time

from ._common import estimate_cost_usd, llm_chat, llm_chat_async, llm_config

# Answers in compare mode are capped so the comparison stays compact
# for the agent (the agent core already caps tool output at 4000 chars).
ANSWER_CAP_CHARS = 1000

TOOL_SPEC = {
    "name": "test_inference",
    "description": (
        "Send a prompt to an OpenAI-compatible inference endpoint "
        "(default: the dev DeepSeek backend) and return the answer, "
        "latency in ms, tokens used, and estimated USD cost "
        "('unknown' when pricing is not known for the model). "
        "Pass `endpoints` (a list of {name?, base_url?, model?, api_key?} "
        "or model-id strings) to send the SAME prompt to several "
        "endpoints in parallel and get back a structured comparison "
        "with `fastest` (lowest latency) and `cheapest` (lowest known "
        "cost). Without `endpoints`, the INFERENCE_ENDPOINTS env var "
        "(JSON list) is used; if that is unset too, a single call to "
        "the default backend is made (legacy behavior)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Prompt to send to the model.",
            },
            "model": {
                "type": "string",
                "description": "Model override (default from "
                               "LLM_MODEL env). Only used in "
                               "single-endpoint mode.",
            },
            "max_tokens": {
                "type": "integer",
                "description": "Max output tokens (default 4096 — "
                               "DeepSeek is reasoning-first, so keep "
                               "this large).",
            },
            "temperature": {
                "type": "number",
                "description": "Sampling temperature (default 0.2).",
            },
            "endpoints": {
                "type": "array",
                "description": "Optional list of endpoints to compare "
                               "in parallel. Each item: an object "
                               "{name?, base_url?, model?, api_key?} or "
                               "a model-id string. Missing fields fall "
                               "back to LLM_BASE_URL / LLM_MODEL / "
                               "LLM_API_KEY env.",
                "items": {"type": "object"},
            },
        },
        "required": ["prompt"],
    },
}


def _endpoint_name(entry: dict, idx: int) -> str:
    """Derive a display name for an endpoint entry."""
    if entry.get("name"):
        return str(entry["name"])
    model = entry.get("model") or ""
    base = entry.get("base_url") or ""
    host = base.split("://", 1)[-1].split("/", 1)[0] if base else ""
    if model and host:
        return f"{model}@{host}"
    return model or host or f"endpoint-{idx + 1}"


def _normalize_endpoints(raw) -> list | None:
    """Normalize a raw endpoints value into a list of dicts, or None
    when the value is empty/invalid. Each dict has name/base_url/model/
    api_key with env fallbacks applied."""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, (list, tuple)):
        return None
    cfg = llm_config()
    out = []
    for i, item in enumerate(raw):
        if isinstance(item, str):
            entry = {"model": item}
        elif isinstance(item, dict):
            entry = dict(item)
        else:
            continue
        entry["base_url"] = entry.get("base_url") or cfg["base_url"]
        entry["model"] = entry.get("model") or cfg["model"]
        entry["api_key"] = entry.get("api_key") \
            if entry.get("api_key") is not None else cfg["api_key"]
        entry["name"] = _endpoint_name(entry, i)
        out.append(entry)
    return out or None


def resolve_endpoints(kwargs: dict) -> tuple:
    """Resolve the endpoint list for this call.

    Returns (endpoints_or_None, error_or_None):
    - kwargs["endpoints"] given -> use it (must be a non-empty list).
    - else INFERENCE_ENDPOINTS env (JSON list) -> use it.
    - else (None, None) -> single-endpoint (legacy) mode.
    """
    if kwargs.get("endpoints") is not None:
        eps = _normalize_endpoints(kwargs.get("endpoints"))
        if eps is None:
            return None, ("endpoints must be a non-empty list of "
                          "{name?, base_url?, model?, api_key?} "
                          "(or model-id strings)")
        return eps, None
    env_raw = os.environ.get("INFERENCE_ENDPOINTS", "").strip()
    if env_raw:
        eps = _normalize_endpoints(env_raw)
        if eps is None:
            return None, ("INFERENCE_ENDPOINTS is not a valid JSON list "
                          "of endpoints")
        return eps, None
    return None, None


async def _compare_async(prompt: str, endpoints: list,
                         max_tokens: int, temperature: float) -> list:
    """Fan out one prompt to all endpoints in parallel. One endpoint
    failing never fails the others — its entry carries ok=False."""

    async def one(ep: dict) -> dict:
        t0 = time.monotonic()
        res = await llm_chat_async(
            prompt, model=ep["model"], base_url=ep["base_url"],
            api_key=ep["api_key"], max_tokens=max_tokens,
            temperature=temperature)
        wall_ms = int((time.monotonic() - t0) * 1000)
        item = {"name": ep["name"], "model": ep["model"],
                "base_url": ep["base_url"]}
        if not res.get("ok"):
            item.update({
                "ok": False,
                "error": res.get("error", "LLM call failed"),
                "latency_ms": res.get("latency_ms", wall_ms),
            })
            return item
        answer = res.get("answer") or ""
        truncated = len(answer) > ANSWER_CAP_CHARS
        item.update({
            "ok": True,
            "answer": answer[:ANSWER_CAP_CHARS],
            "answer_truncated": truncated,
            "latency_ms": res.get("latency_ms", wall_ms),
            "prompt_tokens": res.get("prompt_tokens"),
            "completion_tokens": res.get("completion_tokens"),
            "total_tokens": res.get("total_tokens"),
            "estimated_cost_usd": estimate_cost_usd(
                res["model"], res.get("prompt_tokens"),
                res.get("completion_tokens")),
        })
        return item

    return await asyncio.gather(*(one(ep) for ep in endpoints))


def _run_compare(prompt: str, endpoints: list,
                 max_tokens: int, temperature: float) -> list:
    """Run the async compare from sync code.

    The tool is called synchronously, but the agent loop runs inside a
    running event loop — asyncio.run() would raise there. So: no running
    loop -> asyncio.run directly; running loop -> run the coroutine in a
    dedicated thread with its own loop.
    """
    factory = lambda: _compare_async(prompt, endpoints, max_tokens,
                                     temperature)  # noqa: E731
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    box: dict = {}

    def _target() -> None:
        try:
            box["results"] = asyncio.run(factory())
        except Exception as exc:  # noqa: BLE001 - surfaced below
            box["error"] = f"{type(exc).__name__}: {exc}"

    th = threading.Thread(target=_target, daemon=True)
    th.start()
    th.join()
    if "error" in box:
        raise RuntimeError(box["error"])
    return box["results"]


def _rank(results: list) -> tuple:
    """Return (fastest_name_or_None, cheapest_name_or_None).

    fastest = lowest latency among ok results; cheapest = lowest known
    numeric cost among ok results (entries with cost "unknown" are
    ignored for cheapest)."""
    ok = [r for r in results if r.get("ok")]
    fastest = None
    cheapest = None
    if ok:
        with_lat = [r for r in ok
                    if isinstance(r.get("latency_ms"), (int, float))]
        if with_lat:
            fastest = min(with_lat,
                          key=lambda r: r["latency_ms"])["name"]
        with_cost = [r for r in ok
                     if isinstance(r.get("estimated_cost_usd"),
                                   (int, float))]
        if with_cost:
            cheapest = min(with_cost,
                           key=lambda r: r["estimated_cost_usd"])["name"]
    return fastest, cheapest


def test_inference(**kwargs) -> dict:
    prompt = kwargs.get("prompt") or ""
    if not prompt.strip():
        return {"ok": False, "error": "prompt is required"}
    try:
        max_tokens = int(kwargs.get("max_tokens") or 4096)
    except (TypeError, ValueError):
        max_tokens = 4096
    try:
        temperature = float(kwargs.get("temperature")
                            if kwargs.get("temperature") is not None
                            else 0.2)
    except (TypeError, ValueError):
        temperature = 0.2

    endpoints, err = resolve_endpoints(kwargs)
    if err:
        return {"ok": False, "error": err}

    if endpoints is None:
        # --- Legacy single-endpoint mode (behavior unchanged) ---------
        res = llm_chat(prompt, model=kwargs.get("model") or None,
                       max_tokens=max_tokens, temperature=temperature)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "LLM call failed"),
                    "latency_ms": res.get("latency_ms")}
        return {
            "ok": True,
            "answer": res["answer"],
            "latency_ms": res["latency_ms"],
            "model": res["model"],
            "prompt_tokens": res.get("prompt_tokens"),
            "completion_tokens": res.get("completion_tokens"),
            "total_tokens": res.get("total_tokens"),
            "estimated_cost_usd": estimate_cost_usd(
                res["model"], res.get("prompt_tokens"),
                res.get("completion_tokens")),
        }

    # --- Multi-endpoint compare mode ----------------------------------
    try:
        results = _run_compare(prompt, endpoints, max_tokens, temperature)
    except Exception as exc:  # noqa: BLE001 - compare infra failed
        return {"ok": False, "mode": "compare",
                "error": f"compare failed: {exc}", "results": []}
    fastest, cheapest = _rank(results)
    n_ok = sum(1 for r in results if r.get("ok"))
    summary = f"{n_ok}/{len(results)} endpoints ok."
    if fastest:
        summary += f" Fastest: {fastest}."
    if cheapest:
        summary += f" Cheapest: {cheapest}."
    else:
        summary += " Cheapest: unknown (no known prices)."
    out = {
        "ok": n_ok > 0,
        "mode": "compare",
        "prompt": prompt[:200],
        "results": results,
        "fastest": fastest,
        "cheapest": cheapest,
        "summary": summary,
    }
    if n_ok == 0:
        out["error"] = "all endpoints failed"
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(test_inference(
        prompt="What is 2+2? Answer with just the number.",
        max_tokens=512), indent=2))
