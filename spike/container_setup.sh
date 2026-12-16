#!/usr/bin/env bash
# Isolated openminion spike env inside python:3.11 container (no system installs).
set -euo pipefail
python3.11 -m venv /tmp/om
/tmp/om/bin/pip install -q --upgrade pip
/tmp/om/bin/pip install -q openminion==0.1.25
mkdir -p /tmp/work
cd /tmp/work
/tmp/om/bin/openminion setup --provider ollama --model qwen2.5:7b --no-chat
/tmp/om/bin/python /spike/patch_ollama_baseurl.py
/tmp/om/bin/python -c "from openminion import Agent, ProviderError, TurnTimeoutError, tool; print('SDK ready in container')"
/tmp/om/bin/openminion --version
