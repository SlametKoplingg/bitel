"""Agent core untuk Bittensor Developer AI Assistant.

Diekstrak dari ponai v7.13 (~/workspace/gemma-hackathon/kernels/v0-baseline-v713/run_v0.py)
dan ditulis ulang bersih untuk backend LLM OpenAI-compatible (packet.ai DeepSeek).

Yang diekstrak dari ponai:
  * Pola single-agent loop: kirim messages + tools ke LLM (function calling),
    eksekusi tool call yang diminta, append hasilnya, ulang sampai jawaban final.
  * Sampling: temperature 0.2, max_tokens 4096 (configs/sampling.yaml v7.13).
  * Budget: max_tool_calls 40 / max_turns 500 / timeout 6 menit per task
    (eval_config.yaml) -> di sini default max_turns=20, max_tool_calls=40.
  * Kontrol generik: cap output tool 4000 karakter (head 2000 + tail 2000,
    dari v7.5) supaya tool output besar tidak membanjiri context.

Yang DIBUANG total (tidak ada di file ini):
  * Semua harness Kaggle, semua kode Gemma / endpoint Google, semua patch
    litellm (install_litellm_reasoning_patch, sitecustomize, _wrap_acompletion).

Transport LLM:
  * litellm (a)completion polos, model "openai/<LLM_MODEL>", api_base dari env.
  * Auth: untuk dev, pakai proxy lokal packet.ai yang sudah jalan di
    http://127.0.0.1:8767/v1 (packet-proxy-trueagent.py) — proxy yang
    menangani auth ke api.packet.ai, jadi LLM_API_KEY boleh placeholder.
    Untuk akses langsung https://api.packet.ai/v1, isi LLM_API_KEY dengan
    key asli lewat env (jangan pernah print key ke log).
  * Model DeepSeek "reasoning dulu": max_tokens besar (4096) dan kalau
    `content` kosong, baca `reasoning_content`.

Kontrak tool (dipakai subagent lain juga):
  * Tiap tool: `def <nama>(**kwargs) -> dict` JSON-serializable dengan
    {"ok": bool, ...}; error -> {"ok": False, "error": "..."} (jangan raise).
  * Registry: dict[str, {"spec": TOOL_SPEC, "func": callable}] dengan TOOL_SPEC
    format OpenAI function-calling. agent_core menerima dict seperti itu.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Callable

import litellm

# --- Config -----------------------------------------------------------------

DEFAULT_BASE_URL = "https://api.packet.ai/v1"
DEFAULT_MODEL = "nvidia-deepseek-v4-1-flash-nvfp4"

# Dev default: proxy lokal yang menangani auth (lihat docstring di atas).
# Set LLM_BASE_URL ke https://api.packet.ai/v1 + LLM_API_KEY asli untuk direct.
DEV_PROXY_URL = "http://127.0.0.1:8767/v1"

# Sampling dari ponai v7.13 (configs/sampling.yaml).
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 4096

# Budget dari ponai v7.13 (eval_config.yaml): 40 tool calls per task.
DEFAULT_MAX_TOOL_CALLS = 40

# Kontrol generik dari ponai v7.5: cap output tool 4000 karakter.
TOOL_OUTPUT_CAP_CHARS = 4000
TOOL_OUTPUT_CAP_HEAD = 2000
TOOL_OUTPUT_CAP_TAIL = 2000

# Retry sederhana untuk error transient (rate limit / 5xx).
MAX_LLM_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2.0


def load_llm_config() -> dict:
    """Baca config LLM dari env. Tidak pernah print API key.

    Env:
      LLM_BASE_URL  (default https://api.packet.ai/v1)
      LLM_MODEL     (default nvidia-deepseek-v4-1-flash-nvfp4)
      LLM_API_KEY   (default "" -> placeholder "proxy" untuk proxy lokal)
    """
    base_url = os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL)
    model = os.environ.get("LLM_MODEL", DEFAULT_MODEL)
    api_key = os.environ.get("LLM_API_KEY", "")
    if not api_key:
        # Proxy lokal mengabaikan key; direct api.packet.ai butuh key asli.
        api_key = "proxy"
    return {"base_url": base_url, "model": model, "api_key": api_key}


# --- Tool helpers -----------------------------------------------------------

def _cap_tool_output(text: str) -> str:
    """Cap output tool (ponai v7.5): head + marker + tail."""
    if len(text) <= TOOL_OUTPUT_CAP_CHARS:
        return text
    omitted = len(text) - TOOL_OUTPUT_CAP_HEAD - TOOL_OUTPUT_CAP_TAIL
    return (
        text[:TOOL_OUTPUT_CAP_HEAD]
        + f"\n[... {omitted} chars omitted, total {len(text)} ...]\n"
        + text[-TOOL_OUTPUT_CAP_TAIL:]
    )


def _registry_to_litellm_tools(tools: dict) -> list[dict]:
    """Ubah registry {name: {"spec": ..., "func": ...}} ke format litellm."""
    out = []
    for name, entry in (tools or {}).items():
        spec = dict(entry["spec"])
        spec.setdefault("name", name)
        out.append({"type": "function", "function": spec})
    return out


def _execute_tool(tools: dict, name: str, arguments: dict) -> dict:
    """Eksekusi satu tool. Tidak pernah raise: error jadi {"ok": False}."""
    entry = (tools or {}).get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown tool: {name}"}
    func: Callable = entry["func"]
    try:
        result = func(**arguments)
    except Exception as exc:  # noqa: BLE001 - kontrak: error jadi dict
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not isinstance(result, dict):
        return {"ok": False, "error": f"tool {name} returned non-dict result"}
    return result


def _extract_text(message: Any) -> tuple[str, str]:
    """Ambil (content, reasoning_content) dari message litellm.

    DeepSeek reasoning dulu: content bisa kosong sementara reasoning_content
    terisi. Kalau content kosong, reasoning dipakai sebagai fallback jawaban.
    """
    content = getattr(message, "content", None) or ""
    reasoning = getattr(message, "reasoning_content", None) or ""
    # litellm kadang menaruh reasoning di dict message.
    if not reasoning and isinstance(message, dict):
        reasoning = message.get("reasoning_content") or ""
    if not content and isinstance(message, dict):
        content = message.get("content") or ""
    return str(content), str(reasoning)


async def _call_llm(messages: list[dict], litellm_tools: list[dict],
                    cfg: dict) -> Any:
    """Satu panggilan litellm.acompletion polos, retry untuk error transient."""
    last_exc: Exception | None = None
    for attempt in range(MAX_LLM_RETRIES):
        try:
            kwargs: dict[str, Any] = {
                "model": f"openai/{cfg['model']}",
                "messages": messages,
                "api_base": cfg["base_url"],
                "api_key": cfg["api_key"],
                "temperature": DEFAULT_TEMPERATURE,
                "max_tokens": DEFAULT_MAX_TOKENS,
            }
            if litellm_tools:
                kwargs["tools"] = litellm_tools
            return await litellm.acompletion(**kwargs)
        except Exception as exc:  # noqa: BLE001 - retry lalu raise
            last_exc = exc
            err = str(exc).lower()
            transient = any(s in err for s in (
                "rate limit", "429", "500", "502", "503", "timeout", "overloaded",
            ))
            if not transient or attempt == MAX_LLM_RETRIES - 1:
                raise
            await asyncio.sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
    raise last_exc  # pragma: no cover


# --- Agent loop -------------------------------------------------------------

async def run_agent(
    user_message: str,
    system_prompt: str,
    tools: dict | None = None,
    max_turns: int = 20,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
) -> dict:
    """Jalankan agent loop single-agent + function calling.

    Args:
        user_message: pesan user.
        system_prompt: instruksi sistem untuk agent.
        tools: registry {name: {"spec": TOOL_SPEC, "func": callable}}.
        max_turns: batas iterasi LLM (default 20).
        max_tool_calls: batas total eksekusi tool (default 40, ponai v7.13).

    Returns:
        {"answer": str, "tool_calls": [...], "turns": int}
        Tiap entri tool_calls: {"name", "arguments", "result"}.
    """
    cfg = load_llm_config()
    tools = tools or {}
    litellm_tools = _registry_to_litellm_tools(tools)

    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]
    tool_calls_log: list[dict] = []
    total_tool_calls = 0
    answer = ""
    turns_used = 0

    for turn in range(1, max_turns + 1):
        turns_used = turn
        response = await _call_llm(messages, litellm_tools, cfg)
        message = response.choices[0].message
        content, reasoning = _extract_text(message)
        raw_calls = getattr(message, "tool_calls", None) or []

        if not raw_calls:
            # Jawaban final. Kalau content kosong (masih reasoning), pakai
            # reasoning_content sebagai fallback supaya tidak pulang kosong.
            answer = content or reasoning
            break

        # Append pesan assistant (dengan tool_calls) lalu eksekusi tiap tool.
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content or None}
        if raw_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in raw_calls
            ]
        messages.append(assistant_msg)

        for tc in raw_calls:
            if total_tool_calls >= max_tool_calls:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(
                        {"ok": False, "error": "tool call budget exhausted"},
                        ensure_ascii=False),
                })
                continue
            total_tool_calls += 1
            try:
                arguments = json.loads(tc.function.arguments or "{}")
                if not isinstance(arguments, dict):
                    arguments = {}
            except json.JSONDecodeError:
                arguments = {}
                result = {"ok": False,
                          "error": f"invalid JSON arguments: {tc.function.arguments!r}"}
                tool_calls_log.append({
                    "name": tc.function.name, "arguments": arguments,
                    "result": result})
                messages.append({
                    "role": "tool", "tool_call_id": tc.id,
                    "content": _cap_tool_output(json.dumps(result, ensure_ascii=False)),
                })
                continue
            result = _execute_tool(tools, tc.function.name, arguments)
            tool_calls_log.append({
                "name": tc.function.name, "arguments": arguments,
                "result": result})
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": _cap_tool_output(json.dumps(result, ensure_ascii=False)),
            })

    else:
        # max_turns habis tanpa jawaban final.
        answer = answer or "Agent berhenti: batas turn tercapai tanpa jawaban final."

    return {"answer": answer, "tool_calls": tool_calls_log, "turns": turns_used}


def run_agent_sync(
    user_message: str,
    system_prompt: str,
    tools: dict | None = None,
    max_turns: int = 20,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
) -> dict:
    """Wrapper sync untuk run_agent, supaya backend web gampang manggil."""
    return asyncio.run(run_agent(
        user_message, system_prompt, tools,
        max_turns=max_turns, max_tool_calls=max_tool_calls))
