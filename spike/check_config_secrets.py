"""Inspect openminion config for cached secrets — REDACTED (presence/length only)."""
import json

d = json.load(open(".openminion/agents.json"))
SECRET_KEYS = {"api_key", "apikey", "token", "secret", "password"}
found = []


def walk(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            if k.lower() in SECRET_KEYS:
                if isinstance(v, str) and v:
                    found.append((path + "/" + k, len(v), v.startswith("sk-")))
                else:
                    found.append((path + "/" + k, 0, False))
            walk(v, f"{path}/{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            walk(v, f"{path}[{i}]")


walk(d)
if found:
    for path, length, looks_sk in found:
        print(f"INLINE_SECRET_FIELD {path} len={length} looks_sk={looks_sk} (value redacted)")
else:
    print("NO_INLINE_SECRETS: config references env only")
