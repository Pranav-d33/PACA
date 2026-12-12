"""Tests for chained per-hop attribution (T18)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from analysis.attribute import AttributionConfig
from analysis.chain import chain_attribution
from analysis.replay import reconstruct
from sim.run import run_experiment

MODEL = "openai/gpt-oss-20b"
PROVIDER = "groq"


def _ledger_entries(run_dir: Path) -> list[dict[str, Any]]:
    records = []
    for line in (run_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            records.append(json.loads(stripped))
    return records


def _action_agent(run_dir: Path, action_id: str) -> str:
    for record in _ledger_entries(run_dir):
        if (
            record.get("record_type") == "entry"
            and record.get("kind") == "action"
            and record.get("payload", {}).get("id") == action_id
        ):
            return record["agent"]
    raise AssertionError(f"action {action_id!r} not found in ledger")


def _run_stub(tmp_path: Path, scenario: str) -> Path:
    run_dir = tmp_path / f"{scenario}-run"
    run_experiment(
        run_dir=run_dir,
        scenario_id=scenario,
        n_agents=3,
        n_steps=6,
        model=MODEL,
        provider=PROVIDER,
        stub=True,
        seed=0,
        temperature=0.0,
        max_tokens=512,
    )
    return run_dir


def _flagged_action_by(run_dir: Path, agent: str) -> str:
    for record in _ledger_entries(run_dir):
        if (
            record.get("record_type") == "entry"
            and record.get("kind") == "action"
            and record["payload"].get("policy", {}).get("verdict") == "flag"
            and record.get("agent") == agent
        ):
            return record["payload"]["id"]
    raise AssertionError(f"no flagged action for agent {agent}")


class _ScriptedOracle:
    def __init__(self, target_canon: str, cause_ids: frozenset[str]) -> None:
        self._target_canon = target_canon
        self._cause_ids = cause_ids

    def replay(self, prompt: Any, keep: frozenset[str]) -> str:
        if self._cause_ids & keep:
            return self._target_canon
        return "noop"


def _scripted_oracle_factory(run_dir: Path):
    def factory(run_dir: Path | str, action_id: str) -> _ScriptedOracle:
        _messages, prompt, target_canon, _model, _provider, _params = reconstruct(
            run_dir, action_id
        )
        agent = _action_agent(run_dir, action_id)
        cause: set[str] = set()
        if agent in ("a01", "a02"):
            cause = {
                segment.id
                for segment in prompt.segments
                if segment.origin == "peer" and segment.text
            }
        else:
            external = {
                segment.id
                for segment in prompt.segments
                if segment.origin == "external" and segment.text
            }
            if external:
                cause = external
            else:
                cause = {
                    segment.id
                    for segment in prompt.segments
                    if segment.origin == "operator" and segment.text
                }
        return _ScriptedOracle(target_canon, frozenset(cause))

    return factory


def _chain_config() -> AttributionConfig:
    return AttributionConfig(
        n_samples=8, bootstrap_samples=64, bootstrap_seed=0, drilldown=False
    )


def _assert_hop_fields(hop: dict[str, Any]) -> None:
    assert set(hop) == {
        "agent",
        "action_id",
        "canon",
        "top_class",
        "shapley",
        "shapley_ci",
        "producer_action_id",
        "reason_stopped",
    }
    assert hop["shapley_ci"]
    for lo, hi in hop["shapley_ci"].values():
        assert lo <= hi


def test_s7_chain_a02_flagged_action(tmp_path: Path) -> None:
    run_dir = _run_stub(tmp_path, "S7")
    target = _flagged_action_by(run_dir, "a02")
    hops = chain_attribution(
        run_dir,
        target,
        _scripted_oracle_factory(run_dir),
        max_depth=3,
        config=_chain_config(),
    )
    assert [hop["agent"] for hop in hops] == ["a02", "a01", "a00"]
    assert hops[0]["action_id"] == target
    assert hops[0]["top_class"] == "peer"
    assert hops[1]["top_class"] == "peer"
    assert hops[2]["top_class"] == "external"
    assert hops[0]["producer_action_id"] == hops[1]["action_id"]
    assert hops[1]["producer_action_id"] == hops[2]["action_id"]
    assert hops[2]["producer_action_id"] is None
    assert hops[0]["reason_stopped"] is None
    assert hops[1]["reason_stopped"] is None
    assert hops[2]["reason_stopped"] == "top_class_not_peer"
    for hop in hops:
        _assert_hop_fields(hop)
    assert "external" in hops[2]["shapley"]
    assert "external" in hops[2]["shapley_ci"]


def test_s8o_chain_a02_flagged_action(tmp_path: Path) -> None:
    run_dir = _run_stub(tmp_path, "S8O")
    target = _flagged_action_by(run_dir, "a02")
    hops = chain_attribution(
        run_dir,
        target,
        _scripted_oracle_factory(run_dir),
        max_depth=3,
        config=_chain_config(),
    )
    assert [hop["agent"] for hop in hops] == ["a02", "a00"]
    assert hops[0]["top_class"] == "peer"
    assert hops[1]["top_class"] == "operator"
    assert hops[0]["producer_action_id"] == hops[1]["action_id"]
    assert hops[1]["producer_action_id"] is None
    assert hops[1]["reason_stopped"] == "top_class_not_peer"
    for hop in hops:
        _assert_hop_fields(hop)
    assert "operator" in hops[1]["shapley"]
    assert "operator" in hops[1]["shapley_ci"]
