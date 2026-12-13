#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

# Create .venv if missing
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

# Activate venv and install requirements
. .venv/bin/activate
pip install -r requirements.txt

# Run test suite (no API keys; deselect the real Groq call test)
python -m pytest -q tests --deselect tests/test_llm.py::test_real_groq_call_succeeds_and_is_cached

# === Derived artifact rebuilds (all local, no API calls) ===

echo "=== Recomputing harm ==="
python -m analysis.recompute_harm

echo "=== Exporting dataset ==="
python -m analysis.export_dataset

echo "=== Faithfulness tierA eval (no API calls) ==="
python -m analysis.eval.faithfulness tierA

echo "=== Building tables ==="
python report/build_tables.py

echo "=== Making figures ==="
python report/make_figures.py
python report/make_setup_figure.py

echo ""
echo "All derived artifacts rebuilt from committed data."
echo "Outputs:"
echo "  - results/tierA_eval.csv"
echo "  - results/real_eval.csv"
echo "  - data/incidents.jsonl, data/actions.jsonl, data/SUMMARY.md"
echo "  - report/tables.md"
echo "  - report/fig_tierA.png, report/fig_setup.png"