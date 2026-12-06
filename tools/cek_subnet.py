"""cek_subnet — info about a Bittensor subnet.

Primary path: the official Python SDK `bittensor` 11.x, async
`bt.Client` + `bt.metagraph.fetch` on network "finney". No API key
needed — it talks to the chain directly. Two gotchas (found by
testing, 6 Dec 2026):

  * `bt.Subtensor` is the SYNC client; `bt.metagraph.fetch` is async
    and needs the async `bt.Client` (with `async with` / connect).
    Passing a Subtensor raises TypeError.
  * The SDK's `websockets` transport auto-detects the egress proxy
    from the environment — the proxy env vars must be PRESENT (removing
    them makes the TLS handshake hit the proxy IP directly and fail).
  * Neuron stake/emission are `Balance` objects: use `.alpha` for
    alpha amounts and `.tao` for TAO amounts (float() raises).

Fallback path: scrape the public taostats.io subnet page (no key —
the v1 API needs one). The page embeds subnet metadata + detail
stats in its RSC payload. The response reports which path was used
in the `source` field. The fallback CANNOT provide `n_neurons`
(the page does not publish it) — that field is null there.
"""
from __future__ import annotations

import asyncio
import time

from ._common import http_client

TOOL_SPEC = {
    "name": "cek_subnet",
    "description": (
        "Get info about a Bittensor subnet by netuid (number) or by "
        "name (e.g. 'text prompting', 'chutes'). Returns name, netuid, "
        "model/owner info and stats (stake, emission, neurons) when "
        "available. No API key needed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "netuid": {
                "type": "integer",
                "description": "Subnet netuid (0-...).",
            },
            "name": {
                "type": "string",
                "description": "Subnet name to search for "
                               "(case-insensitive substring).",
            },
            "network": {
                "type": "string",
                "description": "Bittensor network (default 'finney').",
            },
        },
        "required": [],
    },
}

# A few well-known subnets, verified live against the chain 6 Dec 2026
# (netuid 1 is Apex now — "Text Prompting" no longer exists there).
KNOWN_SUBNETS = {
    "apex": 1,
    "chutes": 64,
    "targon": 4,
    "redteam": 61,
    "saygm": 28,
    "sn1": 1,
    "sn28": 28,
    "sn64": 64,
}

_SDK_TIMEOUT_S = 90.0
_HTTP_CACHE_TTL_S = 600.0
_http_cache: dict = {"at": 0.0, "text": None}


def _run_coro(coro, timeout: float = _SDK_TIMEOUT_S):
    """Run a coroutine in a fresh event loop (in a thread when a loop
    is already running in this thread). Raises TimeoutError if it does
    not finish within `timeout` seconds."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(coro, timeout))
    import threading

    box: dict = {}

    def _target():
        try:
            box["value"] = asyncio.run(asyncio.wait_for(coro, timeout))
        except Exception as exc:  # noqa: BLE001 - forwarded to caller
            box["error"] = exc

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout + 5)
    if t.is_alive():
        raise TimeoutError(f"SDK call timed out after {timeout}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _bal_float(v, *attrs):
    """Extract a float from a bittensor Balance (via .alpha / .tao)
    or a plain number. Returns None when unavailable."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    for a in attrs:
        try:
            return float(getattr(v, a))
        except Exception:
            continue
    return None


def _via_sdk(netuid: int | None, name: str | None,
             network: str) -> dict:
    """bittensor SDK 11.x: async bt.Client + bt.metagraph.fetch."""
    import bittensor as bt

    if netuid is None and name:
        key = name.strip().lower()
        if key in KNOWN_SUBNETS:
            netuid = KNOWN_SUBNETS[key]
        else:
            return {"ok": False,
                    "error": f"cannot resolve subnet name {name!r} "
                             f"via SDK without scanning all netuids; "
                             f"known names: {sorted(KNOWN_SUBNETS)}"}
    if netuid is None:
        return {"ok": False, "error": "netuid or name is required"}

    async def _fetch():
        async with bt.Client(network=network) as client:
            return await bt.metagraph.fetch(client, netuid,
                                            commitments=False)

    mg = _run_coro(_fetch())
    if mg is None:
        return {"ok": False, "source": "bittensor-sdk",
                "error": f"subnet {netuid} does not exist"}
    neurons = mg.neurons or []
    total_alpha = sum(
        _bal_float(getattr(n, "alpha_stake", None), "alpha") or 0.0
        for n in neurons)
    total_tao = sum(
        _bal_float(getattr(n, "tao_stake", None), "tao") or 0.0
        for n in neurons)
    total_emission = sum(
        _bal_float(getattr(n, "emission", None), "alpha", "tao") or 0.0
        for n in neurons)
    return {
        "ok": True,
        "source": "bittensor-sdk",
        "netuid": netuid,
        "name": mg.name,
        "symbol": mg.symbol,
        "mechid": mg.mechid,
        "owner_hotkey": mg.owner_hotkey,
        "owner_coldkey": mg.owner_coldkey,
        "n_neurons": mg.num_uids,
        "max_uids": mg.max_uids,
        "tempo": mg.tempo,
        "block": mg.block,
        "price_tao": mg.price,
        "total_alpha": total_alpha,
        "total_stake_tao": total_tao,
        "total_emission": total_emission,
        "identity": mg.identity,
    }


def _via_http(netuid: int | None, name: str | None) -> dict:
    """Fallback: scrape the public taostats.io subnet page (no key).

    The page embeds a React-Query dehydrated state (RSC payload) with
    a metadata object per subnet (flat JSON: netuid, subnet_name,
    github_repo, subnet_url, description, contact) plus a detail
    object for the requested subnet (price, total_tao, alpha stakes,
    owner, rank, registration date). Values are in rao (1 TAO = 1e9).
    This is screen-scraping of a public page: if taostats changes its
    markup, this path degrades to ok=False with a clear error.
    n_neurons is NOT published on the page (null here).
    """
    import json as _json
    import re as _re

    def _fetch_page(url: str):
        try:
            with http_client(timeout=30.0) as client:
                resp = client.get(url, follow_redirects=True)
        except Exception as exc:
            return None, f"taostats fetch failed: {exc}"
        if resp.status_code != 200:
            return None, f"taostats HTTP {resp.status_code}"
        # RSC payload is JSON-escaped once: \" -> ", \\ -> \
        text = resp.text.replace('\\"', '"').replace('\\\\', '\\')
        return text, None

    def _metadata(text: str) -> dict:
        """netuid -> metadata dict, from flat subnet objects."""
        out = {}
        for m in _re.finditer(
                r'\{[^{}]*"subnet_name":\s*"[^"]+"[^{}]*\}', text):
            try:
                d = _json.loads(m.group(0))
            except Exception:
                continue
            if isinstance(d, dict) and "netuid" in d:
                out[int(d["netuid"])] = d
        return out

    def _scalar(window: str, key: str):
        m = _re.search(r'"%s":\s*"?([^",}\]]+)"?' % _re.escape(key),
                       window)
        return m.group(1) if m else None

    def _list_text():
        # Cached subnets list page (name resolution + metadata).
        now = time.monotonic()
        if _http_cache["text"] is not None and \
                now - _http_cache["at"] < _HTTP_CACHE_TTL_S:
            return _http_cache["text"], None
        text, err = _fetch_page("https://taostats.io/subnets")
        if err:
            return None, err
        _http_cache["text"] = text
        _http_cache["at"] = now
        return text, None

    if netuid is None and name:
        key = name.strip().lower()
        if key in KNOWN_SUBNETS:
            netuid = KNOWN_SUBNETS[key]
        else:
            text, err = _list_text()
            if err:
                return {"ok": False, "source": "taostats-html",
                        "error": err}
            for uid, meta in _metadata(text).items():
                if key in str(meta.get("subnet_name", "")).lower():
                    netuid = uid
                    break
            if netuid is None:
                return {"ok": False, "source": "taostats-html",
                        "error": f"no subnet matching name {name!r}"}
    if netuid is None:
        return {"ok": False, "error": "netuid or name is required"}

    text, err = _fetch_page(f"https://taostats.io/subnets/{netuid}")
    if err:
        return {"ok": False, "source": "taostats-html", "error": err}
    meta = _metadata(text).get(netuid)
    if meta is None:
        return {"ok": False, "source": "taostats-html",
                "error": f"subnet {netuid} not found on taostats"}
    result = {
        "ok": True,
        "source": "taostats-html",
        "netuid": netuid,
        "name": meta.get("subnet_name"),
        "github_repo": meta.get("github_repo"),
        "subnet_url": meta.get("subnet_url"),
        "subnet_contact": meta.get("subnet_contact"),
        "description": meta.get("description") or meta.get("summary"),
        "owner_hotkey": None,
        "n_neurons": None,
        "total_stake_tao": None,
        "note": "n_neurons is not published on the taostats page; "
                "the SDK path provides it.",
    }
    # Detail stats: the object holding "total_tao" (rao) for THIS subnet.
    # The page embeds several total_tao values (table rows for other
    # subnets), so anchor on the occurrence whose window contains this
    # subnet's name.
    sname = str(meta.get("subnet_name") or "")
    win = None
    total_raw = None
    for m in _re.finditer(r'"total_tao":\s*"([^"]+)"', text):
        cand = text[max(0, m.start() - 5000):m.start() + 2500]
        if sname and (f'"name":"{sname}"' in cand
                      or f'"subnet_name":"{sname}"' in cand):
            win = cand
            total_raw = m.group(1)
            break
    if win is None:
        # Fallback strategy: first total_tao on the page (the detail
        # page is about this subnet, so the first one usually is it).
        m = _re.search(r'"total_tao":\s*"([^"]+)"', text)
        if m:
            win = text[max(0, m.start() - 5000):m.start() + 2500]
            total_raw = m.group(1)
    if win is not None:
        try:
            result["total_stake_tao"] = float(total_raw) / 1e9
        except (TypeError, ValueError):
            pass
        # Detail price: the LAST "price" before total_tao in this
        # window (earlier ones belong to the price-history array).
        prices = _re.findall(r'"price":\s*"([^"]+)"',
                             win[:win.find('"total_tao"')])
        if prices:
            try:
                result["price_tao_per_alpha"] = float(prices[-1])
            except ValueError:
                pass
        try:
            result["alpha_staked"] = float(_scalar(win, "alpha_staked"))
        except (TypeError, ValueError):
            pass
        try:
            result["rank"] = int(_scalar(win, "rank"))
        except (TypeError, ValueError):
            pass
        result["owner_hotkey"] = _scalar(win, "owner")
        result["registration_timestamp"] = _scalar(
            win, "registration_timestamp")
    return result


def cek_subnet(**kwargs) -> dict:
    netuid = kwargs.get("netuid")
    name = kwargs.get("name")
    network = kwargs.get("network") or "finney"
    if netuid is not None:
        try:
            netuid = int(netuid)
        except (TypeError, ValueError):
            return {"ok": False, "error": "netuid must be an integer"}
    if netuid is None and not name:
        return {"ok": False, "error": "netuid or name is required"}
    try:
        return _via_sdk(netuid, name, network)
    except Exception as exc:
        sdk_err = f"{type(exc).__name__}: {exc}"
    fallback = _via_http(netuid, name)
    if not fallback.get("ok"):
        fallback["sdk_error"] = sdk_err
    return fallback


if __name__ == "__main__":
    import json
    print(json.dumps(cek_subnet(netuid=1), indent=2, default=str))
    print(json.dumps(cek_subnet(name="chutes"), indent=2, default=str))
