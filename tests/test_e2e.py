"""End-to-end test untuk Bittensor Developer AI Assistant.

Jalankan dari root proyek:
    .venv/bin/python tests/test_e2e.py

Langkah:
  (a) agent menjawab "Apa itu subnet 64 (Chutes) di Bittensor?"
      -> jawaban harus menyebut Chutes + inference.
  (b) tool test_inference langsung, prompt "What is 2+2?"
      -> ok True, ada answer + latency.
  (c) verifikasi_output pada sebuah output (kriteria contains)
      -> ada empirical/effective error rate + tamper_test.
  (d) start server web, GET /api/health + POST /api/chat
      -> HTTP 200 + ada answer.

DeepSeek free tier rate-limit kalau dipanggil beruntun: ada jeda antar
langkah LLM, dan tiap langkah yang kena rate limit di-retry sekali
setelah tidur 60 detik. Keluar dengan kode 0 kalau semua PASS.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

# Env dev default — sebelum import agent/tools (mereka baca env).
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8767/v1")
os.environ.setdefault("LLM_MODEL", "nvidia-deepseek-v4-1-flash-nvfp4")
os.environ.setdefault("LLM_API_KEY", "proxy")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from agent.agent_core import run_agent_sync  # noqa: E402
from tools import TOOLS  # noqa: E402
from tools._common import http_client  # noqa: E402
from tools.test_inference import test_inference  # noqa: E402
from tools.verifikasi_output import verifikasi_output  # noqa: E402

SYSTEM_PROMPT_PATH = os.path.join(PROJECT_ROOT, "web", "system_prompt.md")
E2E_PORT = 8123
SLEEP_BETWEEN_LLM_CALLS = 30
RATE_LIMIT_WAIT = 60


def load_system_prompt() -> str:
    with open(SYSTEM_PROMPT_PATH, encoding="utf-8") as f:
        return f.read().strip()


def looks_rate_limited(obj) -> bool:
    text = str(obj).lower()
    return "rate limit" in text or "429" in text or "rate_limited" in text


def run_with_rate_limit_retry(fn, label):
    """Jalankan fn(); kalau hasilnya kena rate limit, tidur 60 dtk dan
    coba sekali lagi. Return (result, retried_bool)."""
    result = fn()
    if looks_rate_limited(result):
        print(f"  [{label}] rate limited — tidur {RATE_LIMIT_WAIT} dtk, retry 1x...")
        time.sleep(RATE_LIMIT_WAIT)
        result = fn()
        return result, True
    return result, False


RESULTS: list[tuple[str, bool, str]] = []


def report(step: str, ok: bool, detail: str) -> None:
    RESULTS.append((step, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {step}: {detail}")


# --- (a) agent: subnet 64 Chutes -------------------------------------------
def step_a():
    print("== (a) agent: subnet 64 (Chutes) ==")
    def call():
        try:
            return run_agent_sync(
                "Apa itu subnet 64 (Chutes) di Bittensor?",
                load_system_prompt(), TOOLS)
        except Exception as exc:  # noqa: BLE001 - rate limit dideteksi di bawah
            return {"answer": "", "error": str(exc)}
    res, _ = run_with_rate_limit_retry(call, "a")
    answer = (res.get("answer") or "").strip()
    low = answer.lower()
    ok = ("chutes" in low and "inference" in low and len(answer) > 20)
    tools_used = [t.get("name") for t in res.get("tool_calls") or []]
    report("a-agent-subnet-64", ok,
           f"turns={res.get('turns')} tools={tools_used} "
           f"answer[:200]={answer[:200]!r}")
    return ok


# --- (b) test_inference langsung -------------------------------------------
def step_b():
    print("== (b) test_inference: What is 2+2? ==")
    def call():
        return test_inference(prompt="What is 2+2?", max_tokens=512)
    res, _ = run_with_rate_limit_retry(call, "b")
    ok = bool(res.get("ok")) and bool((res.get("answer") or "").strip()) \
        and res.get("latency_ms") is not None
    report("b-test-inference", ok,
           f"answer={str(res.get('answer'))[:120]!r} "
           f"latency_ms={res.get('latency_ms')} "
           f"model={res.get('model')} error={res.get('error')}")
    return ok


# --- (c) verifikasi_output (candidate_output, tanpa panggilan LLM) ---------
def step_c():
    print("== (c) verifikasi_output: contains ==")
    res = verifikasi_output(
        candidate_output="Bittensor adalah jaringan desentralisasi "
                         "untuk machine learning.",
        check={"type": "contains", "keyword": "Bittensor"})
    ok = bool(res.get("ok")) \
        and "empirical_error_rate" in res \
        and "effective_error_rate" in res \
        and isinstance(res.get("tamper_test"), dict) \
        and "passed" in res["tamper_test"]
    report("c-verifikasi-output", ok,
           f"empirical={res.get('empirical_error_rate')} "
           f"effective={res.get('effective_error_rate')} "
           f"tamper_passed={res.get('tamper_test', {}).get('passed')} "
           f"error={res.get('error')}")
    return ok


# --- (d) server web: health + chat -----------------------------------------
def step_d():
    print(f"== (d) server web di port {E2E_PORT} ==")
    env = dict(os.environ)
    env["PORT"] = str(E2E_PORT)
    log_path = "/tmp/bittensor-e2e-server.log"
    logf = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(PROJECT_ROOT, "web", "server.py")],
        cwd=PROJECT_ROOT, env=env,
        stdout=logf, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{E2E_PORT}"
    try:
        # Tunggu server siap (maks 30 dtk).
        up = False
        with http_client(timeout=5.0) as client:
            for _ in range(30):
                try:
                    r = client.get(f"{base}/api/health")
                    if r.status_code == 200:
                        up = True
                        break
                except Exception:
                    pass
                time.sleep(1)
            if not up:
                report("d-server-health", False,
                       "server tidak menjawab /api/health dalam 30 dtk "
                       f"(lihat {log_path})")
                return False
            health = r.json()
            ok_h = health.get("status") == "ok" and bool(health.get("model"))
            report("d-server-health", ok_h,
                   f"model={health.get('model')} "
                   f"backend_reachable={health.get('backend_reachable')} "
                   f"tools={health.get('tools')}")

            def chat_call():
                try:
                    resp = client.post(
                        f"{base}/api/chat",
                        json={"message": "Apa itu TAO? Jawab singkat dalam 2 kalimat."},
                        timeout=180)
                    return {"status": resp.status_code, "body": resp.json()}
                except Exception as exc:  # noqa: BLE001
                    return {"status": None, "body": {},
                            "error": str(exc)}

            res, _ = run_with_rate_limit_retry(chat_call, "d-chat")
            body = res.get("body") or {}
            answer = (body.get("answer") or "").strip()
            ok_c = res.get("status") == 200 and len(answer) > 10
            report("d-server-chat", ok_c,
                   f"http={res.get('status')} turns={body.get('turns')} "
                   f"answer[:200]={answer[:200]!r} "
                   f"error={body.get('error') or res.get('error')}")
            return ok_h and ok_c
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        logf.close()


def main() -> int:
    print("Bittensor Assistant — E2E test")
    print(f"LLM_BASE_URL={os.environ.get('LLM_BASE_URL')}")
    print(f"LLM_MODEL={os.environ.get('LLM_MODEL')}")
    print()
    step_a()
    print(f"  (jeda {SLEEP_BETWEEN_LLM_CALLS} dtk sebelum langkah LLM berikut...)")
    time.sleep(SLEEP_BETWEEN_LLM_CALLS)
    step_b()
    step_c()
    print(f"  (jeda {SLEEP_BETWEEN_LLM_CALLS} dtk sebelum langkah server...)")
    time.sleep(SLEEP_BETWEEN_LLM_CALLS)
    step_d()
    print()
    n_pass = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"Ringkasan: {n_pass}/{len(RESULTS)} PASS")
    for step, ok, detail in RESULTS:
        print(f"  [{'PASS' if ok else 'FAIL'}] {step}")
    return 0 if n_pass == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
