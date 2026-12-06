"""edit_file — generic coding tool, adapted from the ponai v0 agent
(swgemma.tools.workspace.edit_file semantics as captured in
gemma-hackathon/kernels/v0-baseline-v713/run_v0.py).

Semantics kept from ponai:
- Params: filepath, old_string, new_string (aliases: path).
- Match in 3 tiers: exact, then whitespace-insensitive, then regex.
- Idempotency (v7.10 wrapper): if old_string is not found but
  new_string is already present, report success with
  strategy "already-applied" instead of failing — the model must not
  re-issue the same edit.
- One edit per call; refuses to touch test/config files is NOT enforced
  here (that was a harness rule); the sandbox rule below IS enforced.

Safety added for this project:
- The target path must resolve inside the workspace (default
  ~/workspace/bittensor-assistant). Absolute paths outside it, and
  ".." escapes, are rejected.
- If the file does not exist and old_string is empty, create it with
  new_string (write_file behaviour); otherwise missing file = error.

Enhancements (bitel):
- Diff preview: every successful edit (and every preview) returns a
  real unified diff (difflib.unified_diff) in the "diff" field.
  Pass preview_only=True (alias dry_run=True) to get the diff
  WITHOUT writing anything to disk.
- Rollback: before every write, the previous content is saved to a
  backup file "<nama>.bak" next to the target file (e.g. "a.txt" ->
  "a.txt.bak"), always inside the workspace (same directory as the
  target, so the sandbox rule holds). Pass rollback=True to
  edit_file(), or call rollback_file(filepath, workspace=...),
  to restore the file from its most recent backup.
- Syntax validation: after writing a .py file, its content is checked
  with compile(). If the syntax is broken, the write is automatically
  rolled back to the previous content (a newly created file is
  deleted instead) and the call returns ok=False with the syntax
  error including the line number. Non-.py files are not checked.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from ._common import resolve_inside, resolve_workspace

TOOL_SPEC = {
    "name": "edit_file",
    "description": (
        "Edit a text file inside the project workspace: replace "
        "old_string with new_string (exact match first, then "
        "whitespace-insensitive, then regex). If old_string is empty "
        "and the file does not exist, create it with new_string. "
        "Reports already-applied edits as success instead of failing. "
        "Returns a unified diff of the change in 'diff'. Pass "
        "preview_only=True to see the diff without writing anything. "
        "Pass rollback=True (no new_string needed) to restore the "
        "file from its most recent <name>.bak backup. After writing "
        "a .py file, its syntax is checked; a broken edit is "
        "automatically rolled back and reported as an error."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "filepath": {
                "type": "string",
                "description": "Path to the file, relative to the "
                               "workspace or absolute inside it.",
            },
            "old_string": {
                "type": "string",
                "description": "Text to replace. Empty string means "
                               "create the file with new_string.",
            },
            "new_string": {
                "type": "string",
                "description": "Replacement text / file content when "
                               "creating.",
            },
            "workspace": {
                "type": "string",
                "description": "Workspace root (default "
                               "~/workspace/bittensor-assistant).",
            },
            "preview_only": {
                "type": "boolean",
                "description": "If true, do not write anything: "
                               "return ok=True with the unified diff "
                               "of the edit that would be applied "
                               "(alias: dry_run).",
            },
            "rollback": {
                "type": "boolean",
                "description": "If true, restore the file from its "
                               "most recent <name>.bak backup instead "
                               "of editing (new_string not needed).",
            },
        },
        "required": ["filepath", "new_string"],
    },
}


def _norm(text: str) -> str:
    return "\n".join(line.strip() for line in text.splitlines())


def _already_applied(content: str, old: str, new: str) -> bool:
    """ponai v7.10 check: new present + old absent (exact, then
    whitespace-normalized) means the edit is already applied."""
    if not new:
        return False
    if new in content:
        if old not in content:
            return True
        return old in new
    nc, nn, no = _norm(content), _norm(new), _norm(old)
    if nn in nc:
        if no not in nc:
            return True
        return no in nn
    return False


def _unified_diff(old: str, new: str, fromfile: str,
                  tofile: str) -> str:
    """Real unified diff (difflib) between old and new content."""
    return "".join(difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=fromfile, tofile=tofile))


def _backup_path(target: Path) -> Path:
    """Backup file next to the target: '<name>.bak' (same directory,
    hence always inside the workspace when the target is)."""
    return target.with_name(target.name + ".bak")


def _syntax_error(content: str, filename: str):
    """Return the SyntaxError for .py `content`, or None if valid."""
    try:
        compile(content, filename, "exec")
    except SyntaxError as exc:
        return exc
    return None


def rollback_file(filepath: str = "", workspace=None,
                  **kwargs) -> dict:
    """Restore a file from its most recent '<name>.bak' backup.

    Returns {"ok": bool, "filepath", "strategy": "rollback",
    "backup": <backup path>, "diff": <unified diff of the restore>,
    ...}. Never raises. Fails (ok=False) when the file or its backup
    does not exist.
    """
    filepath = filepath or kwargs.get("path") or ""
    if not filepath:
        return {"ok": False, "error": "filepath is required"}
    try:
        target = resolve_inside(workspace, filepath)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        backup = _backup_path(target)
        if not backup.exists():
            return {"ok": False, "filepath": str(target),
                    "error": f"no backup found for: {filepath} "
                             f"(expected {backup.name})"}
        if not target.exists():
            return {"ok": False, "filepath": str(target),
                    "error": f"file not found: {filepath}"}
        current = target.read_text(encoding="utf-8", errors="replace")
        restored = backup.read_text(encoding="utf-8", errors="replace")
        target.write_text(restored, encoding="utf-8")
        return {"ok": True, "filepath": str(target),
                "strategy": "rollback", "backup": str(backup),
                "diff": _unified_diff(current, restored,
                                      f"a/{target.name}",
                                      f"b/{target.name}"),
                "note": "File restored from its most recent backup."}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def edit_file(**kwargs) -> dict:
    filepath = kwargs.get("filepath") or kwargs.get("path") or ""
    old = kwargs.get("old_string") or ""
    new = kwargs.get("new_string")
    workspace = kwargs.get("workspace")
    preview_only = bool(kwargs.get("preview_only")
                        or kwargs.get("dry_run"))
    rollback = bool(kwargs.get("rollback"))
    if not filepath:
        return {"ok": False, "error": "filepath is required"}
    if rollback:
        return rollback_file(filepath=filepath, workspace=workspace)
    if new is None:
        return {"ok": False, "error": "new_string is required"}
    try:
        target = resolve_inside(workspace, filepath)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        if not target.exists():
            if old:
                return {"ok": False,
                        "error": f"file not found: {filepath}"}
            diff = _unified_diff("", new, f"a/{target.name}",
                                 f"b/{target.name}")
            if preview_only:
                return {"ok": True, "filepath": str(target),
                        "strategy": "create", "occurrences": 0,
                        "diff": diff, "preview_only": True,
                        "note": "Preview only: file was not created."}
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new, encoding="utf-8")
            if target.suffix == ".py":
                err = _syntax_error(new, str(target))
                if err is not None:
                    target.unlink(missing_ok=True)
                    return {"ok": False, "filepath": str(target),
                            "strategy": "create",
                            "error": f"syntax error in {target.name} "
                                     f"line {err.lineno}: {err.msg}",
                            "rolled_back": True,
                            "note": "Created file removed: its Python "
                                    "syntax was invalid."}
            return {"ok": True, "filepath": str(target),
                    "strategy": "create", "occurrences": 0,
                    "diff": diff}
        content = target.read_text(encoding="utf-8", errors="replace")
        strategy, new_content, occurrences = None, None, 0
        if old and old in content:
            occurrences = content.count(old)
            new_content = content.replace(old, new)
            strategy = "exact"
        elif old and _norm(old) in _norm(content):
            # whitespace-insensitive: replace line-by-line blocks
            old_lines = [ln.strip() for ln in old.splitlines()]
            lines = content.splitlines(keepends=True)
            norm_lines = [ln.strip() for ln in lines]
            idx = None
            for i in range(len(lines) - len(old_lines) + 1):
                if norm_lines[i:i + len(old_lines)] == old_lines:
                    idx = i
                    break
            if idx is not None:
                new_content = "".join(
                    lines[:idx]) + new + "".join(lines[idx + len(old_lines):])
                occurrences = 1
                strategy = "whitespace-insensitive"
        elif old:
            try:
                candidate, occurrences = re.subn(
                    old, lambda _: new, content, count=1)
                if occurrences:
                    new_content, strategy = candidate, "regex"
                else:
                    new_content, strategy = None, None
            except re.error:
                strategy = None
        if new_content is None:
            if _already_applied(content, old, new):
                return {"ok": True, "filepath": str(target),
                        "occurrences": 0, "strategy": "already-applied",
                        "diff": "",
                        "note": "Edit already applied: new text is "
                                "present and old text is gone. Do NOT "
                                "re-issue this edit."}
            return {"ok": False, "filepath": str(target),
                    "error": "old_string not found (exact, "
                             "whitespace-insensitive, or regex)"}
        diff = _unified_diff(content, new_content, f"a/{target.name}",
                             f"b/{target.name}")
        if preview_only:
            return {"ok": True, "filepath": str(target),
                    "occurrences": occurrences, "strategy": strategy,
                    "diff": diff, "preview_only": True,
                    "note": "Preview only: file was not modified."}
        # Backup previous content before writing (rollback source).
        _backup_path(target).write_text(content, encoding="utf-8")
        target.write_text(new_content, encoding="utf-8")
        if target.suffix == ".py":
            err = _syntax_error(new_content, str(target))
            if err is not None:
                # Auto-rollback: restore previous content.
                target.write_text(content, encoding="utf-8")
                return {"ok": False, "filepath": str(target),
                        "occurrences": occurrences, "strategy": strategy,
                        "diff": diff, "rolled_back": True,
                        "error": f"syntax error in {target.name} "
                                 f"line {err.lineno}: {err.msg}",
                        "note": "Edit rolled back: the new Python "
                                "syntax was invalid, file restored."}
        return {"ok": True, "filepath": str(target),
                "occurrences": occurrences, "strategy": strategy,
                "diff": diff}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


if __name__ == "__main__":
    import json
    import tempfile
    ws = tempfile.mkdtemp(prefix="edit_file_demo_")
    print(json.dumps(edit_file(filepath="demo.txt", old_string="",
                               new_string="hello world\n", workspace=ws),
                     indent=2))
    print(json.dumps(edit_file(filepath="demo.txt",
                               old_string="hello world",
                               new_string="hello bittensor",
                               workspace=ws), indent=2))
    print(json.dumps(edit_file(filepath="demo.txt",
                               old_string="hello world",
                               new_string="hello bittensor",
                               workspace=ws), indent=2))  # already-applied
    print(json.dumps(edit_file(filepath="/etc/passwd",
                               old_string="x", new_string="y",
                               workspace=ws), indent=2))  # rejected
