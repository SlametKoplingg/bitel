"""cek_atestasi — TEE attestation check (real TDX verification).

Verifies an Intel TDX quote (DCAP, ECDSA P-256) for real, using
tools/_tdx.py:

  * quote structure + attestation-key type + TEE type (TDX 0x81)
  * PCK certificate chain up to the pinned Intel SGX Root CA
  * QE report signed by the PCK key
  * QE report data commits to the attestation key
  * quote header + TD report signed by the attestation key
  * TD_ATTRIBUTES.DEBUG bit clear
  * collateral fetched live from Intel PCS (TCB info, QE identity,
    PCK CRL): collateral signatures, freshness, revocation, FMSPC
    match, QE identity match, platform + TDX module TCB status
  * policy: REPORTDATA and MRTD/RTMR measurements vs expected values

HONESTY RULE (hard): `verified` is True ONLY when the full chain
passes, including TCB status + revocation (collateral from Intel
PCS). If collateral cannot be fetched, or no quote is available,
the tool reports exactly what was checked and `verified` stays
False. It never claims verification without evidence.

When no quote is available at all (only an endpoint URL), the tool
falls back to probing the endpoint for TEE claims and validating the
structure of any attestation document it exposes — that path can
only say "claims TEE" / "document looks plausible", never
"verified".

Params: endpoint (base URL to probe), attestation_url (direct URL of
a quote/report document), quote (base64 or hex TDX quote bytes),
expected_mrtd / expected_rtmr0..3 (hex, measurements to compare),
expected_report_data (hex), expected_tee (default 'TDX'),
trusted_root_pem (override the pinned Intel root — tests only),
fetch_collateral (default True; set False to skip the PCS fetch).
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from urllib.parse import unquote

from ._common import http_client
from ._tdx import (AttestationError, load_pem_chain, parse_quote,
                   pck_extension, verify_chain, verify_quote,
                   pinned_root_pem)

TOOL_SPEC = {
    "name": "cek_atestasi",
    "description": (
        "Verify an Intel TDX attestation quote for real: parse the "
        "quote, verify its PCK chain to the Intel SGX Root CA, the QE "
        "report signature and binding, the quote signature, and (via "
        "Intel PCS collateral) TCB status and revocation. verified=True "
        "ONLY when the full chain passes. Without a quote it probes the "
        "endpoint for TEE claims and validates document structure only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "endpoint": {
                "type": "string",
                "description": "Base URL of the inference endpoint / "
                               "provider to probe for TEE claims.",
            },
            "attestation_url": {
                "type": "string",
                "description": "Direct URL of an attestation quote or "
                               "report document to fetch and verify.",
            },
            "quote": {
                "type": "string",
                "description": "TDX quote bytes as base64 (or hex) to "
                               "verify directly.",
            },
            "expected_mrtd": {
                "type": "string",
                "description": "Expected MRTD (hex, 96 chars) to "
                               "compare the quote's measurement against.",
            },
            "expected_rtmr0": {"type": "string",
                               "description": "Expected RTMR0 (hex)."},
            "expected_rtmr1": {"type": "string",
                               "description": "Expected RTMR1 (hex)."},
            "expected_rtmr2": {"type": "string",
                               "description": "Expected RTMR2 (hex)."},
            "expected_rtmr3": {"type": "string",
                               "description": "Expected RTMR3 (hex)."},
            "expected_report_data": {
                "type": "string",
                "description": "Expected REPORTDATA (hex, up to 128 "
                               "chars) to compare against.",
            },
            "expected_tee": {
                "type": "string",
                "description": "Expected TEE type, e.g. 'TDX', 'SGX', "
                               "'SEV-SNP' (default 'TDX').",
            },
            "trusted_root_pem": {
                "type": "string",
                "description": "PEM of a trust anchor to use instead "
                               "of the pinned Intel SGX Root CA "
                               "(tests only).",
            },
            "fetch_collateral": {
                "type": "boolean",
                "description": "Fetch TCB info / QE identity / CRL "
                               "from Intel PCS (default true).",
            },
            "collateral": {
                "type": "object",
                "description": "Pre-fetched Intel PCS collateral "
                               "(tcb_info, signatures, issuer chains, "
                               "CRLs) to use instead of fetching from "
                               "PCS — tests / cached collateral.",
            },
        },
        "required": [],
    },
}

_PCS = "https://api.trustedservices.intel.com/sgx/certification/v4"
_TEE_KEYWORDS = ("tdx", "sgx", "sev", "tee", "attestation",
                 "confidential", "enclave", "trust domain")


# ---------------------------------------------------------------------------
# Intel PCS collateral
# ---------------------------------------------------------------------------

def _pcs_get(url: str, timeout: float = 30.0):
    with http_client(timeout=timeout) as client:
        resp = client.get(url, follow_redirects=True)
    if resp.status_code != 200:
        raise AttestationError(f"Intel PCS HTTP {resp.status_code} "
                               f"for {url}")
    return resp


def _issuer_chain(resp, *names):
    for name in names:
        v = resp.headers.get(name)
        if v:
            return unquote(v).encode()
    raise AttestationError("Intel PCS response has no issuer-chain "
                           "header")


def _fetch_collateral(fmspc: str, pck_leaf):
    """Fetch TCB info, QE identity and the PCK CRL from Intel PCS.
    Returns the collateral dict for verify_quote. Raises
    AttestationError if any piece cannot be fetched."""
    tcb_resp = _pcs_get(f"{_PCS}/tcb?fmspc={fmspc}")
    tcb = tcb_resp.json()
    qe_resp = _pcs_get(f"{_PCS}/qe/identity")
    qe = qe_resp.json()
    issuer_cn = pck_leaf.issuer.rfc4514_string()
    ca = "processor" if "Processor" in issuer_cn else "platform"
    crl_resp = _pcs_get(f"{_PCS}/pckcrl?ca={ca}&encoding=der")
    return {
        "tcb_info": tcb["tcbInfo"],
        "tcb_info_signature": tcb["signature"],
        "tcb_info_issuer_chain": _issuer_chain(
            tcb_resp, "TCB-Info-Issuer-Chain",
            "sgx-tcb-info-issuer-chain"),
        "qe_identity": qe["enclaveIdentity"],
        "qe_identity_signature": qe["signature"],
        "qe_identity_issuer_chain": _issuer_chain(
            qe_resp, "sgx-enclave-identity-issuer-chain",
            "Enclave-Identity-Issuer-Chain"),
        # Intel PCS does not serve the root CA CRL; the verifier
        # skips the intermediate-CA revocation sub-check when it is
        # absent (noted in the result).
        "pck_crl": crl_resp.content,
    }


def _leaf_for_fmspc(quote, trusted_root_pem):
    """Return (pck_leaf_cert, fmspc) for a parsed quote, or (None,
    None) when the chain cannot be resolved."""
    try:
        anchors = load_pem_chain(trusted_root_pem.encode()) \
            if trusted_root_pem else load_pem_chain(pinned_root_pem())
        chain = load_pem_chain(quote.pck_chain_pem)
        leaf = verify_chain(chain, anchors=anchors)
        ext = pck_extension(leaf)
        return leaf, ext["fmspc"]
    except Exception:
        return None, None


# ---------------------------------------------------------------------------
# Quote acquisition + endpoint probing (fallback path)
# ---------------------------------------------------------------------------

def _decode_quote_blob(text: str):
    """Decode a quote from base64 or hex text. Returns bytes or None."""
    blob = text.strip()
    if not blob:
        return None
    # JSON wrapper with a quote field?
    try:
        data = json.loads(blob)
        if isinstance(data, dict):
            for key in ("quote", "td_quote", "attestation", "evidence"):
                v = data.get(key)
                if isinstance(v, str):
                    out = _decode_quote_blob(v)
                    if out is not None:
                        return out
    except Exception:
        pass
    if re.fullmatch(r"[A-Za-z0-9+/=\s]+", blob) and len(blob) > 100:
        try:
            raw = base64.b64decode(blob, validate=False)
            if len(raw) >= 48:
                return raw
        except (binascii.Error, ValueError):
            pass
    if re.fullmatch(r"[0-9a-fA-F\s]+", blob) and len(blob) > 200:
        try:
            raw = bytes.fromhex(blob)
            if len(raw) >= 48:
                return raw
        except ValueError:
            pass
    return None


def _probe_endpoint(url: str) -> dict:
    """GET the endpoint root + common attestation paths; look for TEE
    claims in the responses. Returns evidence + tee_claimed flag."""
    evidence: list[str] = []
    tee_claimed = False
    paths = ["", "/attestation", "/v1/attestation", "/tee",
             "/.well-known/attestation", "/health", "/v1/models"]
    with http_client(timeout=15.0) as client:
        client.headers["User-Agent"] = "bittensor-assistant/0.1"
        for path in paths:
            try:
                resp = client.get(url.rstrip("/") + path,
                                  follow_redirects=True)
            except Exception as exc:
                evidence.append(f"{path or '/'}: unreachable ({exc})")
                continue
            body = resp.text or ""
            low = body.lower()
            hits = [kw for kw in _TEE_KEYWORDS if kw in low]
            if hits:
                tee_claimed = True
                evidence.append(
                    f"{path or '/'}: HTTP {resp.status_code}, mentions "
                    f"{sorted(set(hits))}: {body[:300]!r}")
            else:
                evidence.append(f"{path or '/'}: HTTP {resp.status_code}, "
                                f"no TEE keywords")
    return {"tee_claimed": tee_claimed, "evidence": evidence}


def _validate_quote_doc(text: str) -> dict:
    """Structural validation of an attestation document (no quote
    bytes available). FORMAT validation only — it does NOT verify
    signatures or measurements."""
    checks: list[str] = []
    fmt_ok = False
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            keys = sorted(data.keys())
            checks.append(f"JSON object with keys: {keys}")
            if any(k.lower() in ("tee", "tee_type", "tee_technology",
                                 "attestation_type") for k in data):
                checks.append("has a TEE-type field")
            if any("quote" in k.lower() for k in data):
                checks.append("contains a quote field")
            fmt_ok = True
        else:
            checks.append("JSON parsed but not an object")
    except Exception:
        blob = text.strip()
        if re.fullmatch(r"[A-Za-z0-9+/=\s]+", blob) and len(blob) > 100:
            try:
                raw = base64.b64decode(blob, validate=False)
                checks.append(f"base64 quote blob, {len(raw)} bytes "
                              f"decoded")
                if len(raw) >= 4:
                    checks.append(f"quote header bytes: {raw[:4].hex()}")
                fmt_ok = len(raw) >= 100
            except Exception as exc:
                checks.append(f"base64 decode failed: {exc}")
        else:
            checks.append("not JSON and not a base64 quote blob")
    return {"format_ok": fmt_ok, "detail": "; ".join(checks)}


# ---------------------------------------------------------------------------
# The tool
# ---------------------------------------------------------------------------

def cek_atestasi(**kwargs) -> dict:
    endpoint = kwargs.get("endpoint") or ""
    attestation_url = kwargs.get("attestation_url") or ""
    quote_param = kwargs.get("quote") or ""
    expected_tee = (kwargs.get("expected_tee") or "TDX").upper()
    trusted_root_pem = kwargs.get("trusted_root_pem") or None
    fetch_collateral = kwargs.get("fetch_collateral", True)
    if fetch_collateral is None:
        fetch_collateral = True

    # --- acquire quote bytes -------------------------------------------
    quote_bytes = None
    quote_source = None
    if quote_param:
        quote_bytes = _decode_quote_blob(str(quote_param))
        quote_source = "quote parameter"
    if quote_bytes is None and attestation_url:
        try:
            with http_client(timeout=30.0) as client:
                client.headers["User-Agent"] = "bittensor-assistant/0.1"
                resp = client.get(attestation_url, follow_redirects=True)
        except Exception as exc:
            return {"ok": False,
                    "error": f"attestation fetch failed: {exc}"}
        if resp.status_code != 200:
            return {"ok": False, "verified": False,
                    "error": f"attestation URL HTTP {resp.status_code}"}
        quote_bytes = _decode_quote_blob(resp.text)
        if quote_bytes is not None:
            quote_source = f"attestation_url ({attestation_url})"
        else:
            # A document, but not a quote — structural validation only.
            val = _validate_quote_doc(resp.text)
            return {"ok": True, "verified": False, "tee_claimed": False,
                    "evidence": [
                        f"attestation document ({attestation_url}): "
                        f"{val['detail']}"],
                    "verified_items": [],
                    "unverified_items": [
                        "quote signature chain (Intel PCS)",
                        "measurements MRTD/RTMR vs expected values",
                        "revocation status (CRLs)",
                        "TEE type claim itself"],
                    "notes": ("The attestation URL returned a document "
                              "but no decodable TDX quote. Only its "
                              "structure was validated; nothing was "
                              "cryptographically verified.")}

    if quote_bytes is None and not endpoint:
        return {"ok": True, "verified": False, "tee_claimed": False,
                "evidence": [],
                "notes": ("No endpoint, attestation_url or quote given "
                          "— nothing to verify. Pass an endpoint to "
                          "probe for TEE claims, a quote (base64/hex), "
                          "or an attestation_url pointing at a "
                          "quote/report document."),
                "verified_items": [], "unverified_items": [
                    "quote signature chain (Intel PCS)",
                    "measurements MRTD/RTMR vs expected values",
                    "revocation status (CRLs)",
                    "TEE type claim itself"]}

    # --- full quote verification ---------------------------------------
    if quote_bytes is not None:
        try:
            quote = parse_quote(quote_bytes)
        except AttestationError as exc:
            return {"ok": True, "verified": False,
                    "quote_version": None,
                    "evidence": [f"quote does not parse: {exc}"],
                    "verified_items": [], "unverified_items": [
                        "quote format / structure"],
                    "notes": "The supplied bytes are not a valid TDX "
                             "quote."}
        # Expected measurements (only the ones the caller supplied).
        expected = {}
        for key in ("mrtd", "rtmr0", "rtmr1", "rtmr2"):
            v = kwargs.get(f"expected_{key}")
            if v:
                expected[key] = str(v)
        expected_measurements = [expected] if expected else None
        expected_report = None
        if kwargs.get("expected_report_data"):
            try:
                expected_report = bytes.fromhex(
                    str(kwargs["expected_report_data"]))
            except ValueError:
                return {"ok": False,
                        "error": "expected_report_data is not valid hex"}
        # Collateral from Intel PCS (needs the platform's FMSPC),
        # or pre-supplied (tests / cached collateral).
        collateral = kwargs.get("collateral") \
            if isinstance(kwargs.get("collateral"), dict) else None
        collateral_source = "provided" if collateral else "none"
        collateral_error = None
        _leaf, fmspc = _leaf_for_fmspc(quote, trusted_root_pem)
        if collateral is None and fetch_collateral:
            if fmspc:
                try:
                    collateral = _fetch_collateral(fmspc, _leaf)
                    collateral_source = "intel-pcs"
                except Exception as exc:
                    collateral_error = str(exc)
            else:
                collateral_error = ("could not resolve the PCK chain "
                                    "to read the platform FMSPC")
        res = verify_quote(
            quote_bytes, collateral=collateral,
            trusted_root_pem=trusted_root_pem.encode()
            if trusted_root_pem else None,
            expected_report_data=expected_report,
            expected_measurements=expected_measurements)
        verified_items = [c["name"] for c in res.checks if c["ok"]]
        unverified_items = [
            f"{c['name']}: {c['detail']}" for c in res.checks
            if not c["ok"]]
        if collateral_error:
            unverified_items.append(
                f"collateral fetch: {collateral_error}")
        notes = (
            "Full TDX verification: quote signature chain to the Intel "
            "SGX Root CA, QE report signature + attestation-key binding, "
            "quote signature, DEBUG bit, and (with Intel PCS collateral) "
            "TCB status + revocation. verified=True means every check "
            "passed. Root CA CRL is not served by Intel PCS, so the "
            "intermediate-CA revocation sub-check is skipped when no "
            "root CA CRL is supplied."
            + (f" Collateral fetch failed: {collateral_error}."
               if collateral_error else ""))
        return {"ok": True, "verified": res.verified,
                "tee_claimed": True, "tee_type": expected_tee,
                "quote_version": quote.version,
                "fmspc": fmspc,
                "quote_source": quote_source,
                "collateral_source": collateral_source,
                "tcb_status": res.tcb_status,
                "qe_status": res.qe_status,
                "advisories": res.advisories,
                "measurements": quote.body.measurements(),
                "report_data": quote.body.report_data.hex(),
                "checks": res.checks,
                "evidence": [f"{c['name']}: {c['detail']}"
                             for c in res.checks],
                "verified_items": verified_items,
                "unverified_items": unverified_items,
                "notes": notes}

    # --- endpoint probe fallback (no quote) ----------------------------
    evidence: list[str] = []
    tee_claimed = False
    verified_items: list[str] = []
    unverified_items = [
        "quote signature chain (Intel PCS) — not checked",
        "measurements MRTD/RTMR vs expected values — not checked",
        "revocation status (CRLs) — not checked",
    ]
    try:
        probe = _probe_endpoint(endpoint)
    except Exception as exc:
        return {"ok": False, "error": f"probe failed: {exc}"}
    tee_claimed = probe["tee_claimed"]
    evidence.extend(probe["evidence"])
    if tee_claimed:
        verified_items.append(
            "endpoint publicly claims TEE/attestation "
            "(keyword evidence only — claim itself NOT "
            "cryptographically verified)")
    else:
        unverified_items.append(
            "TEE claim — endpoint responses contain no TEE keywords")
    return {"ok": True, "verified": False,
            "tee_claimed": tee_claimed, "evidence": evidence,
            "verified_items": verified_items,
            "unverified_items": unverified_items,
            "notes": ("No quote available, so only the endpoint's "
                      "public TEE claims were probed. Pass a quote "
                      "(base64/hex) or an attestation_url with a quote "
                      "for real verification.")}


if __name__ == "__main__":
    import json
    print(json.dumps(cek_atestasi(), indent=2))
    print(json.dumps(cek_atestasi(endpoint="https://api.packet.ai"),
                     indent=2))
