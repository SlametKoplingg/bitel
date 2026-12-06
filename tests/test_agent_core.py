"""Self-test agent_core: loop agent + function calling vs DeepSeek (packet.ai).

Jalankan dengan venv project (JANGAN system python):
    LLM_BASE_URL=http://127.0.0.1:8767/v1 \
    LLM_MODEL=nvidia-deepseek-v4-1-flash-nvfp4 \
    LLM_API_KEY=dummy \
    ~/workspace/bittensor-assistant/.venv/bin/python tests/test_agent_core.py

Proxy lokal 8767 menangani auth ke api.packet.ai, jadi key boleh dummy.
Tidak pernah print API key.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import load_llm_config, run_agent_sync  # noqa: E402


def echo(**kwargs):
    """Dummy tool: gema kembali argumen."""
    return {"ok": True, "echo": kwargs.get("text", "")}


TOOLS = {
    "echo": {
        "spec": {
            "name": "echo",
            "description": "Echo back the given text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to echo back."},
                },
                "required": ["text"],
            },
        },
        "func": echo,
    },
}

SYSTEM = "You are a helpful assistant. Use the echo tool once with text 'hello from bittensor', then answer briefly."

if __name__ == "__main__":
    cfg = load_llm_config()
    print(f"base_url={cfg['base_url']} model={cfg['model']} "
          f"(api_key set: {bool(os.environ.get('LLM_API_KEY'))})")
    result = run_agent_sync(
        "What is 2+2? First call the echo tool, then give the final answer.",
        SYSTEM,
        TOOLS,
        max_turns=5,
    )
    print(f"turns={result['turns']}")
    print(f"tool_calls={result['tool_calls']}")
    print(f"answer={result['answer']!r}")
    ok_tool = any(
        tc["name"] == "echo" and tc["result"].get("ok") is True
        for tc in result["tool_calls"]
    )
    ok_answer = "4" in result["answer"]
    print(f"CHECK tool echo called ok: {ok_tool}")
    print(f"CHECK answer contains 4: {ok_answer}")
    print("SELF-TEST:", "PASS" if (ok_tool and ok_answer) else "FAIL")
    sys.exit(0 if (ok_tool and ok_answer) else 1)
