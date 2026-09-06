#!/bin/bash
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "Run Install-Forge.command first."; read -n 1 -s -r; exit 1; }
[ -f hf_token.txt ] && export HF_TOKEN="$(cat hf_token.txt)"
export HF_HUB_DISABLE_SYMLINKS_WARNING=1
.venv/bin/python server.py "$@"
