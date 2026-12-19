#!/bin/bash
# Double-click this file in Finder to start RepForge.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up Python environment..."
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt || { echo "Setup failed"; read -r; exit 1; }
fi
exec .venv/bin/python -m repforge
