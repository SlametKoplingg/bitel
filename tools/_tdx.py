"""Intel TDX quote (DCAP, ECDSA P-256) parsing + verification.

Implements the Intel "TDX DCAP Quoting Library API" quote format
(quote v4 with a 584-byte TD report body; quote v5 with body type 2
(TDX 1.0) or 3 (TDX 1.5, 648 bytes)) and the verification steps of the
Intel DCAP Quote Verification Library:

  * quote structure + attestation-key type + TEE type (TDX 0x81)
  * PCK certificate chain up to the pinned Intel SGX Root CA
  * QE report signed by the PCK key
  * QE report data commits to the attestation key
    (SHA-256(attestation key || QE auth data))
  * quote header + TD report signed by the attestation key
  * TD_ATTRIBUTES.DEBUG bit clear
  * with collateral (Intel PCS): TCB info + QE identity signatures,
    collateral freshness, PCK revocation (CRL), FMSPC match, QE
    identity match, platform + TDX module TCB status
  * policy: REPORTDATA and MRTD/RTMR measurements vs expected values

Pure cryptography — no network. Collateral is passed in by the
caller (cek_atestasi fetches it from Intel PCS).

HONESTY RULE (hard): `verified` is True ONLY when every performed
check passes AND collateral was supplied and verified (TCB status +
revocation are part of a complete verification). A quote whose
signature chain is valid but whose TCB/revocation could not be
checked is reported as such, with verified=False. Nothing here ever
fakes a pass.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils as ec_utils

TEE_TDX = 0x81
HEADER_LEN = 48
BODY_V4_LEN = 584
BODY_V5_TDX15_LEN = 648

_SGX_EXT_OID = "1.2.840.113741.1.13.1"

# TCB status order, best first (Intel QVL). The worst of platform and
# QE status wins.
STATUS_ORDER = ("UpToDate", "SWHardeningNeeded", "ConfigurationNeeded",
                "ConfigurationAndSWHardeningNeeded", "OutOfDate",
                "OutOfDateConfigurationNeeded", "Revoked")
ACCEPTABLE_DEFAULT = ("UpToDate", "SWHardeningNeeded")

# SHA-256 (DER) fingerprint of the Intel SGX Root CA certificate
# (public root CA, fetched from Intel; the PEM is bundled in
# tools/_tdx_roots/intel_sgx_root_ca.pem). The bundled PEM is checked
# against this fingerprint before use, so a tampered file cannot
# silently change the trust anchor.
_INTEL_SGX_ROOT_CA_DER_SHA256 = (
    "44a0196b2b99f889b8e149e95b807a350e7424964399e885a7cbb8ccfab674d3")


class AttestationError(Exception):
    """Raised when a quote / collateral does not parse or fails a check."""


@dataclass
class TdReport:
    tee_tcb_svn: bytes
    mrseam: bytes
    mrsignerseam: bytes
    seam_attributes: bytes
    td_attributes: bytes
    xfam: bytes
    mrtd: bytes
    mrconfigid: bytes
    mrowner: bytes
    mrownerconfig: bytes
    rtmrs: list
    report_data: bytes
    tee_tcb_svn2: bytes | None = None
    mrservicetd: bytes | None = None

    @property
    def debug(self) -> bool:
        return bool(self.td_attributes[0] & 0x01)

    def measurements(self) -> dict:
        return {"mrtd": self.mrtd.hex(),
                "rtmr0": self.rtmrs[0].hex(),
                "rtmr1": self.rtmrs[1].hex(),
                "rtmr2": self.rtmrs[2].hex(),
                "rtmr3": self.rtmrs[3].hex()}


@dataclass
class TdxQuote:
    raw: bytes
    version: int
    att_key_type: int
    tee_type: int
    qe_vendor_id: bytes
    header: bytes
    body: TdReport
    signed_bytes: bytes
    signature: bytes
    attestation_key: bytes
    qe_report: bytes
    qe_report_signature: bytes
    qe_auth_data: bytes
    pck_chain_pem: bytes


# ---------------------------------------------------------------------------
# Minimal DER reader (for the Intel SGX extension in the PCK certificate)
# ---------------------------------------------------------------------------

def _tlv(buf: bytes, i: int):
    tag = buf[i]
    ln = buf[i + 1]
    j = i + 2
    if ln & 0x80:
        n = ln & 0x7F
        ln = int.from_bytes(buf[j:j + n], "big")
        j += n
    return tag, buf[j:j + ln], j + ln


def _children(buf: bytes):
    out, i = [], 0
    while i < len(buf):
        tag, val, i = _tlv(buf, i)
        out.append((tag, val))
    return out


def _oid(val: bytes) -> str:
    first = val[0]
    parts, n = [first // 40, first % 40], 0
    for b in val[1:]:
        n = (n << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(n)
            n = 0
    return ".".join(map(str, parts))


# ---------------------------------------------------------------------------
# Quote parsing
# ---------------------------------------------------------------------------

def _parse_body(b: bytes, tdx15: bool) -> TdReport:
    r = TdReport(
        tee_tcb_svn=b[0:16], mrseam=b[16:64], mrsignerseam=b[64:112],
        seam_attributes=b[112:120], td_attributes=b[120:128],
        xfam=b[128:136], mrtd=b[136:184], mrconfigid=b[184:232],
        mrowner=b[232:280], mrownerconfig=b[280:328],
        rtmrs=[b[328 + 48 * i:376 + 48 * i] for i in range(4)],
        report_data=b[520:584])
    if tdx15:
        r.tee_tcb_svn2, r.mrservicetd = b[584:600], b[600:648]
    return r


def parse_quote(raw: bytes) -> TdxQuote:
    """Parse a TDX quote (v4 or v5). Raises AttestationError if the
    bytes do not look like a TDX ECDSA quote."""
    raw = bytes(raw)
    if len(raw) < HEADER_LEN + BODY_V4_LEN + 4:
        raise AttestationError("TDX quote is too short")
    version, akt, tee = struct.unpack_from("<HHI", raw, 0)
    if version == 4:
        body_off, body_len, tdx15 = HEADER_LEN, BODY_V4_LEN, False
    elif version == 5:
        btype, bsize = struct.unpack_from("<HI", raw, HEADER_LEN)
        if btype not in (2, 3) or bsize not in (584, 648):
            raise AttestationError(
                f"TDX quote v5 body type {btype} size {bsize} "
                f"is not a TD report")
        body_off, body_len, tdx15 = HEADER_LEN + 6, bsize, btype == 3
    else:
        raise AttestationError(f"unsupported quote version {version}")
    p = body_off + body_len
    signed = raw[:p]
    (sig_len,) = struct.unpack_from("<I", raw, p)
    p += 4
    sig_data = raw[p:p + sig_len]
    if len(sig_data) != sig_len or sig_len < 128 + 6:
        raise AttestationError("TDX quote signature data is truncated")
    sig, ak = sig_data[:64], sig_data[64:128]
    q = 128
    ctype, _csize = struct.unpack_from("<HI", sig_data, q)
    q += 6
    if ctype != 6:
        raise AttestationError(
            f"certification data type {ctype}; expected 6 "
            f"(QE report certification data)")
    qe_report = sig_data[q:q + 384]
    qe_sig = sig_data[q + 384:q + 448]
    q += 448
    (auth_len,) = struct.unpack_from("<H", sig_data, q)
    auth = sig_data[q + 2:q + 2 + auth_len]
    q += 2 + auth_len
    ctype2, csize2 = struct.unpack_from("<HI", sig_data, q)
    q += 6
    if ctype2 != 5:
        raise AttestationError(
            f"inner certification data type {ctype2}; expected 5 "
            f"(PCK certificate chain)")
    chain = sig_data[q:q + csize2]
    if len(chain) != csize2:
        raise AttestationError("PCK certificate chain is truncated")
    return TdxQuote(
        raw=raw, version=version, att_key_type=akt, tee_type=tee,
        qe_vendor_id=raw[12:28], header=raw[:HEADER_LEN],
        body=_parse_body(raw[body_off:body_off + body_len], tdx15),
        signed_bytes=signed, signature=sig, attestation_key=ak,
        qe_report=qe_report, qe_report_signature=qe_sig,
        qe_auth_data=auth, pck_chain_pem=chain)


# ---------------------------------------------------------------------------
# X.509 helpers
# ---------------------------------------------------------------------------

def load_pem_chain(pem: bytes) -> list:
    """Split a concatenated PEM bundle into certificates (in order)."""
    certs = []
    for block in pem.split(b"-----BEGIN CERTIFICATE-----"):
        if b"-----END CERTIFICATE-----" not in block:
            continue
        body = block.split(b"-----END CERTIFICATE-----")[0]
        try:
            certs.append(x509.load_pem_x509_certificate(
                b"-----BEGIN CERTIFICATE-----" + body +
                b"-----END CERTIFICATE-----"))
        except ValueError:
            continue
    if not certs:
        raise AttestationError("no certificates found in PEM chain")
    return certs


def _der_sha256(cert) -> str:
    return hashlib.sha256(cert.public_bytes(
        serialization.Encoding.DER)).hexdigest()


def pinned_root_pem() -> bytes:
    """Load the bundled Intel SGX Root CA PEM, verifying its DER
    fingerprint against the hardcoded pin. Raises AttestationError
    if the file is missing or does not match the pin."""
    path = Path(__file__).resolve().parent / "_tdx_roots" / \
        "intel_sgx_root_ca.pem"
    try:
        pem = path.read_bytes()
    except OSError as exc:
        raise AttestationError(
            f"bundled Intel SGX Root CA not found: {exc}") from exc
    try:
        cert = x509.load_pem_x509_certificate(pem)
    except ValueError as exc:
        raise AttestationError(
            "bundled Intel SGX Root CA is not valid PEM") from exc
    if _der_sha256(cert) != _INTEL_SGX_ROOT_CA_DER_SHA256:
        raise AttestationError(
            "bundled Intel SGX Root CA does not match the pinned "
            "fingerprint — refusing to trust it")
    return pem


def _cert_is_ca(cert) -> bool:
    try:
        return cert.extensions.get_extension_for_oid(
            x509.OID_BASIC_CONSTRAINTS).value.ca
    except x509.ExtensionNotFound:
        return False


def verify_chain(chain: list, anchors, now=None):
    """Verify a certificate chain up to one of the anchor certs.

    `chain` is a list of certificates in any order (leaf, intermediate,
    root). Links them by issuer/subject, verifies each signature and
    validity period, and requires the top certificate to match an
    anchor by DER fingerprint. Returns the leaf (end-entity) cert.
    Raises AttestationError on any failure.
    """
    if not chain:
        raise AttestationError("empty certificate chain")
    now = now or _dt.datetime.now(_dt.timezone.utc)
    if isinstance(now, str):
        now = _dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
    anchor_fps = {_der_sha256(a) for a in anchors}
    # Order the chain: leaf = the cert that is not the issuer of any
    # other cert in the list.
    by_subject = {}
    for c in chain:
        by_subject.setdefault(c.subject.rfc4514_string(), []).append(c)
    issuers = {c.issuer.rfc4514_string() for c in chain}
    leaves = [c for c in chain
              if c.subject.rfc4514_string() not in issuers]
    if len(leaves) != 1:
        raise AttestationError(
            f"cannot identify a single leaf certificate "
            f"({len(leaves)} candidates)")
    leaf = leaves[0]
    # Walk leaf -> ... -> root, verifying signatures + validity.
    cur = leaf
    seen = set()
    while True:
        fp = _der_sha256(cur)
        if fp in seen:
            raise AttestationError("certificate chain loops")
        seen.add(fp)
        if not (cur.not_valid_before_utc <= now <=
                cur.not_valid_after_utc):
            raise AttestationError(
                f"certificate {cur.subject.rfc4514_string()} is not "
                f"valid at {now.isoformat()}")
        if cur.issuer == cur.subject:
            # Self-signed root: must be a pinned anchor.
            if fp not in anchor_fps:
                raise AttestationError(
                    "chain root is not the pinned Intel SGX Root CA")
            if not _cert_is_ca(cur):
                raise AttestationError("chain root is not a CA")
            return leaf
        parent = by_subject.get(cur.issuer.rfc4514_string())
        if not parent:
            raise AttestationError(
                f"no issuer certificate for "
                f"{cur.subject.rfc4514_string()}")
        parent = parent[0]
        try:
            _verify_cert_signature(parent, cur)
        except Exception as exc:
            raise AttestationError(
                f"signature verification failed for "
                f"{cur.subject.rfc4514_string()}: {exc}") from exc
        cur = parent


def _verify_cert_signature(issuer_cert, subject_cert):
    """Verify `subject_cert`'s signature with the issuer's key.
    Handles ECDSA (P-256/384/521) and RSA PKCS#1 v1.5."""
    pub = issuer_cert.public_key()
    alg = subject_cert.signature_algorithm_oid
    data = subject_cert.tbs_certificate_bytes
    sig = subject_cert.signature
    if isinstance(pub, ec.EllipticCurvePublicKey):
        h = {x509.OID_ECDSA_WITH_SHA256: hashes.SHA256(),
             x509.OID_ECDSA_WITH_SHA384: hashes.SHA384(),
             x509.OID_ECDSA_WITH_SHA512: hashes.SHA512()}.get(alg)
        if h is None:
            raise AttestationError(
                f"unsupported ECDSA signature algorithm {alg}")
        pub.verify(sig, data, ec.ECDSA(h))
        return
    from cryptography.hazmat.primitives.asymmetric import padding
    h = {"1.2.840.113549.1.1.11": hashes.SHA256(),
         "1.2.840.113549.1.1.12": hashes.SHA384(),
         "1.2.840.113549.1.1.13": hashes.SHA512()}.get(
             alg.dotted_string)
    if h is None:
        raise AttestationError(
            f"unsupported signature algorithm {alg}")
    pub.verify(sig, data, padding.PKCS1v15(), h)


def ecdsa_raw_verify(public_key, sig_raw: bytes, data: bytes,
                     curve_bytes: int = 32,
                     algo=None) -> bool:
    """Verify a raw ECDSA signature (r||s, big-endian) over `data`."""
    if len(sig_raw) != 2 * curve_bytes:
        return False
    r = int.from_bytes(sig_raw[:curve_bytes], "big")
    s = int.from_bytes(sig_raw[curve_bytes:], "big")
    try:
        public_key.verify(ec_utils.encode_dss_signature(r, s), data,
                          ec.ECDSA(algo or hashes.SHA256()))
    except Exception:
        return False
    return True


def p256_from_raw(raw64: bytes):
    """EC P-256 public key from a raw 64-byte x||y point."""
    if len(raw64) != 64:
        raise AttestationError("attestation key is not 64 bytes")
    x = int.from_bytes(raw64[:32], "big")
    y = int.from_bytes(raw64[32:], "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


# ---------------------------------------------------------------------------
# PCK certificate SGX extension + QE report fields
# ---------------------------------------------------------------------------

def pck_extension(pck) -> dict:
    """FMSPC, PCE ID, the 16 SGX TCB component SVNs, PCESVN and CPUSVN
    from the PCK certificate's Intel SGX extension."""
    try:
        ext = pck.extensions.get_extension_for_oid(
            x509.ObjectIdentifier(_SGX_EXT_OID)).value.value
    except x509.ExtensionNotFound:
        raise AttestationError("PCK certificate has no SGX extension") \
            from None
    (_tag, seq, _), out = _tlv(ext, 0), {"comps": [0] * 16}
    for _, item in _children(seq):
        kids = _children(item)
        oid = _oid(kids[0][1])
        _tag, val = kids[1]
        if oid == _SGX_EXT_OID + ".4":
            out["fmspc"] = val.hex().upper()
        elif oid == _SGX_EXT_OID + ".3":
            out["pceid"] = val.hex().upper()
        elif oid == _SGX_EXT_OID + ".2":
            for _, t in _children(val):
                tk = _children(t)
                toid = _oid(tk[0][1])
                idx = int(toid.rsplit(".", 1)[1])
                if 1 <= idx <= 16:
                    out["comps"][idx - 1] = int.from_bytes(tk[1][1], "big")
                elif idx == 17:
                    out["pcesvn"] = int.from_bytes(tk[1][1], "big")
                elif idx == 18:
                    out["cpusvn"] = tk[1][1].hex()
    if "fmspc" not in out or "pcesvn" not in out:
        raise AttestationError("PCK SGX extension lacks FMSPC or PCESVN")
    return out


def _qe_fields(qe: bytes) -> dict:
    return {"miscselect": qe[16:20], "attributes": qe[48:64],
            "mrenclave": qe[64:96], "mrsigner": qe[128:160],
            "isvprodid": struct.unpack_from("<H", qe, 256)[0],
            "isvsvn": struct.unpack_from("<H", qe, 258)[0],
            "report_data": qe[320:384]}


# ---------------------------------------------------------------------------
# TCB evaluation + full verification
# ---------------------------------------------------------------------------

def _parse_iso(s: str) -> _dt.datetime:
    return _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _worst(*statuses):
    s = [x for x in statuses if x]
    if not s:
        return None
    return max(s, key=lambda x: STATUS_ORDER.index(x)
               if x in STATUS_ORDER else len(STATUS_ORDER))


def _masked(a: bytes, mask: bytes) -> bytes:
    return bytes(x & m for x, m in zip(a, mask))


def evaluate_tcb(quote: TdxQuote, pck: dict, tcb_info: dict):
    """Platform + TDX module TCB status from Intel's TCB info.
    Returns (worst_status, advisory_ids). Raises AttestationError if
    the TCB info does not cover this platform."""
    svn = quote.body.tee_tcb_svn
    module_status = None
    if svn[1] > 0:  # TDX module major version > 0: check module identity
        mid = f"TDX_{svn[1]:02d}"
        ident = next((m for m in tcb_info.get("tdxModuleIdentities", [])
                      if m.get("id") == mid), None)
        if ident is None:
            raise AttestationError(
                f"TCB info has no TDX module identity {mid}")
        mask = bytes.fromhex(ident["attributesMask"])
        if (bytes.fromhex(ident["mrsigner"]) != quote.body.mrsignerseam
                or _masked(quote.body.seam_attributes, mask) != _masked(
                    bytes.fromhex(ident["attributes"]), mask)):
            raise AttestationError(
                "TDX module MRSIGNERSEAM or SEAM attributes do not "
                "match the TCB info identity")
        lvl = next((l for l in ident["tcbLevels"]
                    if svn[0] >= l["tcb"]["isvsvn"]), None)
        module_status = lvl["tcbStatus"] if lvl else "Revoked"
    for lvl in tcb_info["tcbLevels"]:
        t = lvl["tcb"]
        sgx = [c["svn"] for c in t["sgxtcbcomponents"]]
        if any(p < s for p, s in zip(pck["comps"], sgx)) or \
                pck["pcesvn"] < t["pcesvn"]:
            continue
        tdx = [c["svn"] for c in t["tdxtcbcomponents"]]
        start = 2 if svn[1] > 0 else 0
        if any(svn[i] < tdx[i] for i in range(start, 16)):
            continue
        return _worst(lvl["tcbStatus"], module_status), \
            list(lvl.get("advisoryIDs", []))
    return "Revoked", []  # below every listed level


@dataclass
class TdxResult:
    quote: TdxQuote | None
    checks: list = field(default_factory=list)
    tcb_status: str | None = None
    qe_status: str | None = None
    advisories: list = field(default_factory=list)
    collateral_checked: bool = False

    @property
    def verified(self) -> bool:
        """True ONLY when checks ran, all passed, AND collateral was
        supplied and verified (TCB status + revocation are part of a
        complete verification)."""
        return bool(self.checks) and self.collateral_checked and \
            all(c["ok"] for c in self.checks)


class _Checks:
    def __init__(self):
        self.items = []

    def add(self, name, ok, detail):
        self.items.append({"name": name, "ok": bool(ok),
                           "detail": str(detail)})
        return ok

    def run(self, name, fn, detail):
        try:
            value = fn()
        except AttestationError as exc:
            self.add(name, False, str(exc))
            return None
        self.add(name, True, detail)
        return value


def _as_bytes(v):
    if v is None:
        return None
    if isinstance(v, bytes):
        return v
    if isinstance(v, str):
        return bytes.fromhex(v) if all(
            c in "0123456789abcdefABCDEF" for c in v.strip()) \
            and len(v.strip()) % 2 == 0 and v.strip() else \
            v.encode()
    return bytes(v)


def _signed_json(body, signature_hex: str, issuer_chain_pem: bytes,
                 anchors, now) -> dict:
    """Verify a PCS signed-JSON document (TCB info / QE identity):
    the issuer chain must chain to the pinned root, and the hex
    ECDSA signature must verify over the canonical body bytes."""
    signer = verify_chain(load_pem_chain(issuer_chain_pem),
                          anchors=anchors, now=now)
    body_bytes = body.encode() if isinstance(body, str) else \
        json.dumps(body, separators=(",", ":")).encode()
    sig = bytes.fromhex(signature_hex)
    if not ecdsa_raw_verify(signer.public_key(), sig, body_bytes):
        raise AttestationError("signed JSON signature does not verify")
    return json.loads(body_bytes)


def _check_collateral(ck: _Checks, q: TdxQuote, chain, pck_leaf, qe: dict,
                      col: dict, now, anchors, res: TdxResult,
                      acceptable) -> None:
    def both():
        return (
            _signed_json(col["tcb_info"], col["tcb_info_signature"],
                         col["tcb_info_issuer_chain"], anchors, now),
            _signed_json(col["qe_identity"],
                         col["qe_identity_signature"],
                         col["qe_identity_issuer_chain"], anchors, now))

    got = ck.run("collateral_signatures", both,
                 "TCB info and QE identity signed by Intel's TCB "
                 "signing key")
    if got is None:
        return
    tcb_info, qe_id = got
    res.collateral_checked = True
    t = now or _dt.datetime.now(_dt.timezone.utc)
    if isinstance(t, str):
        t = _parse_iso(t)
    fresh = t < _parse_iso(tcb_info["nextUpdate"]) and \
        t < _parse_iso(qe_id["nextUpdate"])
    ck.add("collateral_fresh", fresh,
           f"collateral nextUpdate {tcb_info['nextUpdate']} / "
           f"{qe_id['nextUpdate']} vs check time {t.isoformat()}")

    def crls():
        pck_crl_der = _as_bytes(col.get("pck_crl"))
        if pck_crl_der is None:
            raise AttestationError("no PCK CRL in collateral")
        pck_crl = x509.load_der_x509_crl(pck_crl_der)
        ca = chain[1]
        if not pck_crl.is_signature_valid(ca.public_key()):
            raise AttestationError(
                "PCK CRL is not signed by the PCK's issuing CA")
        if pck_crl.get_revoked_certificate_by_serial_number(
                pck_leaf.serial_number) is not None:
            raise AttestationError("the PCK certificate is revoked")
        root_crl_der = _as_bytes(col.get("root_ca_crl"))
        if root_crl_der is None:
            # Intel PCS does not serve the root CA CRL; the
            # intermediate-CA revocation check is skipped (noted).
            return "PCK leaf not revoked; root CA CRL unavailable, " \
                "intermediate CA revocation not checked"
        root_crl = x509.load_der_x509_crl(root_crl_der)
        root = anchors[0]
        if not root_crl.is_signature_valid(root.public_key()):
            raise AttestationError(
                "root CA CRL is not signed by the Intel root")
        if root_crl.get_revoked_certificate_by_serial_number(
                ca.serial_number) is not None:
            raise AttestationError("the PCK issuing CA is revoked")
        return "PCK leaf and its CA are absent from Intel's CRLs"

    ck.run("not_revoked", crls,
           "PCK certificate not revoked (CRL signed by its CA)")

    pck = ck.run("pck_extension", lambda: pck_extension(pck_leaf),
                 "PCK SGX extension parsed (FMSPC, TCB)")
    if pck is None:
        return
    ck.add("fmspc",
           tcb_info.get("fmspc", "").upper() == pck["fmspc"] and
           tcb_info.get("pceId", "").upper() == pck.get("pceid", ""),
           f"TCB info FMSPC {tcb_info.get('fmspc')} / PCE "
           f"{tcb_info.get('pceId')} vs PCK {pck['fmspc']} / "
           f"{pck.get('pceid')}")
    ok_id = (
        qe["mrsigner"].hex().upper() == qe_id["mrsigner"].upper()
        and qe["isvprodid"] == qe_id["isvprodid"]
        and _masked(qe["miscselect"],
                    bytes.fromhex(qe_id["miscselectMask"])) ==
        bytes.fromhex(qe_id["miscselect"])
        and _masked(qe["attributes"],
                    bytes.fromhex(qe_id["attributesMask"])) ==
        _masked(bytes.fromhex(qe_id["attributes"]),
                bytes.fromhex(qe_id["attributesMask"])))
    lvl = next((l for l in qe_id["tcbLevels"]
                if qe["isvsvn"] >= l["tcb"]["isvsvn"]), None)
    res.qe_status = lvl["tcbStatus"] if lvl else "Revoked"
    ck.add("qe_identity", ok_id and res.qe_status in acceptable,
           f"QE identity {'matches' if ok_id else 'does NOT match'}; "
           f"QE TCB {res.qe_status}")
    try:
        status, adv = evaluate_tcb(q, pck, tcb_info)
    except AttestationError as exc:
        ck.add("tcb_status", False, str(exc))
        return
    res.tcb_status, res.advisories = _worst(status, res.qe_status), adv
    ck.add("tcb_status", res.tcb_status in acceptable,
           f"platform TCB {res.tcb_status}"
           + (f" (advisories {', '.join(adv)})" if adv else "")
           + f"; accepted: {', '.join(acceptable)}")


def verify_quote(raw_quote: bytes, *, collateral: dict | None = None,
                 trusted_root_pem: bytes | None = None,
                 expected_report_data: bytes | None = None,
                 expected_measurements: list | None = None,
                 acceptable_status=ACCEPTABLE_DEFAULT,
                 allow_debug: bool = False, now=None) -> TdxResult:
    """Verify a TDX quote. Returns a TdxResult with per-check results.

    `collateral` (Intel PCS): dict with tcb_info, tcb_info_signature,
    tcb_info_issuer_chain, qe_identity, qe_identity_signature,
    qe_identity_issuer_chain, pck_crl, and optionally root_ca_crl.
    Without collateral, TCB status + revocation cannot be checked and
    `verified` stays False (the core chain checks still run and are
    reported). `trusted_root_pem` overrides the pinned Intel root
    (for tests). `expected_measurements` is a list of dicts with
    mrtd/rtmr0/rtmr1/rtmr2 hex strings; the quote must match one.
    """
    ck = _Checks()
    try:
        q = parse_quote(raw_quote)
    except (AttestationError, struct.error, IndexError) as exc:
        ck.add("format", False, f"quote does not parse: {exc}")
        return TdxResult(None, ck.items)
    ck.add("format", q.att_key_type == 2 and q.tee_type == TEE_TDX,
           f"quote v{q.version}, attestation key type "
           f"{q.att_key_type} (2 = ECDSA-256), TEE type "
           f"{hex(q.tee_type)} (0x81 = TDX)")
    if trusted_root_pem is not None:
        anchors = load_pem_chain(trusted_root_pem)
    else:
        anchors = load_pem_chain(pinned_root_pem())
    try:
        chain = load_pem_chain(q.pck_chain_pem)
    except AttestationError as exc:
        ck.add("pck_chain", False, str(exc))
        return TdxResult(q, ck.items)
    pck_leaf = ck.run(
        "pck_chain",
        lambda: verify_chain(chain, anchors=anchors, now=now),
        "PCK certificate chains to the pinned Intel SGX Root CA")
    if pck_leaf is not None:
        ck.add("qe_signature",
               ecdsa_raw_verify(pck_leaf.public_key(),
                                q.qe_report_signature, q.qe_report),
               "QE report signed by the PCK key")
    else:
        ck.add("qe_signature", False, "no trusted PCK key")
    qe = _qe_fields(q.qe_report)
    ck.add("qe_binding",
           qe["report_data"][:32] == hashlib.sha256(
               q.attestation_key + q.qe_auth_data).digest()
           and qe["report_data"][32:] == b"\x00" * 32,
           "QE report data commits to the attestation key")
    try:
        ak_pub = p256_from_raw(q.attestation_key)
        sig_ok = ecdsa_raw_verify(ak_pub, q.signature, q.signed_bytes)
    except AttestationError as exc:
        sig_ok = False
        ck.add("signature", False, str(exc))
    else:
        ck.add("signature", sig_ok,
               "quote header and TD report signed by the attestation key")
    ck.add("debug_off", allow_debug or not q.body.debug,
           f"TD_ATTRIBUTES {q.body.td_attributes.hex()}: DEBUG "
           f"{'on' if q.body.debug else 'off'}")
    res = TdxResult(q)
    if collateral is not None and pck_leaf is not None:
        _check_collateral(ck, q, chain, pck_leaf, qe, collateral, now,
                          anchors, res, tuple(acceptable_status))
    else:
        ck.add("collateral", False,
               "no collateral supplied — TCB status and revocation "
               "NOT checked (fetch from Intel PCS to complete "
               "verification)")
    if expected_report_data is not None:
        ck.add("report_data",
               q.body.report_data ==
               bytes(expected_report_data).ljust(64, b"\x00"),
               "REPORTDATA equals the expected value")
    if expected_measurements is not None:
        m = q.body.measurements()
        hit = any(all(m.get(k, "").lower() == str(v).lower()
                      for k, v in ref.items()
                      if k in ("mrtd", "rtmr0", "rtmr1", "rtmr2"))
                  for ref in expected_measurements)
        ck.add("measurements", hit,
               f"MRTD {m['mrtd'][:16]}... and RTMR0-2 "
               f"{'match' if hit else 'do NOT match'} an expected "
               f"measurement set")
    res.checks = ck.items
    return res
