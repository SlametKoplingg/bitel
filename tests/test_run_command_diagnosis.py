"""Tests for automatic error diagnosis in run_command.

Run with the project venv (no LLM backend, no network needed):
    ~/workspace/bittensor-assistant/.venv/bin/python \
        tests/test_run_command_diagnosis.py
Exit code 0 when all tests pass.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import TOOLS  # noqa: E402

FN = TOOLS["run_command"]["func"]


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


def _diag(r):
    """Return the diagnosis dict, or {} when missing."""
    assert isinstance(r, dict), r
    assert not r["ok"], r
    d = r.get("diagnosis")
    assert isinstance(d, dict), f"no diagnosis field: {r}"
    for key in ("category", "likely_cause", "suggestion"):
        assert d.get(key), f"diagnosis missing {key!r}: {d}"
    return d


def test_command_not_found():
    r = FN(command="perintah_tidak_ada_xyz_123 --help")
    d = _diag(r)
    assert d["category"] == "command-not-found", d
    assert r["returncode"] == 127, r
    sugg = d["suggestion"].lower()
    assert "instal" in sugg or "path" in sugg, d
    return _report("diagnosis command-not-found", True,
                   f"({d['category']}; rc={r['returncode']})")


def test_module_not_found():
    r = FN(command='python3 -c "import modul_tidak_ada_xyz"')
    d = _diag(r)
    assert d["category"] == "module-not-found", d
    sugg = d["suggestion"].lower()
    assert "pip install" in sugg, d
    assert "modul_tidak_ada_xyz" in d["suggestion"], d
    assert "modul_tidak_ada_xyz" in d["likely_cause"], d
    return _report("diagnosis module-not-found", True,
                   f"({d['category']}; modul terdeteksi)")


def test_permission_denied():
    ws = tempfile.mkdtemp(prefix="t_diag_perm_")
    path = os.path.join(ws, "script.sh")
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\necho hi\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # tanpa +x
    r = FN(command="./script.sh", workspace=ws)
    d = _diag(r)
    assert d["category"] == "permission-denied", d
    assert "chmod" in d["suggestion"].lower(), d
    return _report("diagnosis permission-denied", True,
                   f"({d['category']}; rc={r['returncode']})")


def test_syntax_error():
    r = FN(command='python3 -c "def broken("')
    d = _diag(r)
    assert d["category"] == "syntax-error", d
    assert "baris" in d["suggestion"].lower(), d
    assert "1" in d["suggestion"], d  # nomor baris dari traceback
    return _report("diagnosis syntax-error", True,
                   f"({d['category']}; {d['likely_cause'][:60]})")


def test_syntax_error_file():
    ws = tempfile.mkdtemp(prefix="t_diag_syn_")
    path = os.path.join(ws, "broken.py")
    with open(path, "w") as fh:
        fh.write("x = 1\ndef broken(\n    pass\n")
    r = FN(command="python3 broken.py", workspace=ws)
    d = _diag(r)
    assert d["category"] == "syntax-error", d
    assert "broken.py" in d["likely_cause"], d
    assert "baris 2" in d["suggestion"], d
    return _report("diagnosis syntax-error file", True,
                   f"({d['category']}; file+baris terdeteksi)")


def test_file_not_found():
    r = FN(command="cat /tmp/file_yang_tidak_ada_xyz_123.txt")
    d = _diag(r)
    assert d["category"] == "file-not-found", d
    sugg = d["suggestion"].lower()
    assert "path" in sugg or "ejaan" in sugg, d
    r2 = FN(command='python3 -c "open(\'/tmp/nope_xyz_123.txt\')"')
    d2 = _diag(r2)
    assert d2["category"] == "file-not-found", d2
    return _report("diagnosis file-not-found", True,
                   "(shell cat + Python FileNotFoundError)")


def test_fallback_unknown():
    r = FN(command='python3 -c "raise ValueError(\'sesuatu_gagal_xyz\')"')
    d = _diag(r)
    assert d["category"] == "unknown", d
    assert "sesuatu_gagal_xyz" in d["likely_cause"], d
    assert "exit code" in d["suggestion"].lower(), d
    return _report("diagnosis fallback unknown", True,
                   "(baris error terakhir dipakai sebagai cause)")


def test_success_and_blocked_unchanged():
    # Jalur sukses: field lama sama, tanpa diagnosis.
    r = FN(command="echo hi")
    assert r["ok"] and "hi" in r["output"], r
    assert r["returncode"] == 0 and r["error"] == "", r
    assert "diagnosis" not in r, r
    # Command diblokir: pesan sama seperti sebelumnya, tanpa diagnosis.
    r = FN(command="rm -rf /")
    assert not r["ok"] and "blocked" in r["error"], r
    assert "diagnosis" not in r, r
    # Timeout: error timeout tetap, diagnosis kategori timeout.
    r = FN(command="sleep 2", timeout=1)
    assert not r["ok"] and "timed out" in r["error"], r
    assert r.get("diagnosis", {}).get("category") == "timeout", r
    # Field lama tetap ada pada hasil gagal.
    r = FN(command="false")
    assert set(("ok", "returncode", "output", "truncated", "error",
                "diagnosis")) <= set(r), r
    assert r["error"] == "exit code 1", r
    return _report("backward-compat success/block/timeout", True,
                   "(sukses tanpa diagnosis; blokir sama; timeout ok)")


def test_tool_spec_mentions_diagnosis():
    spec = TOOLS["run_command"]["spec"]
    desc = spec["description"].lower()
    assert "diagnos" in desc, spec
    assert "diagnosis" in desc, spec
    return _report("tool-spec mentions diagnosis", True,
                   "(deskripsi menyebut diagnosis + field diagnosis)")


if __name__ == "__main__":
    tests = (test_command_not_found, test_module_not_found,
             test_permission_denied, test_syntax_error,
             test_syntax_error_file, test_file_not_found,
             test_fallback_unknown, test_success_and_blocked_unchanged,
             test_tool_spec_mentions_diagnosis)
    results = []
    for t in tests:
        try:
            results.append(t())
        except AssertionError as exc:
            results.append(_report(t.__name__, False, f"assert: {exc}"))
        except Exception as exc:
            results.append(_report(t.__name__, False,
                                   f"{type(exc).__name__}: {exc}"))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
