# bitel — Pitch & Go-to-Market

**In one sentence:** An AI assistant for Bittensor developers — help pick subnets, test inference, and verify outputs with confidence, not guesswork.

## The problem (real, felt by developers)

Bittensor has dozens of inference subnets, but developers who want to use them are stuck:

1. **Which subnet is good?** There is no quick way to compare output quality, latency, and price across subnets. Developers have to try them one by one, manually.
2. **Can the output be trusted?** Inference from decentralized subnets comes with no quality guarantee. One good answer does not mean consistency — developers don't know how much the output can be relied on.
3. **Is the TEE real?** Some subnets claim to run in a Trusted Execution Environment (Intel TDX), but there is no easy way for developers to verify that claim themselves.
4. **Documentation is scattered.** Subnet info, pricing, and how-to guides are scattered across many places — new developers take a long time to onboard.

As a result: developers waste hours on manual research, pick the wrong subnet, or hesitate to use decentralized inference at all.

## Target users

1. **Application developers** building on Bittensor inference subnets (need to pick a subnet + test outputs).
2. **Subnet teams** that want to validate the quality of their own subnet before promoting it.
3. **Validators / miners** evaluating subnet quality.
4. **New developers** onboarding to the Bittensor ecosystem who need a quick guide.

## The solution: bitel

An AI assistant (chat + web) with 7 Bittensor-specific tools:

- **cek_subnet** — live subnet info from the chain (neurons, price, stake, emissions).
- **test_inference** — test inference on a subnet, plus a compare mode: one prompt to several endpoints at once, then compare answers, latency, and cost.
- **verifikasi_output** — verify output quality statistically (sampling + Clopper-Pearson error bound + tamper check), so developers know how much the output can be relied on — not from a single answer alone.
- **cek_atestasi** — verify TDX quotes (Intel DCAP) all the way to the root CA, so TEE claims can be checked, not just trusted.
- **ambil_docs** — fetch + summarize Bittensor documentation (semantic search, multi-source).
- **edit_file + run_command** — help developers change code and diagnose errors during integration.

The inference backend uses a Bittensor subnet itself (SayGM, subnet 28) — bitel eats its own dog food.

## Why now & why we win

- The Bittensor ecosystem keeps growing (dozens of active subnets), but developer tooling is still minimal — the gap is real and unfilled.
- What sets bitel apart is not just being a "Bittensor chatbot": **statistical output verification + TDX attestation verification** are capabilities no other tool has. Developers don't just get an answer, they get **confidence**.
- Built on a proven pattern (agent loop + tools + OpenAI-compatible transport), tested 64/64 passing, and the backend can be swapped to any Bittensor inference provider without changing code.

## Go-to-market

1. **Open-source, free to use.** Public repo on GitHub (SlametKoplingg/bitel) with a clear setup — developers can run it themselves in minutes.
2. **Reach the Bittensor developer community.** Demos on Bittensor Discord / X, documentation that answers the most common questions ("which subnet for X?", "can this output be trusted?").
3. **Become a reference in the documentation.** Goal: bitel is mentioned as the helper tool when developers choose and test inference subnets.
4. **Iterate from developer feedback.** Next features are prioritized from real problems reported by users (e.g. which subnets are compared most often, which verification types are needed most).

## Sustainability

- **Low operating cost:** the inference backend uses Bittensor subnets (pay per token, no expensive servers); the self-hosted version is free.
- **Open model:** the core stays open-source. In the future, a hosted version (no setup) could become a light paid option for teams that don't want to self-host — the free core keeps running.
- **Community-maintained:** tools developers use tend to get contributions back (new subnets, doc fixes, verification templates).

## Summary for the judges

| Criterion (Track 3) | Evidence in bitel |
|---|---|
| Product quality & UX (30%) | New Web UI (dark, GSAP, logo), integrated chat + tools, tested locally with 4 endpoints passing |
| Integration depth (25%) | Live cek_subnet from the chain, test_inference + multi-subnet comparison, SayGM backend (SN28) |
| Market potential (20%) | Real developer problems, clear target users, go-to-market + sustainability above |
| Innovation (15%) | Statistical output verification + TDX attestation verification — a differentiator no other tool has |
| Technical execution (10%) | 64 checks, 0 failures; clean architecture; error handling + retry |

**Status:** working prototype (local), public repo, live deployment + demo video coming before the 12 Jan 2027 deadline.
