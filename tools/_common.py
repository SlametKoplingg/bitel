"""Shared helpers for bittensor-assistant tools.

- Workspace sandboxing: every file/command path must resolve inside the
  project workspace (default ~/workspace/bittensor-assistant).
- LLM call helper: OpenAI-compatible chat completions against the dev
  backend (packet.ai DeepSeek by default). DeepSeek is a "reasoning first"
  model: use a large max_tokens and read `content`, falling back to
  `reasoning_content` when content is empty.
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from pathlib import Path

import httpx

DEFAULT_WORKSPACE = Path.home() / "workspace" / "bittensor-assistant"

# Known per-token prices (USD per 1M tokens). Research prices, Dec 2026 —
# HARGA BISA BERUBAH, cek ulang sebelum submit. Unknown models report
# cost as "unknown" instead of inventing a number.
KNOWN_PRICES = {
    # packet.ai DeepSeek V4.1 Flash (NVFP4) — free tier (gratis s/d 15 Des
    # 2026, konteks proyek). Biaya = $0 selama tier gratis.
    "nvidia-deepseek-v4-1-flash-nvfp4": {"input": 0.0, "output": 0.0},
    # SayGM (Bittensor subnet 28) DeepSeek V4.1 Flash — $1 kredit gratis
    # akun baru, tanpa kartu (riset saygm.com/pricing, Des 2026).
    # Cached input $0,002/1M tidak dimodelkan di sini (estimate_cost_usd
    # hanya memakai input/output) — estimasi jadi sedikit di atas.
    "deepseek-v4.1-flash": {"input": 0.08, "output": 0.32},
}

# Substring patterns (lowercase) -> per-1M-token USD, for Chutes models
# whose exact model ids vary. Checked in order; first match wins.
# Harga riset Des 2026 (Chutes): Qwen3 32B $0.10/$0.42, DeepSeek V3.2
# $1.00/$1.00, Gemma 4 31B ~$0.12/$0.37. Gemma HANYA ada di tabel harga
# sebagai referensi perbandingan — JANGAN dipakai sebagai model (perintah).
PRICE_PATTERNS = [
    ("qwen3-32b", {"input": 0.10, "output": 0.42}),
    ("deepseek-v3.2", {"input": 1.00, "output": 1.00}),
    ("deepseek-v3", {"input": 1.00, "output": 1.00}),
    ("gemma-4-31b", {"input": 0.12, "output": 0.37}),
]


def lookup_price(model: str):
    """Return {"input", "output"} per-1M-token USD for `model`, or None
    when the price is not known. Exact match first, then substring
    patterns (model ids di Chutes bisa bervariasi)."""
    if not model:
        return None
    prices = KNOWN_PRICES.get(model)
    if prices is not None:
        return prices
    low = model.lower()
    for substr, p in PRICE_PATTERNS:
        if substr in low:
            return p
    return None


def resolve_workspace(workspace: str | None) -> Path:
    """Return the workspace root as an absolute, resolved Path."""
    root = Path(workspace).expanduser() if workspace else DEFAULT_WORKSPACE
    return root.resolve()


def resolve_inside(workspace: str | None, path: str) -> Path:
    """Resolve `path` (relative or absolute) and require it to stay
    inside the workspace. Raises ValueError otherwise."""
    root = resolve_workspace(workspace)
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"path outside workspace: {path!r} "
                         f"(workspace {root})")
    return p


def _httpx_kwargs(timeout: float, async_client: bool = False) -> dict:
    """Kwargs httpx yang dipakai sync + async client (satu sumber).

    Dua gotcha (found by testing, 6 Des 2026):
    - Default httpx (trust_env=True) crashes with
      `InvalidURL: Invalid port: ':1]'` — it chokes parsing the
      bracketed IPv6 entries ([::1]) in NO_PROXY.
    - trust_env=False alone then fails TLS verification, because the
      egress proxy MITMs with its own CA (SSL_CERT_FILE env).
    So: disable env trust, pass the proxy explicitly, and verify with
    the egress CA bundle from SSL_CERT_FILE.

    FIX (6 Des 2026, subagent BUILD): passing `proxy=` to the client
    routes EVERYTHING through the egress proxy, including localhost —
    the proxy hangs/refuses 127.0.0.1 targets, so llm_chat() to the
    local packet proxy (http://127.0.0.1:8767) timed out after 120 s.
    httpx `mounts` fix this: localhost targets bypass the proxy while
    all other URLs still go through it (verified: /v1/models 200 +
    example.com 200).
    """
    proxy = (os.environ.get("https_proxy")
             or os.environ.get("HTTPS_PROXY")
             or os.environ.get("http_proxy")
             or os.environ.get("HTTP_PROXY"))
    verify = os.environ.get("SSL_CERT_FILE", True)
    transport_cls = (httpx.AsyncHTTPTransport if async_client
                     else httpx.HTTPTransport)
    mounts = {
        "http://127.0.0.1": transport_cls(),
        "http://localhost": transport_cls(),
        "all://": transport_cls(proxy=proxy),
    }
    return {"timeout": timeout, "trust_env": False,
            "mounts": mounts, "verify": verify}


def http_client(timeout: float = 30.0) -> httpx.Client:
    """httpx sync client yang bekerja di balik egress proxy VM ini."""
    return httpx.Client(**_httpx_kwargs(timeout))


def async_http_client(timeout: float = 30.0) -> httpx.AsyncClient:
    """httpx async client — kwargs SAMA dengan http_client() (mounts
    localhost-bypass + proxy eksplisit + verify SSL_CERT_FILE). Dipakai
    test_inference multi-endpoint supaya panggilan paralel tidak kena
    bug proxy lokal yang sama."""
    return httpx.AsyncClient(**_httpx_kwargs(timeout, async_client=True))


def llm_config() -> dict:
    return {
        "base_url": os.environ.get("LLM_BASE_URL",
                                   "https://api.packet.ai/v1").rstrip("/"),
        "model": os.environ.get("LLM_MODEL",
                                "nvidia-deepseek-v4-1-flash-nvfp4"),
        "api_key": os.environ.get("LLM_API_KEY", ""),
    }


def llm_chat(prompt: str, model: str | None = None,
             max_tokens: int = 4096, timeout: float = 120.0,
             temperature: float = 0.2, base_url: str | None = None,
             api_key: str | None = None) -> dict:
    """One chat-completion call. Returns {"ok", "answer", "latency_ms",
    "prompt_tokens", "completion_tokens", "model", "error"?}.

    `base_url` / `api_key` override the env config for this call only
    (dipakai test_inference multi-endpoint); default = env.
    Never prints or returns the API key.
    """
    cfg = llm_config()
    use_model = model or cfg["model"]
    use_base = (base_url or cfg["base_url"]).rstrip("/")
    use_key = api_key if api_key is not None else cfg["api_key"]
    if not use_key:
        return {"ok": False, "error": "LLM_API_KEY not set in environment"}
    url = f"{use_base}/chat/completions"
    payload = {
        "model": use_model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    t0 = time.monotonic()
    try:
        with http_client(timeout=timeout) as client:
            resp = client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {use_key}",
                         "Content-Type": "application/json"},
            )
    except Exception as exc:  # network / timeout
        return {"ok": False, "error": f"LLM request failed: {exc}",
                "latency_ms": int((time.monotonic() - t0) * 1000)}
    latency_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code != 200:
        return {"ok": False,
                "error": f"LLM HTTP {resp.status_code}: "
                         f"{resp.text[:500]}",
                "latency_ms": latency_ms}
    try:
        data = resp.json()
        choice = data["choices"][0]["message"]
        # DeepSeek "reasoning first": content may be empty while the
        # reasoning trace holds the answer.
        answer = choice.get("content") or choice.get("reasoning_content") or ""
        usage = data.get("usage") or {}
    except Exception as exc:
        return {"ok": False, "error": f"bad LLM response: {exc}",
                "latency_ms": latency_ms}
    return {
        "ok": True,
        "answer": answer,
        "latency_ms": latency_ms,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "model": use_model,
    }


async def llm_chat_async(prompt: str, model: str | None = None,
                         max_tokens: int = 4096, timeout: float = 120.0,
                         temperature: float = 0.2,
                         base_url: str | None = None,
                         api_key: str | None = None,
                         max_retries: int = 3) -> dict:
    """Async version of llm_chat — satu chat-completion call via
    httpx.AsyncClient (dipakai test_inference multi-endpoint supaya
    panggilan ke banyak endpoint jalan paralel).

    Retry untuk error transient (429, 5xx, timeout, connection error):
    sampai `max_retries` kali dengan backoff 2 dtk x percobaan. Kalau
    tetap gagal, kembalikan {"ok": False} — JANGAN raise, supaya satu
    endpoint yang mati tidak menggagalkan perbandingan.
    """
    cfg = llm_config()
    use_model = model or cfg["model"]
    use_base = (base_url or cfg["base_url"]).rstrip("/")
    use_key = api_key if api_key is not None else cfg["api_key"]
    if not use_key:
        return {"ok": False, "error": "LLM_API_KEY not set in environment"}
    url = f"{use_base}/chat/completions"
    payload = {
        "model": use_model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    headers = {"Authorization": f"Bearer {use_key}",
               "Content-Type": "application/json"}
    t0 = time.monotonic()
    last_error = "LLM call failed"
    for attempt in range(max_retries):
        try:
            async with async_http_client(timeout=timeout) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except Exception as exc:  # network / timeout -> transient
            last_error = f"LLM request failed: {exc}"
            if attempt < max_retries - 1:
                # Jitter supaya panggilan paralel yang sama-sama kena
                # rate limit tidak retry berbarengan.
                await asyncio.sleep(2.0 * (attempt + 1)
                                    + random.uniform(0, 1.0))
                continue
            break
        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code == 200:
            try:
                data = resp.json()
                choice = data["choices"][0]["message"]
                answer = (choice.get("content")
                          or choice.get("reasoning_content") or "")
                usage = data.get("usage") or {}
            except Exception as exc:
                return {"ok": False, "error": f"bad LLM response: {exc}",
                        "latency_ms": latency_ms}
            return {
                "ok": True,
                "answer": answer,
                "latency_ms": latency_ms,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "model": use_model,
            }
        last_error = (f"LLM HTTP {resp.status_code}: "
                      f"{resp.text[:500]}")
        transient = resp.status_code in (429, 500, 502, 503, 504)
        if not transient or attempt == max_retries - 1:
            return {"ok": False, "error": last_error,
                    "latency_ms": latency_ms}
        await asyncio.sleep(2.0 * (attempt + 1) + random.uniform(0, 1.0))
    return {"ok": False, "error": last_error,
            "latency_ms": int((time.monotonic() - t0) * 1000)}


def estimate_cost_usd(model: str, prompt_tokens, completion_tokens):
    """Return estimated USD cost, or the string "unknown" when the
    per-token price for this model is not known."""
    prices = lookup_price(model)
    if not prices or prices.get("input") is None \
            or prices.get("output") is None:
        return "unknown"
    if prompt_tokens is None or completion_tokens is None:
        return "unknown"
    return round(prompt_tokens * prices["input"] / 1_000_000
                 + completion_tokens * prices["output"] / 1_000_000, 6)
