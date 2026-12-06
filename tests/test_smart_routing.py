"""Tests for test_inference smart routing (mode="smart").

Run with the project venv:
    ~/workspace/bittensor-assistant/.venv/bin/python tests/test_smart_routing.py

- Unit tests (no network): scoring (exact scores + presets + missing
  data), candidate resolution, endpoint callability.
- Mock tests (local HTTP server + monkeypatched cek_subnet, no external
  service): full smart flow (skip uncallable top scorer, route to the
  best callable one), no-callable failure, and proof that no api_key
  ever appears in a tool result.
- Live test (ONE short SayGM call, ~$0.000003): real chain fetch for
  netuid 28 + real SayGM inference through the smart path. Skipped
  gracefully when .env.saygm is absent. The SayGM key is loaded
  in-process and NEVER printed.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Env dev default — sebelum import agent/tools (mereka baca env).
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8767/v1")
os.environ.setdefault("LLM_MODEL", "nvidia-deepseek-v4-1-flash-nvfp4")
os.environ.setdefault("LLM_API_KEY", "proxy")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tools.test_inference  # noqa: E402  (pastikan modul ter-import)
# NOTE: JANGAN `import tools.test_inference as ti` — tools/__init__.py
# menimpa atribut `tools.test_inference` dengan FUNGSI test_inference
# (from .test_inference import ... test_inference), jadi alias itu
# mengikat fungsi, bukan modul. Ambil modul asli dari sys.modules.
ti = sys.modules["tools.test_inference"]
from tools.test_inference import (  # noqa: E402
    DEFAULT_SMART_CANDIDATES,
    SUBNET_ENDPOINTS,
    _resolve_endpoint_call,
    resolve_candidates,
    route_smart,
    score_candidates,
    test_inference,
)


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


# --- Mock chain data (canned cek_subnet results) --------------------------
# Angka dipilih supaya skor "seimbang" bisa dihitung tangan:
#   cost USD/1M (input+output): SayGM 0.40, Chutes 0.52, Targon 2.00
#   (lookup_price: deepseek-v4.1-flash 0.08+0.32, Qwen3-32B 0.10+0.42,
#    DeepSeek-V3.2 1.00+1.00). Apex tanpa model -> proxy harga alpha.
#   trust log10(stake+1): SayGM 5.00, Chutes 6.74, Targon 6.30
#   neurons: SayGM 128, Chutes 256, Targon 200
# Skor seimbang yang diharapkan: Chutes 97.0, Targon ~40.2, SayGM 40.0.

MOCK_CHAIN = {
    28: {"ok": True, "source": "bittensor-sdk", "netuid": 28,
         "name": "SayGM", "price_tao": 0.05, "total_stake_tao": 100000,
         "n_neurons": 128, "block": 9000000},
    64: {"ok": True, "source": "bittensor-sdk", "netuid": 64,
         "name": "Chutes", "price_tao": 0.058, "total_stake_tao": 5500000,
         "n_neurons": 256, "block": 9000000},
    4: {"ok": True, "source": "bittensor-sdk", "netuid": 4,
        "name": "Targon", "price_tao": 0.02, "total_stake_tao": 2000000,
        "n_neurons": 200, "block": 9000000},
    1: {"ok": True, "source": "bittensor-sdk", "netuid": 1,
        "name": "Apex", "price_tao": 0.10, "total_stake_tao": 3000000,
        "n_neurons": 256, "block": 9000000},
}


def _mock_rows(uids):
    """Build score_candidates input rows from MOCK_CHAIN (like
    route_smart does, incl. endpoint price lookup)."""
    from tools._common import lookup_price
    rows = []
    for uid in uids:
        res = MOCK_CHAIN[uid]
        entry = SUBNET_ENDPOINTS.get(uid)
        rows.append({
            "netuid": uid, "name": res["name"],
            "price_tao": res.get("price_tao"),
            "total_stake_tao": res.get("total_stake_tao"),
            "n_neurons": res.get("n_neurons"),
            "endpoint_price": lookup_price(entry["model"])
            if entry and entry.get("model") else None,
        })
    return rows


# --- Unit: scoring ----------------------------------------------------------

def test_score_balanced():
    ranked = score_candidates(_mock_rows([28, 64, 4]), "seimbang")
    by_uid = {r["netuid"]: r for r in ranked}
    assert [r["netuid"] for r in ranked] == [64, 4, 28], ranked
    assert by_uid[64]["score"] == 97.0, by_uid[64]
    assert by_uid[28]["score"] == 40.0, by_uid[28]
    assert 40.0 < by_uid[4]["score"] < 41.0, by_uid[4]
    assert all(r["cost_source"] == "usd" for r in ranked), ranked
    assert by_uid[28]["cost_score"] == 1.0, by_uid[28]  # termurah
    assert by_uid[64]["trust_score"] == 1.0, by_uid[64]  # stake terbesar
    return _report("score_balanced", True,
                   "(Chutes 97.0 > Targon ~40.2 > SayGM 40.0)")


def test_score_presets():
    rows = _mock_rows([28, 64, 4])
    cheap = score_candidates(rows, "termurah")
    assert [r["netuid"] for r in cheap] == [64, 28, 4], cheap
    trust = score_candidates(rows, "terpercaya")
    assert [r["netuid"] for r in trust] == [64, 4, 28], trust
    assert trust[0]["score"] > 99.0, trust
    try:
        score_candidates(rows, "ngawur")
    except ValueError as exc:
        assert "unknown kriteria" in str(exc), exc
    else:
        raise AssertionError("unknown kriteria did not raise")
    return _report("score_presets", True,
                   "(termurah 64>28>4, terpercaya 64>4>28, invalid raises)")


def test_score_missing_data():
    # Semua field hilang -> netral, tidak crash, skor 50.0 (satu kandidat).
    ranked = score_candidates([{"netuid": 28, "name": "SayGM",
                                "price_tao": None, "total_stake_tao": None,
                                "n_neurons": None, "endpoint_price": None}],
                              "seimbang")
    assert ranked[0]["score"] == 50.0, ranked
    assert ranked[0]["cost_source"] == "none", ranked
    # Fallback taostats: price_tao_per_alpha dipakai saat price_tao None.
    ranked = score_candidates([
        {"netuid": 28, "name": "A", "price_tao": None,
         "price_tao_per_alpha": 0.01, "total_stake_tao": 10,
         "n_neurons": 5, "endpoint_price": None},
        {"netuid": 64, "name": "B", "price_tao": None,
         "price_tao_per_alpha": 0.09, "total_stake_tao": 10,
         "n_neurons": 5, "endpoint_price": None},
    ], "termurah")
    assert ranked[0]["netuid"] == 28, ranked  # alpha lebih murah menang
    assert ranked[0]["cost_source"] == "tao", ranked
    return _report("score_missing_data", True,
                   "(single=50.0, tao fallback, no crash)")


# --- Unit: candidate resolution ---------------------------------------------

def test_resolve_candidates():
    uids, err = resolve_candidates(None)
    assert err is None and uids == DEFAULT_SMART_CANDIDATES, (uids, err)
    assert DEFAULT_SMART_CANDIDATES == [28, 64, 4, 1], \
        DEFAULT_SMART_CANDIDATES
    uids, err = resolve_candidates([28, "chutes", "64", "saygm", 28])
    assert err is None and uids == [28, 64], (uids, err)
    uids, err = resolve_candidates(["TARGON", "apex"])
    assert err is None and uids == [4, 1], (uids, err)
    uids, err = resolve_candidates([])
    assert uids is None and err, err
    uids, err = resolve_candidates(["subnet-ngawur"])
    assert uids is None and "unknown subnet name" in err, err
    uids, err = resolve_candidates([{"x": 1}])
    assert uids is None and err, err
    uids, err = resolve_candidates([-1])
    assert uids is None and err, err
    return _report("resolve_candidates", True,
                   "(default, names, dedup, invalid)")


# --- Unit: endpoint callability ---------------------------------------------

def test_callability():
    saved = {k: os.environ.get(k) for k in
             ("SAYGM_API_KEY", "CHUTES_API_KEY", "TARGON_API_KEY",
              "LLM_BASE_URL", "LLM_API_KEY")}
    try:
        for k in ("SAYGM_API_KEY", "CHUTES_API_KEY", "TARGON_API_KEY"):
            os.environ.pop(k, None)
        os.environ["LLM_BASE_URL"] = "http://127.0.0.1:8767/v1"
        os.environ["LLM_API_KEY"] = "proxy"

        ep, reason = _resolve_endpoint_call(28)
        assert ep is None and "SAYGM_API_KEY" in reason, reason
        ep, reason = _resolve_endpoint_call(64)
        assert ep is None and "CHUTES_API_KEY" in reason, reason
        ep, reason = _resolve_endpoint_call(4)
        assert ep is None and "410" in reason, reason
        ep, reason = _resolve_endpoint_call(1)
        assert ep is None and "tidak menyediakan API" in reason, reason
        ep, reason = _resolve_endpoint_call(999)
        assert ep is None and "tidak ada di registry" in reason, reason

        # SAYGM_API_KEY set -> callable.
        os.environ["SAYGM_API_KEY"] = "mock-key"
        ep, reason = _resolve_endpoint_call(28)
        assert ep is not None and ep["base_url"] == \
            "https://api.saygm.com/v1" and ep["model"] == \
            "deepseek-v4.1-flash", (ep, reason)
        assert ep["api_key"] == "mock-key", ep
        os.environ.pop("SAYGM_API_KEY", None)

        # Deployment yang sudah di-swap ke SayGM: LLM_* dipakai.
        os.environ["LLM_BASE_URL"] = "https://api.saygm.com/v1"
        os.environ["LLM_API_KEY"] = "swapped-key"
        ep, reason = _resolve_endpoint_call(28)
        assert ep is not None and ep["api_key"] == "swapped-key", (ep, reason)
        assert "swap" in reason, reason
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return _report("callability", True,
                   "(no-key/dead/no-api/unknown, key + swap fallback)")


# --- Mock server ------------------------------------------------------------

def _make_handler(label: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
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


def _start_mock(label: str):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(label))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, srv.server_address[1]


class _Patch:
    """Context manager kecil buat monkeypatch atribut + env."""

    def __init__(self):
        self._saved = []

    def attr(self, obj, name, value):
        self._saved.append(("attr", obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def env(self, key, value):
        self._saved.append(("env", key, os.environ.get(key)))
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for kind, *rest in reversed(self._saved):
            if kind == "attr":
                obj, name, old = rest
                setattr(obj, name, old)
            else:
                key, old = rest
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
        return False


def _fake_cek_subnet(**kwargs):
    uid = kwargs.get("netuid")
    if uid in MOCK_CHAIN:
        return dict(MOCK_CHAIN[uid])
    return {"ok": False, "netuid": uid, "error": "mock: unknown netuid"}


# --- Mock integration -------------------------------------------------------

def test_smart_mock():
    srv, port = _start_mock("mock-saygm")
    try:
        with _Patch() as p:
            p.attr(ti, "cek_subnet", _fake_cek_subnet)
            p.env("SAYGM_API_KEY", "mock")
            p.env("CHUTES_API_KEY", None)
            p.env("TARGON_API_KEY", None)
            old_url = SUBNET_ENDPOINTS[28]["base_url"]
            SUBNET_ENDPOINTS[28]["base_url"] = \
                f"http://127.0.0.1:{port}/v1"
            try:
                r = test_inference(
                    prompt="Reply with exactly the word YES.",
                    mode="smart", candidates=[28, 64, 4, 1],
                    kriteria="seimbang", max_tokens=64, temperature=0.2)
            finally:
                SUBNET_ENDPOINTS[28]["base_url"] = old_url
        assert r.get("ok") and r.get("mode") == "smart", r
        assert r["selected"]["netuid"] == 28, r  # SayGM menang (callable)
        # Skor SayGM 33.7 di set 4 kandidat: Apex (sumber biaya TAO 0,10)
        # jadi min biaya dan menggeser normalisasi — lihat cost_source.
        assert r["selected"]["score"] == 33.7, r
        assert r["answer"] == "mock answer from mock-saygm", r
        assert r["model"] == "deepseek-v4.1-flash", r
        assert r["criteria"] == "seimbang", r
        # Ranking: Apex (94.7, sumber TAO) > Chutes (91.2) > Targon >
        # SayGM — ketiganya di atas SayGM tapi dilewati (tidak callable).
        order = [x["netuid"] for x in r["ranking"]]
        assert order == [1, 64, 4, 28], order
        apex = [x for x in r["ranking"] if x["netuid"] == 1][0]
        assert apex["cost_source"] == "tao", apex  # campuran sumber biaya
        assert apex["callable"] is False, apex
        skipped_uids = [s["netuid"] for s in r["skipped"]]
        assert skipped_uids == [1, 64, 4], r["skipped"]
        assert any("CHUTES_API_KEY" in s["reason"]
                   for s in r["skipped"]), r["skipped"]
        assert any("410" in s["reason"] for s in r["skipped"]), r["skipped"]
        # TIDAK ADA api_key di hasil manapun.
        assert '"api_key"' not in json.dumps(r), r
        assert r["estimated_cost_usd"] == 0.0 or isinstance(
            r["estimated_cost_usd"], float), r
        return _report(
            "smart_mock", True,
            f"(selected=SayGM 33.7, skipped Apex 94.7 + Chutes 91.2 + "
            f"Targon, answer ok, no api_key in result)")
    finally:
        srv.shutdown()


def test_smart_no_callable():
    with _Patch() as p:
        p.attr(ti, "cek_subnet", _fake_cek_subnet)
        p.env("SAYGM_API_KEY", None)
        p.env("CHUTES_API_KEY", None)
        p.env("TARGON_API_KEY", None)
        p.env("LLM_BASE_URL", "http://127.0.0.1:8767/v1")
        p.env("LLM_API_KEY", "proxy")
        r = test_inference(prompt="Hello", mode="smart",
                           candidates=[28, 64, 4, 1], max_tokens=64)
    assert r.get("ok") is False and r.get("mode") == "smart", r
    assert len(r.get("ranking", [])) == 4, r
    assert "SAYGM_API_KEY" in r.get("error", ""), r
    assert "answer" not in r, r
    assert '"api_key"' not in json.dumps(r), r
    return _report("smart_no_callable", True,
                   "(ok=False, ranking 4, error menyebut SAYGM_API_KEY)")


def test_smart_mode_errors():
    r = test_inference(prompt="Hi", mode="ngawur")
    assert r.get("ok") is False and "unknown mode" in r.get("error", ""), r
    r = test_inference(prompt="Hi", mode="smart", candidates=[])
    assert r.get("ok") is False and "candidates" in r.get("error", ""), r
    r = test_inference(prompt="Hi", mode="smart", kriteria="ngawur")
    assert r.get("ok") is False and "kriteria" in r.get("error", ""), r
    r = test_inference(prompt="Hi", mode="compare")
    assert r.get("ok") is False and "compare" in r.get("error", ""), r
    return _report("smart_mode_errors", True,
                   "(unknown mode/kriteria/candidates, compare tanpa endpoint)")


# --- Live: ONE short SayGM call ---------------------------------------------

def _load_saygm_env():
    """Load .env.saygm — return True bila file ada. Key TIDAK PERNAH
    ditampilkan. Catatan: file .env.saygm menyimpan key SayGM sebagai
    LLM_API_KEY (file swap buat deployment) — di sini dipetakan ke
    SAYGM_API_KEY yang dipakai router, TANPA mengubah LLM_* dev
    (proxy lokal tetap dipakai buat backend dev)."""
    path = Path(__file__).resolve().parent.parent / ".env.saygm"
    if not path.is_file():
        return False
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    if "saygm" in values.get("LLM_BASE_URL", "") \
            and values.get("LLM_API_KEY") \
            and not os.environ.get("SAYGM_API_KEY"):
        os.environ["SAYGM_API_KEY"] = values["LLM_API_KEY"]
    return True


def test_smart_live_saygm():
    """SATU panggilan chat pendek ke SayGM lewat jalur smart (kandidat
    tunggal 28): chain fetch asli + seleksi + inference asli.
    Perkiraan biaya: prompt ~15 token + completion ~5 token di
    deepseek-v4.1-flash ($0.08/$0.32 per 1M) = ~$0.000003."""
    if not _load_saygm_env():
        return _report("smart_live_saygm", True,
                       "(SKIP — .env.saygm tidak ada)")
    if not os.environ.get("SAYGM_API_KEY"):
        return _report("smart_live_saygm", True,
                       "(SKIP — SAYGM_API_KEY kosong)")
    r = test_inference(
        prompt="Reply with exactly the word YES and nothing else.",
        mode="smart", candidates=[28], kriteria="seimbang",
        max_tokens=32, temperature=0.0)
    assert '"api_key"' not in json.dumps(r), r
    assert r.get("ok") and r.get("mode") == "smart", r
    assert r["selected"]["netuid"] == 28, r
    assert r["selected"]["score"] == 50.0, r  # kandidat tunggal
    assert "yes" in (r.get("answer") or "").lower(), r
    assert r["model"] == "deepseek-v4.1-flash", r
    assert isinstance(r.get("estimated_cost_usd"), float), r
    assert r["estimated_cost_usd"] < 0.005, r  # hemat: jauh di bawah batas
    return _report(
        "smart_live_saygm", True,
        f"(selected=SayGM 50.0, answer={r['answer']!r}, "
        f"cost=${r['estimated_cost_usd']}, latency={r['latency_ms']}ms)")


if __name__ == "__main__":
    results = []
    for t in (test_score_balanced, test_score_presets,
              test_score_missing_data, test_resolve_candidates,
              test_callability, test_smart_mock, test_smart_no_callable,
              test_smart_mode_errors, test_smart_live_saygm):
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
