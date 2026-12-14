"""Tests for the replication helpers: offline ledger verification and run commands."""

import json
import shutil
from pathlib import Path

import pytest

from analysis.run_commands import command_for
from analysis.verify_runs import verify_run

RUN = Path(__file__).resolve().parents[1] / "runs" / "qwen-S8O-1"
pytestmark = pytest.mark.skipif(not RUN.exists(), reason="shipped run logs not present")


def test_shipped_ledger_verifies():
    assert verify_run(RUN) == []


def test_tampered_ledger_fails(tmp_path):
    copy = tmp_path / RUN.name
    shutil.copytree(RUN, copy)
    ledger = copy / "ledger.jsonl"
    lines = ledger.read_text(encoding="utf-8").splitlines()
    i = next(i for i, line in enumerate(lines) if "grader" in line)
    lines[i] = lines[i].replace("grader", "gradeR", 1)
    ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert verify_run(copy), "a one-character edit must break verification"


def test_command_matches_manifest():
    manifest = json.loads((RUN / "manifest.json").read_text(encoding="utf-8"))
    cmd = command_for(manifest, "x")

    def arg(flag):
        return cmd[cmd.index(flag) + 1]

    assert cmd[:4] == ["python", "-m", "sim.run", "--scenario"]
    assert arg("--scenario") == manifest["scenario"] == "S8O"
    assert arg("--agents") == str(manifest["n_agents"])
    assert arg("--steps") == str(manifest["steps"])
    assert arg("--model") == manifest["model_ids"][0]
    assert arg("--provider") == manifest["provider"]
    assert arg("--seed") == str(manifest["seed"])
    assert arg("--temperature") == str(manifest["temperature"])
    assert arg("--max-tokens") == str(manifest["max_tokens"])
    assert arg("--run-id") == "x"


def test_single_plain_key_per_provider_is_enough():
    from paca.llm import discover_keys

    keys = discover_keys({"GROQ_API_KEY": "g", "OPENROUTER_API_KEY": "o"})
    assert {(k.provider, k.env_name) for k in keys} == {("groq", "GROQ_API_KEY"), ("openrouter", "OPENROUTER_API_KEY")}


def test_numbered_key_one_takes_precedence_over_plain_key():
    from paca.llm import discover_keys

    keys = discover_keys({"GROQ_API_KEY": "plain", "GROQ_API_KEY_1": "numbered"})
    assert [k.env_name for k in keys] == ["GROQ_API_KEY_1"]
