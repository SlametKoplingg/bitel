"""Tests for test_inference multi-endpoint compare.

Run with the project venv:
    ~/workspace/bittensor-assistant/.venv/bin/python tests/test_compare.py

- Unit tests (no network): price lookup, endpoint resolution, ranking.
- Mock tests (local HTTP server only, no external service): parallel
  fan-out proven by request arrival times, latency/cost ranking,
  backward-compatible single-endpoint shape, and calling compare from
  inside a running event loop (the agent-loop path).
- Live test (dev DeepSeek via proxy 127.0.0.1:8767): two parallel calls
  to the same endpoint; retries once after 60 s on rate limit.

DeepSeek free tier rate-limits on rapid calls: the live test sleeps 30 s
before calling and retries once after 60 s when rate-limited.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Env dev default — sebelum import agent/tools (mereka baca env).
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8767/v1")
os.environ.setdefault("LLM_MODEL", "nvidia-deepseek-v4-1-flash-nvfp4")
os.environ.setdefault("LLM_API_KEY", "proxy")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools._common import estimate_cost_usd, lookup_price  # noqa: E402
from tools.test_inference import (  # noqa: E402
    _normalize_endpoints, _rank, resolve_endpoints, test_inference)


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


def _looks_rate_limited(obj) -> bool:
    text = str(obj).lower()
    return "rate limit" in text or "429" in text or "rate_limited" in text


# --- Unit: prices -----------------------------------------------------------

def test_price_lookup():
    assert lookup_price("nvidia-deepseek-v4-1-flash-nvfp4") == \
        {"input": 0.0, "output": 0.0}
    assert lookup_price("Qwen/Qwen3-32B") == {"input": 0.10, "output": 0.42}
    assert lookup_price("deepseek-ai/DeepSeek-V3.2") == \
        {"input": 1.00, "output": 1.00}
    assert lookup_price("google/gemma-4-31b-it") == \
        {"input": 0.12, "output": 0.37}
    assert lookup_price("some-unknown-model-xyz") is None
    # 1M in + 1M out Qwen3-32B = 0.10 + 0.42 = 0.52
    assert estimate_cost_usd("Qwen/Qwen3-32B", 1_000_000, 1_000_000) == 0.52
    assert estimate_cost_usd("nvidia-deepseek-v4-1-flash-nvfp4",
                             1000, 500) == 0.0
    assert estimate_cost_usd("unknown-model", 100, 100) == "unknown"
    assert estimate_cost_usd("Qwen/Qwen3-32B", None, 100) == "unknown"
    return _report("price_lookup", True,
                   "(free DeepSeek=0.0, Qwen3-32B 0.52/1M+1M, unknown)")


# --- Unit: endpoint resolution ----------------------------------------------

def test_resolve_endpoints():
    saved = {k: os.environ.get(k) for k in
             ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY",
              "INFERENCE_ENDPOINTS")}
    try:
        os.environ["LLM_BASE_URL"] = "http://127.0.0.1:8767/v1"
        os.environ["LLM_MODEL"] = "nvidia-deepseek-v4-1-flash-nvfp4"
        os.environ["LLM_API_KEY"] = "proxy"
        os.environ.pop("INFERENCE_ENDPOINTS", None)

        # No endpoints anywhere -> legacy mode.
        eps, err = resolve_endpoints({})
        assert eps is None and err is None, (eps, err)

        # Dict entries: explicit name kept, missing fields from env.
        eps, err = resolve_endpoints({"endpoints": [
            {"name": "a", "model": "Qwen/Qwen3-32B"},
            {"base_url": "https://llm.chutes.ai/v1",
             "model": "deepseek-ai/DeepSeek-V3.2"}]})
        assert err is None and len(eps) == 2, (eps, err)
        assert eps[0]["name"] == "a"
        assert eps[0]["base_url"] == "http://127.0.0.1:8767/v1"
        assert eps[0]["api_key"] == "proxy"
        assert eps[1]["name"].startswith("deepseek-ai/DeepSeek-V3.2@")

        # String entries -> model id, base_url from env.
        eps, err = resolve_endpoints({"endpoints": ["Qwen/Qwen3-32B"]})
        assert err is None and eps[0]["model"] == "Qwen/Qwen3-32B"

        # Invalid values -> error, not silent fallback.
        _, err = resolve_endpoints({"endpoints": []})
        assert err, err
        _, err = resolve_endpoints({"endpoints": "not-a-list"})
        assert err, err
        _, err = resolve_endpoints({"endpoints": [123]})
        assert err, err

        # INFERENCE_ENDPOINTS env (JSON) used when kwargs has none.
        os.environ["INFERENCE_ENDPOINTS"] = json.dumps([
            {"name": "env-ep", "model": "Qwen/Qwen3-32B"}])
        eps, err = resolve_endpoints({})
        assert err is None and len(eps) == 1 and eps[0]["name"] == "env-ep"
        # kwargs wins over env.
        eps, err = resolve_endpoints({"endpoints": [{"name": "kw"}]})
        assert eps[0]["name"] == "kw"

        # Invalid env JSON -> error.
        os.environ["INFERENCE_ENDPOINTS"] = "{not json"
        _, err = resolve_endpoints({})
        assert err, err
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return _report("resolve_endpoints", True,
                   "(legacy/env/kwargs/string/invalid)")


# --- Unit: ranking ----------------------------------------------------------

def test_rank():
    results = [
        {"name": "a", "ok": True, "latency_ms": 500,
         "estimated_cost_usd": 0.10},
        {"name": "b", "ok": True, "latency_ms": 100,
         "estimated_cost_usd": "unknown"},
        {"name": "c", "ok": True, "latency_ms": 300,
         "estimated_cost_usd": 0.01},
        {"name": "d", "ok": False, "latency_ms": 10,
         "estimated_cost_usd": 0.0},
    ]
    fastest, cheapest = _rank(results)
    assert fastest == "b", (fastest, cheapest)  # failed entry ignored
    assert cheapest == "c", (fastest, cheapest)  # unknown cost ignored
    assert _rank([{"name": "x", "ok": False}]) == (None, None)
    assert _rank([{"name": "x", "ok": True, "latency_ms": 5,
                   "estimated_cost_usd": "unknown"}]) == ("x", None)
    return _report("rank", True, "(fastest=b, cheapest=c, all-fail)")


# --- Mock server ------------------------------------------------------------

_ARRIVALS: list = []
_ARRIVALS_LOCK = threading.Lock()


def _make_handler(delay: float, label: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            with _ARRIVALS_LOCK:
                _ARRIVALS.append((label, time.monotonic(), body))
            time.sleep(delay)
            payload = {
                "id": "mock", "object": "chat.completion",
                "choices": [{"index": 0, "message": {
                    "role": "assistant",
                    "content": f"mock answer from {label}"},
                    "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15},
            }
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return H


def _start_mock(delay: float, label: str):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(delay, label))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, srv.server_address[1]


def test_compare_mock():
    _ARRIVALS.clear()
    srv_fast, port_fast = _start_mock(0.05, "fast-qwen")
    srv_slow, port_slow = _start_mock(1.0, "slow-free")
    try:
        eps = [
            {"name": "fast-qwen",
             "base_url": f"http://127.0.0.1:{port_fast}/v1",
             "model": "Qwen/Qwen3-32B", "api_key": "mock"},
            {"name": "slow-free",
             "base_url": f"http://127.0.0.1:{port_slow}/v1",
             "model": "nvidia-deepseek-v4-1-flash-nvfp4", "api_key": "mock"},
        ]
        t0 = time.monotonic()
        r = test_inference(prompt="Hello, reply with the word OK.",
                           endpoints=eps, max_tokens=64, temperature=0.2)
        wall = time.monotonic() - t0
        assert r.get("ok") and r.get("mode") == "compare", r
        assert len(r["results"]) == 2, r
        by_name = {x["name"]: x for x in r["results"]}
        assert by_name["fast-qwen"]["ok"] and by_name["slow-free"]["ok"], r
        assert r["fastest"] == "fast-qwen", r
        # slow-free is free (cost 0.0) vs fast-qwen > 0 -> cheapest differs
        assert r["cheapest"] == "slow-free", r
        assert "mock answer from fast-qwen" in by_name["fast-qwen"]["answer"]
        assert "mock answer from slow-free" in by_name["slow-free"]["answer"]
        # Latencies reflect the artificial delays (loose bounds: VM ini
        # shared CPU, overhead request pertama bisa ~700 ms).
        assert by_name["fast-qwen"]["latency_ms"] < 1500, r
        assert by_name["fast-qwen"]["latency_ms"] < \
            by_name["slow-free"]["latency_ms"], r
        assert by_name["slow-free"]["latency_ms"] >= 900, r
        # Parallelism proof: both requests ARRIVED within 0.5 s of each
        # other (sequential would put the second ~1.0 s after the first).
        times = sorted(t for _, t, _ in _ARRIVALS)
        assert len(times) == 2, _ARRIVALS
        assert times[1] - times[0] < 0.5, times
        bodies = [b for _, _, b in _ARRIVALS]
        assert all(b"Hello" in b for b in bodies), bodies
        # Wall time is ~slow delay, not the sum of both delays.
        assert wall < 1.5, wall
        return _report(
            "compare_mock", True,
            f"(fastest={r['fastest']}, cheapest={r['cheapest']}, "
            f"arrival_gap={times[1] - times[0]:.3f}s, wall={wall:.2f}s)")
    finally:
        srv_fast.shutdown()
        srv_slow.shutdown()


def test_backward_compat_mock():
    """Legacy single-endpoint shape, proven against a mock backend
    (no real LLM call): no 'mode' key, full answer + cost fields."""
    srv, port = _start_mock(0.0, "mock-single")
    saved = {k: os.environ.get(k) for k in
             ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")}
    try:
        os.environ["LLM_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
        os.environ["LLM_MODEL"] = "Qwen/Qwen3-32B"
        os.environ["LLM_API_KEY"] = "mock"
        os.environ.pop("INFERENCE_ENDPOINTS", None)
        r = test_inference(prompt="What is 2+2?", max_tokens=64)
        assert r.get("ok"), r
        assert "mode" not in r, r
        assert r["answer"] == "mock answer from mock-single", r
        assert r["model"] == "Qwen/Qwen3-32B", r
        assert isinstance(r["estimated_cost_usd"], float), r
        assert r["latency_ms"] is not None, r
        return _report("backward_compat_mock", True,
                       f"(answer={r['answer']!r}, "
                       f"cost={r['estimated_cost_usd']})")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        srv.shutdown()


def test_compare_inside_loop():
    """Compare called from inside a running event loop (the agent-loop
    path) — must work via the dedicated-thread runner, not crash with
    'asyncio.run() cannot be called from a running event loop'."""
    srv_fast, port_fast = _start_mock(0.05, "loop-fast")
    srv_slow, port_slow = _start_mock(0.2, "loop-slow")
    try:
        eps = [
            {"name": "loop-fast",
             "base_url": f"http://127.0.0.1:{port_fast}/v1",
             "model": "Qwen/Qwen3-32B", "api_key": "mock"},
            {"name": "loop-slow",
             "base_url": f"http://127.0.0.1:{port_slow}/v1",
             "model": "nvidia-deepseek-v4-1-flash-nvfp4", "api_key": "mock"},
        ]

        async def _call():
            return test_inference(prompt="Hello", endpoints=eps,
                                  max_tokens=64)

        r = asyncio.run(_call())
        assert r.get("ok") and r.get("mode") == "compare", r
        assert len(r["results"]) == 2, r
        assert r["fastest"] == "loop-fast", r
        return _report("compare_inside_loop", True,
                       f"(fastest={r['fastest']}, "
                       f"cheapest={r['cheapest']})")
    finally:
        srv_fast.shutdown()
        srv_slow.shutdown()


def test_compare_live_deepseek():
    """Two parallel calls to the real dev DeepSeek proxy. Retry once
    after 60 s when rate-limited."""
    print("  (jeda 30 dtk sebelum panggilan live...)")
    time.sleep(30)
    eps = [
        {"name": "deepseek-a", "base_url": "http://127.0.0.1:8767/v1",
         "model": "nvidia-deepseek-v4-1-flash-nvfp4", "api_key": "proxy"},
        {"name": "deepseek-b", "base_url": "http://127.0.0.1:8767/v1",
         "model": "nvidia-deepseek-v4-1-flash-nvfp4", "api_key": "proxy"},
    ]

    def call():
        return test_inference(
            prompt="Reply with exactly the word YES and nothing else.",
            endpoints=eps, max_tokens=64, temperature=0.2)

    r = call()
    if not r.get("ok") and _looks_rate_limited(r):
        print("  [live] rate limited — tidur 60 dtk, retry 1x...")
        time.sleep(60)
        r = call()
    assert r.get("mode") == "compare" and len(r.get("results", [])) == 2, r
    n_ok = sum(1 for x in r["results"] if x.get("ok"))
    assert n_ok >= 1, r
    assert r["fastest"] in ("deepseek-a", "deepseek-b"), r
    assert r["cheapest"] in ("deepseek-a", "deepseek-b"), r
    return _report("compare_live_deepseek", True,
                   f"({n_ok}/2 ok, fastest={r['fastest']}, "
                   f"cheapest={r['cheapest']}, "
                   f"summary={r.get('summary')!r})")


if __name__ == "__main__":
    results = []
    for t in (test_price_lookup, test_resolve_endpoints, test_rank,
              test_compare_mock, test_backward_compat_mock,
              test_compare_inside_loop, test_compare_live_deepseek):
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
