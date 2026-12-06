"""Standalone tests for all 7 tools. Run with the project venv:
    ~/workspace/bittensor-assistant/.venv/bin/python -m pytest tests/test_tools.py -v
or plain: .../python tests/test_tools.py
Live tests (test_inference, verifikasi_output sampling, cek_subnet SDK)
need network + LLM_API_KEY; they are skipped gracefully when the
backend is unreachable.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import TOOLS  # noqa: E402
from tools.verifikasi_output import (  # noqa: E402
    _binom_cdf_le, clopper_pearson_upper)


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


def test_registry():
    assert set(TOOLS) == {"edit_file", "run_command", "cek_subnet",
                          "ambil_docs", "test_inference",
                          "verifikasi_output", "cek_atestasi"}
    for name, entry in TOOLS.items():
        spec = entry["spec"]
        assert spec["name"] == name
        assert spec["parameters"]["type"] == "object"
        assert callable(entry["func"])
    return _report("registry", True, "(7 tools, specs valid)")


def test_edit_file():
    ws = tempfile.mkdtemp(prefix="t_edit_")
    fn = TOOLS["edit_file"]["func"]
    r = fn(filepath="a.txt", old_string="", new_string="foo bar\n",
           workspace=ws)
    assert r["ok"] and r["strategy"] == "create", r
    r = fn(filepath="a.txt", old_string="foo", new_string="baz",
           workspace=ws)
    assert r["ok"] and r["strategy"] == "exact", r
    r = fn(filepath="a.txt", old_string="foo", new_string="baz",
           workspace=ws)
    assert r["ok"] and r["strategy"] == "already-applied", r
    r = fn(filepath="/etc/passwd", old_string="x", new_string="y",
           workspace=ws)
    assert not r["ok"], r
    r = fn(filepath="nope.txt", old_string="x", new_string="y",
           workspace=ws)
    assert not r["ok"], r
    return _report("edit_file", True,
                   "(create/exact/already-applied/outside-reject)")


def test_run_command():
    fn = TOOLS["run_command"]["func"]
    r = fn(command="echo hi")
    assert r["ok"] and "hi" in r["output"], r
    r = fn(command="rm -rf /")
    assert not r["ok"] and "blocked" in r["error"], r
    r = fn(command="sleep 2", timeout=1)
    assert not r["ok"] and "timed out" in r["error"], r
    return _report("run_command", True, "(echo/block/timeout)")


def test_cek_subnet():
    fn = TOOLS["cek_subnet"]["func"]
    r = fn(netuid=64)
    if not r["ok"]:
        return _report("cek_subnet", False, json.dumps(r)[:400])
    # Primary path must be the live chain (SDK), with real neuron data.
    assert r.get("source") == "bittensor-sdk", r.get("source")
    assert r.get("netuid") == 64 and r.get("name"), r
    assert isinstance(r.get("n_neurons"), int) and r["n_neurons"] > 0, r
    assert r.get("total_stake_tao") and r["total_stake_tao"] > 0, r
    r2 = fn(name="chutes")
    name_ok = r2.get("ok") and r2.get("netuid") == 64
    return _report("cek_subnet", name_ok,
                   f"(source={r.get('source')}, "
                   f"name={r.get('name')}, "
                   f"n_neurons={r.get('n_neurons')}, "
                   f"stake_tao={r.get('total_stake_tao'):.0f}, "
                   f"price={r.get('price_tao')}, "
                   f"chutes->64: {name_ok})")


def test_ambil_docs():
    fn = TOOLS["ambil_docs"]["func"]
    r = fn(query="subnet")
    if not r["ok"]:
        return _report("ambil_docs", False, json.dumps(r)[:300])
    assert r["excerpt"], r
    r2 = fn(url="https://example.com/")
    assert not r2["ok"], r2  # host not allowed
    return _report("ambil_docs", True,
                   f"(title={r.get('title')!r}, "
                   f"excerpt={r.get('excerpt_chars')} chars)")


def test_test_inference():
    fn = TOOLS["test_inference"]["func"]
    r = fn(prompt="What is 2+2? Answer with just the number.",
           max_tokens=256)
    if not r["ok"]:
        return _report("test_inference", False, json.dumps(r)[:300])
    return _report("test_inference", True,
                   f"(answer={r.get('answer','')[:60]!r}, "
                   f"latency={r.get('latency_ms')}ms, "
                   f"tokens={r.get('total_tokens')}, "
                   f"cost={r.get('estimated_cost_usd')})")


def test_verifikasi_math():
    # Known values: n=5,k=0,delta=2^-10 -> upper ~= 0.75; n=50,k=0 -> ~0.13
    u5 = clopper_pearson_upper(0, 5, 2 ** -10)
    u50 = clopper_pearson_upper(0, 50, 2 ** -10)
    assert 0.70 < u5 < 0.80, u5
    assert 0.10 < u50 < 0.16, u50
    # CDF sanity: P(X<=0|n=5,p=0.5) = 0.5^5
    assert abs(_binom_cdf_le(0, 5, 0.5) - 0.03125) < 1e-6
    # -128 default would give ~1.0 (documented bad choice)
    u_bad = clopper_pearson_upper(0, 5, 2 ** -128)
    assert u_bad > 0.99, u_bad
    return _report("verifikasi_output math", True,
                   f"(CP upper n=5,k=0: {u5:.3f}; n=50,k=0: {u50:.3f}; "
                   f"n=5,k=0 @-128: {u_bad:.4f} -> always fails)")


def test_verifikasi_output():
    fn = TOOLS["verifikasi_output"]["func"]
    r = fn(candidate_output='{"answer": 4}',
           check={"type": "json_schema",
                  "schema": {"type": "object", "required": ["answer"],
                             "properties": {"answer": {"type": "integer"}}}})
    assert r["ok"] and r["pass"] is False, r  # n=1, upper bound high
    assert r["tamper_test"]["passed"], r
    assert r["empirical_error_rate"] == 0.0, r
    # Live sampling (small n).
    r2 = fn(prompt="Reply with exactly the word YES and nothing else.",
            check={"type": "equals", "expected": "YES"},
            n_samples=2, max_tokens=256)
    if not r2["ok"]:
        return _report("verifikasi_output", False, json.dumps(r2)[:300])
    return _report("verifikasi_output", True,
                   f"(candidate: empirical=0, upper={r['effective_error_rate']}, "
                   f"tamper passed; live n=2 upper={r2['effective_error_rate']}, "
                   f"pass={r2['pass']})")


def test_cek_atestasi():
    fn = TOOLS["cek_atestasi"]["func"]
    r = fn()
    assert r["ok"] and r["verified"] is False, r
    r2 = fn(endpoint="https://api.packet.ai")
    assert r2["ok"] and r2["verified"] is False, r2
    assert "not checked" in " ".join(r2["unverified_items"]).lower() \
        or r2["unverified_items"], r2
    # Real verification: a synthetic TDX quote + its collateral must
    # verify True through the tool (and a tampered one must fail).
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from test_tdx import Fixture, MRTD, RTMRS
        import base64
        fx = Fixture()
        r3 = fn(quote=base64.b64encode(fx.quote).decode(),
                trusted_root_pem=fx.trusted_root_pem.decode(),
                collateral=fx.collateral,
                expected_mrtd=MRTD.hex(),
                expected_rtmr0=RTMRS[0].hex(),
                expected_rtmr1=RTMRS[1].hex(),
                expected_rtmr2=RTMRS[2].hex())
        assert r3["ok"] and r3["verified"] is True, r3
        assert r3.get("tcb_status") == "UpToDate", r3
        assert r3.get("quote_version") == 4, r3
        fx_bad = Fixture(tamper_body=True)
        r4 = fn(quote=base64.b64encode(fx_bad.quote).decode(),
                trusted_root_pem=fx_bad.trusted_root_pem.decode(),
                collateral=fx_bad.collateral)
        assert r4["ok"] and r4["verified"] is False, r4
    except ImportError as exc:
        return _report("cek_atestasi", False,
                       f"cannot import test_tdx fixtures: {exc}")
    return _report("cek_atestasi", True,
                   "(no-endpoint + live probe both honestly "
                   "verified=False; synthetic quote verified=True, "
                   "tampered quote verified=False)")


if __name__ == "__main__":
    results = []
    for t in (test_registry, test_edit_file, test_run_command,
              test_cek_subnet, test_ambil_docs, test_test_inference,
              test_verifikasi_math, test_verifikasi_output,
              test_cek_atestasi):
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
