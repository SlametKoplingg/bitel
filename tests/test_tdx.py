"""Tests for the TDX quote verifier (tools/_tdx.py).

Builds SYNTHETIC TDX quotes v4 from scratch (test CA chain, test PCK
leaf, test attestation key, test collateral signed by a test TCB
signing key) and verifies that the verifier accepts a good quote and
rejects tampered / wrong-chain / debug / revoked / stale variants.

Run standalone: ~/workspace/bittensor-assistant/.venv/bin/python tests/test_tdx.py
or: .../python -m pytest tests/test_tdx.py -v

A live test (test_real_pcs_collateral) fetches REAL TCB info + QE
identity from Intel PCS and verifies their signatures against the
pinned Intel root — it is skipped gracefully when PCS is unreachable.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils as ec_utils
from cryptography.x509.oid import NameOID

from tools._tdx import (AttestationError, parse_quote, verify_quote,
                        pinned_root_pem, load_pem_chain, verify_chain,
                        _signed_json)

# ---------------------------------------------------------------------------
# Minimal DER helpers (for the SGX extension + quote building)
# ---------------------------------------------------------------------------

def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(content)) + content


def _oid_der(dotted: str) -> bytes:
    parts = [int(p) for p in dotted.split(".")]
    out = bytes([40 * parts[0] + parts[1]])
    for p in parts[2:]:
        enc = [p & 0x7F]
        p >>= 7
        while p:
            enc.append(0x80 | (p & 0x7F))
            p >>= 7
        out += bytes(reversed(enc))
    return _tlv(0x06, out)


def _int_der(n: int) -> bytes:
    b = n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return _tlv(0x02, b)


def _oct_der(b: bytes) -> bytes:
    return _tlv(0x04, b)


def _seq_der(*items: bytes) -> bytes:
    return _tlv(0x30, b"".join(items))


def _sgx_ext_value(fmspc: bytes, pceid: bytes, comps, pcesvn: int,
                   cpusvn: bytes) -> bytes:
    """DER of the Intel SGX extension (OID 1.2.840.113741.1.13.1)."""
    base = "1.2.840.113741.1.13.1"
    tcb_items = []
    for i, svn in enumerate(comps, start=1):
        tcb_items.append(_seq_der(_oid_der(f"{base}.2.{i}"),
                                  _int_der(svn)))
    tcb_items.append(_seq_der(_oid_der(f"{base}.2.17"), _int_der(pcesvn)))
    tcb_items.append(_seq_der(_oid_der(f"{base}.2.18"),
                              _oct_der(cpusvn)))
    return _seq_der(
        _seq_der(_oid_der(f"{base}.4"), _oct_der(fmspc)),
        _seq_der(_oid_der(f"{base}.3"), _oct_der(pceid)),
        _seq_der(_oid_der(f"{base}.2"), _seq_der(*tcb_items)))


# ---------------------------------------------------------------------------
# Test PKI: root -> PCK Platform CA -> PCK leaf ; TCB signing cert
# ---------------------------------------------------------------------------

def _ec_key():
    return ec.generate_private_key(ec.SECP256R1())


def _name(cn: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Test"),
        x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(subject_cn, issuer_cn, subject_key, issuer_key, *, is_ca,
          sgx_ext=None, serial=1, days=365):
    now = _dt.datetime.now(_dt.timezone.utc)
    b = (x509.CertificateBuilder()
         .subject_name(_name(subject_cn))
         .issuer_name(_name(issuer_cn))
         .public_key(subject_key.public_key())
         .serial_number(serial)
         .not_valid_before(now - _dt.timedelta(days=1))
         .not_valid_after(now + _dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None),
                        critical=True)
         .add_extension(
             x509.SubjectKeyIdentifier.from_public_key(
                 subject_key.public_key()), critical=False)
         .add_extension(
             x509.AuthorityKeyIdentifier.from_issuer_public_key(
                 issuer_key.public_key()), critical=False))
    if sgx_ext is not None:
        b = b.add_extension(
            x509.UnrecognizedExtension(
                x509.ObjectIdentifier("1.2.840.113741.1.13.1"),
                sgx_ext), critical=False)
    return b.sign(issuer_key, hashes.SHA256())


def _pem(cert) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def _raw_sig(priv, data: bytes) -> bytes:
    der = priv.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = ec_utils.decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _pub_raw(pub) -> bytes:
    n = pub.public_numbers()
    return n.x.to_bytes(32, "big") + n.y.to_bytes(32, "big")


# ---------------------------------------------------------------------------
# Synthetic quote + collateral builder
# ---------------------------------------------------------------------------

FMSPC = bytes.fromhex("AABBCCDDEEFF")
PCEID = bytes.fromhex("0000")
COMPS = [1] * 16
PCESVN = 1
CPUSVN = bytes.fromhex("00" * 16)
MRSIGNER_QE = bytes.fromhex("11" * 32)
MRTD = bytes.fromhex("22" * 48)
RTMRS = [bytes.fromhex(f"{0x30 + i:02x}" * 48) for i in range(4)]
QE_VENDOR_ID = bytes.fromhex("939a7233f79c4ca9940a0db3957f0607")  # Intel
NOW = _dt.datetime(2026, 12, 6, 12, 0, 0, tzinfo=_dt.timezone.utc)


class Fixture:
    """A complete synthetic TDX attestation: quote + collateral."""

    def __init__(self, *, debug=False, tamper_body=False,
                 tamper_qe=False, revoked=False, stale_collateral=False,
                 wrong_root=False):
        # --- PKI ---
        self.root_key = _ec_key()
        self.root_cert = _cert("Test SGX Root CA", "Test SGX Root CA",
                               self.root_key, self.root_key, is_ca=True,
                               serial=0x1000)
        self.ca_key = _ec_key()
        self.ca_cert = _cert("Test SGX PCK Platform CA",
                             "Test SGX Root CA", self.ca_key, self.root_key,
                             is_ca=True, serial=0x1001)
        self.pck_key = _ec_key()
        sgx_ext = _sgx_ext_value(FMSPC, PCEID, COMPS, PCESVN, CPUSVN)
        self.pck_cert = _cert("Test SGX PCK", "Test SGX PCK Platform CA",
                              self.pck_key, self.ca_key, is_ca=False,
                              sgx_ext=sgx_ext, serial=0x2001)
        self.tcb_key = _ec_key()
        self.tcb_cert = _cert("Test SGX TCB Signing", "Test SGX Root CA",
                              self.tcb_key, self.root_key, is_ca=False,
                              serial=0x1002)
        self.trusted_root_pem = _pem(self.root_cert)
        if wrong_root:
            other_key = _ec_key()
            other_root = _cert("Other Root", "Other Root", other_key,
                               other_key, is_ca=True, serial=0x9999)
            self.trusted_root_pem = _pem(other_root)

        # --- Attestation key + QE report ---
        self.ak_key = _ec_key()
        self.ak_pub = _pub_raw(self.ak_key.public_key())
        self.auth_data = b"test-auth-data"
        qe_report_data = hashlib.sha256(
            self.ak_pub + self.auth_data).digest() + b"\x00" * 32
        qe = bytearray(384)
        qe[16:20] = b"\x00" * 4            # miscselect
        qe[48:64] = b"\x00" * 16           # attributes
        qe[64:96] = bytes.fromhex("33" * 32)   # mrenclave
        qe[128:160] = MRSIGNER_QE
        struct.pack_into("<H", qe, 256, 1)    # isvprodid
        struct.pack_into("<H", qe, 258, 3)    # isvsvn
        qe[320:384] = qe_report_data
        self.qe_report = bytes(qe)
        self.qe_sig = _raw_sig(self.pck_key, self.qe_report)

        # --- TD body ---
        body = bytearray(584)
        body[0:16] = bytes([2] + [1] * 15)    # tee_tcb_svn
        body[16:64] = bytes.fromhex("44" * 48)    # mrseam
        body[64:112] = bytes.fromhex("55" * 48)   # mrsignerseam
        body[112:120] = b"\x00" * 8          # seam attributes
        td_attr = bytearray(8)
        if debug:
            td_attr[0] = 0x01
        body[120:128] = bytes(td_attr)       # td attributes
        body[128:136] = bytes.fromhex("66" * 8)   # xfam
        body[136:184] = MRTD
        body[184:232] = bytes.fromhex("77" * 48)  # mrconfigid
        body[232:280] = bytes.fromhex("88" * 48)  # mrowner
        body[280:328] = bytes.fromhex("99" * 48)  # mrownerconfig
        for i, rtmr in enumerate(RTMRS):
            body[328 + 48 * i:376 + 48 * i] = rtmr
        body[520:584] = hashlib.sha256(b"test-report-data").digest() \
            + hashlib.sha256(b"test-report-data-2").digest()
        self.body = bytes(body)

        # --- header + quote signature ---
        # Header: version(2) + att_key_type(2) + tee_type(4) +
        # reserved(4) + qe_vendor_id(16) + user_data(20) = 48 bytes.
        header = struct.pack("<HHI", 4, 2, 0x81) + b"\x00" * 4 + \
            QE_VENDOR_ID + b"\x00" * 20
        assert len(header) == 48
        self.header = header
        self.quote_sig = _raw_sig(self.ak_key, header + self.body)
        if tamper_body:
            # Tamper AFTER signing, so the signature must fail.
            b2 = bytearray(self.body)
            b2[140] ^= 0xFF
            self.body = bytes(b2)

        # --- signature data ---
        chain_pem = _pem(self.pck_cert) + _pem(self.ca_cert) + \
            _pem(self.root_cert)
        qe_report2 = self.qe_report
        if tamper_qe:
            q2 = bytearray(qe_report2)
            q2[130] ^= 0xFF
            qe_report2 = bytes(q2)
        inner = struct.pack("<HI", 5, len(chain_pem)) + chain_pem
        cert6 = qe_report2 + self.qe_sig + \
            struct.pack("<H", len(self.auth_data)) + self.auth_data + inner
        sig_data = self.quote_sig + self.ak_pub + \
            struct.pack("<HI", 6, len(cert6)) + cert6
        self.quote = header + self.body + \
            struct.pack("<I", len(sig_data)) + sig_data

        # --- collateral ---
        issue = NOW - _dt.timedelta(days=1)
        nxt = NOW + _dt.timedelta(days=30)
        if stale_collateral:
            nxt = NOW - _dt.timedelta(days=1)
        self.tcb_info = {
            "id": "SGX", "version": 3,
            "issueDate": issue.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "nextUpdate": nxt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fmspc": FMSPC.hex().upper(), "pceId": PCEID.hex().upper(),
            "tcbType": 0, "tcbEvaluationDataNumber": 1,
            "tcbLevels": [{
                "tcb": {
                    "sgxtcbcomponents": [{"svn": 1}] * 16,
                    "pcesvn": 1,
                    "tdxtcbcomponents": [{"svn": 1}] * 16},
                "tcbStatus": "UpToDate", "advisoryIDs": []}],
            "tdxModuleIdentities": [{
                "id": "TDX_01",
                "mrsigner": bytes.fromhex("55" * 48).hex(),
                "attributes": "00" * 8,
                "attributesMask": "ff" * 8,
                "tcbLevels": [{"tcb": {"isvsvn": 1},
                               "tcbStatus": "UpToDate"}]}]}
        self.qe_identity = {
            "id": "QE", "version": 2,
            "issueDate": issue.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "nextUpdate": nxt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "miscselect": "00000000", "miscselectMask": "FFFFFFFF",
            "attributes": "00" * 16, "attributesMask": "ff" * 16,
            "mrsigner": MRSIGNER_QE.hex(), "isvprodid": 1,
            "tcbLevels": [{"tcb": {"isvsvn": 1},
                           "tcbStatus": "UpToDate"}]}
        issuer_chain = _pem(self.tcb_cert) + _pem(self.root_cert)
        tcb_body = json.dumps(self.tcb_info, separators=(",", ":"))
        qe_body = json.dumps(self.qe_identity, separators=(",", ":"))
        pck_crl = self._crl(self.ca_cert, self.ca_key,
                            revoked_serials=[0x2001] if revoked else [])
        root_crl = self._crl(self.root_cert, self.root_key,
                             revoked_serials=[])
        self.collateral = {
            "tcb_info": tcb_body,
            "tcb_info_signature": _raw_sig(self.tcb_key,
                                            tcb_body.encode()).hex(),
            "tcb_info_issuer_chain": issuer_chain,
            "qe_identity": qe_body,
            "qe_identity_signature": _raw_sig(
                self.tcb_key, qe_body.encode()).hex(),
            "qe_identity_issuer_chain": issuer_chain,
            "pck_crl": pck_crl,
            "root_ca_crl": root_crl}

    @staticmethod
    def _crl(issuer_cert, issuer_key, revoked_serials):
        b = (x509.CertificateRevocationListBuilder()
             .issuer_name(issuer_cert.subject)
             .last_update(NOW - _dt.timedelta(days=1))
             .next_update(NOW + _dt.timedelta(days=30)))
        for serial in revoked_serials:
            b = b.add_revoked_certificate(
                x509.RevokedCertificateBuilder()
                .serial_number(serial)
                .revocation_date(NOW - _dt.timedelta(days=1))
                .build())
        return b.sign(issuer_key, hashes.SHA256()).public_bytes(
            serialization.Encoding.DER)


def _check(fx: Fixture, **kw) -> dict:
    kw.setdefault("trusted_root_pem", fx.trusted_root_pem)
    kw.setdefault("collateral", fx.collateral)
    kw.setdefault("now", NOW)
    return verify_quote(fx.quote, **kw)


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_parse():
    fx = Fixture()
    q = parse_quote(fx.quote)
    assert q.version == 4 and q.att_key_type == 2 and q.tee_type == 0x81
    assert q.body.measurements()["mrtd"] == MRTD.hex()
    assert q.body.measurements()["rtmr0"] == RTMRS[0].hex()
    return _report("tdx parse", True,
                   f"(v{q.version}, mrtd={MRTD.hex()[:16]}...)")


def test_verify_full():
    fx = Fixture()
    res = _check(fx)
    failed = [c for c in res.checks if not c["ok"]]
    assert res.verified, [(c["name"], c["detail"]) for c in failed]
    assert res.tcb_status == "UpToDate", res.tcb_status
    assert res.qe_status == "UpToDate", res.qe_status
    return _report("tdx verify full", True,
                   f"(checks={len(res.checks)}, tcb={res.tcb_status}, "
                   f"qe={res.qe_status})")


def test_tamper_body():
    fx = Fixture(tamper_body=True)
    res = _check(fx)
    assert not res.verified
    sig = next(c for c in res.checks if c["name"] == "signature")
    assert not sig["ok"]
    return _report("tdx tamper body rejected", True,
                   "(quote signature check fails)")


def test_tamper_qe_report():
    fx = Fixture(tamper_qe=True)
    res = _check(fx)
    assert not res.verified
    qe_sig = next(c for c in res.checks if c["name"] == "qe_signature")
    assert not qe_sig["ok"]
    return _report("tdx tamper QE report rejected", True,
                   "(QE report signature check fails)")


def test_wrong_root():
    fx = Fixture(wrong_root=True)
    res = _check(fx)
    assert not res.verified
    chain = next(c for c in res.checks if c["name"] == "pck_chain")
    assert not chain["ok"]
    return _report("tdx wrong root rejected", True,
                   "(PCK chain does not reach the trusted root)")


def test_debug_on():
    fx = Fixture(debug=True)
    res = _check(fx)
    assert not res.verified
    dbg = next(c for c in res.checks if c["name"] == "debug_off")
    assert not dbg["ok"]
    return _report("tdx debug TD rejected", True,
                   "(DEBUG bit set in TD_ATTRIBUTES)")


def test_measurements():
    fx = Fixture()
    res = _check(fx, expected_measurements=[
        {"mrtd": MRTD.hex(), "rtmr0": RTMRS[0].hex(),
         "rtmr1": RTMRS[1].hex(), "rtmr2": RTMRS[2].hex()}])
    assert res.verified
    m = next(c for c in res.checks if c["name"] == "measurements")
    assert m["ok"]
    res2 = _check(fx, expected_measurements=[
        {"mrtd": "00" * 48, "rtmr0": RTMRS[0].hex(),
         "rtmr1": RTMRS[1].hex(), "rtmr2": RTMRS[2].hex()}])
    assert not res2.verified
    m2 = next(c for c in res2.checks if c["name"] == "measurements")
    assert not m2["ok"]
    return _report("tdx measurements", True,
                   "(matching MRTD/RTMR passes, wrong MRTD fails)")


def test_revoked_pck():
    fx = Fixture(revoked=True)
    res = _check(fx)
    assert not res.verified
    rev = next(c for c in res.checks if c["name"] == "not_revoked")
    assert not rev["ok"]
    return _report("tdx revoked PCK rejected", True,
                   "(PCK leaf serial present in the PCK CRL)")


def test_stale_collateral():
    fx = Fixture(stale_collateral=True)
    res = _check(fx)
    assert not res.verified
    fresh = next(c for c in res.checks
                 if c["name"] == "collateral_fresh")
    assert not fresh["ok"]
    return _report("tdx stale collateral rejected", True,
                   "(nextUpdate in the past)")


def test_no_collateral():
    fx = Fixture()
    res = verify_quote(fx.quote, trusted_root_pem=fx.trusted_root_pem,
                       now=NOW)
    assert not res.verified  # TCB + revocation not checked
    core = [c for c in res.checks
            if c["name"] in ("format", "pck_chain", "qe_signature",
                             "qe_binding", "signature", "debug_off")]
    assert all(c["ok"] for c in core), core
    col = next(c for c in res.checks if c["name"] == "collateral")
    assert not col["ok"]
    return _report("tdx no collateral honest", True,
                   "(core chain passes, verified=False: TCB/revocation "
                   "not checked)")


def test_garbage_quote():
    res = verify_quote(b"not a quote at all",
                       trusted_root_pem=Fixture().trusted_root_pem)
    assert not res.verified
    fmt = next(c for c in res.checks if c["name"] == "format")
    assert not fmt["ok"]
    return _report("tdx garbage quote rejected", True)


def test_real_pcs_collateral():
    """Live: verify REAL Intel PCS TCB info + QE identity signatures
    against the pinned root. Skipped gracefully if PCS unreachable."""
    from urllib.parse import unquote
    from tools._common import http_client
    try:
        with http_client(timeout=20.0) as c:
            r = c.get("https://api.trustedservices.intel.com/"
                      "sgx/certification/v4/tcb?fmspc=00606A000000")
            r2 = c.get("https://api.trustedservices.intel.com/"
                       "sgx/certification/v4/qe/identity")
        if r.status_code != 200 or r2.status_code != 200:
            return _report("tdx real PCS collateral", True,
                           "(skipped: PCS HTTP "
                           f"{r.status_code}/{r2.status_code})")
    except Exception as exc:
        return _report("tdx real PCS collateral", True,
                       f"(skipped: PCS unreachable: {exc})")
    d, d2 = r.json(), r2.json()
    root = load_pem_chain(pinned_root_pem())
    tcb = _signed_json(d["tcbInfo"], d["signature"],
                       unquote(r.headers["TCB-Info-Issuer-Chain"]).encode(),
                       root, now=None)
    qe = _signed_json(d2["enclaveIdentity"], d2["signature"],
                      unquote(r2.headers[
                          "sgx-enclave-identity-issuer-chain"]).encode(),
                      root, now=None)
    assert tcb["fmspc"] == "00606A000000"
    assert qe["id"] == "QE"
    return _report("tdx real PCS collateral", True,
                   f"(TCB info + QE identity signatures verify; "
                   f"fmspc={tcb['fmspc']})")


if __name__ == "__main__":
    results = []
    for t in (test_parse, test_verify_full, test_tamper_body,
              test_tamper_qe_report, test_wrong_root, test_debug_on,
              test_measurements, test_revoked_pck, test_stale_collateral,
              test_no_collateral, test_garbage_quote,
              test_real_pcs_collateral):
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
