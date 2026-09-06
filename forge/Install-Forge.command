#!/bin/bash
# Double-click on a Mac. Finds a Python PyTorch supports (3.10-3.12), makes a private environment, installs.
cd "$(dirname "$0")"
for c in python3.12 python3.11 python3.10 python3; do command -v "$c" >/dev/null 2>&1 && PY="$c" && break; done
[ -n "$PY" ] || { echo "Python 3.12 is needed once: https://python.org/downloads"; read -n 1 -s -r; exit 1; }
"$PY" doctor.py check || { read -n 1 -s -r -p "Press any key to close"; exit 2; }
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip --disable-pip-version-check >/dev/null 2>&1
.venv/bin/python doctor.py install-cpu    # Macs take the CPU/Metal build; torch picks Metal on Apple Silicon
read -n 1 -s -r -p "Press any key to close"
