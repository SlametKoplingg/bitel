# bitel — Bittensor Tool

**bitel** adalah asisten AI untuk developer Bittensor: jawab pertanyaan soal subnet, bantu
pilih model/subnet, test inference, dan verifikasi output model.

Proyek ini dibuat untuk **Bittensor Global Hackathon** (deadline submit
12 Januari 2027). Track yang ditargetkan: **Track 3 — Build with Subnets**
(utama) dan **Track 2 — Tools** dalam satu proyek; submit nanti di satu
track (rekomendasi: Track 3).

Proyek ini **baru**, bukan port dari proyek lain.

## Arsitektur

```
bittensor-assistant/
├── agent/
│   └── agent_core.py      # Agent loop single-agent + function calling
│                          # (litellm (a)completion polos, OpenAI-compatible)
├── tools/                 # 7 tools, registry TOOLS di tools/__init__.py
│   ├── _common.py         # http_client() (wajib dipakai — lihat bawah),
│   │                      # llm_chat(), sandbox workspace
│   ├── _tdx.py            # Parser + verifier quote TDX (DCAP, ECDSA
│   │                      # P-256, rantai PCK, collateral Intel PCS)
│   ├── _tdx_roots/        # Intel SGX Root CA (PEM, di-pin fingerprint)
│   ├── cek_subnet.py      # Info subnet (SDK bittensor, fallback taostats)
│   ├── ambil_docs.py      # Ambil + ringkas dokumentasi/halaman web
│   ├── test_inference.py  # Panggil endpoint inference OpenAI-compatible
│   ├── verifikasi_output.py # Verifikasi output: Clopper-Pearson + tamper check
│   ├── cek_atestasi.py    # Cek klaim atestasi TDX endpoint
│   ├── edit_file.py       # Baca/tulis file di workspace
│   └── run_command.py     # Jalankan perintah shell (terbatas, aman)
├── web/
│   ├── server.py          # Backend FastAPI: /, /api/health, /api/chat
│   ├── index.html         # Playground chat (satu file, responsif, HP-friendly)
│   └── system_prompt.md   # System prompt Bittensor (default server)
└── tests/
    ├── test_agent_core.py # Self-test agent core
    ├── test_tools.py      # Test 7 tools (9 test)
    ├── test_tdx.py        # Test verifier TDX: quote sintetis (valid,
    │                      # tamper, root salah, debug, revoked, stale)
    │                      # + signature collateral PCS asli
    └── test_e2e.py        # End-to-end: agent + tools + server web
```

Kontrak tool: tiap tool `def <nama>(**kwargs) -> dict` mengembalikan
`{"ok": bool, ...}`; error dikembalikan sebagai
`{"ok": False, "error": ...}` dan **tidak pernah raise**. Tiap tool punya
`TOOL_SPEC` format OpenAI function-calling.

## Setup

```bash
cd ~/workspace/bittensor-assistant
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # opsional; default dev sudah mengarah ke proxy lokal
```

Variabel env:

| Variabel | Default (dev) | Keterangan |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8767/v1` | Proxy lokal packet.ai (menangani auth). Direct: `https://api.packet.ai/v1` |
| `LLM_MODEL` | `nvidia-deepseek-v4-1-flash-nvfp4` | Model backend |
| `LLM_API_KEY` | `proxy` (placeholder) | Wajib terisi (placeholder) karena `tools` menolak key kosong. Direct URL butuh key asli |
| `PORT` | `8000` | Port server web |

**Jangan pernah** menulis API key asli ke file yang di-commit, dan jangan
print key ke log.

## Menjalankan server

```bash
.venv/bin/python web/server.py
# lalu buka http://localhost:8000
```

Atau dengan uvicorn langsung:

```bash
.venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8000
```

Endpoint:

- `GET /` — halaman playground chat.
- `GET /api/health` — status, model, `base_url` (tanpa key), dan apakah
  backend bisa dihubungi.
- `POST /api/chat` `{"message": "..."}` — menjalankan agent dengan system
  prompt Bittensor + 7 tools; mengembalikan
  `{"answer", "tool_calls", "turns", "error"}`.

## Playground

Buka `http://localhost:8000` di browser HP/laptop. Ketik pertanyaan, mis.:

- "Apa itu subnet 64 (Chutes) di Bittensor?"
- "Subnet mana yang bagus buat inference teks?"
- "Test inference: jawab 2+2"

Jawaban menampilkan chip tool yang dipakai (hijau = sukses, merah = gagal).
Kalau backend rate limited, muncul pesan ramah "coba lagi sebentar".

## Ganti backend ke Chutes / Targon nanti

Tidak perlu ubah kode — cukup env var (tanpa signup sekarang):

```bash
LLM_BASE_URL=https://<endpoint-chutes-atau-targon>/v1 \
LLM_MODEL=<nama-model> \
LLM_API_KEY=<key-asli> \
.venv/bin/python web/server.py
```

Backend apa pun yang OpenAI-compatible (`/chat/completions`) bisa dipakai,
termasuk endpoint subnet Bittensor sendiri.

## Daftar 7 tools

| Tool | Fungsi |
|---|---|
| `cek_subnet` | Info subnet by netuid/nama (stake, emisi, neuron) |
| `ambil_docs` | Ambil + ringkas dokumentasi / halaman web |
| `test_inference` | Kirim prompt ke endpoint inference, laporkan jawaban + latensi + token; mode compare: prompt yang sama ke beberapa endpoint paralel, kembalikan `fastest` (latensi terendah) + `cheapest` (biaya terendah) |
| `verifikasi_output` | Verifikasi output vs kriteria (contains/json_schema/equals), bound error Clopper-Pearson, tamper check |
| `cek_atestasi` | Verifikasi quote TDX BENERAN (rantai PCK → Intel Root CA, signature QE + quote, TCB + revocation via Intel PCS); tanpa quote hanya probing klaim |
| `edit_file` | Baca/tulis file di workspace proyek |
| `run_command` | Jalankan perintah shell di workspace (ada batas aman) |

## Banding multi-subnet (`test_inference`)

`test_inference` punya dua mode (tetap 1 tool, bukan tool baru):

- **Single endpoint** (default, perilaku lama): `test_inference(prompt=...)`
  memanggil backend default dan mengembalikan jawaban + latensi + token +
  estimasi biaya.
- **Compare**: `test_inference(prompt=..., endpoints=[...])` mengirim prompt
  yang SAMA ke semua endpoint SEKALIGUS secara paralel (httpx async) dan
  mengembalikan perbandingan terstruktur: jawaban + latensi + token + biaya
  tiap endpoint, plus `fastest` (latensi terendah) dan `cheapest` (biaya
  terendah yang diketahui). Satu endpoint yang gagal tidak menggagalkan
  yang lain (entrinya `ok: False`).

Tiap endpoint: `{"name"?, "base_url"?, "model"?, "api_key"?}` — field yang
kosong diambil dari env `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`.
String polos dianggap model id. Daftar endpoint juga bisa lewat env var
`INFERENCE_ENDPOINTS` (JSON list) supaya ganti ke Chutes/Targon nanti
tidak perlu ubah kode:

```bash
INFERENCE_ENDPOINTS='[{"name":"chutes-qwen","base_url":"https://llm.chutes.ai/v1","model":"Qwen/Qwen3-32B","api_key":"..."},
{"name":"targon-deepseek","base_url":"https://api.targon.com/v1","model":"deepseek-ai/DeepSeek-V3.2","api_key":"..."}]'
```

**Harga** (di `tools/_common.py`): DeepSeek packet.ai = gratis ($0, tier
gratis). Chutes (riset Des 2026): Qwen3 32B $0.10 input / $0.42 output
per 1M token, DeepSeek V3.2 $1.00 / $1.00, Gemma 4 31B ~$0.12 / $0.37.
Model yang harganya tidak diketahui dilaporkan `"unknown"` — jangan
pernah mengarang harga. **Harga bisa berubah; cek ulang sebelum submit.**

**Batasan jujur:** perbandingan Chutes-vs-Targon yang sesungguhnya butuh
akses inference (signup + key) yang ditunda user — sampai akses itu ada,
jalur compare dibuktikan dengan server mock lokal + endpoint dev DeepSeek
(lihat `tests/test_compare.py`). Jangan klaim sudah membandingkan
Chutes vs Targon sebelum aksesnya dites.

## Cara test

```bash
.venv/bin/python -m pytest tests/ -v        # kalau pytest tersedia
# atau langsung per file:
.venv/bin/python tests/test_agent_core.py
.venv/bin/python tests/test_tools.py
.venv/bin/python tests/test_compare.py      # banding multi-subnet
.venv/bin/python tests/test_e2e.py           # end-to-end (butuh backend hidup)
```

`test_e2e.py` menjalankan: (a) agent menjawab soal subnet 64 Chutes,
(b) `test_inference` "What is 2+2?", (c) `verifikasi_output` kriteria
contains, (d) start server, `GET /api/health` + `POST /api/chat`.
Ada jeda antar panggilan LLM dan satu retry setelah 60 detik kalau kena
rate limit.

## Batasan yang jujur

- **`cek_subnet` jalur utama adalah SDK `bittensor` (chain langsung)** —
  memakai `bt.Client` (async) + `bt.metagraph.fetch`; di VM ini sudah
  terverifikasi hidup (subnet 64 Chutes: 256 neuron, block, harga,
  total stake). Kegagalan awal disebabkan pemakaian `bt.Subtensor`
  (sync) untuk fetch async, bukan proxy. Fallback scraping
  taostats.io tetap ada (dengan cache + degradasi jelas) kalau SDK
  gagal; fallback TIDAK menyediakan `n_neurons` (halaman taostats
  tidak mempublikasikannya). Kolom `source` di hasil tool menunjukkan
  jalur mana yang dipakai.
- **`cek_atestasi` memverifikasi quote TDX BENERAN** (tools/_tdx.py):
  struktur quote v4/v5, rantai sertifikat PCK sampai Intel SGX Root
  CA (di-pin, PEM dibundel di `tools/_tdx_roots/`), signature laporan
  QE oleh kunci PCK, binding laporan QE ke attestation key, signature
  quote, bit DEBUG, plus collateral Intel PCS (TCB info, QE identity,
  PCK CRL) untuk status TCB + revocation. `verified=True` HANYA kalau
  semua check lolos. Dua batasan jujur: (1) Root CA CRL TIDAK
  disediakan Intel PCS, jadi sub-check revocation intermediate CA
  dilewati (revocation PCK leaf tetap dicek via PCK CRL); (2) tanpa
  quote (cuma URL endpoint), tool hanya bisa memprobing klaim TEE
  yang dinyatakan endpoint — `verified` tetap False.
- **DeepSeek free tier rate-limit** kalau dipanggil beruntun. Agent core
  sudah retry 3x + backoff; kalau masih gagal, server menampilkan pesan
  ramah dan user bisa coba lagi setelah ~1 menit.
- **Biaya inference Bittensor ditunda** oleh user — belum ada integrasi
  pembayaran / estimasi biaya on-chain TAO.
- **httpx default rusak di VM ini**: `trust_env=True` crash karena gagal
  parse entri IPv6 `[::1]` di `NO_PROXY`; `trust_env=False` saja gagal TLS
  karena egress proxy MITM dengan CA sendiri. Solusinya sudah ada di
  `tools/_common.py::http_client()` (proxy eksplisit + `verify=SSL_CERT_FILE`)
  — **semua** pemakaian httpx di proyek ini wajib lewat helper itu.
- **Tidak ada Gemma / Google / Kaggle** di proyek ini. Backend dev adalah
  packet.ai DeepSeek lewat proxy lokal `http://127.0.0.1:8767/v1`; kalau
  proxy mati, backend mengembalikan error yang jelas di `/api/chat`.
