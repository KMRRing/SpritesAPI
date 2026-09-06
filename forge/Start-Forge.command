#!/bin/bash
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "Run Install-Forge.command first."; read -n 1 -s -r; exit 1; }
.venv/bin/python server.py "$@"
