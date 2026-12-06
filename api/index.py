"""Vercel serverless entrypoint — membungkus aplikasi FastAPI bitel.

Vercel Python runtime melayani `app` di file ini sebagai aplikasi ASGI.
Semua route (/, /api/health, /api/chat, /logo.png) ditangani web/server.py;
file ini hanya adaptasi import path buat deployment.

Env yang dipakai di Vercel (di-set sebagai Environment Variables proyek,
BUKAN dari file .env):
  LLM_BASE_URL, LLM_MODEL, LLM_API_KEY, PORT

Catatan: jangan commit file .env / .env.saygm (berisi key) ke repo.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Project root = parent dari api/ (dan dari web/).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from web.server import app  # noqa: E402  (import setelah sys.path di-set)

__all__ = ["app"]
