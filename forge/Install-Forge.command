#!/bin/bash
# Double-click on a Mac. Apple Silicon runs the models on the GPU through Metal, slowly but usably.
cd "$(dirname "$0")"
python3 -m venv .venv && source .venv/bin/activate && pip install --upgrade pip && pip install -r requirements.txt \
  && python -c "import torch; print('MPS available:', torch.backends.mps.is_available())" \
  && echo "Done. Double-click Start-Forge.command next." || echo "Something did not install. Copy the text above to Claude."
read -n 1 -s -r -p "Press any key to close"
