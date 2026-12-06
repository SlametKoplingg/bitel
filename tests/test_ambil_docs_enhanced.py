"""Enhanced ambil_docs tests: ranking, multi-source, caching.

Run with the project venv:
    ~/workspace/bittensor-assistant/.venv/bin/python \
        tests/test_ambil_docs_enhanced.py

Hermetic by design: ranking is tested on the internal scoring /
excerpt helpers with local text fixtures, and multi-source + caching
are tested through a fake http_client (no live docs.bittensor.com,
no network). The one live test at the end degrades to a PASS-skip
when the network/backend is unreachable.
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import importlib  # noqa: E402

# NB: `tools.ambil_docs` attribute is shadowed by the `ambil_docs`
# function imported in tools/__init__.py, so load the module object
# explicitly instead of `import tools.ambil_docs as ad`.
ad = importlib.import_module("tools.ambil_docs")  # noqa: E402
from tools import TOOLS  # noqa: E402


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


# ---------------------------------------------------------------- fixtures
SUBNETS_URL = "https://docs.bittensor.com/subnets"
VALIDATORS_URL = "https://docs.bittensor.com/validators"
MINERS_URL = "https://docs.bittensor.com/miners"
DEFAULT_URL = "https://docs.bittensor.com/"

HTML_SUBNETS = """<html><head><title>Subnets | Bittensor Docs</title></head>
<body><h1>Subnets</h1>
<p>Bittensor subnets are independent networks. Each subnet has its own
validators and miners. Validators stake TAO on a subnet, miners serve
the subnet, and the subnet owner sets subnet parameters. Subnet
registration costs TAO, and every subnet emits rewards to its
validators and miners.</p>
<p>Advanced subnet mechanics: emission, stake, and validator weight
on each subnet. A validator validates miner outputs on every subnet
it serves, and subnet incentives follow validator stake.</p>
</body></html>"""

HTML_VALIDATORS = """<html><head><title>Validators | Bittensor Docs</title></head>
<body><h1>Validators</h1>
<p>Validators evaluate miner outputs and set weights. A validator
stakes TAO, runs validation, and earns a share of emission. Becoming
a validator requires stake and a running node. Validators are the
backbone of each subnet they serve.</p>
</body></html>"""

HTML_MINERS = """<html><head><title>Miners | Bittensor Docs</title></head>
<body><h1>Miners</h1>
<p>Miners answer validator queries and earn emission. A miner serves
one subnet at a time. Miners compete on response quality.</p>
</body></html>"""

HTML_HOME = """<html><head><title>Bittensor Docs</title></head>
<body><h1>Bittensor Documentation</h1>
<p>Welcome to the Bittensor docs. Learn about subnets, validators,
miners, staking, and the network.</p>
</body></html>"""

PAGES = {
    SUBNETS_URL: (HTML_SUBNETS, 200),
    VALIDATORS_URL: (HTML_VALIDATORS, 200),
    MINERS_URL: (HTML_MINERS, 200),
    DEFAULT_URL: (HTML_HOME, 200),
    "https://docs.bittensor.com/nope": ("", 404),
}


class _FakeResp:
    def __init__(self, url, text, status=200):
        self.status_code = status
        self.text = text
        self.url = url


class _FakeClient:
    """Stands in for tools._common.http_client(); counts GETs."""

    def __init__(self, calls):
        self.calls = calls
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, follow_redirects=True):
        self.calls.append(url)
        text, status = PAGES.get(url, ("", 404))
        return _FakeResp(url, text, status)


class _FakeHttp:
    """Context manager that swaps ad.http_client for the fake one."""

    def __init__(self):
        self.calls: list[str] = []
        self._orig = ad.http_client

    def __enter__(self):
        ad.clear_docs_cache()
        ad.http_client = lambda timeout=30.0: _FakeClient(self.calls)
        return self

    def __exit__(self, *exc):
        ad.http_client = self._orig
        ad.clear_docs_cache()
        return False


# ------------------------------------------------------------------- ranking
def test_ranking_score():
    # More query terms matched -> higher score.
    title = "Subnets | Bittensor Docs"
    text_both = "subnet validator " * 3
    text_one = "subnet subnet subnet subnet subnet subnet"
    s_both = ad._relevance_score(title, text_both, ["subnet", "validator"])
    s_one = ad._relevance_score(title, text_one, ["subnet", "validator"])
    assert s_both > s_one, (s_both, s_one)
    # Same body, term in the title beats term only in the body.
    s_title = ad._relevance_score("Validators | Docs", "plain text",
                                  ["validator"])
    s_body = ad._relevance_score("Other | Docs",
                                 "validator validator", ["validator"])
    assert s_title > s_body, (s_title, s_body)
    # No query -> 0.0 for every page (ties keep request order).
    assert ad._relevance_score(title, text_both, []) == 0.0
    # Term counts: page matching the query outranks one that does not.
    s_sub = ad._relevance_score("Subnets | Bittensor Docs",
                                "subnet subnet subnet", ["subnet"])
    s_val = ad._relevance_score("Validators | Bittensor Docs",
                                "validator validator", ["subnet"])
    assert s_sub > s_val, (s_sub, s_val)
    return _report("ranking score",
                   True, f"(both-terms={s_both} > one-term={s_one}; "
                         f"title={s_title} > body-only={s_body})")


def test_ranking_excerpt():
    # Long first section mentions only "subnet"; the later section is
    # dense in both "subnet" and "validator".
    filler = ("subnet background notes. " * 40)  # ~1040 chars, subnet only
    dense = ("validator subnet weight. " * 16)  # both terms, dense
    text = filler + "\n\n" + dense
    terms = ad._query_terms("subnet validator")
    assert terms == ["subnet", "validator"], terms
    excerpt = ad._best_excerpt(text, terms, 400)
    assert "validator" in excerpt.lower(), excerpt[:120]
    assert "subnet" in excerpt.lower()
    # Single-term query keeps the legacy behaviour: window centered
    # on the FIRST occurrence (500 chars of lead-in).
    idx = text.lower().find("validator")
    expected = text[max(0, idx - 500):max(0, idx - 500) + 400]
    assert ad._best_excerpt(text, ["validator"], 400) == expected
    # No term found -> head of the text.
    assert ad._best_excerpt(text, ["nonexistent"], 400) == text[:400]
    assert ad._best_excerpt(text, [], 400) == text[:400]
    return _report("ranking excerpt",
                   True, "(multi-word window holds both terms; "
                         "single-term == legacy first-occurrence window)")


# -------------------------------------------------------------- multi-source
def test_multi_source_success():
    fn = TOOLS["ambil_docs"]["func"]
    with _FakeHttp():
        r = fn(urls=[VALIDATORS_URL, SUBNETS_URL],
               query="subnet validator")
        assert r["ok"] and r["n_ok"] == 2 and r["n_failed"] == 0, r
        assert len(r["results"]) == 2
        # Sorted by score, most relevant first: the subnets page
        # matches both terms heavily; validators matches less.
        assert r["results"][0]["url"] == SUBNETS_URL, r["results"]
        assert r["results"][0]["score"] > r["results"][1]["score"], r
        assert all(res["ok"] for res in r["results"])
        assert all("score" in res and "cached" in res
                   for res in r["results"])
        assert "subnet" in r["combined_excerpt"].lower()
        assert "validator" in r["combined_excerpt"].lower()
        assert r["combined_chars"] == len(r["combined_excerpt"])
        # A list passed as `url` behaves the same as `urls`.
        r2 = fn(url=[SUBNETS_URL, MINERS_URL], query="subnet")
        assert r2["ok"] and r2["n_ok"] == 2, r2
        assert r2["results"][0]["url"] == SUBNETS_URL, r2["results"]
    return _report("multi-source success",
                   True, "(2 URLs merged, sorted by score desc, "
                         "combined_excerpt holds both pages)")


def test_multi_source_partial_failure():
    fn = TOOLS["ambil_docs"]["func"]
    with _FakeHttp() as fake:
        r = fn(urls=[SUBNETS_URL,
                     "https://example.com/",          # host not allowed
                     "https://docs.bittensor.com/nope"],  # HTTP 404
               query="subnet")
        assert r["ok"] is True, r          # one good URL -> overall ok
        assert r["n_ok"] == 1 and r["n_failed"] == 2, r
        good = [x for x in r["results"] if x["ok"]]
        bad = [x for x in r["results"] if not x["ok"]]
        assert len(good) == 1 and good[0]["url"] == SUBNETS_URL
        assert len(bad) == 2 and all("error" in x for x in bad)
        assert any("not allowed" in x["error"] for x in bad), bad
        assert any("404" in x["error"] for x in bad), bad
        assert "subnet" in r["combined_excerpt"].lower()
        # All URLs failing -> overall ok False, but results still listed.
        r2 = fn(urls=["https://example.com/",
                      "https://docs.bittensor.com/nope"])
        assert r2["ok"] is False and r2["n_ok"] == 0, r2
        assert len(r2["results"]) == 2 and "error" in r2
        assert len(fake.calls) == 3, fake.calls  # host-rejected URL
        # never even fetched (2 in 1st call + 1 in 2nd)
    return _report("multi-source partial failure",
                   True, "(good URL survives 2 bad ones; all-bad -> "
                         "ok=False with per-URL errors)")


# -------------------------------------------------------------------- caching
def test_caching():
    fn = TOOLS["ambil_docs"]["func"]
    with _FakeHttp() as fake:
        r1 = fn(url=SUBNETS_URL, query="subnet")
        assert r1["ok"] and r1["cached"] is False, r1
        assert len(fake.calls) == 1, fake.calls
        r2 = fn(url=SUBNETS_URL, query="subnet")
        assert r2["ok"] and r2["cached"] is True, r2
        assert len(fake.calls) == 1, fake.calls  # no second fetch
        assert r2["excerpt"] == r1["excerpt"]
        # Multi-source second call is also served from cache.
        r3 = fn(urls=[SUBNETS_URL, VALIDATORS_URL], query="subnet")
        assert r3["results"][0]["cached"] is True
        assert r3["results"][1]["cached"] is False  # first fetch
        assert len(fake.calls) == 2, fake.calls
        r4 = fn(urls=[SUBNETS_URL, VALIDATORS_URL], query="subnet")
        assert all(x["cached"] for x in r4["results"])
        assert len(fake.calls) == 2, fake.calls
        # Expired entry (>10 min) is fetched again.
        ts, page = ad._CACHE[SUBNETS_URL]
        ad._CACHE[SUBNETS_URL] = (time.monotonic()
                                  - ad.CACHE_TTL_SECONDS - 1, page)
        r5 = fn(url=SUBNETS_URL, query="subnet")
        assert r5["ok"] and r5["cached"] is False, r5
        assert len(fake.calls) == 3, fake.calls
        # use_cache=False bypasses the cache entirely.
        r6 = fn(url=SUBNETS_URL, query="subnet", use_cache=False)
        assert r6["ok"] and r6["cached"] is False, r6
        assert len(fake.calls) == 4, fake.calls
        r7 = fn(url=SUBNETS_URL, query="subnet")
        assert r7["cached"] is True, r7  # bypass did not poison cache
        assert len(fake.calls) == 4, fake.calls
    return _report("caching",
                   True, "(2nd call cached=True, 0 extra fetches; "
                         "expired entry refetched; use_cache=False "
                         "bypasses)")


# ------------------------------------------------------------ backward compat
def test_backward_compat():
    fn = TOOLS["ambil_docs"]["func"]
    with _FakeHttp():
        # Default URL, no query: legacy single-URL shape.
        r = fn()
        assert r["ok"] and r["url"] == DEFAULT_URL, r
        assert r["title"] == "Bittensor Docs", r
        assert r["excerpt"] and r["excerpt_chars"] == len(r["excerpt"])
        assert r["total_chars"] > 0 and r["score"] == 0.0
        # Single-term query: excerpt centered on first occurrence.
        r2 = fn(url=SUBNETS_URL, query="validator")
        assert r2["ok"] and "validator" in r2["excerpt"].lower(), r2
        assert r2["score"] > 0, r2
        # Disallowed host still rejected exactly as before.
        r3 = fn(url="https://example.com/")
        assert not r3["ok"] and "not allowed" in r3["error"], r3
        # max_chars clamp still applies (200..20000).
        r4 = fn(url=SUBNETS_URL, max_chars=50)
        assert r4["ok"] and r4["excerpt_chars"] == 200, r4
    return _report("backward compat",
                   True, "(default URL + no query, single-term query, "
                         "host reject, max_chars clamp)")


# ------------------------------------------------------------------ live opt
def test_live_optional():
    """Live fetch of the real docs site; PASS-skip when offline."""
    fn = TOOLS["ambil_docs"]["func"]
    ad.clear_docs_cache()
    try:
        r = fn(query="subnet")
    except Exception as exc:  # noqa: BLE001 - network may be absent
        return _report("live (optional)", True,
                       f"SKIP (exception: {type(exc).__name__})")
    if not r.get("ok"):
        return _report("live (optional)", True,
                       f"SKIP (no network: {str(r.get('error'))[:100]})")
    assert r["excerpt"] and r.get("score", 0) > 0, r
    return _report("live (optional)", True,
                   f"(title={r.get('title')!r}, "
                   f"excerpt={r.get('excerpt_chars')} chars, "
                   f"score={r.get('score')})")


if __name__ == "__main__":
    results = []
    for t in (test_ranking_score, test_ranking_excerpt,
              test_multi_source_success, test_multi_source_partial_failure,
              test_caching, test_backward_compat, test_live_optional):
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
