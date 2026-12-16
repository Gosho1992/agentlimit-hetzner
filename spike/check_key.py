"""Verify OPENAI_API_KEY presence ONLY (operator-specified check). Never prints the value."""
import os
import sys

k = os.environ.get("OPENAI_API_KEY", "")
ok = k.startswith("sk-") and "placeholder" not in k.lower()
print("OK" if ok else "MISSING/PLACEHOLDER", len(k))
sys.exit(0 if ok else 1)
