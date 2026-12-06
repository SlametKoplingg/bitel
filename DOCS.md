# bitel — Documentation (DOCS.md)

**bitel** (Bittensor Tool) is an AI assistant for Bittensor developers: answering
questions about subnets, helping pick models/subnets, running inference
tests, and verifying model outputs — with evidence, not claims.

This document explains all features and components in detail. Every claim
here refers to the actual code in this repo (see the file links).
Anything not yet possible or not yet verified is written honestly in
[the Limitations section](#13-security--honest-limitations).

This project was built for the **Bittensor Global Hackathon** (submission deadline
12 January 2027). Target track: **Track 3 — Build with Subnets**
(primary) and **Track 2 — Tools** in one project; it will be submitted under one
track (recommendation: Track 3). This project is **new**, not a port of
another project. Solo project.

> Short version (if you're in a hurry): see [`README.md`](README.md).
> This document is the complete version.

---

## Table of contents

1. [Overview](#1-overview)
2. [Architecture & components](#2-architecture--components)
3. [Tool 1 — cek_subnet](#3-tool-1--cek_subnet)
4. [Tool 2 — ambil_docs](#4-tool-2--ambil_docs)
5. [Tool 3 — test_inference](#5-tool-3--test_inference)
6. [Tool 4 — verifikasi_output](#6-tool-4--verifikasi_output)
7. [Tool 5 — cek_atestasi](#7-tool-5--cek_atestasi)
8. [Tool 6 — edit_file](#8-tool-6--edit_file)
9. [Tool 7 — run_command](#9-tool-7--run_command)
10. [Backend & configuration](#10-backend--configuration)
11. [Web UI](#11-web-ui)
12. [Testing](#12-testing)
13. [Security & honest limitations](#13-security--honest-limitations)
14. [Repository structure](#14-repository-structure)

---

## 1. Overview

### 1.1 What is bitel

bitel is an AI assistant (agent) that helps Bittensor developers with
three main things:

1. **Understanding subnets** — subnet info by netuid or name
   (`cek_subnet`), plus official Bittensor documentation (`ambil_docs`).
2. **Testing inference** — send prompts to OpenAI-compatible inference
   endpoints, compare several endpoints at once
   (`test_inference`), then verify the outputs statistically
   (`verifikasi_output`).
3. **Verifying trust** — check whether an inference endpoint really
   runs in a TEE (Intel TDX) by verifying its attestation quote
   cryptographically (`cek_atestasi`).

Two generic tools (`edit_file`, `run_command`) let the agent
read/write files and run commands in the project workspace —
useful when a developer asks the agent to fix code or run tests.

### 1.2 Who it is for

Bittensor developers who are:

- choosing an inference subnet/model for their application;
- comparing the price and latency of several inference providers;
- making sure model outputs can be trusted (not just "look right");
- making sure an inference provider really runs in a TEE (not an
  empty claim).

### 1.3 How it works, briefly

```
User (chat Web UI)
   │  POST /api/chat {"message": "..."}
   ▼
FastAPI (web/server.py)
   │  run_agent_sync(message, system_prompt, TOOLS)
   ▼
Agent loop (agent/agent_core.py)
   │  litellm.acompletion (OpenAI-compatible, function calling)
   │  → LLM requests a tool → tool executes → result back to LLM → repeat
   │  → final answer (max 20 turns, max 40 tool calls)
   ▼
Tools (tools/*.py) → real data:
   cek_subnet (Bittensor chain) · ambil_docs (docs.bittensor.com)
   test_inference (LLM endpoint) · verifikasi_output (statistics)
   cek_atestasi (TDX quote + Intel PCS) · edit_file · run_command
```

The agent **never invents numbers, subnet names, or verification
status**. All factual data comes through tools; a "verified" claim
may only rest on `verifikasi_output` / `cek_atestasi` results
(this rule is also written in [`web/system_prompt.md`](web/system_prompt.md)).

---

## 2. Architecture & components

### 2.1 Component map

| Component | File | Role |
|---|---|---|
| Agent core / loop | [`agent/agent_core.py`](agent/agent_core.py) | Single-agent loop + function calling (litellm), budget, tool output cap |
| Tools registry | [`tools/__init__.py`](tools/__init__.py) | `TOOLS`: dict name → `{spec, func}` for 7 tools |
| Shared helpers | [`tools/_common.py`](tools/_common.py) | Sandbox workspace, `http_client()`, `llm_chat()`/`llm_chat_async()`, price table |
| TDX verifier | [`tools/_tdx.py`](tools/_tdx.py) + [`tools/_tdx_roots/`](tools/_tdx_roots/) | TDX quote parser + verifier (DCAP, ECDSA P-256, PCK chain, Intel PCS collateral) |
| 7 tools | [`tools/cek_subnet.py`](tools/cek_subnet.py), [`tools/ambil_docs.py`](tools/ambil_docs.py), [`tools/test_inference.py`](tools/test_inference.py), [`tools/verifikasi_output.py`](tools/verifikasi_output.py), [`tools/cek_atestasi.py`](tools/cek_atestasi.py), [`tools/edit_file.py`](tools/edit_file.py), [`tools/run_command.py`](tools/run_command.py) | See Chapters 3–9 |
| Web backend | [`web/server.py`](web/server.py) | FastAPI: `/`, `/api/health`, `/api/chat`, `/logo.png` |
| Web UI | [`web/index.html`](web/index.html) | Single-file chat playground (inline GSAP, no CDN) |
| System prompt | [`web/system_prompt.md`](web/system_prompt.md) | Agent system instructions (English) |
| Logo | [`assets/bitel-logo.png`](assets/bitel-logo.png) | White letter B on a black background, 1600×1600 |
| Example config | [`.env.example`](.env.example) | Env var template (no real keys) |
| Dependencies | [`requirements.txt`](requirements.txt) | litellm, httpx, fastapi, uvicorn, cryptography, bittensor |

### 2.2 Agent core (loop)

File: [`agent/agent_core.py`](agent/agent_core.py). This pattern was
rewritten cleanly from the ponai v7.13 agent skeleton (loop + budget +
output cap pattern), with the transport fully replaced by litellm
OpenAI-compatible. There is no Gemma/Google/Kaggle code in this project.

**Loop flow** (`run_agent` / `run_agent_sync`):

1. Send `messages` (system prompt + user message) + the tool list to the LLM
   via `litellm.acompletion` (model `openai/<LLM_MODEL>`,
   `api_base` from env).
2. If the LLM returns `tool_calls`, execute each tool
   (`_execute_tool`), then append the results as `role: "tool"` messages.
3. Repeat until the LLM gives a final answer (no tool call) or the budget
   runs out.

**Budget & controls** (values from ponai v7.13):

| Setting | Value | Description |
|---|---|---|
| `temperature` | 0.2 | Sampling |
| `max_tokens` | 4096 | Per LLM call (DeepSeek "reasons first", so it must be large) |
| `max_turns` | 20 (default) | Max LLM iterations per task |
| `max_tool_calls` | 40 (default) | Max total tool executions per task |
| Tool output cap | 4000 characters (head 2000 + tail 2000) | So large tool outputs don't flood the context |
| LLM retry | 3x, backoff 2s × attempt | Only for transient errors: rate limit, 429, 500, 502, 503, timeout, overloaded |

**DeepSeek "reasons first":** `content` can be empty while
`reasoning_content` is filled. The agent reads `content` first, then falls
back to `reasoning_content` if `content` is empty — so it doesn't come
home with an empty answer.

**Tool contract** (used by all tools and the agent core):

- Each tool: `def <name>(**kwargs) -> dict` returning a
  JSON-serializable dict with `{"ok": bool, ...}`.
- Errors are returned as `{"ok": False, "error": "..."}` — **never
  raise** (if a tool raises, the agent core converts it to
  `{"ok": False, "error": ...}`).
- Each tool has a `TOOL_SPEC` in OpenAI function-calling format
  (`name`, `description`, `parameters`).

### 2.3 LLM transport (OpenAI-compatible)

All LLM calls use OpenAI-compatible endpoints
(`POST {base_url}/chat/completions`). The file
[`tools/_common.py`](tools/_common.py) provides:

- **`llm_config()`** — reads `LLM_BASE_URL` / `LLM_MODEL` /
  `LLM_API_KEY` from env. Defaults: base URL
  `https://api.packet.ai/v1`, model `nvidia-deepseek-v4-1-flash-nvfp4`.
- **`llm_chat()`** (sync) and **`llm_chat_async()`** (async, for
  parallel calls in `test_inference`).
  - `llm_chat_async` retries transient errors (429, 500, 502, 503,
    504, timeout, connection error) up to 3x with backoff
    2s × attempt + random jitter, so parallel calls hit by the same
    rate limit don't retry at the same moment.
  - Neither ever prints or returns an API key.
- **`http_client()`** — an httpx client that works behind this VM's
  egress proxy. Two gotchas already fixed here (found during
  testing on 6 Dec 2026):
  - Default httpx (`trust_env=True`) crashes because it fails to parse the
    IPv6 `[::1]` entry in `NO_PROXY` (`InvalidURL: Invalid port: ':1]'`).
  - `trust_env=False` alone fails TLS verification, because the egress proxy
    MITMs with its own CA (verification uses the CA bundle from
    `SSL_CERT_FILE`).
  - Fix: explicit proxy + `verify=SSL_CERT_FILE`, and
    httpx `mounts` so localhost targets (`127.0.0.1` / `localhost`)
    **bypass the proxy** (the proxy rejects localhost targets) while other URLs
    still go through the proxy.
  - **All httpx usage in this project must go through this helper.**
- **`estimate_cost_usd()` / `lookup_price()`** — cost estimates from
  the price table (see Chapter 5.4). Models with unknown prices
  are reported as `"unknown"` — never invent a price.
- **Sandbox workspace** — `resolve_workspace()` /
  `resolve_inside()` ensure file/command paths always stay inside
  the project workspace (default `~/workspace/bittensor-assistant`).
  Paths outside the workspace are rejected with a `ValueError`.

### 2.4 Env configuration (summary)

See the full details in [Chapter 10](#10-backend--configuration). In short:
backend LLM is fully controlled via env vars (`LLM_BASE_URL`,
`LLM_MODEL`, `LLM_API_KEY`, `PORT`, `INFERENCE_ENDPOINTS`) — switching
backends needs no code change.

---

## 3. Tool 1 — cek_subnet

**File:** [`tools/cek_subnet.py`](tools/cek_subnet.py)

**Purpose:** get info about a Bittensor subnet by netuid (number) or name. No API key needed — this tool talks directly to the chain.

### 3.1 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `netuid` | integer | One of `netuid`/`name` | Subnet netuid (0, 1, 4, 64, …) |
| `name` | string | One of `netuid`/`name` | Subnet name, searched as a case-insensitive substring (e.g. `"chutes"`, `"apex"`, `"targon"`) |
| `network` | string | No (default `"finney"`) | Bittensor network |

Known names (mapped directly, no scan):
`apex` → 1, `chutes` → 64, `targon` → 4, `redteam` → 61,
`sn1` → 1, `sn64` → 64. Other unknown names are searched via
the fallback (see 3.3).

### 3.2 Main path: Bittensor SDK (direct chain)

The tool uses the official `bittensor` 11.x SDK: `bt.Client` (async) +
`bt.metagraph.fetch` on network `"finney"`, 90-second timeout. Two things
found during testing (6 Dec 2026) and already fixed:

1. `bt.Subtensor` is a **sync** client; `bt.metagraph.fetch` is
   async and needs `bt.Client` (async) with `async with` / `connect`.
   Using Subtensor for an async fetch throws a `TypeError`.
2. The SDK's `websockets` transport reads the proxy from the environment —
   the proxy env variables **must stay set**. Removing them makes the TLS
   handshake fail (going straight to the proxy IP).

**Info returned (SDK path):**

| Field | Content |
|---|---|
| `source` | `"bittensor-sdk"` |
| `netuid`, `name`, `symbol`, `mechid` | Subnet identity |
| `owner_hotkey`, `owner_coldkey` | Subnet owner |
| `n_neurons`, `max_uids` | Neuron count / capacity |
| `tempo`, `block` | Tempo and block number at fetch time |
| `price_tao` | Price (TAO per alpha) |
| `total_alpha` | Total staked alpha (summed from all neurons) |
| `total_stake_tao` | Total stake in TAO |
| `total_emission` | Total emissions (alpha per block) |
| `identity` | Subnet identity (if any) |

Stake/emission values in the SDK are `Balance` objects: the tool uses `.alpha`
for alpha amounts and `.tao` for TAO amounts (calling `float()`
directly on that object fails).

**Live-verified example (6 Dec 2026):** subnet 64 (Chutes) →
256 neurons, block 9,661,045, price 0.05827 TAO/alpha, total alpha
2,725,999, total stake 5,545,011 TAO, emissions 295.2 alpha/block.
Subnet 1 (Apex) → 256 neurons. Name `"targon"` → netuid 4.

### 3.3 Fallback path: taostats.io

If the SDK fails (e.g. the chain can't be reached), the tool falls back to
scraping the public page `taostats.io/subnets/<netuid>` (no key —
the taostats v1 API needs a key, so the HTML page is used).
That page embeds subnet metadata + detailed statistics in its
RSC payload. The subnet list is cached for 10 minutes.

The `source` field in the result shows which path was used
(`"bittensor-sdk"` or `"taostats-html"`).

**Honest fallback limitation:** `n_neurons` is **not available** (the
taostats page doesn't publish it) — that field is `null` on this path.
Fallback results also provide `github_repo`, `subnet_url`,
`subnet_contact`, `description`, `rank`, `registration_timestamp`,
`price_tao_per_alpha`, and `alpha_staked` (if parseable from the
page).

### 3.4 Usage example

```python
from tools.cek_subnet import cek_subnet

cek_subnet(netuid=64)
# {"ok": True, "source": "bittensor-sdk", "netuid": 64, "name": "Chutes",
#  "n_neurons": 256, "price_tao": 0.05827, "total_stake_tao": 5545011, ...}

cek_subnet(name="chutes")   # same, by name
cek_subnet(netuid=1)        # Apex
cek_subnet(netuid=999999)   # {"ok": False, "error": ...} + "sdk_error"
```

---

## 4. Tool 2 — ambil_docs

**File:** [`tools/ambil_docs.py`](tools/ambil_docs.py)

**Purpose:** fetch Bittensor documentation pages
(`docs.bittensor.com` by default, or a specific URL) and
return the title + relevant text excerpts (max ~4000 characters
per result). HTML is cleaned (script/style/nav/footer/header removed)
into readable text.

### 4.1 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `url` | string (or list) | No (default `https://docs.bittensor.com/`) | Docs URL to fetch. **Only allowed hosts:** `docs.bittensor.com`, `bittensor.com`, `www.bittensor.com`. A list in `url` means the same as `urls`. |
| `urls` | array of strings | No | List of URLs to fetch at once (multi-source). |
| `query` | string | No | Keywords: excerpts are centered on the most relevant occurrence. Multi-word queries give relevance ranking (see 4.2). |
| `max_chars` | integer | No (default 4000) | Max excerpt length per result (clamped to 200–20000). |
| `use_cache` | boolean | No (default true) | Use the 10-minute fetch cache. `false` forces a fresh fetch. |

### 4.2 Semantic search / relevance ranking

The query is split into unique terms (lowercase). Each result gets a
**relevance score**:

- **+5** per distinct query term found on the page;
- **+10** per term occurrence in the **title**;
- **+1** per term occurrence in the **text** (capped at 20
  occurrences per term, so one long page doesn't drown out
  the others).

Results are sorted highest score first; each result carries a
`score` field. A 1-term query behaves as before (window from
the first occurrence, 500-character lead-in). A multi-word query picks
the best window — the window containing the most term hits.

### 4.3 Multi-source

The `urls` parameter (list) fetches several pages at once. Each
URL becomes its own entry in `results`; **one failing URL (host
rejected / HTTP 404 / fetch failed) does not fail the others** —
its entry is `ok: False` with its own error. The combined response contains:

- `combined_excerpt` — combined excerpts from all successful URLs;
- `n_ok` / `n_failed` — number of successful / failed URLs;
- `results` — per-URL list (already sorted by score).

If all URLs fail → `ok: False` + combined error. A single URL still
returns the old shape (plus `score` and `cached` fields).

### 4.4 Caching

Successful fetches (HTTP 200) are cached **in-memory for
10 minutes** (`CACHE_TTL_SECONDS = 600`). Repeat requests within the TTL
don't do another HTTP fetch and return `"cached": true`.
Expired entries are re-fetched. Only HTTP 200 responses are
cached. The `clear_docs_cache()` helper empties the cache (used by
tests).

### 4.5 Usage example

```python
from tools.ambil_docs import ambil_docs

ambil_docs(query="subnet")
# {"ok": True, "url": "https://docs.bittensor.com/", "title": "...",
#  "excerpt": "...", "score": 12.0, "cached": False, ...}

ambil_docs(urls=[
    "https://docs.bittensor.com/",
    "https://docs.bittensor.com/subnets",
], query="staking rewards")
# {"ok": True, "results": [...], "combined_excerpt": "...",
#  "n_ok": 2, "n_failed": 0, ...}

ambil_docs(url="https://example.com/")  # host not allowed
# {"ok": False, "error": "URL host 'example.com' not allowed ..."}
```

---

## 5. Tool 3 — test_inference

**File:** [`tools/test_inference.py`](tools/test_inference.py)

**Purpose:** send a prompt to an OpenAI-compatible inference endpoint
and report the answer, latency, tokens, and cost estimate. Has **three modes in one tool** (still 7 tools total, not a new tool).

### 5.1 Mode 1 — single endpoint (default)

`test_inference(prompt=...)` calls the default backend (env
`LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`) and returns:

| Field | Content |
|---|---|
| `ok` | `True` if the call succeeded |
| `answer` | Model answer |
| `latency_ms` | Latency (ms) |
| `model` | Model used |
| `prompt_tokens`, `completion_tokens`, `total_tokens` | Token usage |
| `estimated_cost_usd` | USD cost estimate, or `"unknown"` if the model price is unknown |

Extra parameters: `model` (model override, single mode only),
`max_tokens` (default 4096 — DeepSeek "reasons first", so a
large value is recommended), `temperature` (default 0.2).

### 5.2 Mode 2 — compare (parallel multi-endpoint comparison)

`test_inference(prompt=..., endpoints=[...])` sends the **same**
prompt to all endpoints **at once in parallel** (httpx
`AsyncClient`) and returns a structured comparison:

```python
{
  "ok": True, "mode": "compare", "prompt": "...",
  "results": [
    {"name": "chutes-qwen", "model": "Qwen/Qwen3-32B",
     "base_url": "https://llm.chutes.ai/v1", "ok": True,
     "answer": "...", "answer_truncated": False,
     "latency_ms": 1234, "prompt_tokens": 12,
     "completion_tokens": 45, "total_tokens": 57,
     "estimated_cost_usd": 0.000023},
    {"name": "targon-deepseek", "ok": False,
     "error": "...", "latency_ms": 30000},
  ],
  "fastest": "chutes-qwen",     # lowest latency
  "cheapest": "chutes-qwen",    # lowest known cost
  "summary": "1/2 endpoints ok. Fastest: chutes-qwen. Cheapest: chutes-qwen."
}
```

Compare mode rules:

- **One failing endpoint does not fail the others** — its entry is
  `ok: False` with its own error.
- Answers are capped at **1000 characters** (`ANSWER_CAP_CHARS`) so the
  comparison stays compact (the agent core also caps tool output
  at 4000 characters).
- `fastest` = lowest latency among `ok` results;
  `cheapest` = lowest numeric cost among `ok` results
  (entries with cost `"unknown"` are ignored for `cheapest`).
- If all endpoints fail → `ok: False` + `error: "all endpoints failed"`.

**Per-endpoint format** — an object `{"name"?, "base_url"?, "model"?,
"api_key"?}` or a plain string (treated as a model id). Empty fields
are taken from env `LLM_*`. The display name is derived from `name`, or
`model@host`, or `endpoint-N`.

**The endpoint list can also come from the env var** `INFERENCE_ENDPOINTS`
(JSON list) — so switching to Chutes/Targon later needs no code change.
Priority: `endpoints` parameter → env `INFERENCE_ENDPOINTS` → single
mode (if both are empty).

### 5.3 Mode 3 — smart (smart routing: pick a subnet from LIVE chain data)

`test_inference(prompt=..., mode="smart", candidates=[28, 64, 4, 1],
kriteria="seimbang")` lets bitel pick the best inference subnet
itself — not from a guess, but from **LIVE chain data** per candidate
(`cek_subnet`, called in parallel):

1. **Fetch live data** for each candidate: alpha price (TAO), total stake
   (TAO), neuron count, block — via the existing `cek_subnet`
   (SDK first, taostats fallback). No duplicated chain logic.
2. **Score each subnet (0–100, transparent formula)** — three signals
   min-max normalized across candidates (missing value = neutral 0.5):
   - **cost:** endpoint price USD/1M tokens (input+output) if
     known; otherwise the alpha price (TAO) as a proxy; if
     neither exists = neutral. Cheaper scores higher.
   - **trust:** `log10(total stake TAO + 1)` — log scale
     so stakes that differ by orders of magnitude don't dominate; bigger stake
     scores higher.
   - **capacity:** neuron count; more scores higher.
   - Weights per criterion: `seimbang` (default) = cost 40%, trust 35%,
     capacity 25%; `termurah` = 70/20/10; `terpercaya` = 10/70/20.
   - A single candidate always scores 50.0 (all signals neutral).
3. **Pick the highest-scoring subnet that CAN be called.** The endpoint
   registry (`SUBNET_ENDPOINTS` in `tools/test_inference.py`) records the
   status of each subnet: SayGM (SN28) needs `SAYGM_API_KEY`; Chutes (SN64)
   needs a paid `CHUTES_API_KEY`; Targon (SN4) is **dead** (410 Gone);
   Apex (SN1) has **no inference API**. Keys come from subnet-specific env
   vars; if empty, fallback to `LLM_API_KEY` ONLY if
   `LLM_BASE_URL` has already been swapped to that subnet's base_url (the
   submission-deployment case). Higher-scoring candidates that cannot be called
   are recorded in `skipped` with their reasons — transparent, not silent.
4. **Route the prompt to the chosen subnet endpoint** and return the answer
   + routing info (`selected`, full `ranking` with per-signal scores
   + `cost_source`, `skipped`, `summary`).

Example result (mock):

```python
{
  "ok": True, "mode": "smart", "criteria": "seimbang",
  "ranking": [
    {"netuid": 1, "name": "Apex", "score": 94.7,
     "cost_source": "tao", "callable": False,
     "callable_reason": "Apex (SN1) does not provide an LLM inference API"},
    {"netuid": 64, "name": "Chutes", "score": 91.2,
     "cost_score": 0.779, "trust_score": 1.0, "capacity_score": 1.0,
     "cost_source": "usd", "callable": False,
     "callable_reason": "Chutes has no free tier — needs a paid CHUTES_API_KEY"},
    {"netuid": 28, "name": "SayGM", "score": 33.7, ...,
     "callable": True, ...},
  ],
  "selected": {"netuid": 28, "name": "SayGM", "score": 33.7, ...},
  "skipped": [{"netuid": 1, "name": "Apex", "score": 94.7, ...},
              {"netuid": 64, "name": "Chutes", "score": 91.2, ...}],
  "answer": "...", "latency_ms": 463, "model": "deepseek-v4.1-flash",
  "estimated_cost_usd": 0.000002,
  "summary": "Routed to SayGM (netuid 28, score 33.7, criterion seimbang). 3 higher-scoring candidates skipped (not callable)."
}
```

**Honest rules of smart mode:**

- **Never silently fall back to the dev backend.** If no candidate
  can be called → `ok: False` + ranking + an error naming how to
  enable an endpoint (`SAYGM_API_KEY` / `CHUTES_API_KEY`).
- **api_key never appears in tool results** (not in `ranking`,
  `selected`, or `error`) — the key is only used inside the HTTP
  call and never returned.
- **Default candidates** `[28, 64, 4, 1]` (SayGM, Chutes, Targon, Apex).
  Subnet names work too (`["saygm", "chutes"]` — `KNOWN_SUBNETS`
  in `tools/cek_subnet.py` already covers `saygm`/`sn28`).
- **Slow:** each candidate needs one chain fetch (SDK metagraph can take
  tens of seconds); 4 candidates are fetched in parallel but the total can still be
  ~30 seconds. That's the price of live-data routing — recorded in the result
  via `latency_ms` (inference latency only, not chain fetch).

### 5.4 Retry & resilience

Parallel calls use `llm_chat_async` (
[`tools/_common.py`](tools/_common.py)): transient errors (429, 500,
502, 503, 504, timeout, connection error) are retried up to 3x with
backoff 2s × attempt + jitter. If they still fail, the result is
`{"ok": False}` — **no raise**, so one dead endpoint doesn't
fail the comparison.

### 5.5 Price table

Prices live in [`tools/_common.py`](tools/_common.py)
(`KNOWN_PRICES` + `PRICE_PATTERNS`). Honest rule: models with unknown
prices are reported as `"unknown"` — **never invent a price**. Prices are
**Dec 2026 research prices and can change; re-check before submitting.**

| Model | Input / 1M tokens | Output / 1M tokens | Notes |
|---|---|---|---|
| `nvidia-deepseek-v4-1-flash-nvfp4` | $0 | $0 | DeepSeek packet.ai — free (free tier until 15 Dec 2026) |
| Qwen3 32B (Chutes) | $0.10 | $0.42 | Substring pattern `qwen3-32b` |
| DeepSeek V3.2 (Chutes) | $1.00 | $1.00 | Substring patterns `deepseek-v3.2` / `deepseek-v3` |
| Gemma 4 31B (Chutes) | ~$0.12 | ~$0.37 | Substring pattern `gemma-4-31b` — **price-comparison reference in the table only; DO NOT use as a model** (user order) |

### 5.6 Usage examples

```python
from tools.test_inference import test_inference

# Single mode
test_inference(prompt="What is 2+2? Answer with just the number.",
               max_tokens=512)
# {"ok": True, "answer": "4", "latency_ms": 1890, "model": "...",
#  "total_tokens": 23, "estimated_cost_usd": 0.0}

# Compare mode
test_inference(prompt="Jelaskan apa itu subnet Bittensor dalam 1 kalimat.",
               endpoints=[
                   {"name": "chutes-qwen",
                    "base_url": "https://llm.chutes.ai/v1",
                    "model": "Qwen/Qwen3-32B", "api_key": "..."},
                   {"name": "saygm-deepseek",
                    "base_url": "https://api.saygm.com/v1",
                    "model": "deepseek-v4.1-flash", "api_key": "..."},
               ])
# {"ok": True, "mode": "compare", "results": [...],
#  "fastest": "...", "cheapest": "...", "summary": "..."}

# Smart mode — the router picks a subnet from LIVE chain data
# (needs SAYGM_API_KEY in env, or LLM_* already swapped to SayGM)
test_inference(prompt="Jelaskan apa itu subnet Bittensor dalam 1 kalimat.",
               mode="smart", candidates=[28, 64, 4, 1],
               kriteria="seimbang", max_tokens=512)
# {"ok": True, "mode": "smart", "criteria": "seimbang",
#  "ranking": [{"netuid": 64, "name": "Chutes", "score": 91.2, ...}, ...],
#  "selected": {"netuid": 28, "name": "SayGM", "score": 33.7, ...},
#  "skipped": [{"netuid": 64, "name": "Chutes", "score": 91.2, ...}],
#  "answer": "...", "estimated_cost_usd": 0.000002, ...}
```

### 5.7 Honest limitations

A real Chutes-vs-Targon comparison needs inference access
(signup + key) — until that access exists, the compare path is proven with
a local mock server + the dev DeepSeek endpoint (see
[`tests/test_compare.py`](tests/test_compare.py)). **Don't claim Chutes vs Targon has been
compared before that access is tested.**

Smart mode has the same limitation, plus two notes:

- **Today only SayGM (SN28) can be called for free.** Chutes
  needs a paid key, Targon is dead, Apex has no API — so the router
  practically almost always lands on SayGM and says so in
  `summary`/`skipped`. That's not a router bug; it's a reflection of the access
  available. A second free endpoint is still being sought (see §13).
- **Cost sources can mix in one ranking.** The cost signal uses the
  endpoint USD price when known, otherwise the alpha price
  (TAO) as a proxy — both normalized together. That means
  cost comparisons across rows with different `cost_source` (`usd` vs
  `tao`) are not apples-to-apples (example: Apex with an alpha price of 0.10 TAO can
  score 1.0 on cost above a USD endpoint). The `cost_source` column in each
  ranking row shows which source was used — read it before
  interpreting a score. Routing decisions themselves stay safe: all
  endpoints that CAN be called (SayGM, Chutes) use USD prices,
  so picking among the callable ones is not affected by this distortion.

---

## 6. Tool 4 — verifikasi_output

**File:** [`tools/verifikasi_output.py`](tools/verifikasi_output.py)

**Purpose (security tool — this project's differentiator):** verify model
outputs against **checkable** criteria, with an honest statistical
bound — not just "looks right". Most AI projects don't have this.

### 6.1 Idea (quantum verification pattern)

Borrowed from the Google Quantum AI verification approach: instead of
trusting a single model output, **sample the endpoint n times**, count
how many samples **violate** the criterion, then bound the **true
error rate** with a **Clopper-Pearson upper confidence bound**.

Math: with n samples and k observed errors, the Clopper-Pearson
upper bound at confidence 1 − δ is the smallest p such that
P(X ≤ k | n, p) = δ — i.e. the (1 − δ) quantile of Beta(k+1, n−k).
Implemented from scratch with `math` only (regularized incomplete
beta function, Numerical Recipes `betacf` continued-fraction
expansion) — **no scipy**.

### 6.2 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `check` | object | **Yes** | Criterion (see 6.3). |
| `prompt` | string | Yes, unless `candidate_output` is set | Prompt sampled from the endpoint. |
| `candidate_output` | string | No | One output checked directly (no sampling; n = 1). |
| `n_samples` | integer | No (default 5, max 50) | Number of samples from the endpoint (ignored if `candidate_output` is set). |
| `threshold` | number | No (default 1/16 = 0.0625) | Max allowed effective (upper-bound) error rate. |
| `log2_delta` | number | No (default −10) | log2 of δ for the Clopper-Pearson bound (default −10 → δ = 2⁻¹⁰ ≈ 0.001, 99.9% confidence). |
| `model` | string | No | Model override for sampling. |
| `max_tokens` | integer | No (default 1024) | Max output tokens per sample. |

**Note on `log2_delta`:** −128 (the quantum default) is **wrong** here:
with n=5, k=0, the bound is ≈ 1 − 2^(−128/5) ≈ 1.0 — every check fails
no matter how good the output is. With −10, n=5, k=0 gives a bound of ~0.75 —
still honest (a small sample can't prove a low error rate)
but usable; the bound tightens fast as n grows (n=50, k=0
→ ~0.13).

### 6.3 Criteria (`check.type`)

| Type | Shape | Meaning |
|---|---|---|
| `contains` | `{"type": "contains", "keyword": "..."}` | Output must contain the keyword (case-insensitive). |
| `json_schema` | `{"type": "json_schema", "schema": {...}}` | Output must be valid JSON matching a schema subset: `{"type": "object", "required": [...], "properties": {name: {"type": "string" \| "number" \| "integer" \| "boolean" \| "array" \| "object"}}}`. |
| `equals` | `{"type": "equals", "expected": "..."}` | `output.strip()` must equal `expected` exactly. |

### 6.4 Tamper check (testing the criterion itself)

The same criterion is run against **deliberately corrupted**
output (keyword removed / JSON field dropped / text altered) — and
**must FAIL**. If the corrupted version passes, the criterion itself
is broken and `tamper_test.passed` = `False`. This prevents
overly weak criteria (e.g. a keyword that's always present) from giving
a false sense of safety.

### 6.5 Output & when `pass` = True

```python
{
  "ok": True,
  "n_samples": 5, "errors": 0,
  "value_errors": [],
  "empirical_error_rate": 0.0,          # k / n (observed)
  "effective_error_rate": 0.75,         # Clopper-Pearson upper bound
  "threshold": 0.0625, "log2_delta": -10, "delta": 0.0009765625,
  "pass": False,                        # upper bound <= threshold?
  "tamper_test": {"passed": True,
                  "detail": "tampered output correctly flagged: ..."},
  "note": "effective_error_rate is the Clopper-Pearson upper bound ..."
}
```

**`pass` = True only when `effective_error_rate <= threshold`.**
With small n, the bound stays high even with 0 observed errors — that's honest,
not a bug (a small sample can't prove a low error rate).
To pass the 1/16 threshold, a large enough n with 0 errors is needed
(e.g. n=50, k=0 → bound ~0.13 — still above 1/16; an even larger n
is required).

### 6.6 Usage example

```python
from tools.verifikasi_output import verifikasi_output

# Check one output directly (no sampling, n=1)
verifikasi_output(
    candidate_output='{"answer": 4, "unit": "count"}',
    check={"type": "json_schema", "schema": {
        "type": "object", "required": ["answer"],
        "properties": {"answer": {"type": "integer"}}}},
    threshold=1/16)
# {"ok": True, "n_samples": 1, "errors": 0, ...,
#  "effective_error_rate": 0.999, "pass": False, ...}
# (n=1 can't prove anything — bound ~1.0, honest.)

# Sample the endpoint 3x, exact-match criterion
verifikasi_output(
    prompt="Reply with exactly the word YES and nothing else.",
    check={"type": "equals", "expected": "YES"},
    n_samples=3, max_tokens=256)
```

---

## 7. Tool 5 — cek_atestasi

**File:** [`tools/cek_atestasi.py`](tools/cek_atestasi.py) +
[`tools/_tdx.py`](tools/_tdx.py) + root CA in
[`tools/_tdx_roots/intel_sgx_root_ca.pem`](tools/_tdx_roots/intel_sgx_root_ca.pem)

**Purpose:** verify an inference endpoint's TEE attestation claim
**cryptographically and for real** — not just "the endpoint says
it uses a TEE". This tool verifies Intel TDX quotes (DCAP, ECDSA P-256)
as they are.

### 7.1 Honesty rules (strict)

**`verified` = True ONLY when the entire check chain passes, including
TCB status + revocation (needs collateral from Intel PCS).** If
collateral can't be fetched, or there is no quote at all, the tool
reports exactly what was checked and `verified` stays `False`. This
tool **never** claims verification without evidence.

### 7.2 What is verified (check chain)

Implemented in `verify_quote()` ([`tools/_tdx.py`](tools/_tdx.py)):

| Check | Meaning |
|---|---|
| `format` | Valid quote structure: quote v4/v5, attestation-key type 2 (ECDSA-256), TEE type 0x81 (TDX). |
| `pck_chain` | PCK certificate chain leads to the pinned Intel SGX Root CA (PEM bundled in `tools/_tdx_roots/`). |
| `qe_signature` | QE report signed by the PCK key. |
| `qe_binding` | QE report REPORTDATA commits to the attestation key (SHA-256 of attestation key + QE auth data; second 32 bytes must be zero). |
| `signature` | Quote header + TD report signed by the attestation key (ECDSA P-256). |
| `debug_off` | The `TD_ATTRIBUTES.DEBUG` bit is **off** (debug quotes are rejected). |
| `collateral_signatures` | TCB info + QE identity signed by Intel's TCB signing key (signed JSON documents from Intel PCS). |
| `collateral_fresh` | Collateral still fresh (`nextUpdate` of TCB info + QE identity not yet passed). |
| `not_revoked` | PCK certificate not in the PCK CRL (CRL signed by its issuing CA). |
| `pck_extension` | SGX PCK extensions parse (FMSPC, TCB). |
| `fmspc` | FMSPC + PCE id in TCB info match the PCK. |
| `qe_identity` | QE identity (MRSIGNER, ISVPRODID, MISCSELECT, ATTRIBUTES) matches Intel's QE identity, and the QE TCB status is acceptable. |
| `tcb_status` | Platform + TDX module TCB status is acceptable (with advisories if any). |
| `collateral` | Collateral available (if not, TCB + revocation can't be checked and `verified` stays False). |
| `report_data` | (If `expected_report_data` is set) quote REPORTDATA equals the expected value. |
| `measurements` | (If `expected_mrtd` / `expected_rtmr0..3` are set) MRTD / RTMR0–3 match one of the expected measurement sets. |

Collateral is fetched **live from Intel PCS**
(`https://api.trustedservices.intel.com/sgx/certification/v4`):
TCB info, QE identity, and PCK CRL — based on the quote platform's
FMSPC. PCS document signatures are verified against the pinned root.

### 7.3 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `quote` | string | One of `quote`/`attestation_url`/`endpoint` | TDX quote bytes as base64 (or hex). |
| `attestation_url` | string | One of | URL of a quote/report document — fetched then verified. |
| `endpoint` | string | One of | Provider/endpoint base URL — its TEE claims are probed (fallback, see 7.4). |
| `expected_mrtd` | string (hex, 96 chars) | No | Expected MRTD. |
| `expected_rtmr0` … `expected_rtmr3` | string (hex) | No | Expected RTMR0–3. |
| `expected_report_data` | string (hex, max 128 chars) | No | Expected REPORTDATA. |
| `expected_tee` | string | No (default `"TDX"`) | Expected TEE type (`TDX`, `SGX`, `SEV-SNP`). |
| `fetch_collateral` | boolean | No (default true) | Fetch TCB info / QE identity / CRL from Intel PCS. |
| `collateral` | object | No | Previously fetched Intel PCS collateral (for tests / cache) — contains `tcb_info`, signature, issuer chain, CRL. |
| `trusted_root_pem` | string (PEM) | No | Replacement trust anchor for the pinned Intel root — **tests only**. |

### 7.4 Fallback path (no quote)

With no quote at all (only an endpoint URL), the tool
**only probes** the endpoint: GET root + common paths
(`/attestation`, `/v1/attestation`, `/tee`,
`/.well-known/attestation`, `/health`, `/v1/models`) and searches
for TEE keywords (`tdx`, `sgx`, `sev`, `tee`, `attestation`,
`confidential`, `enclave`, `trust domain`) in the responses.

This path can **only say** "the endpoint claims TEE" or
"the document looks plausible" — **never "verified"**.
`verified` stays `False` and the `unverified_items` list explains
what was not checked (signature chain, measurements, revocation).

If `attestation_url` returns a document that isn't a decodable quote, only the
**structure** of the document is validated (JSON
+ TEE/quote fields, or a base64 blob + header bytes) — again without
cryptographic verification.

### 7.5 Usage example

```python
from tools.cek_atestasi import cek_atestasi

# Verify a quote directly (base64/hex)
cek_atestasi(quote="<base64-quote>", expected_mrtd="<hex-96-char>")
# {"ok": True, "verified": True/False, "tee_type": "TDX",
#  "quote_version": 4, "fmspc": "...", "tcb_status": "UpToDate",
#  "qe_status": "UpToDate", "checks": [...],
#  "verified_items": [...], "unverified_items": [...], ...}

# Fetch a quote from a URL then verify it
cek_atestasi(attestation_url="https://provider.example/attestation")

# Only probe claims (no quote) — verified always False
cek_atestasi(endpoint="https://llm.chutes.ai")
# {"ok": True, "verified": False, "tee_claimed": True/False,
#  "evidence": [...], "notes": "No quote available, so only ..."}
```

### 7.6 Honest limitations

1. **The Root CA CRL is not provided by Intel PCS** — so the
   intermediate CA revocation sub-check is skipped (noted in the result).
   **PCK leaf revocation is still checked** via the PCK CRL.
2. **Full quote verification needs a REAL provider quote** (e.g.
   Chutes/Targon) — until a real quote is available, the quote path
   is proven with synthetic quotes + real PCS collateral (see
   [`tests/test_tdx.py`](tests/test_tdx.py)).
3. Without a quote, the tool can only probe claims — `verified` stays
   False.

---

## 8. Tool 6 — edit_file

**File:** [`tools/edit_file.py`](tools/edit_file.py)

**Purpose:** edit text files inside the project workspace (read/write).
Adapted from the ponai v7.13 workspace tool, with extra safety
and three bitel enhancements (diff preview, rollback, syntax validation).

### 8.1 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `filepath` (alias `path`) | string | Yes | File path, relative to the workspace or absolute inside it. |
| `old_string` | string | No | Text to replace. Empty string = create a new file with `new_string`. |
| `new_string` | string | Yes (except when `rollback=True`) | Replacement text / file content when creating. |
| `workspace` | string | No (default `~/workspace/bittensor-assistant`) | Workspace root. |
| `preview_only` (alias `dry_run`) | boolean | No | `True` = don't write anything, return only the diff (see 8.3). |
| `rollback` | boolean | No | `True` = restore the file from the newest `.bak` backup, not edit (see 8.4). |

### 8.2 Three-level matching + idempotency

Replacement is searched in 3 levels: **exact** (verbatim) → then
**whitespace-insensitive** (per line, spaces ignored) → then
**regex** (first replacement only). One edit per call.

**Idempotency:** if `old_string` is not found but `new_string`
already exists in the file, the tool reports success with strategy
`"already-applied"` — the model must not repeat the same edit.

**Creating a file:** if the file doesn't exist and `old_string` is empty, the file
is created containing `new_string` (parent directories are created if needed).
If the file doesn't exist and `old_string` is set → error.

**Sandbox (security):** the target path must resolve inside the workspace.
Absolute paths outside the workspace and `..` escapes are **rejected**.

### 8.3 Diff preview

Every successful edit (and every preview) returns a **real unified
diff** (`difflib.unified_diff`, header `--- a/<name>` /
`+++ b/<name>` + `-`/`+` lines) in the `diff` field. The
`preview_only=True` parameter (alias `dry_run=True`) returns the diff **without
writing anything to disk** (`"preview_only": true`).

### 8.4 Rollback

Before every write, the old content is saved to a backup
`<name>.bak` next to the target file (always inside the workspace, since
it's in the same directory as the target). Usage:

- `edit_file(..., rollback=True)` — restore the file from the newest
  backup (no `new_string` needed).
- The `rollback_file(filepath, workspace=...)` function exposed
  directly — returns `{"ok": ..., "strategy": "rollback",
  "backup": ..., "diff": ...}`.

Without a backup → `ok: False` with a clear error. `.bak` files
are excluded in `.gitignore` (not committed to the repo).

### 8.5 Syntax validation

After writing a `.py` file, its content is checked with `compile()`. If the
syntax is broken, the write is **automatically rolled back** to the previous
content (a newly created file is **deleted** immediately) and the call
returns `ok: False` + `rolled_back: True` + an error naming
"syntax" and the **line number**. Non-`.py` files are not checked.

### 8.6 Usage example

```python
from tools.edit_file import edit_file, rollback_file

# See the diff first without writing
edit_file(filepath="notes.txt", old_string="lama", new_string="baru",
          preview_only=True)
# {"ok": True, "strategy": "exact", "occurrences": 1,
#  "diff": "--- a/notes.txt\n+++ b/notes.txt\n-...lama\n+...baru\n",
#  "preview_only": True, ...}

# Write for real
edit_file(filepath="notes.txt", old_string="lama", new_string="baru")
# {"ok": True, "strategy": "exact", "occurrences": 1, "diff": "..."}

# Same edit again -> already applied (not an error)
edit_file(filepath="notes.txt", old_string="lama", new_string="baru")
# {"ok": True, "strategy": "already-applied", ...}

# Create a new file
edit_file(filepath="baru.py", old_string="", new_string="x = 1\n")

# Restore the previous content
edit_file(filepath="notes.txt", rollback=True)
# or: rollback_file(filepath="notes.txt")
# {"ok": True, "strategy": "rollback", "backup": ".../notes.txt.bak", ...}

# Edit a .py file with broken syntax -> automatic rollback
edit_file(filepath="a.py", old_string="x = 1", new_string="x = (")
# {"ok": False, "error": "syntax error in a.py line 1: ...",
#  "rolled_back": True, ...}
```

---

## 9. Tool 7 — run_command

**File:** [`tools/run_command.py`](tools/run_command.py)

**Purpose:** run shell commands inside the project workspace and
return stdout/stderr + exit code — with safety limits and
**automatic error diagnosis** when a command fails.

### 9.1 Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `command` | string | Yes | Shell command to run. |
| `timeout` | integer | No (default 30, max 300) | Timeout in seconds. |
| `workspace` | string | No (default `~/workspace/bittensor-assistant`) | Working directory (cwd) for the command. |

### 9.2 Rules & limits

- Runs inside the workspace (`cwd` = workspace).
- Output is combined (stdout + stderr) and capped at **5000 characters**.
- Clearly destructive commands are **blocked before execution**:
  `rm -rf /`, `rm --no-preserve-root`, `mkfs`, `dd` to a device,
  redirect to a block device (`> /dev/sd*`), fork bomb, `chmod`/`chown`
  on `/`, `shutdown`/`reboot`/`poweroff`/`halt`, `init 0/6`,
  `curl | sh`, `wget | sh`.
- A shell is used (needed for pipes/grep), but only after
  passing the blocklist.

### 9.3 Automatic error diagnosis

When a command fails (non-zero exit code), the result also contains a
`diagnosis: {category, likely_cause, suggestion}` field. Diagnosis uses the
**FULL output** (before the 5000-character cap) so error patterns
at the end of the output aren't lost. Diagnosis messages are in Indonesian.

| Category | Trigger | Suggestion |
|---|---|---|
| `command-not-found` | Exit 127 / "command not found" | Check the command spelling/name, check installation and PATH (`which` / `command -v`), install the package if not yet installed. |
| `module-not-found` | `ModuleNotFoundError` / `ImportError` | Install the module in the project venv (`.venv/bin/pip install <module>`); make sure the Python/venv used is the same one where the module is installed. |
| `permission-denied` | "Permission denied" | Check permissions/ownership (`ls -l`); grant execute permission (`chmod +x`) if it's a script file. |
| `syntax-error` | `SyntaxError` (with file + line number from the traceback) | Check the Python syntax in that file/line (brackets/quotes/indentation); fix it then run again. |
| `file-not-found` | `FileNotFoundError` / "No such file or directory" | Check the file or directory path/spelling (`ls <directory>`); make sure the file has been created or the path is correct relative to the workspace. |
| `timeout` | Command didn't finish within the timeout | Raise the timeout (max 300 seconds), or check whether the command is waiting for input / stuck / too slow. |
| `unknown` | No pattern matched | The last error line is used as the cause; check the full output and exit code, try running manually. |

The success path does **not** get a `diagnosis` field. The timeout path
returns a `timeout`-category diagnosis directly (without waiting for
output).

### 9.4 Usage example

```python
from tools.run_command import run_command

run_command(command="echo hello && pwd")
# {"ok": True, "returncode": 0, "output": "hello\n.../bittensor-assistant\n",
#  "truncated": False, "error": ""}

run_command(command="python3 -c 'import modul_tak_ada'")
# {"ok": False, "returncode": 1, "output": "...ModuleNotFoundError...",
#  "diagnosis": {"category": "module-not-found",
#                "likely_cause": "modul Python belum terinstal (modul: modul_tak_ada)",
#                "suggestion": "Instal modulnya di venv proyek: ..."}}

run_command(command="rm -rf /")
# {"ok": False, "error": "blocked destructive command (rm -rf on /)"}

run_command(command="sleep 2", timeout=1)
# {"ok": False, "error": "command timed out after 1s",
#  "diagnosis": {"category": "timeout", ...}}
```

---

## 10. Backend & configuration

### 10.1 Environment variables

All backend configuration goes through env vars — switching backends needs
no code change. Example file: [`.env.example`](.env.example) (copy to
`.env`, then fill in). The server loads `.env` with a minimal loader
(`KEY=VALUE`, no `python-dotenv` dependency) and **does not override**
env vars that are already set.

| Variable | Default (dev) | Description |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8767/v1` | OpenAI-compatible LLM backend base URL. Direct: `https://api.packet.ai/v1`. |
| `LLM_MODEL` | `nvidia-deepseek-v4-1-flash-nvfp4` | Backend model. |
| `LLM_API_KEY` | `proxy` (placeholder) | Must be set — `tools` reject an empty key. For the local proxy a placeholder is fine (the proxy ignores the key); a direct URL needs a real key. **Never write a real key into a committed file, and never print a key to the log.** |
| `PORT` | `8000` | Web server port. |
| `INFERENCE_ENDPOINTS` | (empty) | JSON list of endpoints for `test_inference` compare mode (see Chapter 5.2). Empty fields are taken from `LLM_*`. |

### 10.2 Dev backend: DeepSeek via packet.ai proxy

The dev backend is **packet.ai DeepSeek V4.1 Flash** via the local proxy
`http://127.0.0.1:8767/v1` (the proxy handles auth to `api.packet.ai`,
so `LLM_API_KEY` can be the placeholder `"proxy"`). The DeepSeek model
"reasons first": large `max_tokens` (4096) and the agent reads
`reasoning_content` if `content` is empty.

**Proxy 8767 dies on every VM restart** — restart it before
running the server (the documented restart command uses
`setsid nohup` so it doesn't die when the exec session ends). If the
proxy is down, `/api/chat` returns a clear error message (not a
silent crash).

**The DeepSeek free tier rate-limits** when called in rapid succession. The agent
core already retries 3x + backoff; if it still fails, the server shows a
friendly "try again in a moment" message and the user can try again after
~1 minute. The packet.ai free tier ends **15 Dec 2026** — after that
the dev backend needs to be replaced (see 10.3).

### 10.3 Backend swap before submission: SayGM (subnet 28)

Before the hackathon submission, the backend is swapped to **Bittensor
inference** (what Track 3 judges) — just change 3 env vars, no code change:

```bash
LLM_BASE_URL=https://api.saygm.com/v1 \
LLM_MODEL=deepseek-v4.1-flash \
LLM_API_KEY=<SayGM key> \
.venv/bin/python web/server.py
```

SayGM is Bittensor subnet **SN28** — an OpenAI-compatible LLM gateway
(`https://api.saygm.com/v1`). Eligible new accounts get **$1 free credit**
to try any model, **no card** (card top-up min $5; crypto USDC/TAO/Alpha top-up
min $0.01). This project's SayGM configuration is stored in the file
**`.env.saygm`** (next to `.env`, **not committed to the repo** —
see `.gitignore`). That file contains `LLM_BASE_URL`,
`LLM_MODEL`, and `LLM_API_KEY` for SayGM; **its values are not
written in this document**.

**Swap plan (user-approved):** dev stays on DeepSeek; swap to SayGM
+ test **before submitting**. The $1 credit is used **sparingly** (swap testing +
demo video only, ~50–100 interactions) and the rest is saved so the judges
can try the product after submission. If the $1 runs out, the API stops
(prepaid, no auto-charge). Estimate: $1 ≈ 500–1,800 agent
interactions at SayGM's DeepSeek prices ($0.08 input / $0.32 output per
1M tokens).

**The exact model ID in the SayGM API is VERIFIED — `deepseek-v4.1-flash`** (confirmed by live calls on 6 Dec 2026: the smart routing test and its retry both returned answers with this model ID; see §12.2).

Other OpenAI-compatible backends (`/chat/completions`) can also be
used — including Chutes (`https://llm.chutes.ai/v1`, **no free
tier**: pay-per-token, no minimum, no card) and other Bittensor subnet
endpoints. Targon is **no longer a per-token inference option**
(now GPU rental; `https://api.targon.com/v1` is
dead, HTTP 410). Multi-endpoint comparison can be tested at once via
`INFERENCE_ENDPOINTS` (Chapter 5.2).

### 10.4 Running the server

```bash
cd ~/workspace/bittensor-assistant
.venv/bin/python web/server.py
# then open http://localhost:8000
```

Or with uvicorn directly:

```bash
.venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8000
```

The server is not left running after use (turn it off when
not needed).

---

## 11. Web UI

### 11.1 How to run it

See Chapter 10.4. Open `http://localhost:8000` in a phone/laptop browser.
Single-file chat playground, responsive, phone-friendly.

Example questions to try:

- "What is subnet 64 (Chutes) in Bittensor?"
- "Which subnet is good for text inference?"
- "Test inference: answer 2+2"

Answers show the tool chips used (green = success, red =
failure). If the backend is rate limited, a friendly "try again
in a moment" message appears.

### 11.2 Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Chat playground page ([`web/index.html`](web/index.html)). |
| `/api/health` | GET | Status, model, `base_url` (without key), whether the backend is reachable (`backend_reachable`), and the tool list. |
| `/api/chat` | POST | Body `{"message": "..."}` (1–4000 characters). Runs the agent with the Bittensor system prompt + 7 tools; returns `{"answer", "tool_calls", "turns", "error"}`. A sync def (not async) so `run_agent_sync` using `asyncio.run()` is safe in FastAPI's threadpool. |
| `/logo.png` | GET | bitel logo ([`assets/bitel-logo.png`](assets/bitel-logo.png)), used in the Web UI header + favicon. |

`GET /api/health` checks the backend with `GET {base_url}/models`
(3-second timeout). A failing `POST /api/chat` returns a friendly
error message in Indonesian (rate limit → "try again in a moment";
backend unreachable → check proxy / env).

### 11.3 Visual identity (different from Pena)

The Web UI was polished with the motion-design skill (ui-ux-pro-max +
frontend-design + GSAP) — the **same skill** as the Pena landing page,
but with a **different visual identity** (user order: "don't make it the same,
make it different" — colors and look too):

| Aspect | bitel (this Web UI) | Pena (landing page, comparison) |
|---|---|---|
| Palette | Dark charcoal-indigo `#0d0e1a` / `#171829` + **violet `#7c6cff`** (primary) + **amber `#f5a524`** (accent: Send button, BITTENSOR TOOL pill, glow) | Lime/ink, bright landing |
| Typography | Uppercase monospace + letter-spacing for titles/meta/labels/chips (terminal/dev-tool feel); body system-ui | Different |
| Structure | Developer tool playground (header + health + log + composer) — not a landing page layout/sections | Landing page |

Success = emerald, failure = rose (functional semantics only).
52px rounded logo with a violet ring in the header.

### 11.4 Animation (inline GSAP, no CDN)

- **GSAP 3.15.1 bundled inline** (73,357 bytes, from `npm pack
  gsap@3`, pasted whole into `<script>`) — **no CDN at all**
  (CDNs are blocked on the user's phone; grep of the served HTML = 0 external
  references, except local `/logo.png`).
- Corporate/Premium archetype, signature easing
  `cubic-bezier(0.2,0,0,1)`, quick 120ms / standard 250ms /
  slow 450ms durations. Header/message/composer entrances with stagger, tool
  chip micro-cascade 40ms, error shake 350ms, three motion layers
  (primary + secondary + ambient glow drift + dot pulse).
- **CSS fallback** `@keyframes` under `html.no-gsap` +
  `prefers-reduced-motion` disables animation.

### 11.5 System prompt

[`web/system_prompt.md`](web/system_prompt.md) (English):
the agent is an AI assistant for Bittensor developers; use tools
whenever an answer needs real data; answer briefly and clearly; if
unsure, say so; **never claim verification /
attestation that a tool didn't perform**; don't mention Gemma or
other models not used by this project; answer in the user's language
(default English). If the server can't find that file,
a fallback prompt with the same content is used (in
[`web/server.py`](web/server.py)).

---

## 12. Testing

All tests are **standalone scripts** — run them directly with the
project venv (no pytest needed; pytest is not installed in the venv).
Exit code 0 = all PASS.

```bash
cd ~/workspace/bittensor-assistant
.venv/bin/python tests/test_agent_core.py
.venv/bin/python tests/test_tools.py
.venv/bin/python tests/test_compare.py
.venv/bin/python tests/test_smart_routing.py
.venv/bin/python tests/test_tdx.py
.venv/bin/python tests/test_e2e.py
.venv/bin/python tests/test_edit_file_enhanced.py
.venv/bin/python tests/test_run_command_diagnosis.py
.venv/bin/python tests/test_ambil_docs_enhanced.py
```

### 12.1 Expected results (verified 6 Dec 2026)

| Test file | Result | What is checked |
|---|---|---|
| `tests/test_tools.py` | **9/9 PASS** | 7 tools (cek_subnet, ambil_docs, test_inference, verifikasi_output, cek_atestasi, edit_file, run_command) + live tamper test |
| `tests/test_tdx.py` | **12/12 PASS** | TDX verifier: valid quote → True (13 checks); tampered body/QE → fail; wrong root → fail; DEBUG on → rejected; wrong MRTD → rejected; revoked PCK → rejected; stale collateral → rejected; no collateral → honest False; garbage quote → rejected; real PCS collateral → passes |
| `tests/test_compare.py` | **7/7 PASS** | Multi-endpoint comparison: parallel (2 mock requests arriving 0.000s apart), live 2/2 parallel DeepSeek calls succeed, one failing endpoint doesn't fail the others |
| `tests/test_smart_routing.py` | **9/9 PASS** | Smart routing: balanced score (Chutes 97.0 > Targon ~40.2 > SayGM 40.0), termurah/terpercaya presets, missing data (single = 50.0), candidate resolution, callability (key + swap fallback + dead/no-api), mock end-to-end (SayGM selected, 3 higher-scoring ones skipped with reasons, no api_key in results), honest no-callable failure, error mode/criteria, live ONE SayGM call (answer `YES`, cost $0.000002) |
| `tests/test_agent_core.py` | **SELF-TEST PASS** | Agent core: tool call + answer |
| `tests/test_e2e.py` | **5/5 PASS** | End-to-end: agent answers about subnet 64, `test_inference` "What is 2+2?", `verifikasi_output` contains criterion, server `GET /api/health` + `POST /api/chat` |
| `tests/test_edit_file_enhanced.py` | **6/6 PASS** | Diff preview, diff preview create, rollback, syntax error rollback, valid .py edit, non-.py without syntax check |
| `tests/test_run_command_diagnosis.py` | **9/9 PASS** | Diagnosis: command-not-found, module-not-found, permission-denied, syntax-error (2), file-not-found, fallback unknown, backward-compat success/block/timeout, tool-spec mentions diagnosis |
| `tests/test_ambil_docs_enhanced.py` | **7/7 PASS** | Ranking score, ranking excerpt, multi-source success, multi-source partial failure, caching, backward compat, live (optional) |

**Total: 64 checks, 0 FAIL** (9 + 12 + 7 + 9 + 5 + 6 + 9 + 7),
plus the agent core self-test. Verified 6 Dec 2026.

### 12.2 Notes on the tests

- `test_e2e.py` needs a live backend (proxy + DeepSeek). There are pauses
  between LLM calls and one retry after 60 seconds if
  rate limited.
- On one run, `test_tools.py` was briefly 7/9 because `test_inference`
  + `verifikasi_output` (live sampling) hit **HTTP 429 rate limit**
  from the DeepSeek free tier — **not a regression** (no code change
  touched them). After a 60-second pause, retry → 9/9 PASS.
- The live `ambil_docs` test is optional: if offline, that
  test skips gracefully (still PASS).
- The TDX test uses **synthetic** quotes (made for testing) +
  **real** PCS collateral signatures (live from Intel PCS).
- Live tests need the dev env (`LLM_BASE_URL=http://127.0.0.1:8767/v1`,
  `LLM_MODEL=nvidia-deepseek-v4-1-flash-nvfp4`, `LLM_API_KEY=proxy`) —
  without that env, the live `test_inference` / `verifikasi_output`
  tests fail with "LLM_API_KEY not set" (not a regression).
- The live smart routing test uses **ONE** short call to SayGM
  (measured cost $0.000002) — the key is read from `.env.saygm` inside
  the test process and never printed; if the file is missing, the live
  test is skipped gracefully (still PASS). **Retry on 6 Dec 2026
  ~16:13 WIB (user-approved "Hajar ulang") — PASS again:**
  answer `YES`, cost $0.000002, latency 7,173 ms. The earlier verification
  run failed once with a 120-second read timeout to
  api.saygm.com — a flaky endpoint, not a code bug (the router had
  correctly picked SayGM at the time).

---

## 13. Security & honest limitations

### 13.1 Security

- **Workspace sandbox:** `edit_file` and `run_command` may only
  operate inside the project workspace (default
  `~/workspace/bittensor-assistant`). Paths outside the workspace
  are rejected; `..` escapes are rejected.
- **`run_command` blocklist:** clearly destructive commands are
  blocked before execution (see Chapter 9.2).
- **API keys are never printed** to logs or returned in tool
  results. The `.env` and `.env.saygm` files (which contain keys) are **not committed to
  the repo** (see `.gitignore`).
- **Pinned Root CA:** the TDX verifier uses the Intel SGX Root CA
  pinned by fingerprint (PEM bundled in `tools/_tdx_roots/`).
  `trusted_root_pem` (root override) is tests-only.
- **`cek_atestasi` never claims verification without evidence**
  (see Chapter 7.1). Without a quote, `verified` is always False.
- **`verifikasi_output` never claims a pass without a bound
  meeting the threshold** (see Chapter 6.5). A small sample can't
  prove a low error rate — the bound is honestly high.

### 13.2 Honest limitations (not yet possible / needs verification)

1. **`cek_subnet` fallback does not provide `n_neurons`**
   (the taostats page doesn't publish it). The SDK path
   provides that field.
2. **`cek_atestasi`: the Root CA CRL is not provided by Intel PCS** —
   the intermediate CA revocation sub-check is skipped (noted in the result).
   PCK leaf revocation is still checked via the PCK CRL. Full quote
   verification needs a REAL provider quote (Chutes/Targon) — until a real
   quote is available, the quote path is proven with synthetic quotes +
   real PCS collateral.
3. **A real Chutes-vs-Targon comparison has not been tested yet**
   (needs inference access: signup + key). The compare path is proven
   with a local mock server + the dev DeepSeek endpoint. Don't claim
   Chutes vs Targon has been compared before that access is tested.
4. **Inference prices are Dec 2026 research prices and can change**
   — re-check before submitting. Models with unknown prices
   are reported as `"unknown"`.
5. **DeepSeek free tier rate-limits** when called in rapid succession (HTTP
   429). The agent core retries 3x; the server shows a friendly message. The packet.ai free
   tier ends **15 Dec 2026**.
6. **The model ID in the SayGM API is VERIFIED** — `deepseek-v4.1-flash`
   was used and answered correctly in the local Vercel-prep test
   (6 Dec 2026) and in the live smart routing test (`tests/test_smart_routing.py`,
   answer `YES`, cost $0.000002). SayGM prices in the table
   (`tools/_common.py`): input $0.08 / output $0.32 per 1M tokens
   (research from saygm.com/pricing, Dec 2026).
7. **Bittensor inference costs postponed** by the user — no payment
   integration / on-chain TAO cost estimate yet.
8. **httpx default is broken on this VM** — all httpx usage must
   go through `tools._common.http_client()` (see Chapter 2.3).
9. **No Gemma / Google / Kaggle** in this project. The dev backend
   is packet.ai DeepSeek via the local proxy; if the proxy is down,
   the backend returns a clear error.
10. **The specific Track 2 / Track 3 judging criteria** (HackQuest Judging
    page) have not been checked in detail.
11. **Smart routing: only SayGM (SN28) can be called for free
    today.** Chutes needs a paid key, Targon is dead, Apex has no
    API — the router practically always lands on SayGM. A second free
    inference endpoint (another subnet) is still being sought; if one is found,
    register it in `SUBNET_ENDPOINTS` (`tools/test_inference.py`) and
    the router can use it immediately without changing the scoring logic. Also,
    cost sources can mix (`usd` vs `tao`) in one ranking — check the `cost_source` column (Chapter 5.7).

---

## 14. Repository structure

```
bittensor-assistant/
├── README.md                  # Project summary (start here)
├── DOCS.md                    # Detailed documentation (this file)
├── requirements.txt           # litellm, httpx, fastapi, uvicorn,
│                              # cryptography, bittensor
├── .env.example               # Env var template (no real keys)
├── .gitignore                 # .env, .env.saygm, .venv/, __pycache__/,
│                              # *.bak, *.pyc, .DS_Store
├── agent/
│   ├── __init__.py
│   └── agent_core.py          # Single-agent loop + function calling
├── tools/
│   ├── __init__.py            # TOOLS registry (7 tools)
│   ├── _common.py             # http_client, llm_chat, price table, sandbox
│   ├── _tdx.py                # TDX quote parser + verifier
│   ├── _tdx_roots/
│   │   └── intel_sgx_root_ca.pem  # Intel SGX Root CA (pinned)
│   ├── cek_subnet.py          # Subnet info (SDK + taostats fallback)
│   ├── ambil_docs.py          # Docs + ranking + multi-source + cache
│   ├── test_inference.py      # Single + parallel multi-endpoint compare
│   ├── verifikasi_output.py   # Clopper-Pearson + tamper check
│   ├── cek_atestasi.py        # Real TDX quote verification
│   ├── edit_file.py           # Diff preview + rollback + syntax validation
│   └── run_command.py         # Shell + automatic error diagnosis
├── web/
│   ├── server.py              # FastAPI: /, /api/health, /api/chat, /logo.png
│   ├── index.html             # Chat playground (inline GSAP, no CDN)
│   └── system_prompt.md       # Agent system prompt (Indonesian)
├── assets/
│   └── bitel-logo.png         # Logo: white letter B, black background, 1600×1600
└── tests/
    ├── test_agent_core.py     # Agent core self-test
    ├── test_tools.py          # Test 7 tools (9 tests)
    ├── test_tdx.py            # Test TDX verifier (12 tests)
    ├── test_compare.py        # Test multi-endpoint comparison (7 tests)
    ├── test_e2e.py            # End-to-end (5 tests)
    ├── test_edit_file_enhanced.py    # Test edit_file (6 tests)
    ├── test_run_command_diagnosis.py # Test diagnosis (9 tests)
    └── test_ambil_docs_enhanced.py  # Test ambil_docs (7 tests)
```

Files **not committed to the repo** (in `.gitignore`): `.env`,
`.env.saygm` (contains API keys), `.venv/`, `__pycache__/`, `*.bak`
(`edit_file` rollback backups), `*.pyc`, `.DS_Store`.

---

*bitel — Bittensor Tool. Built for the Bittensor Global Hackathon
(Track 3 — Build with Subnets, Track 2 — Tools). Submission deadline:
12 January 2027.*
