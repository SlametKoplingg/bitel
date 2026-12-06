# bitel — Dokumentasi (DOCS.md)

**bitel** (Bittensor Tool) adalah asisten AI untuk developer Bittensor: menjawab
pertanyaan soal subnet, membantu memilih model/subnet, menjalankan test
inference, dan memverifikasi output model — dengan bukti, bukan klaim.

Dokumen ini menjelaskan semua fitur dan komponen secara detail. Semua klaim
di sini merujuk ke kode yang sebenarnya di repo ini (lihat tautan file).
Kalau ada yang belum bisa atau belum terverifikasi, ditulis jujur di
[bagian Batasan](#13-keamanan--batasan-yang-jujur).

Proyek ini dibuat untuk **Bittensor Global Hackathon** (deadline submit
12 Januari 2027). Track yang ditargetkan: **Track 3 — Build with Subnets**
(utama) dan **Track 2 — Tools** dalam satu proyek; submit nanti di satu
track (rekomendasi: Track 3). Proyek ini **baru**, bukan port dari proyek
lain. Solo project.

> Ringkasan singkat (untuk yang buru-buru): lihat [`README.md`](README.md).
> Dokumen ini adalah versi lengkapnya.

---

## Daftar isi

1. [Gambaran umum](#1-gambaran-umum)
2. [Arsitektur & komponen](#2-arsitektur--komponen)
3. [Tool 1 — cek_subnet](#3-tool-1--cek_subnet)
4. [Tool 2 — ambil_docs](#4-tool-2--ambil_docs)
5. [Tool 3 — test_inference](#5-tool-3--test_inference)
6. [Tool 4 — verifikasi_output](#6-tool-4--verifikasi_output)
7. [Tool 5 — cek_atestasi](#7-tool-5--cek_atestasi)
8. [Tool 6 — edit_file](#8-tool-6--edit_file)
9. [Tool 7 — run_command](#9-tool-7--run_command)
10. [Backend & konfigurasi](#10-backend--konfigurasi)
11. [Web UI](#11-web-ui)
12. [Testing](#12-testing)
13. [Keamanan & batasan yang jujur](#13-keamanan--batasan-yang-jujur)
14. [Struktur repo](#14-struktur-repo)

---

## 1. Gambaran umum

### 1.1 Apa itu bitel

bitel adalah asisten AI (agent) yang membantu developer Bittensor dalam
tiga hal utama:

1. **Memahami subnet** — info subnet berdasarkan netuid atau nama
   (`cek_subnet`), plus dokumentasi resmi Bittensor (`ambil_docs`).
2. **Menguji inference** — kirim prompt ke endpoint inference yang
   OpenAI-compatible, bandingkan beberapa endpoint sekaligus
   (`test_inference`), lalu verifikasi outputnya secara statistik
   (`verifikasi_output`).
3. **Memverifikasi kepercayaan** — cek apakah sebuah endpoint inference
   benar-benar jalan di TEE (Intel TDX) dengan memverifikasi quote
   attestasinya secara kriptografis (`cek_atestasi`).

Dua tool generik (`edit_file`, `run_command`) membuat agent bisa
membaca/menulis file dan menjalankan perintah di workspace proyek —
berguna saat developer minta agent memperbaiki kode atau menjalankan test.

### 1.2 Buat siapa

Developer Bittensor yang sedang:

- memilih subnet/model inference untuk aplikasinya;
- membandingkan harga dan latensi beberapa provider inference;
- memastikan output model bisa dipercaya (bukan sekadar "kelihatan benar");
- memastikan provider inference benar-benar jalan di TEE (bukan klaim
  kosong).

### 1.3 Cara kerja singkat

```
User (chat Web UI)
   │  POST /api/chat {"message": "..."}
   ▼
FastAPI (web/server.py)
   │  run_agent_sync(message, system_prompt, TOOLS)
   ▼
Agent loop (agent/agent_core.py)
   │  litellm.acompletion (OpenAI-compatible, function calling)
   │  → LLM minta tool → eksekusi tool → hasil balik ke LLM → ulang
   │  → jawaban final (max 20 turn, max 40 tool call)
   ▼
Tools (tools/*.py) → data nyata:
   cek_subnet (chain Bittensor) · ambil_docs (docs.bittensor.com)
   test_inference (endpoint LLM) · verifikasi_output (statistik)
   cek_atestasi (quote TDX + Intel PCS) · edit_file · run_command
```

Agent **tidak pernah mengarang angka, nama subnet, atau status
verifikasi**. Semua data faktual diambil lewat tool; klaim "terverifikasi"
hanya boleh bersandar pada hasil `verifikasi_output` / `cek_atestasi`
(aturan ini juga tertulis di [`web/system_prompt.md`](web/system_prompt.md)).

---

## 2. Arsitektur & komponen

### 2.1 Peta komponen

| Komponen | File | Peran |
|---|---|---|
| Agent core / loop | [`agent/agent_core.py`](agent/agent_core.py) | Single-agent loop + function calling (litellm), budget, cap output tool |
| Registry tools | [`tools/__init__.py`](tools/__init__.py) | `TOOLS`: dict nama → `{spec, func}` untuk 7 tools |
| Helper bersama | [`tools/_common.py`](tools/_common.py) | Sandbox workspace, `http_client()`, `llm_chat()`/`llm_chat_async()`, tabel harga |
| Verifier TDX | [`tools/_tdx.py`](tools/_tdx.py) + [`tools/_tdx_roots/`](tools/_tdx_roots/) | Parser + verifier quote TDX (DCAP, ECDSA P-256, rantai PCK, collateral Intel PCS) |
| 7 tools | [`tools/cek_subnet.py`](tools/cek_subnet.py), [`tools/ambil_docs.py`](tools/ambil_docs.py), [`tools/test_inference.py`](tools/test_inference.py), [`tools/verifikasi_output.py`](tools/verifikasi_output.py), [`tools/cek_atestasi.py`](tools/cek_atestasi.py), [`tools/edit_file.py`](tools/edit_file.py), [`tools/run_command.py`](tools/run_command.py) | Lihat Bab 3–9 |
| Web backend | [`web/server.py`](web/server.py) | FastAPI: `/`, `/api/health`, `/api/chat`, `/logo.png` |
| Web UI | [`web/index.html`](web/index.html) | Playground chat satu file (GSAP inline, tanpa CDN) |
| System prompt | [`web/system_prompt.md`](web/system_prompt.md) | Instruksi sistem agent (Bahasa Indonesia) |
| Logo | [`assets/bitel-logo.png`](assets/bitel-logo.png) | Huruf B putih di background hitam, 1600×1600 |
| Config contoh | [`.env.example`](.env.example) | Template env var (tanpa key asli) |
| Dependensi | [`requirements.txt`](requirements.txt) | litellm, httpx, fastapi, uvicorn, cryptography, bittensor |

### 2.2 Agent core (loop)

File: [`agent/agent_core.py`](agent/agent_core.py). Pola ini ditulis ulang
bersih dari kerangka agent ponai v7.13 (pola loop + budget + cap output),
dengan transport yang diganti total ke litellm OpenAI-compatible. Tidak ada
kode Gemma/Google/Kaggle di proyek ini.

**Alur loop** (`run_agent` / `run_agent_sync`):

1. Kirim `messages` (system prompt + pesan user) + daftar tools ke LLM
   lewat `litellm.acompletion` (model `openai/<LLM_MODEL>`,
   `api_base` dari env).
2. Kalau LLM mengembalikan `tool_calls`, eksekusi tiap tool
   (`_execute_tool`), lalu append hasilnya sebagai pesan `role: "tool"`.
3. Ulang sampai LLM memberi jawaban final (tanpa tool call) atau budget
   habis.

**Budget & kontrol** (nilai dari ponai v7.13):

| Pengaturan | Nilai | Keterangan |
|---|---|---|
| `temperature` | 0,2 | Sampling |
| `max_tokens` | 4096 | Per panggilan LLM (DeepSeek "reasoning dulu", jadi harus besar) |
| `max_turns` | 20 (default) | Batas iterasi LLM per tugas |
| `max_tool_calls` | 40 (default) | Batas total eksekusi tool per tugas |
| Cap output tool | 4000 karakter (head 2000 + tail 2000) | Supaya output tool besar tidak membanjiri context |
| Retry LLM | 3x, backoff 2 dtk × percobaan | Hanya untuk error transient: rate limit, 429, 500, 502, 503, timeout, overloaded |

**DeepSeek "reasoning dulu":** `content` bisa kosong sementara
`reasoning_content` terisi. Agent membaca `content` dulu, lalu jatuh
ke `reasoning_content` kalau `content` kosong — supaya tidak pulang
dengan jawaban kosong.

**Kontrak tool** (dipakai semua tool dan agent core):

- Tiap tool: `def <nama>(**kwargs) -> dict` yang mengembalikan dict
  JSON-serializable dengan `{"ok": bool, ...}`.
- Error dikembalikan sebagai `{"ok": False, "error": "..."}` — **tidak
  pernah raise** (kalau tool raise, agent core mengubahnya jadi
  `{"ok": False, "error": ...}`).
- Tiap tool punya `TOOL_SPEC` format OpenAI function-calling
  (`name`, `description`, `parameters`).

### 2.3 Transport LLM (OpenAI-compatible)

Semua panggilan LLM memakai endpoint OpenAI-compatible
(`POST {base_url}/chat/completions`). File
[`tools/_common.py`](tools/_common.py) menyediakan:

- **`llm_config()`** — baca `LLM_BASE_URL` / `LLM_MODEL` /
  `LLM_API_KEY` dari env. Default: base URL
  `https://api.packet.ai/v1`, model `nvidia-deepseek-v4-1-flash-nvfp4`.
- **`llm_chat()`** (sync) dan **`llm_chat_async()`** (async, untuk
  panggilan paralel di `test_inference`).
  - `llm_chat_async` me-retry error transient (429, 500, 502, 503,
    504, timeout, connection error) sampai 3x dengan backoff
    2 dtk × percobaan + jitter acak, supaya panggilan paralel yang
    sama-sama kena rate limit tidak retry berbarengan.
  - Keduanya tidak pernah print atau mengembalikan API key.
- **`http_client()`** — httpx client yang bekerja di balik egress proxy
  VM ini. Ada dua gotcha yang sudah diperbaiki di sini (ditemukan saat
  testing 6 Des 2026):
  - httpx default (`trust_env=True`) crash karena gagal parse entri
    IPv6 `[::1]` di `NO_PROXY` (`InvalidURL: Invalid port: ':1]'`).
  - `trust_env=False` saja gagal verifikasi TLS, karena egress proxy
    MITM dengan CA sendiri (verifikasi memakai bundle CA dari
    `SSL_CERT_FILE`).
  - Perbaikan: proxy eksplisit + `verify=SSL_CERT_FILE`, dan
    `mounts` httpx supaya target localhost (`127.0.0.1` / `localhost`)
    **bypass proxy** (proxy menolak target localhost) sementara URL
    lain tetap lewat proxy.
  - **Semua pemakaian httpx di proyek ini wajib lewat helper ini.**
- **`estimate_cost_usd()` / `lookup_price()`** — estimasi biaya dari
  tabel harga (lihat Bab 5.4). Model yang harganya tidak diketahui
  dilaporkan `"unknown"` — tidak pernah mengarang harga.
- **Sandbox workspace** — `resolve_workspace()` /
  `resolve_inside()` memastikan path file/perintah selalu berada di
  dalam workspace proyek (default `~/workspace/bittensor-assistant`).
  Path di luar workspace ditolak dengan `ValueError`.

### 2.4 Konfigurasi env (ringkas)

Lihat detail lengkap di [Bab 10](#10-backend--konfigurasi). Intinya:
backend LLM diatur penuh lewat env var (`LLM_BASE_URL`,
`LLM_MODEL`, `LLM_API_KEY`, `PORT`, `INFERENCE_ENDPOINTS`) — ganti
backend tidak perlu ubah kode.

---

## 3. Tool 1 — cek_subnet

**File:** [`tools/cek_subnet.py`](tools/cek_subnet.py)

**Tujuan:** mendapatkan info tentang sebuah subnet Bittensor berdasarkan
netuid (angka) atau nama. Tidak butuh API key — tool ini bicara langsung
ke chain.

### 3.1 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `netuid` | integer | Salah satu dari `netuid`/`name` | Netuid subnet (0, 1, 4, 64, …) |
| `name` | string | Salah satu dari `netuid`/`name` | Nama subnet, dicari sebagai substring case-insensitive (mis. `"chutes"`, `"apex"`, `"targon"`) |
| `network` | string | Tidak (default `"finney"`) | Network Bittensor |

Nama yang sudah dikenal (dipetakan langsung tanpa scan):
`apex` → 1, `chutes` → 64, `targon` → 4, `redteam` → 61,
`sn1` → 1, `sn64` → 64. Nama lain yang tidak dikenal dicari lewat
fallback (lihat 3.3).

### 3.2 Jalur utama: SDK Bittensor (chain langsung)

Tool memakai SDK resmi `bittensor` 11.x: `bt.Client` (async) +
`bt.metagraph.fetch` di network `"finney"`, timeout 90 detik. Dua hal
yang ditemukan saat testing (6 Des 2026) dan sudah diperbaiki:

1. `bt.Subtensor` adalah client **sync**; `bt.metagraph.fetch` bersifat
   async dan butuh `bt.Client` (async) dengan `async with` / `connect`.
   Memakai Subtensor untuk fetch async melempar `TypeError`.
2. Transport `websockets` di SDK membaca proxy dari environment —
   variabel env proxy **harus tetap ada**. Menghapusnya membuat TLS
   handshake gagal (mengarah langsung ke IP proxy).

**Info yang dikembalikan (jalur SDK):**

| Field | Isi |
|---|---|
| `source` | `"bittensor-sdk"` |
| `netuid`, `name`, `symbol`, `mechid` | Identitas subnet |
| `owner_hotkey`, `owner_coldkey` | Pemilik subnet |
| `n_neurons`, `max_uids` | Jumlah neuron / kapasitas |
| `tempo`, `block` | Tempo dan nomor blok saat diambil |
| `price_tao` | Harga (TAO per alpha) |
| `total_alpha` | Total alpha yang di-stake (dijumlah dari semua neuron) |
| `total_stake_tao` | Total stake dalam TAO |
| `total_emission` | Total emisi (alpha per blok) |
| `identity` | Identitas subnet (bila ada) |

Nilai stake/emisi di SDK berupa objek `Balance`: tool memakai `.alpha`
untuk jumlah alpha dan `.tao` untuk jumlah TAO (memanggil `float()`
langsung pada objek itu akan gagal).

**Contoh terverifikasi live (6 Des 2026):** subnet 64 (Chutes) →
256 neuron, blok 9.661.045, harga 0,05827 TAO/alpha, total alpha
2.725.999, total stake 5.545.011 TAO, emisi 295,2 alpha/blok.
Subnet 1 (Apex) → 256 neuron. Nama `"targon"` → netuid 4.

### 3.3 Jalur fallback: taostats.io

Kalau SDK gagal (mis. chain tidak bisa dihubungi), tool jatuh ke
scraping halaman publik `taostats.io/subnets/<netuid>` (tanpa key —
API v1 taostats butuh key, jadi yang dipakai halaman HTML-nya).
Halaman itu menyematkan metadata subnet + statistik detail di payload
RSC-nya. Daftar subnet di-cache 10 menit.

Field `source` di hasil menunjukkan jalur mana yang dipakai
(`"bittensor-sdk"` atau `"taostats-html"`).

**Batasan fallback (jujur):** `n_neurons` **tidak tersedia** (halaman
taostats tidak mempublikasikannya) — field itu `null` di jalur ini.
Hasil fallback juga menyediakan `github_repo`, `subnet_url`,
`subnet_contact`, `description`, `rank`, `registration_timestamp`,
`price_tao_per_alpha`, dan `alpha_staked` (bila bisa diparsing dari
halaman).

### 3.4 Contoh pemakaian

```python
from tools.cek_subnet import cek_subnet

cek_subnet(netuid=64)
# {"ok": True, "source": "bittensor-sdk", "netuid": 64, "name": "Chutes",
#  "n_neurons": 256, "price_tao": 0.05827, "total_stake_tao": 5545011, ...}

cek_subnet(name="chutes")   # sama, lewat nama
cek_subnet(netuid=1)        # Apex
cek_subnet(netuid=999999)   # {"ok": False, "error": ...} + "sdk_error"
```

---

## 4. Tool 2 — ambil_docs

**File:** [`tools/ambil_docs.py`](tools/ambil_docs.py)

**Tujuan:** mengambil halaman dokumentasi Bittensor
(`docs.bittensor.com` secara default, atau URL tertentu) dan
mengembalikan judul + kutipan teks yang relevan (maks ~4000 karakter
per hasil). HTML dibersihkan (script/style/nav/footer/header dibuang)
menjadi teks yang bisa dibaca.

### 4.1 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `url` | string (atau list) | Tidak (default `https://docs.bittensor.com/`) | URL docs yang diambil. **Hanya host yang diizinkan:** `docs.bittensor.com`, `bittensor.com`, `www.bittensor.com`. List di `url` sama artinya dengan `urls`. |
| `urls` | array string | Tidak | Daftar URL yang diambil sekaligus (multi-sumber). |
| `query` | string | Tidak | Kata kunci: kutipan dipusatkan pada kemunculan yang paling relevan. Query multi-kata memberi ranking relevansi (lihat 4.2). |
| `max_chars` | integer | Tidak (default 4000) | Panjang maks kutipan per hasil (dibatasi 200–20000). |
| `use_cache` | boolean | Tidak (default true) | Pakai cache fetch 10 menit. `false` memaksa fetch segar. |

### 4.2 Semantic search / ranking relevansi

Query dipecah menjadi istilah unik (lowercase). Setiap hasil diberi
**skor relevansi**:

- **+5** per istilah query berbeda yang ditemukan di halaman;
- **+10** per kemunculan istilah di **judul**;
- **+1** per kemunculan istilah di **teks** (dibatasi maks 20
  kemunculan per istilah, supaya satu halaman panjang tidak menenggelamkan
  yang lain).

Hasil diurutkan dari skor tertinggi dulu; tiap hasil membawa field
`score`. Query 1 istilah berperilaku seperti dulu (jendela dari
kemunculan pertama, lead-in 500 karakter). Query multi-kata memilih
jendela terbaik — jendela yang mengandung hit istilah terbanyak.

### 4.3 Multi-sumber

Parameter `urls` (list) mengambil beberapa halaman sekaligus. Setiap
URL menjadi entri sendiri di `results`; **satu URL yang gagal (host
ditolak / HTTP 404 / fetch gagal) tidak menggagalkan yang lain** —
entrinya `ok: False` dengan error sendiri. Respons gabungan berisi:

- `combined_excerpt` — gabungan kutipan dari semua URL yang berhasil;
- `n_ok` / `n_failed` — jumlah URL berhasil / gagal;
- `results` — daftar per-URL (sudah diurutkan berdasarkan skor).

Kalau semua URL gagal → `ok: False` + error gabungan. Satu URL saja
tetap mengembalikan bentuk lama (ditambah field `score` dan `cached`).

### 4.4 Caching

Hasil fetch yang berhasil (HTTP 200) di-cache **in-memory selama
10 menit** (`CACHE_TTL_SECONDS = 600`). Request ulang dalam TTL
tidak melakukan fetch HTTP lagi dan mengembalikan `"cached": true`.
Entri kedaluwarsa di-fetch ulang. Hanya respons HTTP 200 yang
di-cache. Helper `clear_docs_cache()` mengosongkan cache (dipakai
test).

### 4.5 Contoh pemakaian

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

ambil_docs(url="https://example.com/")  # host tidak diizinkan
# {"ok": False, "error": "URL host 'example.com' not allowed ..."}
```

---

## 5. Tool 3 — test_inference

**File:** [`tools/test_inference.py`](tools/test_inference.py)

**Tujuan:** mengirim prompt ke endpoint inference yang
OpenAI-compatible dan melaporkan jawaban, latensi, token, dan estimasi
biaya. Punya **tiga mode dalam satu tool** (tetap 7 tools total, bukan
tool baru).

### 5.1 Mode 1 — single endpoint (default)

`test_inference(prompt=...)` memanggil backend default (env
`LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`) dan mengembalikan:

| Field | Isi |
|---|---|
| `ok` | `True` bila panggilan berhasil |
| `answer` | Jawaban model |
| `latency_ms` | Latensi (ms) |
| `model` | Model yang dipakai |
| `prompt_tokens`, `completion_tokens`, `total_tokens` | Pemakaian token |
| `estimated_cost_usd` | Estimasi biaya USD, atau `"unknown"` bila harga model tidak diketahui |

Parameter tambahan: `model` (override model, hanya mode single),
`max_tokens` (default 4096 — DeepSeek "reasoning dulu", jadi
disarankan besar), `temperature` (default 0,2).

### 5.2 Mode 2 — compare (banding multi-endpoint paralel)

`test_inference(prompt=..., endpoints=[...])` mengirim prompt yang
**sama** ke semua endpoint **sekaligus secara paralel** (httpx
`AsyncClient`) dan mengembalikan perbandingan terstruktur:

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
  "fastest": "chutes-qwen",     # latensi terendah
  "cheapest": "chutes-qwen",    # biaya terendah yang diketahui
  "summary": "1/2 endpoints ok. Fastest: chutes-qwen. Cheapest: chutes-qwen."
}
```

Aturan mode compare:

- **Satu endpoint gagal tidak menggagalkan yang lain** — entrinya
  `ok: False` dengan error sendiri.
- Jawaban di-cap **1000 karakter** (`ANSWER_CAP_CHARS`) supaya
  perbandingan tetap ringkas (agent core juga men-cap output tool
  di 4000 karakter).
- `fastest` = latensi terendah di antara hasil yang `ok`;
  `cheapest` = biaya numerik terendah di antara hasil yang `ok`
  (entri dengan biaya `"unknown"` diabaikan untuk `cheapest`).
- Kalau semua endpoint gagal → `ok: False` + `error: "all endpoints failed"`.

**Format tiap endpoint** — objek `{"name"?, "base_url"?, "model"?,
"api_key"?}` atau string polos (dianggap model id). Field yang kosong
diambil dari env `LLM_*`. Nama tampilan diturunkan dari `name`, atau
`model@host`, atau `endpoint-N`.

**Daftar endpoint juga bisa lewat env var** `INFERENCE_ENDPOINTS`
(JSON list) — jadi ganti ke Chutes/Targon nanti tidak perlu ubah kode.
Prioritas: parameter `endpoints` → env `INFERENCE_ENDPOINTS` → mode
single (kalau keduanya kosong).

### 5.3 Mode 3 — smart (smart routing: pilih subnet dari data chain LIVE)

`test_inference(prompt=..., mode="smart", candidates=[28, 64, 4, 1],
kriteria="seimbang")` membiarkan bitel memilih sendiri subnet inference
terbaik — bukan dari tebakan, tapi dari **data chain LIVE** per kandidat
(`cek_subnet`, dipanggil paralel):

1. **Ambil data live** tiap kandidat: harga alpha (TAO), total stake
   (TAO), jumlah neuron, blok — lewat `cek_subnet` yang sudah ada
   (SDK dulu, fallback taostats). Tidak ada duplikasi logika chain.
2. **Skor tiap subnet (0–100, rumus transparan)** — tiga sinyal yang
   dinormalisasi min-max antar kandidat (nilai hilang = netral 0,5):
   - **biaya (cost):** harga endpoint USD/1M token (input+output) bila
     diketahui; kalau tidak, harga alpha (TAO) sebagai proxy; kalau
     keduanya tidak ada = netral. Makin murah makin tinggi skor.
   - **kepercayaan (trust):** `log10(total stake TAO + 1)` — skala log
     supaya stake yang beda orde tidak mendominasi; makin besar stake
     makin tinggi skor.
   - **kapasitas (capacity):** jumlah neuron; makin banyak makin tinggi.
   - Bobot per kriteria: `seimbang` (default) = biaya 40%, trust 35%,
     kapasitas 25%; `termurah` = 70/20/10; `terpercaya` = 10/70/20.
   - Kandidat tunggal selalu skor 50,0 (semua sinyal netral).
3. **Pilih skor tertinggi yang BISA dipanggil.** Registry endpoint
   (`SUBNET_ENDPOINTS` di `tools/test_inference.py`) mencatat status
   tiap subnet: SayGM (SN28) butuh `SAYGM_API_KEY`; Chutes (SN64)
   butuh `CHUTES_API_KEY` berbayar; Targon (SN4) **mati** (410 Gone);
   Apex (SN1) **tidak punya API inference**. Key diambil dari env
   khusus subnet; kalau kosong, fallback ke `LLM_API_KEY` HANYA bila
   `LLM_BASE_URL` sudah di-swap ke base_url subnet itu (kasus deployment
   submit). Kandidat skor lebih tinggi yang tidak bisa dipanggil
   dicatat di `skipped` beserta alasannya — transparan, bukan diam-diam.
4. **Route prompt ke endpoint subnet terpilih** dan kembalikan jawaban
   + info routing (`selected`, `ranking` lengkap dengan skor per sinyal
   + `cost_source`, `skipped`, `summary`).

Contoh hasil (mock):

```python
{
  "ok": True, "mode": "smart", "criteria": "seimbang",
  "ranking": [
    {"netuid": 1, "name": "Apex", "score": 94.7,
     "cost_source": "tao", "callable": False,
     "callable_reason": "Apex (SN1) tidak menyediakan API inference LLM"},
    {"netuid": 64, "name": "Chutes", "score": 91.2,
     "cost_score": 0.779, "trust_score": 1.0, "capacity_score": 1.0,
     "cost_source": "usd", "callable": False,
     "callable_reason": "Chutes tanpa free tier — butuh CHUTES_API_KEY berbayar"},
    {"netuid": 28, "name": "SayGM", "score": 33.7, ...,
     "callable": True, ...},
  ],
  "selected": {"netuid": 28, "name": "SayGM", "score": 33.7, ...},
  "skipped": [{"netuid": 1, "name": "Apex", "score": 94.7, ...},
              {"netuid": 64, "name": "Chutes", "score": 91.2, ...}],
  "answer": "...", "latency_ms": 463, "model": "deepseek-v4.1-flash",
  "estimated_cost_usd": 0.000002,
  "summary": "Routed ke SayGM (netuid 28, skor 33.7, kriteria seimbang). 3 kandidat skor lebih tinggi dilewati (tidak bisa dipanggil)."
}
```

**Aturan jujur mode smart:**

- **Tidak pernah fallback diam-diam ke backend dev.** Kalau tidak ada
  kandidat yang bisa dipanggil → `ok: False` + ranking + error yang
  menyebut cara mengaktifkan endpoint (`SAYGM_API_KEY` / `CHUTES_API_KEY`).
- **api_key tidak pernah muncul di hasil tool** (tidak di `ranking`,
  `selected`, maupun `error`) — key hanya dipakai di dalam panggilan
  HTTP dan tidak dikembalikan.
- **Kandidat default** `[28, 64, 4, 1]` (SayGM, Chutes, Targon, Apex).
  Nama subnet juga bisa dipakai (`["saygm", "chutes"]` — `KNOWN_SUBNETS`
  di `tools/cek_subnet.py` sudah mencakup `saygm`/`sn28`).
- **Lambat:** tiap kandidat butuh satu fetch chain (SDK metagraph bisa
  puluhan detik); 4 kandidat diambil paralel tapi totalnya tetap bisa
  ~30 detik. Itu harga routing berbasis data live — dicatat di hasil
  lewat `latency_ms` (hanya latensi inference, bukan fetch chain).

### 5.4 Retry & ketahanan

Panggilan paralel memakai `llm_chat_async` (
[`tools/_common.py`](tools/_common.py)): error transient (429, 500,
502, 503, 504, timeout, connection error) di-retry sampai 3x dengan
backoff 2 dtk × percobaan + jitter. Kalau tetap gagal, hasilnya
`{"ok": False}` — **tidak raise**, supaya satu endpoint yang mati
tidak menggagalkan perbandingan.

### 5.5 Tabel harga

Harga ada di [`tools/_common.py`](tools/_common.py)
(`KNOWN_PRICES` + `PRICE_PATTERNS`). Aturan jujur: model yang harganya
tidak diketahui dilaporkan `"unknown"` — **tidak pernah mengarang
harga**. Harga adalah **harga riset Des 2026 dan bisa berubah; cek
ulang sebelum submit.**

| Model | Input / 1M token | Output / 1M token | Keterangan |
|---|---|---|---|
| `nvidia-deepseek-v4-1-flash-nvfp4` | $0 | $0 | DeepSeek packet.ai — gratis (tier gratis s/d 15 Des 2026) |
| Qwen3 32B (Chutes) | $0,10 | $0,42 | Pola substring `qwen3-32b` |
| DeepSeek V3.2 (Chutes) | $1,00 | $1,00 | Pola substring `deepseek-v3.2` / `deepseek-v3` |
| Gemma 4 31B (Chutes) | ~$0,12 | ~$0,37 | Pola substring `gemma-4-31b` — **hanya referensi perbandingan di tabel harga; JANGAN dipakai sebagai model** (perintah user) |

### 5.6 Contoh pemakaian

```python
from tools.test_inference import test_inference

# Mode single
test_inference(prompt="What is 2+2? Answer with just the number.",
               max_tokens=512)
# {"ok": True, "answer": "4", "latency_ms": 1890, "model": "...",
#  "total_tokens": 23, "estimated_cost_usd": 0.0}

# Mode compare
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

# Mode smart — router memilih subnet dari data chain LIVE
# (butuh SAYGM_API_KEY di env, atau LLM_* yang sudah di-swap ke SayGM)
test_inference(prompt="Jelaskan apa itu subnet Bittensor dalam 1 kalimat.",
               mode="smart", candidates=[28, 64, 4, 1],
               kriteria="seimbang", max_tokens=512)
# {"ok": True, "mode": "smart", "criteria": "seimbang",
#  "ranking": [{"netuid": 64, "name": "Chutes", "score": 91.2, ...}, ...],
#  "selected": {"netuid": 28, "name": "SayGM", "score": 33.7, ...},
#  "skipped": [{"netuid": 64, "name": "Chutes", "score": 91.2, ...}],
#  "answer": "...", "estimated_cost_usd": 0.000002, ...}
```

### 5.7 Batasan jujur

Perbandingan Chutes-vs-Targon yang sesungguhnya butuh akses inference
(signup + key) — sampai akses itu ada, jalur compare dibuktikan dengan
server mock lokal + endpoint dev DeepSeek (lihat
[`tests/test_compare.py`](tests/test_compare.py)). **Jangan klaim sudah
membandingkan Chutes vs Targon sebelum aksesnya dites.**

Mode smart punya batasan yang sama, plus dua catatan:

- **Hari ini hanya SayGM (SN28) yang bisa dipanggil gratis.** Chutes
  butuh key berbayar, Targon mati, Apex tidak punya API — jadi router
  praktis hampir selalu mendarat di SayGM dan mengatakannya di
  `summary`/`skipped`. Itu bukan bug router; itu cerminan akses yang
  ada. Endpoint ke-2 yang gratis masih dicari (lihat §13).
- **Sumber biaya bisa tercampur dalam satu ranking.** Sinyal biaya
  memakai harga endpoint USD bila diketahui, kalau tidak harga alpha
  (TAO) sebagai proxy — keduanya dinormalisasi bersama. Artinya
  perbandingan biaya antar baris yang `cost_source`-nya beda (`usd` vs
  `tao`) tidak sepadan (contoh: Apex dengan harga alpha 0,10 TAO bisa
  skor biaya 1,0 di atas endpoint USD). Kolom `cost_source` di tiap
  baris ranking menunjukkan sumber yang dipakai — baca itu sebelum
  menafsirkan skor. Keputusan routing sendiri tetap aman: semua
  endpoint yang BISA dipanggil (SayGM, Chutes) memakai harga USD,
  jadi pemilihan di antara yang callable tidak kena distorsi ini.

---

## 6. Tool 4 — verifikasi_output

**File:** [`tools/verifikasi_output.py`](tools/verifikasi_output.py)

**Tujuan (tool keamanan — pembeda proyek ini):** memverifikasi output
model terhadap kriteria yang **bisa dicek**, dengan bound statistik
yang jujur — bukan sekadar "kelihatan benar". Kebanyakan proyek AI
tidak punya ini.

### 6.1 Ide (pola verifikasi kuantum)

Dipinjam dari pendekatan verifikasi Google Quantum AI: daripada
mempercayai satu output model, **sample endpoint n kali**, hitung
berapa sample yang **melanggar** kriteria, lalu batasi (bound) **true
error rate** dengan **Clopper-Pearson upper confidence bound**.

Matematika: dengan n sample dan k error teramati, Clopper-Pearson
upper bound pada confidence 1 − δ adalah p terkecil sehingga
P(X ≤ k | n, p) = δ — yaitu kuantil (1 − δ) dari Beta(k+1, n−k).
Diimplementasikan dari nol dengan `math` saja (fungsi beta incomplete
teregularisasi, ekspansi continued-fraction Numerical Recipes
`betacf`) — **tanpa scipy**.

### 6.2 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `check` | object | **Ya** | Kriteria (lihat 6.3). |
| `prompt` | string | Ya, kecuali `candidate_output` diisi | Prompt yang di-sample dari endpoint. |
| `candidate_output` | string | Tidak | Satu output yang dicek langsung (tanpa sampling; n = 1). |
| `n_samples` | integer | Tidak (default 5, maks 50) | Jumlah sample dari endpoint (diabaikan bila `candidate_output` diisi). |
| `threshold` | number | Tidak (default 1/16 = 0,0625) | Batas maks effective (upper-bound) error rate yang diizinkan. |
| `log2_delta` | number | Tidak (default −10) | log2 dari δ untuk bound Clopper-Pearson (default −10 → δ = 2⁻¹⁰ ≈ 0,001, confidence 99,9%). |
| `model` | string | Tidak | Override model untuk sampling. |
| `max_tokens` | integer | Tidak (default 1024) | Maks token output per sample. |

**Catatan soal `log2_delta`:** −128 (default kuantum) **salah** di sini:
dengan n=5, k=0, bound-nya ≈ 1 − 2^(−128/5) ≈ 1,0 — semua check gagal
betapa pun bagusnya output. Dengan −10, n=5, k=0 memberi bound ~0,75 —
tetap jujur (sample kecil tidak bisa membuktikan error rate rendah)
tapi bisa dipakai; bound mengencang cepat saat n bertambah (n=50, k=0
→ ~0,13).

### 6.3 Kriteria (`check.type`)

| Tipe | Bentuk | Arti |
|---|---|---|
| `contains` | `{"type": "contains", "keyword": "..."}` | Output harus mengandung keyword (case-insensitive). |
| `json_schema` | `{"type": "json_schema", "schema": {...}}` | Output harus JSON valid yang cocok dengan subset skema: `{"type": "object", "required": [...], "properties": {nama: {"type": "string" \| "number" \| "integer" \| "boolean" \| "array" \| "object"}}}`. |
| `equals` | `{"type": "equals", "expected": "..."}` | `output.strip()` harus sama persis dengan `expected`. |

### 6.4 Tamper check (uji kriteria itu sendiri)

Kriteria yang sama dijalankan terhadap output yang **sengaja
dirusak** (keyword dihapus / field JSON di-drop / teks diubah) — dan
**harus GAGAL**. Kalau versi yang dirusak malah lolos, kriterianya
sendiri rusak dan `tamper_test.passed` = `False`. Ini mencegah
kriteria yang terlalu lemah (mis. keyword yang selalu ada) memberi
rasa aman palsu.

### 6.5 Output & kapan `pass` = True

```python
{
  "ok": True,
  "n_samples": 5, "errors": 0,
  "value_errors": [],
  "empirical_error_rate": 0.0,          # k / n (yang teramati)
  "effective_error_rate": 0.75,         # Clopper-Pearson upper bound
  "threshold": 0.0625, "log2_delta": -10, "delta": 0.0009765625,
  "pass": False,                        # upper bound <= threshold?
  "tamper_test": {"passed": True,
                  "detail": "tampered output correctly flagged: ..."},
  "note": "effective_error_rate is the Clopper-Pearson upper bound ..."
}
```

**`pass` = True hanya bila `effective_error_rate <= threshold`.**
Dengan n kecil, bound tetap tinggi walau 0 error teramati — itu jujur,
bukan bug (sample kecil tidak bisa membuktikan error rate rendah).
Untuk lolos threshold 1/16, perlu n yang cukup besar dengan 0 error
(mis. n=50, k=0 → bound ~0,13 — masih di atas 1/16; n yang lebih
besar lagi diperlukan).

### 6.6 Contoh pemakaian

```python
from tools.verifikasi_output import verifikasi_output

# Cek satu output langsung (tanpa sampling, n=1)
verifikasi_output(
    candidate_output='{"answer": 4, "unit": "count"}',
    check={"type": "json_schema", "schema": {
        "type": "object", "required": ["answer"],
        "properties": {"answer": {"type": "integer"}}}},
    threshold=1/16)
# {"ok": True, "n_samples": 1, "errors": 0, ...,
#  "effective_error_rate": 0.999, "pass": False, ...}
# (n=1 tidak bisa membuktikan apa-apa — bound ~1.0, jujur.)

# Sampling endpoint 3x, kriteria exact match
verifikasi_output(
    prompt="Reply with exactly the word YES and nothing else.",
    check={"type": "equals", "expected": "YES"},
    n_samples=3, max_tokens=256)
```

---

## 7. Tool 5 — cek_atestasi

**File:** [`tools/cek_atestasi.py`](tools/cek_atestasi.py) +
[`tools/_tdx.py`](tools/_tdx.py) + root CA di
[`tools/_tdx_roots/intel_sgx_root_ca.pem`](tools/_tdx_roots/intel_sgx_root_ca.pem)

**Tujuan:** memverifikasi klaim atestasi TEE sebuah endpoint inference
**secara kriptografis dan beneran** — bukan sekadar "endpoint bilang
pakai TEE". Tool ini memverifikasi quote Intel TDX (DCAP, ECDSA P-256)
apa adanya.

### 7.1 Aturan kejujuran (keras)

**`verified` = True HANYA bila seluruh rantai check lolos, termasuk
status TCB + revocation (butuh collateral dari Intel PCS).** Kalau
collateral tidak bisa diambil, atau tidak ada quote sama sekali, tool
melaporkan persis apa yang dicek dan `verified` tetap `False`. Tool
ini **tidak pernah** mengklaim verifikasi tanpa bukti.

### 7.2 Apa yang diverifikasi (rantai check)

Implementasi di `verify_quote()` ([`tools/_tdx.py`](tools/_tdx.py)):

| Check | Arti |
|---|---|
| `format` | Struktur quote valid: quote v4/v5, attestation-key type 2 (ECDSA-256), TEE type 0x81 (TDX). |
| `pck_chain` | Rantai sertifikat PCK mengarah ke Intel SGX Root CA yang di-pin (PEM dibundel di `tools/_tdx_roots/`). |
| `qe_signature` | Laporan QE ditandatangani oleh kunci PCK. |
| `qe_binding` | REPORTDATA laporan QE meng-commit ke attestation key (SHA-256 dari attestation key + QE auth data; 32 byte kedua harus nol). |
| `signature` | Header quote + laporan TD ditandatangani oleh attestation key (ECDSA P-256). |
| `debug_off` | Bit `TD_ATTRIBUTES.DEBUG` **mati** (quote debug ditolak). |
| `collateral_signatures` | TCB info + QE identity ditandatangani oleh kunci signing TCB Intel (dokumen JSON bertanda tangan dari Intel PCS). |
| `collateral_fresh` | Collateral masih segar (`nextUpdate` TCB info + QE identity belum lewat). |
| `not_revoked` | Sertifikat PCK tidak ada di PCK CRL (CRL ditandatangani oleh CA penerbitnya). |
| `pck_extension` | Ekstensi SGX PCK ter-parse (FMSPC, TCB). |
| `fmspc` | FMSPC + PCE id di TCB info cocok dengan PCK. |
| `qe_identity` | Identitas QE (MRSIGNER, ISVPRODID, MISCSELECT, ATTRIBUTES) cocok dengan QE identity Intel, dan status TCB QE bisa diterima. |
| `tcb_status` | Status TCB platform + modul TDX bisa diterima (dengan advisories bila ada). |
| `collateral` | Collateral tersedia (kalau tidak ada, TCB + revocation tidak bisa dicek dan `verified` tetap False). |
| `report_data` | (Bila `expected_report_data` diisi) REPORTDATA quote sama dengan nilai yang diharapkan. |
| `measurements` | (Bila `expected_mrtd` / `expected_rtmr0..3` diisi) MRTD / RTMR0–3 cocok dengan salah satu set pengukuran yang diharapkan. |

Collateral diambil **live dari Intel PCS**
(`https://api.trustedservices.intel.com/sgx/certification/v4`):
TCB info, QE identity, dan PCK CRL — berdasarkan FMSPC platform
quote. Signature dokumen PCS diverifikasi terhadap root yang di-pin.

### 7.3 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `quote` | string | Salah satu dari `quote`/`attestation_url`/`endpoint` | Byte quote TDX sebagai base64 (atau hex). |
| `attestation_url` | string | Salah satu | URL langsung dokumen quote/report — diambil lalu diverifikasi. |
| `endpoint` | string | Salah satu | Base URL endpoint/provider — di-probing klaim TEE-nya (fallback, lihat 7.4). |
| `expected_mrtd` | string (hex, 96 karakter) | Tidak | MRTD yang diharapkan. |
| `expected_rtmr0` … `expected_rtmr3` | string (hex) | Tidak | RTMR0–3 yang diharapkan. |
| `expected_report_data` | string (hex, maks 128 karakter) | Tidak | REPORTDATA yang diharapkan. |
| `expected_tee` | string | Tidak (default `"TDX"`) | Tipe TEE yang diharapkan (`TDX`, `SGX`, `SEV-SNP`). |
| `fetch_collateral` | boolean | Tidak (default true) | Ambil TCB info / QE identity / CRL dari Intel PCS. |
| `collateral` | object | Tidak | Collateral Intel PCS yang sudah diambil sebelumnya (untuk test / cache) — berisi `tcb_info`, signature, issuer chain, CRL. |
| `trusted_root_pem` | string (PEM) | Tidak | Trust anchor pengganti root Intel yang di-pin — **hanya untuk test**. |

### 7.4 Jalur fallback (tanpa quote)

Kalau tidak ada quote sama sekali (hanya URL endpoint), tool
**hanya memprobing** endpoint: GET root + path umum
(`/attestation`, `/v1/attestation`, `/tee`,
`/.well-known/attestation`, `/health`, `/v1/models`) dan mencari
keyword TEE (`tdx`, `sgx`, `sev`, `tee`, `attestation`,
`confidential`, `enclave`, `trust domain`) di responsnya.

Jalur ini **hanya bisa bilang** "endpoint mengklaim TEE" atau
"dokumen terlihat masuk akal" — **tidak pernah "verified"**.
`verified` tetap `False` dan daftar `unverified_items` menjelaskan
apa saja yang tidak dicek (rantai signature, pengukuran, revocation).

Kalau `attestation_url` mengembalikan dokumen tapi bukan quote yang
bisa di-decode, hanya **struktur** dokumennya yang divalidasi (JSON
+ field TEE/quote, atau blob base64 + header byte) — lagi-lagi tanpa
verifikasi kriptografis.

### 7.5 Contoh pemakaian

```python
from tools.cek_atestasi import cek_atestasi

# Verifikasi quote langsung (base64/hex)
cek_atestasi(quote="<base64-quote>", expected_mrtd="<hex-96-char>")
# {"ok": True, "verified": True/False, "tee_type": "TDX",
#  "quote_version": 4, "fmspc": "...", "tcb_status": "UpToDate",
#  "qe_status": "UpToDate", "checks": [...],
#  "verified_items": [...], "unverified_items": [...], ...}

# Ambil quote dari URL lalu verifikasi
cek_atestasi(attestation_url="https://provider.example/attestation")

# Hanya probing klaim (tanpa quote) — verified selalu False
cek_atestasi(endpoint="https://llm.chutes.ai")
# {"ok": True, "verified": False, "tee_claimed": True/False,
#  "evidence": [...], "notes": "No quote available, so only ..."}
```

### 7.6 Batasan jujur

1. **Root CA CRL tidak disediakan Intel PCS** — jadi sub-check
   revocation intermediate CA dilewati (dicatat di hasil).
   Revocation **PCK leaf tetap dicek** via PCK CRL.
2. **Verifikasi quote penuh butuh quote ASLI provider** (mis.
   Chutes/Targon) — sampai quote asli tersedia, jalur quote
   dibuktikan dengan quote sintetis + collateral PCS asli (lihat
   [`tests/test_tdx.py`](tests/test_tdx.py)).
3. Tanpa quote, tool hanya bisa memprobing klaim — `verified` tetap
   False.

---

## 8. Tool 6 — edit_file

**File:** [`tools/edit_file.py`](tools/edit_file.py)

**Tujuan:** mengedit file teks di dalam workspace proyek (baca/tulis).
Diadaptasi dari tool workspace ponai v7.13, dengan tambahan keamanan
dan tiga enhancement bitel (diff preview, rollback, validasi sintaks).

### 8.1 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `filepath` (alias `path`) | string | Ya | Path file, relatif terhadap workspace atau absolut di dalamnya. |
| `old_string` | string | Tidak | Teks yang diganti. String kosong = buat file baru dengan `new_string`. |
| `new_string` | string | Ya (kecuali `rollback=True`) | Teks pengganti / isi file saat membuat. |
| `workspace` | string | Tidak (default `~/workspace/bittensor-assistant`) | Root workspace. |
| `preview_only` (alias `dry_run`) | boolean | Tidak | `True` = jangan tulis apa-apa, kembalikan diff saja (lihat 8.3). |
| `rollback` | boolean | Tidak | `True` = kembalikan file dari backup `.bak` terbaru, bukan mengedit (lihat 8.4). |

### 8.2 Pencocokan 3 tingkat + idempotensi

Penggantian dicari dalam 3 tingkat: **exact** (persis) → lalu
**whitespace-insensitive** (per baris, spasi diabaikan) → lalu
**regex** (satu penggantian pertama). Satu edit per panggilan.

**Idempotensi:** kalau `old_string` tidak ditemukan tapi `new_string`
sudah ada di file, tool melaporkan sukses dengan strategy
`"already-applied"` — model tidak boleh mengulang edit yang sama.

**Membuat file:** kalau file belum ada dan `old_string` kosong, file
dibuat berisi `new_string` (direktori induk dibuat bila perlu).
Kalau file belum ada dan `old_string` terisi → error.

**Sandbox (keamanan):** path target harus resolve di dalam workspace.
Path absolut di luar workspace dan escape `..` **ditolak**.

### 8.3 Diff preview

Setiap edit yang berhasil (dan setiap preview) mengembalikan **unified
diff beneran** (`difflib.unified_diff`, header `--- a/<nama>` /
`+++ b/<nama>` + baris `-`/`+`) di field `diff`. Parameter
`preview_only=True` (alias `dry_run=True`) mengembalikan diff **tanpa
menulis apa pun ke disk** (`"preview_only": true`).

### 8.4 Rollback

Sebelum setiap penulisan, isi lama disimpan ke backup
`<nama>.bak` di sebelah file target (selalu di dalam workspace, karena
satu direktori dengan target). Cara pakai:

- `edit_file(..., rollback=True)` — kembalikan file dari backup
  terbaru (tidak perlu `new_string`).
- Fungsi `rollback_file(filepath, workspace=...)` yang diekspos
  langsung — mengembalikan `{"ok": ..., "strategy": "rollback",
  "backup": ..., "diff": ...}`.

Tanpa backup → `ok: False` dengan error yang jelas. File `.bak`
termasuk yang dikecualikan di `.gitignore` (tidak ikut ke repo).

### 8.5 Validasi sintaks

Setelah menulis file `.py`, isinya dicek dengan `compile()`. Kalau
sintaks rusak, penulisan **otomatis di-rollback** ke isi sebelumnya
(file yang baru dibuat langsung **dihapus**) dan panggilan
mengembalikan `ok: False` + `rolled_back: True` + error yang menyebut
"sintaks" dan **nomor baris**. File non-`.py` tidak dicek.

### 8.6 Contoh pemakaian

```python
from tools.edit_file import edit_file, rollback_file

# Lihat diff dulu tanpa menulis
edit_file(filepath="notes.txt", old_string="lama", new_string="baru",
          preview_only=True)
# {"ok": True, "strategy": "exact", "occurrences": 1,
#  "diff": "--- a/notes.txt\n+++ b/notes.txt\n-...lama\n+...baru\n",
#  "preview_only": True, ...}

# Tulis beneran
edit_file(filepath="notes.txt", old_string="lama", new_string="baru")
# {"ok": True, "strategy": "exact", "occurrences": 1, "diff": "..."}

# Edit yang sama lagi -> sudah diterapkan (bukan error)
edit_file(filepath="notes.txt", old_string="lama", new_string="baru")
# {"ok": True, "strategy": "already-applied", ...}

# Buat file baru
edit_file(filepath="baru.py", old_string="", new_string="x = 1\n")

# Kembalikan ke isi sebelumnya
edit_file(filepath="notes.txt", rollback=True)
# atau: rollback_file(filepath="notes.txt")
# {"ok": True, "strategy": "rollback", "backup": ".../notes.txt.bak", ...}

# Edit .py yang sintaksnya rusak -> otomatis rollback
edit_file(filepath="a.py", old_string="x = 1", new_string="x = (")
# {"ok": False, "error": "syntax error in a.py line 1: ...",
#  "rolled_back": True, ...}
```

---

## 9. Tool 7 — run_command

**File:** [`tools/run_command.py`](tools/run_command.py)

**Tujuan:** menjalankan perintah shell di dalam workspace proyek dan
mengembalikan stdout/stderr + exit code — dengan batas aman dan
**diagnosis error otomatis** saat perintah gagal.

### 9.1 Parameter

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `command` | string | Ya | Perintah shell yang dijalankan. |
| `timeout` | integer | Tidak (default 30, maks 300) | Timeout dalam detik. |
| `workspace` | string | Tidak (default `~/workspace/bittensor-assistant`) | Working directory (cwd) perintah. |

### 9.2 Aturan & batas

- Berjalan di dalam workspace (`cwd` = workspace).
- Output digabung (stdout + stderr) dan di-cap **5000 karakter**.
- Perintah yang jelas-jelas merusak **diblokir sebelum dieksekusi**:
  `rm -rf /`, `rm --no-preserve-root`, `mkfs`, `dd` ke device,
  redirect ke block device (`> /dev/sd*`), fork bomb, `chmod`/`chown`
  pada `/`, `shutdown`/`reboot`/`poweroff`/`halt`, `init 0/6`,
  `curl | sh`, `wget | sh`.
- Shell dipakai (diperlukan untuk pipe/grep), tapi hanya setelah
  lolos blocklist.

### 9.3 Diagnosis error otomatis

Saat perintah gagal (exit code bukan 0), hasil juga berisi field
`diagnosis: {category, likely_cause, suggestion}`. Diagnosis memakai
**output LENGKAP** (sebelum di-cap 5000 karakter) supaya pola error
di akhir output tidak hilang. Pesan diagnosis berbahasa Indonesia.

| Kategori | Pemicu | Saran |
|---|---|---|
| `command-not-found` | Exit 127 / "command not found" | Periksa ejaan/nama perintah, cek instalasi dan PATH (`which` / `command -v`), instal paketnya bila belum terinstal. |
| `module-not-found` | `ModuleNotFoundError` / `ImportError` | Instal modulnya di venv proyek (`.venv/bin/pip install <modul>`); pastikan Python/venv yang dipakai sama dengan tempat modul diinstal. |
| `permission-denied` | "Permission denied" | Cek hak akses/kepemilikan (`ls -l`); beri izin eksekusi (`chmod +x`) bila file script. |
| `syntax-error` | `SyntaxError` (dengan file + nomor baris dari traceback) | Periksa sintaks Python di file/baris tersebut (kurung/kutip/indentasi); perbaiki lalu jalankan ulang. |
| `file-not-found` | `FileNotFoundError` / "No such file or directory" | Periksa path/ejaan file atau direktori (`ls <direktori>`); pastikan file sudah dibuat atau path benar relatif terhadap workspace. |
| `timeout` | Perintah tidak selesai dalam batas timeout | Naikkan timeout (maks 300 detik), atau periksa apakah perintah menunggu input / macet / terlalu lama. |
| `unknown` | Tidak ada pola yang cocok | Baris error terakhir dijadikan penyebab; periksa output lengkap dan exit code, coba jalankan manual. |

Jalur sukses **tidak** mendapat field `diagnosis`. Jalur timeout
mengembalikan diagnosis kategori `timeout` langsung (tanpa menunggu
output).

### 9.4 Contoh pemakaian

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

## 10. Backend & konfigurasi

### 10.1 Variabel environment

Semua konfigurasi backend lewat env var — ganti backend tidak perlu
ubah kode. File contoh: [`.env.example`](.env.example) (salin ke
`.env`, lalu isi). Server memuat `.env` dengan loader minimal
(`KEY=VALUE`, tanpa dependensi `python-dotenv`) dan **tidak menimpa**
env yang sudah ada.

| Variabel | Default (dev) | Keterangan |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8767/v1` | Base URL backend LLM OpenAI-compatible. Direct: `https://api.packet.ai/v1`. |
| `LLM_MODEL` | `nvidia-deepseek-v4-1-flash-nvfp4` | Model backend. |
| `LLM_API_KEY` | `proxy` (placeholder) | Wajib terisi — `tools` menolak key kosong. Untuk proxy lokal boleh placeholder (proxy mengabaikan key); URL direct butuh key asli. **Jangan pernah tulis key asli ke file yang di-commit, dan jangan print key ke log.** |
| `PORT` | `8000` | Port server web. |
| `INFERENCE_ENDPOINTS` | (kosong) | JSON list endpoint untuk mode compare `test_inference` (lihat Bab 5.2). Field kosong diambil dari `LLM_*`. |

### 10.2 Backend dev: DeepSeek via proxy packet.ai

Backend dev adalah **packet.ai DeepSeek V4.1 Flash** lewat proxy lokal
`http://127.0.0.1:8767/v1` (proxy menangani auth ke `api.packet.ai`,
jadi `LLM_API_KEY` boleh placeholder `"proxy"`). Model DeepSeek
"reasoning dulu": `max_tokens` besar (4096) dan agent membaca
`reasoning_content` kalau `content` kosong.

**Proxy 8767 mati di setiap restart VM** — hidupkan lagi sebelum
menjalankan server (perintah restart yang didokumentasikan memakai
`setsid nohup` supaya tidak mati saat sesi exec berakhir). Kalau
proxy mati, `/api/chat` mengembalikan pesan error yang jelas (bukan
crash diam-diam).

**Free tier DeepSeek rate-limit** kalau dipanggil beruntun. Agent
core sudah retry 3x + backoff; kalau masih gagal, server menampilkan
pesan ramah "coba lagi sebentar" dan user bisa coba lagi setelah
~1 menit. Free tier packet.ai berakhir **15 Des 2026** — setelah itu
backend dev perlu diganti (lihat 10.3).

### 10.3 Swap backend sebelum submit: SayGM (subnet 28)

Sebelum submit hackathon, backend diganti ke **inference Bittensor**
(yang dinilai Track 3) — cukup ganti 3 env var, tanpa ubah kode:

```bash
LLM_BASE_URL=https://api.saygm.com/v1 \
LLM_MODEL=deepseek-v4.1-flash \
LLM_API_KEY=<key SayGM> \
.venv/bin/python web/server.py
```

SayGM adalah subnet Bittensor **SN28** — gateway LLM yang
OpenAI-compatible (`https://api.saygm.com/v1`). Akun baru yang
eligible mendapat **kredit gratis $1** untuk mencoba model apa pun,
**tanpa kartu** (top-up kartu min $5; top-up crypto USDC/TAO/Alpha
min $0,01). Konfigurasi SayGM proyek ini disimpan di file
**`.env.saygm`** (di samping `.env`, **tidak ikut ke repo** —
lihat `.gitignore`). File itu berisi `LLM_BASE_URL`,
`LLM_MODEL`, dan `LLM_API_KEY` untuk SayGM; **nilainya tidak
ditulis di dokumen ini**.

**Rencana swap (disetujui user):** dev tetap DeepSeek; swap ke SayGM
+ tes **sebelum submit**. Kredit $1 dipakai **irit** (testing swap +
video demo saja, ~50–100 interaksi) dan sisanya disimpan supaya juri
bisa mencoba produk setelah submit. Kalau $1 habis, API berhenti
(prepaid, tidak auto-charge). Estimasi: $1 ≈ 500–1.800 interaksi
agent pada harga DeepSeek SayGM ($0,08 input / $0,32 output per
1M token).

**ID model persis di API SayGM belum terverifikasi** — konfirmasi saat
tes swap (nilai `LLM_MODEL` di `.env.saygm` adalah perkiraan dari
nama model di halaman pricing SayGM).

Backend lain yang OpenAI-compatible (`/chat/completions`) juga bisa
dipakai — termasuk Chutes (`https://llm.chutes.ai/v1`, **tidak ada
free tier**: pay-per-token, tanpa minimum, tanpa kartu) dan endpoint
subnet Bittensor lainnya. Targon **bukan lagi opsi inference
per-token** (sekarang sewa GPU; `https://api.targon.com/v1` sudah
mati, HTTP 410). Banding multi-endpoint bisa dites sekaligus lewat
`INFERENCE_ENDPOINTS` (Bab 5.2).

### 10.4 Menjalankan server

```bash
cd ~/workspace/bittensor-assistant
.venv/bin/python web/server.py
# lalu buka http://localhost:8000
```

Atau dengan uvicorn langsung:

```bash
.venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8000
```

Server tidak dibiarkan jalan setelah selesai dipakai (matikan saat
tidak diperlukan).

---

## 11. Web UI

### 11.1 Cara jalanin

Lihat Bab 10.4. Buka `http://localhost:8000` di browser HP/laptop.
Playground chat satu file, responsif, HP-friendly.

Contoh pertanyaan yang bisa dicoba:

- "Apa itu subnet 64 (Chutes) di Bittensor?"
- "Subnet mana yang bagus buat inference teks?"
- "Test inference: jawab 2+2"

Jawaban menampilkan chip tool yang dipakai (hijau = sukses, merah =
gagal). Kalau backend rate limited, muncul pesan ramah "coba lagi
sebentar".

### 11.2 Endpoint

| Endpoint | Metode | Keterangan |
|---|---|---|
| `/` | GET | Halaman playground chat ([`web/index.html`](web/index.html)). |
| `/api/health` | GET | Status, model, `base_url` (tanpa key), apakah backend bisa dihubungi (`backend_reachable`), dan daftar tools. |
| `/api/chat` | POST | Body `{"message": "..."}` (1–4000 karakter). Menjalankan agent dengan system prompt Bittensor + 7 tools; mengembalikan `{"answer", "tool_calls", "turns", "error"}`. Def sync (bukan async) supaya `run_agent_sync` yang memakai `asyncio.run()` aman di threadpool FastAPI. |
| `/logo.png` | GET | Logo bitel ([`assets/bitel-logo.png`](assets/bitel-logo.png)), dipakai header Web UI + favicon. |

`GET /api/health` mengecek backend dengan `GET {base_url}/models`
(timeout 3 detik). `POST /api/chat` yang gagal mengembalikan pesan
error ramah berbahasa Indonesia (rate limit → "coba lagi sebentar";
backend tidak terjangkau → cek proxy / env).

### 11.3 Identitas visual (beda dari Pena)

Web UI dipoles dengan skill motion-design (ui-ux-pro-max +
frontend-design + GSAP) — **skill yang sama** dengan landing page
Pena, tapi **identitas visualnya beda** (perintah user: "jangan sama,
bedain" — warna dan tampilannya juga):

| Aspek | bitel (Web UI ini) | Pena (landing page, pembanding) |
|---|---|---|
| Palet | Gelap charcoal-indigo `#0d0e1a` / `#171829` + **violet `#7c6cff`** (primer) + **amber `#f5a524`** (aksen: tombol Kirim, pill BITTENSOR TOOL, glow) | Lime/ink, landing terang |
| Tipografi | Monospace uppercase + letter-spacing untuk judul/meta/label/chip (nuansa terminal/dev-tool); body system-ui | Berbeda |
| Struktur | Playground tool developer (header + health + log + composer) — bukan layout/section landing page | Landing page |

Sukses = emerald, gagal = rose (semantik fungsional saja).
Logo 52px rounded dengan ring violet di header.

### 11.4 Animasi (GSAP inline, tanpa CDN)

- **GSAP 3.15.1 bundled inline** (73.357 byte, dari `npm pack
  gsap@3`, ditempel utuh di `<script>`) — **tanpa CDN apa pun**
  (CDN diblokir di HP user; grep HTML yang di-serve = 0 referensi
  eksternal, kecuali `/logo.png` lokal).
- Archetype Corporate/Premium, signature easing
  `cubic-bezier(0.2,0,0,1)`, durasi quick 120ms / standard 250ms /
  slow 450ms. Entrance header/pesan/composer dengan stagger, chip
  tool micro-cascade 40ms, error shake 350ms, tiga layer motion
  (primary + secondary + ambient glow drift + dot pulse).
- **Fallback CSS** `@keyframes` di bawah `html.no-gsap` +
  `prefers-reduced-motion` mematikan animasi.

### 11.5 System prompt

[`web/system_prompt.md`](web/system_prompt.md) (Bahasa Indonesia):
agent adalah asisten AI untuk developer Bittensor; pakai tools
kapan pun jawaban butuh data nyata; jawab ringkas dan jelas; kalau
tidak yakin, katakan tidak yakin; **jangan pernah klaim verifikasi /
atestasi yang tidak dilakukan tool**; jangan menyebut Gemma atau
model lain yang tidak dipakai proyek ini; jawab dalam bahasa user
(default Bahasa Indonesia). Kalau server tidak menemukan file itu,
dipakai fallback prompt yang sama isinya (di
[`web/server.py`](web/server.py)).

---

## 12. Testing

Semua test adalah **script standalone** — jalankan langsung dengan
venv proyek (tidak perlu pytest; pytest tidak terinstal di venv).
Exit code 0 = semua PASS.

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

### 12.1 Hasil yang diharapkan (terverifikasi 6 Des 2026)

| File test | Hasil | Yang dicek |
|---|---|---|
| `tests/test_tools.py` | **9/9 PASS** | 7 tools (cek_subnet, ambil_docs, test_inference, verifikasi_output, cek_atestasi, edit_file, run_command) + tamper test live |
| `tests/test_tdx.py` | **12/12 PASS** | Verifier TDX: quote valid → True (13 check); tamper body/QE → gagal; root salah → gagal; DEBUG on → ditolak; MRTD salah → ditolak; PCK revoked → ditolak; collateral basi → ditolak; tanpa collateral → jujur False; quote sampah → ditolak; collateral PCS asli → lolos |
| `tests/test_compare.py` | **7/7 PASS** | Banding multi-endpoint: paralel (2 request mock tiba selisih 0,000 dtk), live 2/2 paralel DeepSeek berhasil, satu endpoint gagal tidak menggagalkan yang lain |
| `tests/test_smart_routing.py` | **9/9 PASS** | Smart routing: skor seimbang (Chutes 97,0 > Targon ~40,2 > SayGM 40,0), preset termurah/terpercaya, data hilang (tunggal = 50,0), resolusi kandidat, callability (key + swap fallback + dead/no-api), mock end-to-end (SayGM terpilih, 3 skor lebih tinggi dilewati beralasan, tanpa api_key di hasil), no-callable jujur gagal, error mode/kriteria, live SATU panggilan SayGM (jawaban `YES`, biaya $0,000002) |
| `tests/test_agent_core.py` | **SELF-TEST PASS** | Agent core: tool call + jawaban |
| `tests/test_e2e.py` | **5/5 PASS** | End-to-end: agent jawab soal subnet 64, `test_inference` "What is 2+2?", `verifikasi_output` kriteria contains, server `GET /api/health` + `POST /api/chat` |
| `tests/test_edit_file_enhanced.py` | **6/6 PASS** | Diff preview, diff preview create, rollback, syntax error rollback, valid .py edit, non-.py tanpa syntax check |
| `tests/test_run_command_diagnosis.py` | **9/9 PASS** | Diagnosis: command-not-found, module-not-found, permission-denied, syntax-error (2), file-not-found, fallback unknown, backward-compat sukses/block/timeout, tool-spec menyebut diagnosis |
| `tests/test_ambil_docs_enhanced.py` | **7/7 PASS** | Ranking score, ranking excerpt, multi-source sukses, multi-source partial failure, caching, backward compat, live (opsional) |

**Total: 64 checks, 0 FAIL** (9 + 12 + 7 + 9 + 5 + 6 + 9 + 7),
ditambah self-test agent core. Terverifikasi 6 Des 2026.

### 12.2 Catatan soal test

- `test_e2e.py` butuh backend hidup (proxy + DeepSeek). Ada jeda
  antar panggilan LLM dan satu retry setelah 60 detik kalau kena
  rate limit.
- Pada satu run, `test_tools.py` sempat 7/9 karena `test_inference`
  + `verifikasi_output` (live sampling) kena **HTTP 429 rate limit**
  dari free tier DeepSeek — **bukan regresi** (tidak ada perubahan
  kode yang menyentuhnya). Setelah jeda 60 detik, retry → 9/9 PASS.
- Test `ambil_docs` yang live bersifat opsional: kalau offline, test
  itu skip dengan anggun (tetap PASS).
- Test TDX memakai quote **sintetis** (dibuat untuk test) +
  signature collateral PCS **asli** (live dari Intel PCS).
- Tes live butuh env dev (`LLM_BASE_URL=http://127.0.0.1:8767/v1`,
  `LLM_MODEL=nvidia-deepseek-v4-1-flash-nvfp4`, `LLM_API_KEY=proxy`) —
  tanpa env itu, tes live `test_inference` / `verifikasi_output`
  gagal dengan "LLM_API_KEY not set" (bukan regresi).
- Tes live smart routing memakai **SATU** panggilan pendek ke SayGM
  (biaya terukur $0,000002) — key dibaca dari `.env.saygm` di dalam
  proses tes dan tidak pernah di-print; kalau file tidak ada, tes
  live di-skip dengan anggun (tetap PASS). **Retry 6 Des 2026
  ~16:13 WIB (atas persetujuan user "Hajar ulang") — PASS lagi:**
  jawaban `YES`, biaya $0,000002, latensi 7.173 ms. Run verifikasi
  sebelumnya sempat gagal sekali karena timeout baca 120 detik ke
  api.saygm.com — flaky endpoint, bukan bug kode (router sudah
  benar memilih SayGM saat itu).

---

## 13. Keamanan & batasan yang jujur

### 13.1 Keamanan

- **Sandbox workspace:** `edit_file` dan `run_command` hanya boleh
  beroperasi di dalam workspace proyek (default
  `~/workspace/bittensor-assistant`). Path di luar workspace
  ditolak; escape `..` ditolak.
- **Blocklist `run_command`:** perintah yang jelas-jelas merusak
  diblokir sebelum dieksekusi (lihat Bab 9.2).
- **API key tidak pernah di-print** ke log atau dikembalikan di hasil
  tool. File `.env` dan `.env.saygm` (berisi key) **tidak ikut ke
  repo** (lihat `.gitignore`).
- **Root CA di-pin:** verifier TDX memakai Intel SGX Root CA yang
  di-pin fingerprint (PEM dibundel di `tools/_tdx_roots/`).
  `trusted_root_pem` (override root) hanya untuk test.
- **`cek_atestasi` tidak pernah mengklaim verifikasi tanpa bukti**
  (lihat Bab 7.1). Tanpa quote, `verified` selalu False.
- **`verifikasi_output` tidak pernah mengklaim lolos tanpa bound
  yang memenuhi threshold** (lihat Bab 6.5). Sample kecil tidak bisa
  membuktikan error rate rendah — bound-nya jujur tinggi.

### 13.2 Batasan yang jujur (yang belum bisa / butuh verifikasi)

1. **`cek_subnet` fallback tidak menyediakan `n_neurons`**
   (halaman taostats tidak mempublikasikannya). Jalur SDK yang
   menyediakan field itu.
2. **`cek_atestasi`: Root CA CRL tidak disediakan Intel PCS** —
   sub-check revocation intermediate CA dilewati (dicatat di hasil).
   Revocation PCK leaf tetap dicek via PCK CRL. Verifikasi quote
   penuh butuh quote ASLI provider (Chutes/Targon) — sampai quote
   asli tersedia, jalur quote dibuktikan dengan quote sintetis +
   collateral PCS asli.
3. **Perbandingan Chutes-vs-Targon yang sesungguhnya belum dites**
   (butuh akses inference: signup + key). Jalur compare dibuktikan
   dengan server mock lokal + endpoint dev DeepSeek. Jangan klaim
   sudah membandingkan Chutes vs Targon sebelum aksesnya dites.
4. **Harga inference adalah harga riset Des 2026 dan bisa berubah**
   — cek ulang sebelum submit. Model yang harganya tidak diketahui
   dilaporkan `"unknown"`.
5. **DeepSeek free tier rate-limit** kalau dipanggil beruntun (HTTP
   429). Agent core retry 3x; server menampilkan pesan ramah. Free
   tier packet.ai berakhir **15 Des 2026**.
6. **ID model di API SayGM TERVERIFIKASI** — `deepseek-v4.1-flash`
   dipakai dan dijawab dengan benar di tes lokal Vercel-prep
   (6 Des 2026) dan di tes live smart routing (`tests/test_smart_routing.py`,
   jawaban `YES`, biaya $0,000002). Harga SayGM di tabel
   (`tools/_common.py`): input $0,08 / output $0,32 per 1M token
   (riset saygm.com/pricing, Des 2026).
7. **Biaya inference Bittensor ditunda** oleh user — belum ada
   integrasi pembayaran / estimasi biaya on-chain TAO.
8. **httpx default rusak di VM ini** — semua pemakaian httpx wajib
   lewat `tools._common.http_client()` (lihat Bab 2.3).
9. **Tidak ada Gemma / Google / Kaggle** di proyek ini. Backend dev
   adalah packet.ai DeepSeek lewat proxy lokal; kalau proxy mati,
   backend mengembalikan error yang jelas.
10. **Kriteria juri spesifik Track 2 / Track 3** (halaman Judging
    HackQuest) belum dicek detail.
11. **Smart routing: hanya SayGM (SN28) yang bisa dipanggil gratis
    hari ini.** Chutes butuh key berbayar, Targon mati, Apex tidak
    punya API — router praktis selalu mendarat di SayGM. Endpoint
    inference gratis ke-2 (subnet lain) masih dicari; kalau ketemu,
    daftarkan di `SUBNET_ENDPOINTS` (`tools/test_inference.py`) dan
    router langsung bisa memakainya tanpa ubah logika skor. Selain
    itu, sumber biaya bisa tercampur (`usd` vs `tao`) dalam satu
    ranking — lihat kolom `cost_source` (Bab 5.7).

---

## 14. Struktur repo

```
bittensor-assistant/
├── README.md                  # Ringkasan proyek (mulai dari sini)
├── DOCS.md                    # Dokumentasi detail (file ini)
├── requirements.txt           # litellm, httpx, fastapi, uvicorn,
│                              # cryptography, bittensor
├── .env.example               # Template env var (tanpa key asli)
├── .gitignore                 # .env, .env.saygm, .venv/, __pycache__/,
│                              # *.bak, *.pyc, .DS_Store
├── agent/
│   ├── __init__.py
│   └── agent_core.py          # Agent loop single-agent + function calling
├── tools/
│   ├── __init__.py            # Registry TOOLS (7 tools)
│   ├── _common.py             # http_client, llm_chat, tabel harga, sandbox
│   ├── _tdx.py                # Parser + verifier quote TDX
│   ├── _tdx_roots/
│   │   └── intel_sgx_root_ca.pem  # Intel SGX Root CA (di-pin)
│   ├── cek_subnet.py          # Info subnet (SDK + fallback taostats)
│   ├── ambil_docs.py          # Docs + ranking + multi-sumber + cache
│   ├── test_inference.py      # Single + compare paralel multi-endpoint
│   ├── verifikasi_output.py   # Clopper-Pearson + tamper check
│   ├── cek_atestasi.py        # Verifikasi quote TDX beneran
│   ├── edit_file.py           # Diff preview + rollback + validasi sintaks
│   └── run_command.py         # Shell + diagnosis error otomatis
├── web/
│   ├── server.py              # FastAPI: /, /api/health, /api/chat, /logo.png
│   ├── index.html             # Playground chat (GSAP inline, tanpa CDN)
│   └── system_prompt.md       # System prompt agent (Bahasa Indonesia)
├── assets/
│   └── bitel-logo.png         # Logo: huruf B putih, background hitam, 1600×1600
└── tests/
    ├── test_agent_core.py     # Self-test agent core
    ├── test_tools.py          # Test 7 tools (9 test)
    ├── test_tdx.py            # Test verifier TDX (12 test)
    ├── test_compare.py        # Test banding multi-endpoint (7 test)
    ├── test_e2e.py            # End-to-end (5 test)
    ├── test_edit_file_enhanced.py    # Test edit_file (6 test)
    ├── test_run_command_diagnosis.py # Test diagnosis (9 test)
    └── test_ambil_docs_enhanced.py  # Test ambil_docs (7 test)
```

File yang **tidak ikut ke repo** (ada di `.gitignore`): `.env`,
`.env.saygm` (berisi API key), `.venv/`, `__pycache__/`, `*.bak`
(backup rollback `edit_file`), `*.pyc`, `.DS_Store`.

---

*bitel — Bittensor Tool. Dibuat untuk Bittensor Global Hackathon
(Track 3 — Build with Subnets, Track 2 — Tools). Deadline submit:
12 Januari 2027.*
