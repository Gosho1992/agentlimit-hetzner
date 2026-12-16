"""Point the spike-local openminion ollama config at the Docker host's ollama."""
import json

p = ".openminion/agents.json"
d = json.load(open(p))
d["providers"]["ollama"]["base_url"] = "http://host.docker.internal:11434"
json.dump(d, open(p, "w"), indent=2)
print("ollama base_url ->", d["providers"]["ollama"]["base_url"])
