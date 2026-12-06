# bitel — Bittensor Tool

**bitel** is an AI assistant for Bittensor developers: answer questions about subnets, help
pick models/subnets, test inference, and verify model outputs.

This project was built for the **Bittensor Global Hackathon** (submission deadline
12 January 2027). Target track: **Track 3 — Build with Subnets**
(primary) and **Track 2 — Tools** in one project; it will be submitted under one
track (recommendation: Track 3).

This project is **new**, not a port of another project.

## The problem it solves

Bittensor developers who want to use inference subnets face 4 things:

1. **Which subnet is good?** Dozens of inference subnets are active, but there is no quick way to compare output quality, latency, and price — developers have to try them one by one, manually.
2. **Can the output be trusted?** One good answer does not mean consistency. Developers don't know how much a subnet's output can be relied on.
3. **Is the TEE real?** Trusted Execution Environment (Intel TDX) claims have no easy way to be verified independently.
4. **Documentation is scattered.** Subnet info, pricing, and how-to guides are scattered across many places — onboarding new developers is slow.

**Who uses bitel:** application developers building on Bittensor subnets, subnet teams validating the quality of their own subnet, validators/miners evaluating subnets, and new developers onboarding to Bittensor.

**Differentiator:** not just a chatbot — bitel verifies outputs statistically (sampling + Clopper-Pearson error bound + tamper check) and verifies TDX attestation claims all the way to the root CA. Developers don't just get an answer, they get **confidence**.

Full pitch + go-to-market strategy: see [PITCH.md](PITCH.md).

## Architecture

```
bittensor-assistant/
├── agent/
│   └── agent_core.py      # Single-agent loop + function calling
│                          # (plain litellm (a)completion, OpenAI-compatible)
├── tools/                 # 7 tools, registry TOOLS in tools/__init__.py
│   ├── _common.py         # http_client() (must be used — see below),
│   │                      # llm_chat(), sandbox workspace
│   ├── _tdx.py            # TDX quote parser + verifier (DCAP, ECDSA
│   │                      # P-256, PCK chain, Intel PCS collateral)
│   ├── _tdx_roots/        # Intel SGX Root CA (PEM, fingerprint-pinned)
│   ├── cek_subnet.py      # Subnet info (bittensor SDK, taostats fallback)
│   ├── ambil_docs.py      # Fetch + summarize documentation/web pages
│   ├── test_inference.py  # Call OpenAI-compatible inference endpoints
│   ├── verifikasi_output.py # Output verification: Clopper-Pearson + tamper check
│   ├── cek_atestasi.py    # Check TDX attestation claims of endpoints
│   ├── edit_file.py       # Read/write files in the workspace
│   └── run_command.py     # Run shell commands (limited, safe)
├── web/
│   ├── server.py          # FastAPI backend: /, /api/health, /api/chat
│   ├── index.html         # Chat playground (single file, responsive, phone-friendly)
│   └── system_prompt.md   # Bittensor system prompt (server default)
└── tests/
    ├── test_agent_core.py # Agent core self-test
    ├── test_tools.py      # Test 7 tools (9 tests)
    ├── test_tdx.py        # Test TDX verifier: synthetic quotes (valid,
    │                      # tampered, wrong root, debug, revoked, stale)
    │                      # + real PCS collateral signatures
    └── test_e2e.py        # End-to-end: agent + tools + web server
```

Tool contract: each tool `def <name>(**kwargs) -> dict` returns
`{"ok": bool, ...}`; errors are returned as
`{"ok": False, "error": ...}` and **never raise**. Each tool has a
`TOOL_SPEC` in OpenAI function-calling format.

## Setup

```bash
cd ~/workspace/bittensor-assistant
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # optional; dev default already points to the local proxy
```

Environment variables:

| Variable | Default (dev) | Description |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8767/v1` | Local packet.ai proxy (handles auth). Direct: `https://api.packet.ai/v1` |
| `LLM_MODEL` | `nvidia-deepseek-v4-1-flash-nvfp4` | Backend model |
| `LLM_API_KEY` | `proxy` (placeholder) | Must be set (placeholder) because `tools` reject an empty key. A direct URL needs a real key |
| `PORT` | `8000` | Web server port |

**Never** write a real API key into a committed file, and never
print a key to the log.

## Running the server

```bash
.venv/bin/python web/server.py
# then open http://localhost:8000
```

Or with uvicorn directly:

```bash
.venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8000
```

Endpoints:

- `GET /` — chat playground page.
- `GET /api/health` — status, model, `base_url` (without key), and whether
  the backend is reachable.
- `POST /api/chat` `{"message": "..."}` — runs the agent with the
  Bittensor system prompt + 7 tools; returns
  `{"answer", "tool_calls", "turns", "error"}`.

## Playground

Open `http://localhost:8000` in a phone/laptop browser. Type a question, e.g.:

- "What is subnet 64 (Chutes) in Bittensor?"
- "Which subnet is good for text inference?"
- "Test inference: answer 2+2"

Answers show the tool chips used (green = success, red = failure).
If the backend is rate limited, a friendly "try again in a moment" message appears.

## Switching the backend to Chutes / Targon later

No code changes needed — just env vars (no signup now):

```bash
LLM_BASE_URL=https://<chutes-or-targon-endpoint>/v1 \
LLM_MODEL=<model-name> \
LLM_API_KEY=<real-key> \
.venv/bin/python web/server.py
```

Any OpenAI-compatible backend (`/chat/completions`) can be used,
including Bittensor subnet endpoints themselves.

## List of 7 tools

| Tool | Function |
|---|---|
| `cek_subnet` | Subnet info by netuid/name (stake, emissions, neurons) |
| `ambil_docs` | Fetch + summarize documentation / web pages |
| `test_inference` | Send a prompt to an inference endpoint, report answer + latency + tokens; compare mode: the same prompt to several endpoints in parallel, returning `fastest` (lowest latency) + `cheapest` (lowest cost); smart mode: pick the best inference subnet from LIVE chain data and route to it (transparent ranking + score + reasons) |
| `verifikasi_output` | Verify output vs criteria (contains/json_schema/equals), Clopper-Pearson error bound, tamper check |
| `cek_atestasi` | Verify REAL TDX quotes (PCK chain → Intel Root CA, QE + quote signatures, TCB + revocation via Intel PCS); without a quote, only probing claims |
| `edit_file` | Read/write files in the project workspace |
| `run_command` | Run shell commands in the workspace (with safety limits) |

## Multi-subnet comparison & smart routing (`test_inference`)

`test_inference` has three modes (still 1 tool, not a new tool):

- **Single endpoint** (default, old behavior): `test_inference(prompt=...)`
  calls the default backend and returns answer + latency + tokens +
  cost estimate.
- **Compare**: `test_inference(prompt=..., endpoints=[...])` sends the
  SAME prompt to all endpoints AT ONCE in parallel (httpx async) and
  returns a structured comparison: answer + latency + tokens + cost
  per endpoint, plus `fastest` (lowest latency) and `cheapest` (lowest
  known cost). One failing endpoint does not fail the others
  (its entry is `ok: False`).
- **Smart routing**: `test_inference(prompt=..., mode="smart",
  candidates=[28, 64, 4, 1], kriteria="seimbang")` — bitel picks
  the best inference subnet itself from **LIVE chain data** (`cek_subnet`
  per candidate, in parallel), then routes the prompt to that subnet. A
  transparent 0–100 score: cost 40% (endpoint price USD/1M, or alpha
  price as proxy), trust 35% (`log10` of total stake), capacity 25%
  (neuron count). `kriteria` can be `seimbang` (default), `termurah`
  (cost 70%), or `terpercaya` (trust 70%). The highest-scoring subnet
  that **cannot be called** (Targon dead, Chutes needs a paid key,
  Apex has no API) is skipped with a reason in `skipped`; if nothing
  can be called, the tool fails honestly (`ok: False` + ranking + how
  to enable) — never silently falling back to the dev backend.
  Needs `SAYGM_API_KEY` in env (or `LLM_*` already swapped to
  SayGM). Details + formula: `DOCS.md` §5.3; tests:
  `tests/test_smart_routing.py` (9/9, including ONE live
  SayGM call costing $0.000002).

Each endpoint: `{"name"?, "base_url"?, "model"?, "api_key"?}` — empty fields
are taken from env `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`.
A plain string is treated as a model id. The endpoint list can also come from
the env var `INFERENCE_ENDPOINTS` (JSON list) so switching to Chutes/Targon later
needs no code change:

```bash
INFERENCE_ENDPOINTS='[{"name":"chutes-qwen","base_url":"https://llm.chutes.ai/v1","model":"Qwen/Qwen3-32B","api_key":"..."},
{"name":"targon-deepseek","base_url":"https://api.targon.com/v1","model":"deepseek-ai/DeepSeek-V3.2","api_key":"..."}]'
```

**Pricing** (in `tools/_common.py`): DeepSeek packet.ai = free ($0, free
tier). Chutes (Dec 2026 research): Qwen3 32B $0.10 input / $0.42 output
per 1M tokens, DeepSeek V3.2 $1.00 / $1.00, Gemma 4 31B ~$0.12 / $0.37.
Models with unknown prices are reported as `"unknown"` — never
invent a price. **Prices can change; re-check before submitting.**

**Honest limitation:** a real Chutes-vs-Targon comparison needs
inference access (signup + key) that the user postponed — until that access
exists, the compare path is proven with a local mock server + the dev DeepSeek
endpoint (see `tests/test_compare.py`). Don't claim Chutes vs Targon has been
compared before that access is tested.

- **Smart routing: today only SayGM (SN28) can be called for free** — Chutes needs a paid key, Targon is dead (410), Apex has no API — so the router practically always lands on SayGM and says so in `summary`/`skipped`. A second free inference endpoint is still being sought; if one is found, register it in `SUBNET_ENDPOINTS` (`tools/test_inference.py`). Also, cost sources can mix (`usd` vs `tao`) in one ranking — check the `cost_source` column before interpreting a score (details: `DOCS.md` §5.7).

## How to test

```bash
.venv/bin/python -m pytest tests/ -v        # if pytest is available
# or directly per file:
.venv/bin/python tests/test_agent_core.py
.venv/bin/python tests/test_tools.py
.venv/bin/python tests/test_compare.py      # multi-subnet comparison
.venv/bin/python tests/test_smart_routing.py # smart routing (9/9)
.venv/bin/python tests/test_e2e.py           # end-to-end (needs a live backend)
```

`test_e2e.py` runs: (a) the agent answers about subnet 64 Chutes,
(b) `test_inference` "What is 2+2?", (c) `verifikasi_output` with a
contains criterion, (d) starts the server, `GET /api/health` + `POST /api/chat`.
There are pauses between LLM calls and one retry after 60 seconds if
rate limited.

## Honest limitations

- **`cek_subnet`'s main path is the `bittensor` SDK (direct chain)** —
  using `bt.Client` (async) + `bt.metagraph.fetch`; verified live on this VM
  (subnet 64 Chutes: 256 neurons, block, price,
  total stake). The early failure was caused by using `bt.Subtensor`
  (sync) for an async fetch, not the proxy. The taostats.io scraping
  fallback remains (with cache + clear degradation) if the SDK
  fails; the fallback does NOT provide `n_neurons` (the taostats
  page doesn't publish it). The `source` column in the tool result shows
  which path was used.
- **`cek_atestasi` verifies REAL TDX quotes** (tools/_tdx.py):
  quote v4/v5 structure, PCK certificate chain to the Intel SGX Root
  CA (pinned, PEM bundled in `tools/_tdx_roots/`), QE report signature
  by the PCK key, QE report binding to the attestation key, quote
  signature, DEBUG bit, plus Intel PCS collateral (TCB info, QE identity,
  PCK CRL) for TCB status + revocation. `verified=True` ONLY if
  all checks pass. Two honest limitations: (1) the Root CA CRL is NOT
  provided by Intel PCS, so the intermediate CA revocation sub-check
  is skipped (PCK leaf revocation is still checked via the PCK CRL); (2) without
  a quote (only an endpoint URL), the tool can only probe the TEE
  claims the endpoint states — `verified` stays False.
- **DeepSeek free tier rate-limits** when called in rapid succession. The agent core
  already retries 3x + backoff; if it still fails, the server shows a
  friendly message and the user can try again after ~1 minute.
- **Bittensor inference costs postponed** by the user — no payment
  integration / on-chain TAO cost estimate yet.
- **httpx default is broken on this VM**: `trust_env=True` crashes because it fails
  to parse the IPv6 `[::1]` entry in `NO_PROXY`; `trust_env=False` alone fails TLS
  because the egress proxy MITMs with its own CA. The fix is already in
  `tools/_common.py::http_client()` (explicit proxy + `verify=SSL_CERT_FILE`)
  — **all** httpx usage in this project must go through that helper.
- **No Gemma / Google / Kaggle** in this project. The dev backend is
  packet.ai DeepSeek via the local proxy `http://127.0.0.1:8767/v1`; if
  the proxy is down, the backend returns a clear error at `/api/chat`.
