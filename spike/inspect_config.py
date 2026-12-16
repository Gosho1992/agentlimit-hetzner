"""Print only model/provider/base_url fields from the spike openminion config."""
import json

d = json.load(open(".openminion/agents.json"))


def walk(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("model", "provider", "base_url", "default_model", "api_format"):
                print(f"{path}/{k} = {v}")
            walk(v, f"{path}/{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            walk(v, f"{path}[{i}]")


walk(d)
