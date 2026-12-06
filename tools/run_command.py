"""run_command — generic coding tool, adapted from the ponai v0 agent
(swgemma run_command semantics as captured in
gemma-hackathon/kernels/v0-baseline-v713/run_v0.py: output capped at
~5000 chars, run inside the workspace).

Safety added for this project:
- Runs inside the workspace dir (cwd = workspace, default
  ~/workspace/bittensor-assistant).
- Default timeout 30 s (configurable, hard cap 300 s).
- Blocks clearly destructive commands: rm -rf /, mkfs, dd to a device,
  fork bombs, chmod/chown on system paths, `> /dev/sd*`, etc.
- Uses the shell (needed for pipes/grep like ponai used) but only after
  the blocklist check.
"""
from __future__ import annotations

import re
import subprocess

from ._common import resolve_workspace

TOOL_SPEC = {
    "name": "run_command",
    "description": (
        "Run a shell command inside the project workspace and return "
        "its stdout/stderr (capped at 5000 chars) and exit code. "
        "Default timeout 30 s. Destructive commands are blocked. "
        "On failure (non-zero exit code) the result also includes an "
        "automatic error diagnosis in the 'diagnosis' field "
        "({category, likely_cause, suggestion})."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell command to run.",
            },
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 30, "
                               "max 300).",
            },
            "workspace": {
                "type": "string",
                "description": "Working directory (default "
                               "~/workspace/bittensor-assistant).",
            },
        },
        "required": ["command"],
    },
}

OUTPUT_CAP = 5000
MAX_TIMEOUT = 300

# Clearly destructive patterns — blocked before execution.
_BLOCKED = [
    (r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\s+/", "rm -rf on /"),
    (r"\brm\s+--no-preserve-root\b", "rm --no-preserve-root"),
    (r"\bmkfs\b", "mkfs"),
    (r"\bdd\b[^|]*\bof=/dev/", "dd to a device"),
    (r">\s*/dev/(sd|hd|nvme|vd)[a-z]", "redirect to a block device"),
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*;\s*\}\s*;\s*:", "fork bomb"),
    (r"\bchmod\s+(-R\s+)?(777|000)\s+/", "chmod on /"),
    (r"\bchown\s+(-R\s+)?\S+\s+/", "chown on /"),
    (r"\bshutdown\b|\breboot\b|\bpoweroff\b|\bhalt\b", "shutdown/reboot"),
    (r"\binit\s+0\b|\binit\s+6\b", "init 0/6"),
    (r"\bcurl\b.*\|\s*(sh|bash)\b", "curl | sh"),
    (r"\bwget\b.*\|\s*(sh|bash)\b", "wget | sh"),
]


def _blocked_reason(command: str) -> str | None:
    for pattern, label in _BLOCKED:
        if re.search(pattern, command):
            return f"blocked destructive command ({label})"
    return None


def _last_error_line(output: str) -> str:
    """Last non-empty, non-traceback-frame line of `output`."""
    lines = [ln.strip() for ln in (output or "").splitlines()
             if ln.strip()]
    # Skip trailing "File ... line N" frames and caret lines; the real
    # error message is usually the last line, but a bare frame at the
    # end means the message sits just above it.
    while lines and (lines[-1].startswith("File \"")
                     or set(lines[-1]) <= set("^~ ")):
        lines.pop()
    return lines[-1] if lines else ""


def _diagnose(output: str, returncode: int) -> dict:
    """Automatic error diagnosis for a failed command.

    Matches patterns in the combined stdout+stderr (plus returncode)
    and returns {"category", "likely_cause", "suggestion"}.
    Categories: command-not-found, module-not-found,
    permission-denied, syntax-error, file-not-found, timeout,
    unknown.
    """
    text = output or ""
    low = text.lower()

    # 1. Command not found (shell exit 127, or "not found" message).
    if returncode == 127 or "command not found" in low \
            or re.search(r": \d+: \S+: not found\b", text):
        m = re.search(r"(?:command not found|\b(\S+): not found\b)",
                      text)
        name = ""
        if m:
            name = (m.group(1) or "").strip(":")
        cause = ("perintah tidak terinstal atau tidak ada di PATH"
                 + (f" (perintah: {name})" if name else ""))
        return {
            "category": "command-not-found",
            "likely_cause": cause,
            "suggestion": (
                "Periksa ejaan/nama perintah, lalu cek instalasi dan "
                "PATH (mis. `which <perintah>` atau `command -v "
                "<perintah>`); instal paketnya bila belum terinstal."),
        }

    # 2. Python ModuleNotFoundError / ImportError.
    m = re.search(r"(?:ModuleNotFoundError|ImportError): "
                  r"No module named ['\"]?([\w.]+)['\"]?", text)
    if m or "modulenotfounderror" in low or "importerror" in low:
        mod = m.group(1) if m else ""
        # ImportError without a module name (e.g. "cannot import name").
        if not mod:
            m2 = re.search(r"ImportError: (.+)", text)
            detail = f": {m2.group(1)}" if m2 else ""
        else:
            detail = ""
        cause = ("modul Python belum terinstal"
                 + (f" (modul: {mod})" if mod else detail))
        sugg = ("Instal modulnya di venv proyek"
                + (f": `.venv/bin/pip install {mod}`" if mod
                   else " dengan pip (`pip install <nama-modul>`)")
                + "; pastikan perintah dijalankan dengan Python/venv "
                  "yang sama dengan tempat modul diinstal.")
        return {"category": "module-not-found",
                "likely_cause": cause, "suggestion": sugg}

    # 3. Permission denied.
    if "permission denied" in low:
        return {
            "category": "permission-denied",
            "likely_cause": ("file tidak executable atau hak akses "
                             "kurang (Permission denied)"),
            "suggestion": ("Cek hak akses/kepemilikan file "
                           "(`ls -l <file>`); bila file script, beri "
                           "izin eksekusi dengan `chmod +x <file>` dan "
                           "pastikan pemiliknya benar."),
        }

    # 4. Python SyntaxError (with traceback file + line).
    if "syntaxerror" in low:
        file_m = re.findall(r'File "([^"]+)", line (\d+)', text)
        fname, lineno = (file_m[-1] if file_m else (None, None))
        err_m = re.search(r"SyntaxError: (.+)", text)
        detail = f": {err_m.group(1)}" if err_m else ""
        where = ""
        if fname and lineno:
            where = f" di {fname} baris {lineno}"
        elif lineno:
            where = f" di baris {lineno}"
        return {
            "category": "syntax-error",
            "likely_cause": f"kesalahan sintaks Python{where}{detail}",
            "suggestion": (
                f"Periksa sintaks Python{where} (tanda kurung/kutip/"
                f"indentasi yang tidak seimbang); perbaiki baris "
                f"tersebut lalu jalankan ulang."),
        }

    # 5. FileNotFoundError / No such file or directory.
    m = re.search(r"(?:FileNotFoundError|No such file or directory)"
                  r"(?:: \[Errno 2\][^:]*: ['\"]?([^'\"]+)['\"]?)?",
                  text)
    if m or "no such file or directory" in low:
        path = m.group(1) if m and m.group(1) else ""
        cause = ("path/file tidak ada"
                 + (f" (path: {path})" if path else ""))
        return {
            "category": "file-not-found",
            "likely_cause": cause,
            "suggestion": ("Periksa path/ejaan file atau direktori "
                           "yang dimaksud (mis. `ls <direktori>`); "
                           "pastikan file sudah dibuat atau path-nya "
                           "benar relatif terhadap workspace."),
        }

    # 6. Fallback generik.
    last = _last_error_line(text)
    cause = (f"error tidak dikenal (exit code {returncode})"
             + (f": {last}" if last else
                "; tidak ada pesan error di output"))
    return {
        "category": "unknown",
        "likely_cause": cause,
        "suggestion": (f"Periksa output lengkap dan exit code "
                       f"{returncode} di atas; coba jalankan perintah "
                       f"secara manual untuk melihat pesan error "
                       f"selengkapnya."),
    }


def run_command(**kwargs) -> dict:
    command = kwargs.get("command") or ""
    if not command.strip():
        return {"ok": False, "error": "command is required"}
    reason = _blocked_reason(command)
    if reason:
        return {"ok": False, "error": reason}
    try:
        timeout = int(kwargs.get("timeout") or 30)
    except (TypeError, ValueError):
        timeout = 30
    timeout = max(1, min(timeout, MAX_TIMEOUT))
    cwd = resolve_workspace(kwargs.get("workspace"))
    try:
        proc = subprocess.run(
            command, shell=True, cwd=str(cwd), capture_output=True,
            text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"command timed out after "
                                      f"{timeout}s",
                "diagnosis": {
                    "category": "timeout",
                    "likely_cause": ("perintah tidak selesai dalam "
                                     f"batas {timeout} detik"),
                    "suggestion": ("Naikkan timeout (maks 300 detik), "
                                   "atau periksa apakah perintah "
                                   "menunggu input / macet / terlalu "
                                   "lama."),
                }}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "diagnosis": _diagnose(str(exc), -1)}
    out = (proc.stdout or "") + (proc.stderr or "")
    truncated = len(out) > OUTPUT_CAP
    if proc.returncode != 0:
        # Diagnosis pakai output LENGKAP (sebelum di-cap 5000 karakter)
        # supaya pola error di akhir output tidak hilang.
        diagnosis = _diagnose(out, proc.returncode)
    else:
        diagnosis = None
    if truncated:
        out = out[:OUTPUT_CAP]
    result = {"ok": proc.returncode == 0,
              "returncode": proc.returncode,
              "output": out, "truncated": truncated,
              "error": "" if proc.returncode == 0
                       else f"exit code {proc.returncode}"}
    if diagnosis is not None:
        result["diagnosis"] = diagnosis
    return result


if __name__ == "__main__":
    import json
    print(json.dumps(run_command(command="echo hello && pwd"), indent=2))
    print(json.dumps(run_command(command="rm -rf /"), indent=2))
    print(json.dumps(run_command(command="sleep 2", timeout=1), indent=2))
