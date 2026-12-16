"""Direct pollinations probe (no OpenMinion): isolate SDK vs provider behavior."""
import sys

import httpx

model = sys.argv[1] if len(sys.argv) > 1 else "openai-fast"
r = httpx.post(
    "https://text.pollinations.ai/openai/chat/completions",
    json={
        "model": model,
        "messages": [{"role": "user", "content": "Say ok"}],
        "max_tokens": 5,
    },
    timeout=90,
)
print("model sent:", model)
print("status:", r.status_code)
print("body:", r.text[:400])
