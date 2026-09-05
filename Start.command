#!/bin/bash
# Double-click this (macOS / Linux). The machine with GitHub: newest release, data in and out.
cd "$(dirname "$0")" || exit 1
PY="$(command -v python3 || command -v python)"
if [ -z "$PY" ]; then
  echo "Python 3 is needed once: https://python.org/downloads"
  read -r -p "Press return to close."
  exit 1
fi
"$PY" launcher.py "$@" || read -r -p "Press return to close."
