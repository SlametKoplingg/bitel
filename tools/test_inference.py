"""test_inference — call an OpenAI-compatible inference endpoint.

Three modes, same tool (no new tool added — still 7 tools total):

- Single endpoint (default, backward compatible):
  `test_inference(prompt=...)` calls the dev backend
  (LLM_BASE_URL / LLM_MODEL / LLM_API_KEY) and returns
  {answer, latency_ms, tokens, estimated_cost_usd} — exactly like before.

- Multi-endpoint compare:
  `test_inference(prompt=..., endpoints=[...])` sends the SAME prompt to
  every endpoint IN PARALLEL (httpx AsyncClient) and returns a structured
  comparison: per-endpoint answer / latency / tokens / cost, plus
  `fastest` (lowest latency) and `cheapest` (lowest known cost).

- Smart routing:
  `test_inference(prompt=..., mode="smart", candidates=[28, 64, 4, 1],
  kriteria="seimbang")` picks the best inference subnet ITSELF from
  LIVE chain data (cek_subnet per candidate), then routes the prompt to
  the winning subnet's endpoint. The ranking + scores + reason are
  returned transparently, so the choice is auditable — never a black
  box. A higher-scored subnet that cannot be called (dead endpoint,
  missing paid key, no API) is SKIPPED with its reason and the next
  best callable subnet wins; when NO candidate is callable the call
  fails honestly (ok=False) with the ranking and how to enable it —
  it never silently falls back to the dev backend.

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
endpoint (see tests/test_compare.py). Smart routing has the same limit:
today only SayGM (SN28, $1 free credit) is callable for free — Chutes
needs a paid key, Targon is dead (410), Apex has no LLM API — so the
router usually lands on SayGM and says so.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ._common import (
    estimate_cost_usd,
    llm_chat,
    llm_chat_async,
    llm_config,
    lookup_price,
)
from .cek_subnet import KNOWN_SUBNETS, cek_subnet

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
        "the default backend is made (legacy behavior). "
        "Pass `mode='smart'` with `candidates` (subnet netuids or names, "
        "e.g. [28, 64, 4, 1]) to let bitel pick the best inference "
        "subnet itself from LIVE chain data and route the prompt there — "
        "the ranking, scores and reason are returned transparently. "
        "`kriteria` ('seimbang' default, 'termurah', 'terpercaya') "
        "weights the scoring."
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
            "mode": {
                "type": "string",
                "description": "'single' (default legacy behavior), "
                               "'compare' (same as passing endpoints), "
                               "or 'smart' (pick the best inference "
                               "subnet from live chain data and route "
                               "there — see candidates/kriteria).",
            },
            "candidates": {
                "type": "array",
                "description": "Smart mode only: subnet candidates to "
                               "rank — netuid integers or subnet names "
                               "(e.g. [28, 64, 4, 1] or ['saygm', "
                               "'chutes']). Default [28, 64, 4, 1].",
                "items": {},
            },
            "kriteria": {
                "type": "string",
                "description": "Smart mode only: scoring weights — "
                               "'seimbang' (default: cost 40%, trust "
                               "35%, capacity 25%), 'termurah' (cost "
                               "70%), or 'terpercaya' (trust 70%).",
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


# --- Smart routing ----------------------------------------------------------
# bitel memilih sendiri subnet inference terbaik dari data chain LIVE,
# lalu mengarahkan panggilan ke endpoint subnet itu. Registry di bawah
# ini adalah SATU-SATUNYA sumber pemetaan netuid -> endpoint inference
# (riset Des 2026; cek ulang sebelum submit).

SUBNET_ENDPOINTS = {
    # SayGM (SN28): SATU-SATUNYA free tier LLM Bittensor yang beneran —
    # $1 kredit gratis akun baru, tanpa kartu. Key dari env SAYGM_API_KEY,
    # atau dari LLM_API_KEY kalau LLM_BASE_URL sudah di-swap ke SayGM.
    28: {"name": "saygm", "label": "SayGM (SN28)",
         "base_url": "https://api.saygm.com/v1",
         "model": "deepseek-v4.1-flash", "api_key_env": "SAYGM_API_KEY",
         "status": "needs-key",
         "status_reason": "butuh SAYGM_API_KEY (atau swap LLM_* ke "
                          "api.saygm.com)"},
    # Chutes (SN64): tanpa free tier — bayar per token, tanpa langganan /
    # minimum / kartu buat signup, tapi key-nya berbayar.
    64: {"name": "chutes", "label": "Chutes (SN64)",
         "base_url": "https://llm.chutes.ai/v1",
         "model": "Qwen/Qwen3-32B", "api_key_env": "CHUTES_API_KEY",
         "status": "needs-key",
         "status_reason": "Chutes tanpa free tier — butuh CHUTES_API_KEY "
                          "berbayar"},
    # Targon (SN4): MATI — api.targon.com/v1 mengembalikan 410 Gone
    # (6 Des 2026); Targon sekarang sewa GPU per jam, bukan inference LLM.
    4: {"name": "targon", "label": "Targon (SN4)",
        "base_url": "https://api.targon.com/v1",
        "model": "deepseek-ai/DeepSeek-V3.2", "api_key_env": "TARGON_API_KEY",
        "status": "dead",
        "status_reason": "api.targon.com/v1 mati (410 Gone, 6 Des 2026); "
                         "Targon sekarang sewa GPU, bukan inference LLM"},
    # Apex (SN1): tidak menyediakan API inference LLM.
    1: {"name": "apex", "label": "Apex (SN1)",
        "base_url": None, "model": None, "api_key_env": None,
        "status": "no-api",
        "status_reason": "Apex (SN1) tidak menyediakan API inference LLM"},
}

# Kandidat default mode smart: subnet-subnet yang relevan buat inference.
DEFAULT_SMART_CANDIDATES = [28, 64, 4, 1]

# Bobot skor per kriteria: (biaya, kepercayaan, kapasitas).
# - biaya: harga endpoint USD/1M token (input+output) bila diketahui,
#   kalau tidak pakai harga alpha (TAO) sebagai proxy; makin murah
#   makin tinggi skor. Harga yang tidak diketahui di kedua jalur = netral.
# - kepercayaan: log10(total stake TAO + 1) — skala log supaya stake
#   yang beda orde tidak mendominasi; makin besar stake makin tinggi.
# - kapasitas: jumlah neuron; makin banyak makin tinggi.
SMART_CRITERIA = {
    "seimbang": (0.40, 0.35, 0.25),
    "termurah": (0.70, 0.20, 0.10),
    "terpercaya": (0.10, 0.70, 0.20),
}


def resolve_candidates(raw) -> tuple:
    """Normalize smart-mode candidates to a deduped list of netuid ints.

    Items: int netuid, numeric string, or subnet name (KNOWN_SUBNETS —
    e.g. 'saygm', 'chutes', 'targon', 'apex'). None -> default list.
    Returns (netuids_or_None, error_or_None)."""
    if raw is None:
        return list(DEFAULT_SMART_CANDIDATES), None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None, ("candidates must be a list of netuids/names")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None, ("candidates must be a non-empty list of "
                      "netuids/names")
    out = []
    for item in raw:
        if isinstance(item, bool):
            return None, f"invalid candidate: {item!r}"
        if isinstance(item, int):
            uid = item
        elif isinstance(item, str):
            s = item.strip()
            if s.lstrip("-").isdigit():
                uid = int(s)
            else:
                key = s.lower()
                if key in KNOWN_SUBNETS:
                    uid = KNOWN_SUBNETS[key]
                else:
                    return None, (f"unknown subnet name {item!r}; "
                                  f"known names: {sorted(KNOWN_SUBNETS)}")
        else:
            return None, f"invalid candidate: {item!r}"
        if uid < 0:
            return None, f"invalid netuid: {item!r}"
        if uid not in out:
            out.append(uid)
    return out, None


def _minmax_norm(vals: list, invert: bool = False) -> list:
    """Min-max normalize floats to 0..1 (None entries stay None).
    All-equal / single value -> 0.5 (netral). invert=True untuk sinyal
    'makin kecil makin bagus' (harga)."""
    present = [v for v in vals if v is not None]
    if not present:
        return [0.5] * len(vals)
    lo, hi = min(present), max(present)
    out = []
    for v in vals:
        if v is None:
            out.append(0.5)
        elif hi <= lo:
            out.append(0.5)
        else:
            n = (v - lo) / (hi - lo)
            out.append(1.0 - n if invert else n)
    return out


def score_candidates(rows: list, kriteria: str = "seimbang") -> list:
    """Score ranked subnet rows — PURE (no network, gampang dites).

    Each row: dict dengan netuid, name, price_tao (atau
    price_tao_per_alpha), total_stake_tao, n_neurons, endpoint_price
    ({"input", "output"} USD/1M atau None). Nilai yang hilang = netral
    (0.5) untuk sinyal itu, bukan 0. Returns rows baru (dict) dengan
    cost_score / trust_score / capacity_score / score (0-100) /
    cost_source ('usd' | 'tao' | 'none'), diurutkan skor menurun.
    Raises ValueError untuk kriteria yang tidak dikenal."""
    key = (kriteria or "seimbang").strip().lower()
    weights = SMART_CRITERIA.get(key)
    if weights is None:
        raise ValueError(f"unknown kriteria {kriteria!r}; "
                         f"pilih: {sorted(SMART_CRITERIA)}")
    enriched = []
    for r in rows:
        ep_price = r.get("endpoint_price")
        price_tao = r.get("price_tao")
        if price_tao is None:
            price_tao = r.get("price_tao_per_alpha")
        if (isinstance(ep_price, dict)
                and ep_price.get("input") is not None
                and ep_price.get("output") is not None):
            cost_val = float(ep_price["input"]) + float(ep_price["output"])
            cost_source = "usd"
        elif price_tao is not None:
            try:
                cost_val = float(price_tao)
            except (TypeError, ValueError):
                cost_val, cost_source = None, "none"
            else:
                cost_source = "tao"
        else:
            cost_val, cost_source = None, "none"
        stake = r.get("total_stake_tao")
        try:
            trust_val = math.log10(float(stake) + 1.0) \
                if stake is not None else None
        except (TypeError, ValueError):
            trust_val = None
        neurons = r.get("n_neurons")
        try:
            cap_val = float(neurons) if neurons is not None else None
        except (TypeError, ValueError):
            cap_val = None
        enriched.append({"row": r, "cost_val": cost_val,
                         "cost_source": cost_source,
                         "trust_val": trust_val, "cap_val": cap_val})
    cost_n = _minmax_norm([e["cost_val"] for e in enriched], invert=True)
    trust_n = _minmax_norm([e["trust_val"] for e in enriched])
    cap_n = _minmax_norm([e["cap_val"] for e in enriched])
    wc, wt, wcap = weights
    scored = []
    for e, cs, ts, cps in zip(enriched, cost_n, trust_n, cap_n):
        total = round(100.0 * (wc * cs + wt * ts + wcap * cps), 1)
        d = dict(e["row"])
        d.update({"cost_score": round(cs, 3), "trust_score": round(ts, 3),
                  "capacity_score": round(cps, 3), "score": total,
                  "cost_source": e["cost_source"]})
        scored.append(d)
    scored.sort(key=lambda d: d["score"], reverse=True)
    return scored


def _resolve_endpoint_call(netuid: int) -> tuple:
    """Return (endpoint_dict_or_None, reason_str) for a subnet.

    endpoint_dict = {"name", "base_url", "model", "api_key"} — dipakai
    HANYA untuk panggilan; JANGAN PERNAH dikembalikan ke pemanggil tool
    (api_key tidak boleh bocor ke output agent/log). Key diambil dari
    env khusus subnet (mis. SAYGM_API_KEY); kalau kosong, fallback ke
    LLM_API_KEY HANYA bila LLM_BASE_URL sudah di-swap ke base_url
    subnet itu (kasus deployment submit)."""
    entry = SUBNET_ENDPOINTS.get(netuid)
    if entry is None:
        return None, (f"netuid {netuid} tidak ada di registry endpoint "
                      "bitel (SUBNET_ENDPOINTS)")
    status = entry.get("status")
    if status in ("dead", "no-api"):
        return None, entry["status_reason"]
    key = ""
    key_env = entry.get("api_key_env")
    if key_env:
        key = os.environ.get(key_env) or ""
    if key:
        return {"name": entry["name"], "base_url": entry["base_url"],
                "model": entry["model"], "api_key": key}, "ok"
    cfg = llm_config()
    if (entry.get("base_url")
            and cfg["base_url"].rstrip("/")
            == entry["base_url"].rstrip("/")
            and cfg["api_key"]):
        return {"name": entry["name"], "base_url": entry["base_url"],
                "model": entry["model"], "api_key": cfg["api_key"]}, \
            "ok (LLM_* sudah di-swap ke subnet ini)"
    return None, entry["status_reason"] + (
        f" — set {key_env}" if key_env else "")


def _fetch_chain_parallel(netuids: list) -> dict:
    """Fetch cek_subnet per candidate in parallel threads (panggilan
    SDK lambat — tiap metagraph fetch bisa puluhan detik). Returns
    {netuid: cek_subnet result dict}; tidak pernah raise (gagal fetch
    jadi row ok=False)."""
    def _one(uid: int) -> dict:
        try:
            return cek_subnet(netuid=uid)
        except Exception as exc:  # noqa: BLE001 - surfaced as row error
            return {"ok": False, "netuid": uid,
                    "error": f"{type(exc).__name__}: {exc}"}

    out = {}
    if not netuids:
        return out
    with ThreadPoolExecutor(max_workers=min(4, len(netuids))) as ex:
        for uid, res in zip(netuids, ex.map(_one, netuids)):
            out[uid] = res
    return out


def route_smart(prompt: str, candidates=None, kriteria: str = "seimbang",
                max_tokens: int = 4096, temperature: float = 0.2) -> dict:
    """Smart routing: pilih subnet terbaik dari data chain LIVE, lalu
    route prompt ke endpoint subnet itu. Mengembalikan jawaban +
    ranking transparan (skor + alasan). TIDAK PERNAH mengembalikan
    api_key di hasil."""
    netuids, err = resolve_candidates(candidates)
    if err:
        return {"ok": False, "mode": "smart", "error": err}
    key = (kriteria or "seimbang").strip().lower()
    if key not in SMART_CRITERIA:
        return {"ok": False, "mode": "smart",
                "error": f"unknown kriteria {kriteria!r}; "
                         f"pilih: {sorted(SMART_CRITERIA)}"}

    chain = _fetch_chain_parallel(netuids)
    rows = []
    for uid in netuids:
        res = chain.get(uid) or {"ok": False, "error": "no chain data"}
        entry = SUBNET_ENDPOINTS.get(uid)
        ep_price = lookup_price(entry["model"]) \
            if entry and entry.get("model") else None
        rows.append({
            "netuid": uid,
            "name": (res.get("name") if res.get("ok")
                     else (entry["label"] if entry else f"sn{uid}")),
            "chain_ok": bool(res.get("ok")),
            "chain_source": res.get("source"),
            "chain_error": res.get("error") if not res.get("ok") else None,
            "price_tao": (res.get("price_tao")
                          if res.get("ok") else None),
            "price_tao_per_alpha": (res.get("price_tao_per_alpha")
                                    if res.get("ok") else None),
            "total_stake_tao": (res.get("total_stake_tao")
                                if res.get("ok") else None),
            "n_neurons": (res.get("n_neurons")
                          if res.get("ok") else None),
            "block": res.get("block") if res.get("ok") else None,
            "endpoint_name": entry["name"] if entry else None,
            "endpoint_model": entry.get("model") if entry else None,
            "endpoint_base_url": entry.get("base_url") if entry else None,
            "endpoint_price": ep_price,
        })
    ranked = score_candidates(rows, key)

    # Pilih skor tertinggi yang BISA dipanggil (urutan skor). Kandidat
    # skor lebih tinggi yang tidak bisa dipanggil dicatat di `skipped`
    # beserta alasannya — transparan, bukan diam-diam.
    selected = None
    selected_ep = None
    skipped = []
    for r in ranked:
        ep, reason = _resolve_endpoint_call(r["netuid"])
        r["callable"] = ep is not None
        r["callable_reason"] = reason
        if selected is None:
            if ep is not None:
                selected = r
                selected_ep = ep
            else:
                skipped.append({"netuid": r["netuid"], "name": r["name"],
                                "score": r["score"], "reason": reason})

    # Ranking publik: tanpa api_key (tidak pernah ada di hasil).
    public_ranking = []
    for r in ranked:
        pr = dict(r)
        pr["endpoint"] = {"name": r.get("endpoint_name"),
                          "base_url": r.get("endpoint_base_url"),
                          "model": r.get("endpoint_model")}
        public_ranking.append(pr)

    if selected is None:
        why = "; ".join(f"{s['name']} ({s['reason']})" for s in skipped)
        return {
            "ok": False, "mode": "smart", "prompt": prompt[:200],
            "criteria": key, "ranking": public_ranking,
            "skipped": skipped,
            "error": ("tidak ada kandidat yang bisa dipanggil: " + why +
                      ". Aktifkan satu endpoint: set SAYGM_API_KEY "
                      "(SayGM SN28, $1 kredit gratis) atau CHUTES_API_KEY "
                      "(Chutes SN64, berbayar)."),
        }

    res = llm_chat(prompt, model=selected_ep["model"],
                   base_url=selected_ep["base_url"],
                   api_key=selected_ep["api_key"],
                   max_tokens=max_tokens, temperature=temperature)
    sel_info = {"netuid": selected["netuid"], "name": selected["name"],
                "score": selected["score"],
                "reason": f"skor tertinggi di antara kandidat yang bisa "
                          f"dipanggil (kriteria {key})"}
    if not res.get("ok"):
        return {"ok": False, "mode": "smart", "prompt": prompt[:200],
                "criteria": key, "ranking": public_ranking,
                "selected": sel_info, "skipped": skipped,
                "error": (f"panggilan ke {selected['name']} gagal: "
                          f"{res.get('error')}"),
                "latency_ms": res.get("latency_ms")}
    summary = (f"Routed ke {selected['name']} (netuid "
               f"{selected['netuid']}, skor {selected['score']}, "
               f"kriteria {key}).")
    if skipped:
        summary += (f" {len(skipped)} kandidat skor lebih tinggi dilewati "
                    "(tidak bisa dipanggil).")
    return {
        "ok": True, "mode": "smart", "prompt": prompt[:200],
        "criteria": key, "ranking": public_ranking,
        "selected": sel_info, "skipped": skipped,
        "answer": res["answer"], "latency_ms": res["latency_ms"],
        "model": res["model"], "base_url": selected_ep["base_url"],
        "prompt_tokens": res.get("prompt_tokens"),
        "completion_tokens": res.get("completion_tokens"),
        "total_tokens": res.get("total_tokens"),
        "estimated_cost_usd": estimate_cost_usd(
            res["model"], res.get("prompt_tokens"),
            res.get("completion_tokens")),
        "summary": summary,
    }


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

    mode = (kwargs.get("mode") or "").strip().lower() or None
    if mode is not None and mode not in ("single", "compare", "smart"):
        return {"ok": False,
                "error": f"unknown mode {kwargs.get('mode')!r}; "
                         "pilih: single, compare, smart"}
    if mode == "smart":
        # Smart routing mengabaikan `endpoints` — kandidatnya subnet,
        # bukan endpoint bebas.
        return route_smart(prompt, candidates=kwargs.get("candidates"),
                           kriteria=kwargs.get("kriteria"),
                           max_tokens=max_tokens, temperature=temperature)

    endpoints, err = resolve_endpoints(kwargs)
    if err:
        return {"ok": False, "error": err}
    if mode == "compare" and endpoints is None:
        return {"ok": False, "mode": "compare",
                "error": "mode compare butuh endpoints (parameter "
                         "endpoints atau env INFERENCE_ENDPOINTS)"}
    if mode == "single":
        endpoints = None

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
