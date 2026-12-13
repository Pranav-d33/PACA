"""Verify every run's signed, hash-chained ledger offline.

For each run directory this loads the public keys the run exported, re-reads
``ledger.jsonl`` from disk, and checks every entry signature, every hash-chain
link and the signed checkpoint in ``checkpoints/latest.json``. No private keys
or API keys are needed.

Note: the public keys ship with the run, so this proves the records are intact
and internally consistent since signing; it does not prove who held the keys.

Usage:
  python -m analysis.verify_runs                 # every run under runs/
  python -m analysis.verify_runs runs/qwen-S8O-1 # selected runs
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from paca.keys import KeyService
from paca.ledger import Ledger, LedgerCheckpoint

RUNS_DIR = Path("runs")


def verify_run(run_dir: Path) -> list[str]:
    """Return a list of problems; empty means the ledger verified."""
    keys = KeyService()
    keys.import_public_keys(json.loads((run_dir / "public_keys.json").read_text(encoding="utf-8")))
    ledger = Ledger.import_jsonl(run_dir / "ledger.jsonl", key_service=keys)
    trusted = LedgerCheckpoint.from_dict(
        json.loads((run_dir / "checkpoints" / "latest.json").read_text(encoding="utf-8"))
    )
    result = ledger.verify(keys, trusted_checkpoint=trusted, expected_checkpoint_key="checkpoint")
    return [] if result.valid else [str(e) for e in result.errors]


def main(argv: list[str]) -> int:
    run_dirs = [Path(a) for a in argv] or sorted(d for d in RUNS_DIR.iterdir() if (d / "ledger.jsonl").exists())
    failed = 0
    for run_dir in run_dirs:
        problems = verify_run(run_dir)
        if problems:
            failed += 1
            print(f"FAIL {run_dir.name}: {problems[0]}" + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""))
    print(f"ledgers verified: {len(run_dirs) - failed}/{len(run_dirs)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
