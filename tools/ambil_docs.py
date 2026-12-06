"""ambil_docs — fetch Bittensor documentation pages.

GETs docs.bittensor.com (or specific docs URLs from the params) with
httpx and returns the page title + a relevant excerpt (truncated to
~4000 chars). HTML is stripped to readable text. HTTP errors are
returned gracefully as {"ok": False, "error": ...}.

Enhanced (6 Des 2026):
- Semantic/keyword ranking: multi-word queries score every result by
  term matches (title matches weigh more than body matches, plus a
  bonus per distinct query term found). Results are returned most
  relevant first, each with a "score" field; for one URL the excerpt
  is the window around the best-matching occurrence(s).
- Multi-source: pass `urls` (list) — or a list in `url` — to fetch
  several pages at once. One failing URL never fails the rest: each
  entry carries its own ok/error, and the combined response reports
  n_ok / n_failed plus a combined_excerpt.
- Caching: successful fetches are cached in memory for 10 minutes
  (CACHE_TTL_SECONDS). A repeat request inside the TTL returns the
  cached page with "cached": True and performs no HTTP fetch.
"""
from __future__ import annotations

import re
import time
from html import unescape

import httpx

from ._common import http_client

TOOL_SPEC = {
    "name": "ambil_docs",
    "description": (
        "Fetch Bittensor documentation page(s) (docs.bittensor.com by "
        "default, or specific URLs) and return title plus relevant "
        "text excerpt(s) (max ~4000 chars each). Multi-word queries "
        "rank results by keyword relevance (title matches weigh "
        "more); results come back most relevant first, each with a "
        "score. Several URLs can be fetched at once via `urls`; one "
        "failing URL does not fail the others. Fetches are cached in "
        "memory for 10 minutes (results carry a `cached` flag)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "Docs URL to fetch (default "
                               "https://docs.bittensor.com/). Must be "
                               "on docs.bittensor.com or bittensor.com. "
                               "A list of URLs is also accepted "
                               "(same as `urls`).",
            },
            "urls": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of docs URLs to fetch at once. "
                               "Each URL is fetched independently; a "
                               "failing URL is reported as its own "
                               "ok=False entry and does not fail the "
                               "others. Results are sorted by "
                               "relevance score (most relevant first) "
                               "and combined into `combined_excerpt`.",
            },
            "query": {
                "type": "string",
                "description": "Optional keyword(s): the excerpt is "
                               "centered on the best-matching "
                               "occurrence. Multi-word queries rank "
                               "results by term matches — more query "
                               "terms matched (especially in the "
                               "title) means a higher score.",
            },
            "max_chars": {
                "type": "integer",
                "description": "Max excerpt length per result "
                               "(default 4000).",
            },
            "use_cache": {
                "type": "boolean",
                "description": "Use the 10-minute in-memory fetch "
                               "cache (default true). Set false to "
                               "force a fresh fetch.",
            },
        },
        "required": [],
    },
}

DEFAULT_URL = "https://docs.bittensor.com/"
ALLOWED_HOSTS = ("docs.bittensor.com", "bittensor.com",
                 "www.bittensor.com")
EXCERPT_DEFAULT = 4000

# In-memory fetch cache: requested URL -> (fetched_at_monotonic, page).
# Only successful (HTTP 200) fetches are cached.
CACHE_TTL_SECONDS = 600
_CACHE: dict[str, tuple[float, dict]] = {}

# Relevance scoring weights.
TITLE_TERM_WEIGHT = 10   # per occurrence of a query term in the title
TEXT_TERM_WEIGHT = 1     # per occurrence in the body text (capped)
DISTINCT_TERM_BONUS = 5  # per distinct query term found at all
MAX_TERM_OCCURRENCES = 20  # cap counted body occurrences per term


def _html_to_text(html: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if m:
        title = unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    # Drop scripts/styles/nav, then strip tags.
    text = re.sub(r"<(script|style|nav|footer|header)[^>]*>.*?</\1>",
                  " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return title, text.strip()


def _query_terms(query: str) -> list[str]:
    """Split a query into deduped lowercase terms, in order."""
    terms: list[str] = []
    seen: set[str] = set()
    for term in re.findall(r"\w+", query.lower()):
        if term not in seen:
            seen.add(term)
            terms.append(term)
    return terms


def _relevance_score(title: str, text: str, terms: list[str]) -> float:
    """Keyword relevance score for one page.

    Each distinct query term found adds a bonus; every occurrence in
    the title weighs TITLE_TERM_WEIGHT, every occurrence in the body
    TEXT_TERM_WEIGHT (capped per term so one long page cannot drown
    out the rest). No query -> 0.0 (all results tie, order kept).
    """
    if not terms:
        return 0.0
    title_l = title.lower()
    text_l = text.lower()
    score = 0.0
    for term in terms:
        title_hits = title_l.count(term)
        text_hits = min(text_l.count(term), MAX_TERM_OCCURRENCES)
        if title_hits or text_hits:
            score += DISTINCT_TERM_BONUS
        score += TITLE_TERM_WEIGHT * title_hits \
            + TEXT_TERM_WEIGHT * text_hits
    return score


def _best_excerpt(text: str, terms: list[str], max_chars: int) -> str:
    """Pick the most relevant excerpt window for `terms`.

    Single term: legacy behaviour — window centered on the first
    occurrence (500 chars of lead-in). Multi-term: score every window
    centered on a term occurrence by how many query-term hits it
    contains and take the best (earliest wins ties). No term found:
    the head of the text.
    """
    if not terms:
        return text[:max_chars]
    low = text.lower()
    if len(terms) == 1:
        idx = low.find(terms[0])
        if idx >= 0:
            start = max(0, idx - 500)
            return text[start:start + max_chars]
        return text[:max_chars]
    best_start = 0
    best_score = -1
    for term in terms:
        pos = 0
        while True:
            idx = low.find(term, pos)
            if idx < 0:
                break
            # Center the window on the anchor so the term itself is
            # always inside it (a fixed 500-char lead-in would push
            # the anchor out of short windows).
            start = max(0, idx - max_chars // 2)
            window = low[start:start + max_chars]
            score = sum(window.count(t) for t in terms)
            if score > best_score:
                best_score = score
                best_start = start
            pos = idx + 1
    if best_score < 0:
        return text[:max_chars]
    return text[best_start:best_start + max_chars]


def clear_docs_cache() -> None:
    """Drop all cached fetches (mainly for tests)."""
    _CACHE.clear()


def _cache_get(url: str) -> dict | None:
    entry = _CACHE.get(url)
    if entry is None:
        return None
    fetched_at, page = entry
    if time.monotonic() - fetched_at >= CACHE_TTL_SECONDS:
        del _CACHE[url]  # expired — fetch fresh below
        return None
    return page


def _fetch_page(url: str, use_cache: bool = True) -> dict:
    """Fetch + parse one page, honouring the in-memory cache.

    Returns {"ok": True, "url", "title", "text", "cached": bool} or
    {"ok": False, "error": ...}. Only HTTP 200 responses are cached.
    """
    if use_cache:
        cached = _cache_get(url)
        if cached is not None:
            page = dict(cached)
            page.update({"ok": True, "cached": True})
            return page
    try:
        with http_client(timeout=30.0) as client:
            client.headers["User-Agent"] = "bittensor-assistant/0.1"
            resp = client.get(url, follow_redirects=True)
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
    title, text = _html_to_text(resp.text)
    page = {"ok": True, "url": str(resp.url), "title": title,
            "text": text, "cached": False}
    if use_cache:
        _CACHE[url] = (time.monotonic(),
                       {"url": page["url"], "title": title, "text": text})
    return page


def _fetch_one(url: str, terms: list[str], max_chars: int,
               use_cache: bool = True) -> dict:
    """Fetch one URL into a per-URL result dict. Never raises; a
    disallowed host or a failed fetch becomes ok=False with its own
    error, so callers can keep the other results."""
    host = re.sub(r"^https?://", "", url).split("/")[0].lower()
    if host not in ALLOWED_HOSTS:
        return {"ok": False, "url": url, "score": 0.0, "cached": False,
                "error": f"URL host {host!r} not allowed — only "
                         f"{ALLOWED_HOSTS}"}
    page = _fetch_page(url, use_cache=use_cache)
    if not page.get("ok"):
        return {"ok": False, "url": url, "score": 0.0, "cached": False,
                "error": page.get("error", "fetch failed")}
    title, text = page["title"], page["text"]
    excerpt = _best_excerpt(text, terms, max_chars)
    return {"ok": True, "url": page["url"], "title": title,
            "excerpt": excerpt, "excerpt_chars": len(excerpt),
            "total_chars": len(text),
            "score": _relevance_score(title, text, terms),
            "cached": bool(page.get("cached"))}


def ambil_docs(**kwargs) -> dict:
    urls_param = kwargs.get("urls")
    url_param = kwargs.get("url")
    # A list passed as `url` means the same as `urls`.
    if urls_param is None and isinstance(url_param, (list, tuple)):
        urls_param = url_param
        url_param = None
    if urls_param:
        url_list = [str(u) for u in urls_param if u]
    else:
        url_list = [url_param or DEFAULT_URL]
    if not url_list:
        url_list = [DEFAULT_URL]

    query = (kwargs.get("query") or "").strip()
    terms = _query_terms(query)
    try:
        max_chars = int(kwargs.get("max_chars") or EXCERPT_DEFAULT)
    except (TypeError, ValueError):
        max_chars = EXCERPT_DEFAULT
    max_chars = max(200, min(max_chars, 20000))
    use_cache = kwargs.get("use_cache", True)
    if isinstance(use_cache, str):
        use_cache = use_cache.strip().lower() not in ("false", "0", "no")
    use_cache = bool(use_cache)

    # Sequential fetch: simple and reliable; one failure never aborts
    # the rest (each entry carries its own ok/error).
    results = [_fetch_one(u, terms, max_chars, use_cache)
               for u in url_list]
    # Most relevant first. Stable sort: ties keep request order
    # (and with no query every score is 0, so order is unchanged).
    results.sort(key=lambda r: r.get("score", 0.0), reverse=True)

    if len(results) == 1:
        # Legacy single-URL shape (+ score / cached fields).
        return results[0]

    ok_results = [r for r in results if r["ok"]]
    combined = "\n\n---\n\n".join(r["excerpt"] for r in ok_results)
    out: dict = {
        "ok": bool(ok_results),
        "results": results,
        "combined_excerpt": combined,
        "combined_chars": len(combined),
        "n_ok": len(ok_results),
        "n_failed": len(results) - len(ok_results),
        "query": query,
        "urls": url_list,
    }
    if not ok_results:
        out["error"] = "all fetches failed: " + "; ".join(
            f"{r.get('url')}: {r.get('error')}" for r in results)
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(ambil_docs(query="subnet"), indent=2)[:2000])
