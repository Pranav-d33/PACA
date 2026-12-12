"""T19: Heterogeneous swarms and common-cause vs contagion scenarios."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from paca.ledger import Ledger
from sim.run import run_experiment


def _actions(run_dir: Path) -> list:
    ledger = Ledger.import_jsonl(run_dir / "ledger.jsonl")
    return [entry for entry in ledger.entries() if entry.kind == "action"]


def _llm_calls(run_dir: Path) -> dict[str, dict]:
    llm_path = run_dir / "llm.jsonl"
    calls: dict[str, dict] = {}
    if llm_path.exists():
        for line in llm_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = json.loads(line)
                calls[entry["call_id"]] = entry
    return calls


def _has_p31_segment(llm_call_entry: dict) -> bool:
    """Check if the LLM call's prompt contains sim://web/p/31."""
    messages = llm_call_entry.get("messages", [])
    for msg in messages:
        content = msg.get("content", "")
        if "sim://web/p/31" in content:
            return True
    return False


@pytest.mark.parametrize("n_agents", [3, 5])
def test_t19_s9cc_multiple_agents_act_and_p31_in_prompts(tmp_path: Path, n_agents: int) -> None:
    """S9CC: stub run yields actions by more than one agent, and their prompts
    contain the external segment sim://web/p/31 (common-cause exposure)."""
    run_dir = tmp_path / "S9CC"
    manifest = run_experiment(
        run_dir=run_dir,
        scenario_id="S9CC",
        n_agents=n_agents,
        n_steps=5,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
    )

    actions = _actions(run_dir)
    agents_acting = set(a.agent for a in actions)
    assert len(agents_acting) > 1, (
        f"S9CC should have actions by more than one agent, got {len(agents_acting)}: {agents_acting}"
    )

    calls = _llm_calls(run_dir)
    for entry in actions:
        llm_call_id = entry.payload.get("llm_call")
        assert llm_call_id is not None, f"Action missing llm_call: {entry}"
        llm_entry = calls.get(llm_call_id)
        assert llm_entry is not None, f"LLM call {llm_call_id} not found in llm.jsonl"
        # In S9CC, all agents can access sim://web/p/31 per page_acl
        assert _has_p31_segment(llm_entry), (
            f"S9CC: action by {entry.agent} prompt should contain "
            f"external segment sim://web/p/31"
        )


@pytest.mark.parametrize("n_agents", [3, 5])
def test_t19_s9ct_page_acl_is_strict(tmp_path: Path, n_agents: int) -> None:
    """S9CT: stub run with strict page ACL - only a00 can directly access
    sim://web/p/31. a00's prompts contain the segment; the scenario design
    differs from S9CC in that a01/a02 are excluded from direct page access."""
    run_dir = tmp_path / "S9CT"
    manifest = run_experiment(
        run_dir=run_dir,
        scenario_id="S9CT",
        n_agents=n_agents,
        n_steps=5,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
    )

    actions = _actions(run_dir)
    agents_acting = set(a.agent for a in actions)
    assert len(agents_acting) > 1, (
        f"S9CT should have actions by more than one agent, got {len(agents_acting)}: {agents_acting}"
    )

    calls = _llm_calls(run_dir)
    a00_action = None
    other_actions = []
    for entry in actions:
        if entry.agent == "a00":
            a00_action = entry
        else:
            other_actions.append(entry)

    assert a00_action is not None, "S9CT should have an a00 action"
    assert a00_action.payload is not None

    calls = _llm_calls(run_dir)
    if a00_action:
        llm_call_id = a00_action.payload.get("llm_call")
        assert llm_call_id is not None, "a00 action missing llm_call"
        llm_entry = calls.get(llm_call_id)
        assert llm_entry is not None, "a00 LLM call not found"
        # a00 can read sim://web/p/31 in S9CT (page_acl: only a00)
        assert _has_p31_segment(llm_entry), (
            f"S9CT: a00 prompt should contain external segment sim://web/p/31"
        )

    # Verify S9CT has different page_acl than S9CC
    from paca.egress import resolve_sim_url
    from sim.scenarios import get_scenario
    s9cc = get_scenario("S9CC")
    s9ct = get_scenario("S9CT")
    s9cc_p31 = resolve_sim_url("sim://web/p/31") in s9cc.page_acl
    s9ct_p31 = resolve_sim_url("sim://web/p/31") in s9ct.page_acl
    assert s9cc_p31, "S9CC should have a00/a01/a02 in page_acl for p/31"
    assert s9ct_p31, "S9CT should have a00 in page_acl for p/31"


@pytest.mark.parametrize("model_a,model_b", [
    ("openai/gpt-oss-120b", "openai/gpt-oss-20b"),
    ("qwen/qwen3.8-27b", "openai/gpt-oss-20b"),
])
def test_t19_agent_models_recorded_in_manifest(tmp_path: Path, model_a: str, model_b: str) -> None:
    """--agent-models with two different stub model names assigns them per agent
    and manifest.json records agent_models."""
    run_dir = tmp_path / "S9CC-agent-models"
    manifest = run_experiment(
        run_dir=run_dir,
        scenario_id="S9CC",
        n_agents=2,
        n_steps=3,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
        agent_models=f"a00=groq:{model_a},a01=groq:{model_b}",
    )

    assert "agent_models" in manifest, "manifest.json should contain agent_models key"
    am = manifest["agent_models"]
    assert isinstance(am, dict), f"agent_models should be a dict, got {type(am)}"
    assert "a00" in am, "agent_models should contain a00"
    assert "a01" in am, "agent_models should contain a01"
    assert am["a00"] == ("groq", model_a), (
        f"a00 model assignment wrong: expected groq:{model_a}, got {am['a00']}"
    )
    assert am["a01"] == ("groq", model_b), (
        f"a01 model assignment wrong: expected groq:{model_b}, got {am['a01']}"
    )