#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export GROQ_API_KEY=""
export NEO4J_PASSWORD=""
python setup_db.py
python -m pytest tests/ -q
