"""Web backend untuk bitel (Bittensor Tool) — playground chat.

FastAPI + uvicorn. Jalankan dari root proyek:
    .venv/bin/python web/server.py
atau:
    .venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8000

Env (lihat .env.example):
  LLM_BASE_URL  default dev: http://127.0.0.1:8767/v1 (proxy lokal packet.ai)
  LLM_MODEL     default: nvidia-deepseek-v4-1-flash-nvfp4
  LLM_API_KEY   default: "proxy" (placeholder — proxy lokal mengabaikan key;
                direct https://api.packet.ai/v1 butuh key asli)
  PORT          default: 8000

Catatan infra (ditemukan saat dev, 6 Des 2026):
  - httpx default rusak di VM ini (NO_PROXY berisi [::1]); semua pemakaian
    httpx WAJIB lewat tools._common.http_client(). Server ini tidak membuat
    httpx.Client polos.
  - Kalau proxy lokal mati, /api/chat mengembalikan pesan error yang jelas
    (bukan crash diam-diam).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# --- Env defaults (dev) — harus sebelum import agent/tools, karena mereka
# membaca env saat dipanggil. -------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (without the python-dotenv dependency): KEY=VALUE,
    empty lines and # are ignored. Does not overwrite existing env."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(PROJECT_ROOT / ".env")

# Dev default: proxy lokal yang menangani auth ke api.packet.ai.
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8767/v1")
os.environ.setdefault("LLM_MODEL", "nvidia-deepseek-v4-1-flash-nvfp4")
# tools/_common.llm_chat refuses to run if LLM_API_KEY is empty, even though
# the local proxy ignores the key — so use a "proxy" placeholder in dev.
os.environ.setdefault("LLM_API_KEY", "proxy")
os.environ.setdefault("PORT", "8000")

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from agent.agent_core import load_llm_config, run_agent_sync
from tools import TOOLS
from tools._common import http_client

WEB_DIR = Path(__file__).resolve().parent
SYSTEM_PROMPT_PATH = WEB_DIR / "system_prompt.md"

_FALLBACK_SYSTEM_PROMPT = """\
You are an AI assistant for Bittensor developers. Help answer questions
about subnets, TAO, inference, documentation, and output verification. Use
the available tools (cek_subnet, ambil_docs, test_inference, verifikasi_output,
cek_atestasi, edit_file, run_command). Answer concisely and clearly; if unsure,
say so. NEVER claim verification/attestation that a tool did not perform.
Answer in the user's language (default English).\
"""


def load_system_prompt() -> str:
    if SYSTEM_PROMPT_PATH.is_file():
        return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return _FALLBACK_SYSTEM_PROMPT


SYSTEM_PROMPT = load_system_prompt()

app = FastAPI(title="bitel")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class ChatResponse(BaseModel):
    answer: str
    tool_calls: list = []
    turns: int = 0
    error: str | None = None


def _friendly_error(exc: Exception) -> str:
    """Pesan error ramah (Indonesia) untuk kegagalan backend LLM."""
    text = str(exc).lower()
    if "rate limit" in text or "429" in text or "rate_limit" in text:
        return ("Backend is rate limited (free tier usage limit). "
                "Try again in a moment — it usually recovers within 1 minute.")
    if ("connect" in text or "refused" in text or "unreachable" in text
            or "name or service not known" in text):
        return ("Backend LLM cannot be reached. Check whether the local proxy "
                "http://127.0.0.1:8767 is still running, or fill in LLM_BASE_URL / "
                "LLM_API_KEY with a direct backend.")
    return f"An error occurred while calling the backend: {exc}"


def _backend_reachable() -> bool:
    """Quick check whether the backend LLM responds (GET {base_url}/models)."""
    cfg = load_llm_config()
    try:
        with http_client(timeout=3.0) as client:
            resp = client.get(f"{cfg['base_url'].rstrip('/')}/models")
        return resp.status_code == 200
    except Exception:
        return False


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


LOGO_PATH = PROJECT_ROOT / "assets" / "bitel-logo.png"


@app.get("/logo.png")
async def logo():
    """Logo bitel — dipakai header Web UI + favicon (file: assets/bitel-logo.png)."""
    return FileResponse(LOGO_PATH, media_type="image/png")


@app.get("/api/health")
async def health():
    cfg = load_llm_config()
    base_url = cfg["base_url"]
    is_proxy = "127.0.0.1" in base_url or "localhost" in base_url
    return {
        "status": "ok",
        "model": cfg["model"],
        "base_url": base_url,
        "via_local_proxy": is_proxy,
        "backend_reachable": _backend_reachable(),
        "tools": sorted(TOOLS.keys()),
    }


@app.post("/api/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    """Endpoint chat. Def sync (bukan async) supaya run_agent_sync yang
    memakai asyncio.run() aman dijalankan di threadpool FastAPI."""
    try:
        result = run_agent_sync(req.message.strip(), SYSTEM_PROMPT, TOOLS)
        return ChatResponse(answer=result.get("answer") or "",
                            tool_calls=result.get("tool_calls") or [],
                            turns=result.get("turns") or 0)
    except Exception as exc:  # noqa: BLE001 - error becomes a friendly answer
        return ChatResponse(answer=_friendly_error(exc), error=str(exc)[:300])


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
