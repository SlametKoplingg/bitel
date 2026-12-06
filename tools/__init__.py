"""Tool registry for the Bittensor Developer AI Assistant.

Each tool is a Python function ``def <name>(**kwargs) -> dict`` that
returns a JSON-serializable dict {"ok": bool, ...} and never raises.
TOOLS maps name -> {"spec": OpenAI function-calling spec, "func": fn}.
"""
from __future__ import annotations

from .ambil_docs import TOOL_SPEC as _DOCS_SPEC, ambil_docs
from .cek_atestasi import TOOL_SPEC as _AT_SPEC, cek_atestasi
from .cek_subnet import TOOL_SPEC as _SUB_SPEC, cek_subnet
from .edit_file import TOOL_SPEC as _EDIT_SPEC, edit_file
from .run_command import TOOL_SPEC as _RUN_SPEC, run_command
from .test_inference import TOOL_SPEC as _INF_SPEC, test_inference
from .verifikasi_output import TOOL_SPEC as _VER_SPEC, verifikasi_output

TOOLS = {
    "edit_file": {"spec": _EDIT_SPEC, "func": edit_file},
    "run_command": {"spec": _RUN_SPEC, "func": run_command},
    "cek_subnet": {"spec": _SUB_SPEC, "func": cek_subnet},
    "ambil_docs": {"spec": _DOCS_SPEC, "func": ambil_docs},
    "test_inference": {"spec": _INF_SPEC, "func": test_inference},
    "verifikasi_output": {"spec": _VER_SPEC, "func": verifikasi_output},
    "cek_atestasi": {"spec": _AT_SPEC, "func": cek_atestasi},
}

__all__ = ["TOOLS"]
