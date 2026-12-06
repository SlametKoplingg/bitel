"""Enhanced edit_file tests: diff preview, rollback, syntax validation.

Run with the project venv (no LLM / no network needed — tempfile
workspace only):
    ~/workspace/bittensor-assistant/.venv/bin/python tests/test_edit_file_enhanced.py
Exit code 0 when all tests PASS.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import TOOLS  # noqa: E402
from tools.edit_file import rollback_file  # noqa: E402


def _report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


def _read(ws, name):
    with open(os.path.join(ws, name), encoding="utf-8") as f:
        return f.read()


def test_diff_preview():
    ws = tempfile.mkdtemp(prefix="t_edit_preview_")
    fn = TOOLS["edit_file"]["func"]
    r = fn(filepath="a.txt", old_string="", new_string="foo bar\n",
           workspace=ws)
    assert r["ok"] and r["strategy"] == "create", r
    before = _read(ws, "a.txt")
    r = fn(filepath="a.txt", old_string="foo", new_string="baz",
           workspace=ws, preview_only=True)
    assert r["ok"], r
    assert r.get("preview_only") is True, r
    diff = r.get("diff", "")
    assert "-foo bar" in diff or "- foo" in diff or "\n-foo" in diff, diff
    assert "+baz bar" in diff or "+ baz" in diff or "\n+baz" in diff, diff
    assert "--- " in diff and "+++ " in diff, diff  # unified diff header
    assert _read(ws, "a.txt") == before, "preview must not modify file"
    # dry_run alias behaves the same
    r2 = fn(filepath="a.txt", old_string="foo", new_string="baz",
            workspace=ws, dry_run=True)
    assert r2["ok"] and r2.get("preview_only") is True, r2
    assert _read(ws, "a.txt") == before
    return _report("diff preview", True,
                   "(unified diff with -/+ lines; file unchanged; "
                   "dry_run alias ok)")


def test_diff_preview_create():
    ws = tempfile.mkdtemp(prefix="t_edit_preview_create_")
    fn = TOOLS["edit_file"]["func"]
    r = fn(filepath="new.txt", old_string="", new_string="hello\n",
           workspace=ws, preview_only=True)
    assert r["ok"] and r["strategy"] == "create", r
    assert "+hello" in r.get("diff", ""), r
    assert not os.path.exists(os.path.join(ws, "new.txt")), \
        "preview of create must not create the file"
    return _report("diff preview (create)", True,
                   "(create diff shown; file not created)")


def test_rollback():
    ws = tempfile.mkdtemp(prefix="t_edit_rollback_")
    fn = TOOLS["edit_file"]["func"]
    original = "line one\nline two\n"
    fn(filepath="a.txt", old_string="", new_string=original, workspace=ws)
    r = fn(filepath="a.txt", old_string="line one",
           new_string="line ONE", workspace=ws)
    assert r["ok"], r
    assert _read(ws, "a.txt") == "line ONE\nline two\n", _read(ws, "a.txt")
    # Backup file sits next to the target, inside the workspace.
    assert os.path.exists(os.path.join(ws, "a.txt.bak")), "backup missing"
    assert _read(ws, "a.txt.bak") == original
    # Rollback via edit_file(rollback=True) ...
    r = fn(filepath="a.txt", rollback=True, workspace=ws)
    assert r["ok"] and r["strategy"] == "rollback", r
    assert _read(ws, "a.txt") == original, _read(ws, "a.txt")
    # ... and via the exposed rollback_file() after another edit.
    fn(filepath="a.txt", old_string="line two", new_string="line TWO",
       workspace=ws)
    assert _read(ws, "a.txt") == "line one\nline TWO\n"
    r = rollback_file(filepath="a.txt", workspace=ws)
    assert r["ok"], r
    assert _read(ws, "a.txt") == original, _read(ws, "a.txt")
    # No backup -> clean failure, never a raise.
    r = fn(filepath="never.txt", rollback=True, workspace=ws)
    assert not r["ok"], r
    return _report("rollback", True,
                   "(edit -> rollback restores original; .bak beside "
                   "file; rollback_file() exposed; no-backup fails)")


def test_syntax_error_rollback():
    ws = tempfile.mkdtemp(prefix="t_edit_syntax_")
    fn = TOOLS["edit_file"]["func"]
    original = "x = 1\nprint(x)\n"
    fn(filepath="mod.py", old_string="", new_string=original, workspace=ws)
    r = fn(filepath="mod.py", old_string="x = 1",
           new_string="x = 1\ndef broken(:", workspace=ws)
    assert not r["ok"], r
    err = r.get("error", "")
    assert "syntax" in err.lower(), err
    assert "line" in err.lower() and "2" in err, err  # line number present
    assert r.get("rolled_back") is True, r
    assert _read(ws, "mod.py") == original, \
        f"file must be restored, got: {_read(ws, 'mod.py')!r}"
    # Creating a brand-new .py with broken syntax also fails cleanly.
    r2 = fn(filepath="bad.py", old_string="",
            new_string="def nope(:\n", workspace=ws)
    assert not r2["ok"] and "syntax" in r2.get("error", "").lower(), r2
    assert not os.path.exists(os.path.join(ws, "bad.py")), \
        "broken new .py file must be removed"
    return _report("syntax error rollback", True,
                   "(ok=False, error names syntax + line 2, file "
                   "restored; broken create removed)")


def test_valid_py_edit():
    ws = tempfile.mkdtemp(prefix="t_edit_validpy_")
    fn = TOOLS["edit_file"]["func"]
    fn(filepath="mod.py", old_string="", new_string="x = 1\n",
       workspace=ws)
    r = fn(filepath="mod.py", old_string="x = 1",
           new_string="x = 2\nprint(x)", workspace=ws)
    assert r["ok"] and r["strategy"] == "exact", r
    assert _read(ws, "mod.py") == "x = 2\nprint(x)\n", _read(ws, "mod.py")
    assert "--- " in r.get("diff", "") and "-x = 1" in r["diff"], r
    assert "+x = 2" in r["diff"], r
    return _report("valid .py edit", True,
                   "(ok, new content saved, unified diff returned)")


def test_non_py_no_syntax_check():
    ws = tempfile.mkdtemp(prefix="t_edit_nonpy_")
    fn = TOOLS["edit_file"]["func"]
    fn(filepath="notes.txt", old_string="", new_string="hello\n",
       workspace=ws)
    # "def broken(:" is invalid Python but fine in a .txt file.
    r = fn(filepath="notes.txt", old_string="hello",
           new_string="def broken(:", workspace=ws)
    assert r["ok"], r
    assert _read(ws, "notes.txt") == "def broken(:\n"
    return _report("non-.py no syntax check", True,
                   "(invalid-Python text in .txt is accepted)")


if __name__ == "__main__":
    tests = (test_diff_preview, test_diff_preview_create, test_rollback,
             test_syntax_error_rollback, test_valid_py_edit,
             test_non_py_no_syntax_check)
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
