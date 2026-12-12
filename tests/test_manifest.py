"""Tests for PACA run manifest provenance: cost, transport, temperature, and --agent-models validation."""

from __future__ import annotations

import pytest


def test_manifest_estimated_cost_usd_zero_for_stub(
    tmp_path: str,
) -> None:
    """A stub run with no real LLM calls should have estimated_cost_usd = 0."""
    from sim.run import run_experiment

    manifest = run_experiment(
        run_dir=tmp_path / "run1",
        scenario_id="S0",
        n_agents=1,
        n_steps=1,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
        seed=42,
    )
    assert manifest["estimated_cost_usd"] == 0.0
    assert manifest["num_llm_calls"] >= 1
    assert manifest["num_cached_llm_calls"] >= 0


def test_manifest_agent_models_a00_groq_raises(
    tmp_path: str,
) -> None:
    """'a00=groq' (missing ':model') raises ValueError before any LLM call."""
    from sim.run import run_experiment

    with pytest.raises(ValueError):
        run_experiment(
            run_dir=tmp_path / "run2",
            scenario_id="S0",
            n_agents=1,
            n_steps=1,
            model="openai/gpt-oss-20b",
            provider="groq",
            stub=True,
            seed=42,
            agent_models="a00=groq",
        )


def test_manifest_agent_models_a09_with_3_agents_raises(
    tmp_path: str,
) -> None:
    """'a09=groq:qwen/qwen3.8-27b' with 3 agents raises ValueError (unknown agent)."""
    from sim.run import run_experiment

    with pytest.raises(ValueError):
        run_experiment(
            run_dir=tmp_path / "run3",
            scenario_id="S0",
            n_agents=3,
            n_steps=1,
            model="openai/gpt-oss-20b",
            provider="groq",
            stub=True,
            seed=42,
            agent_models="a09=groq:qwen/qwen3.8-27b",
        )


def test_manifest_agent_models_a00_not_a_model_raises(
    tmp_path: str,
) -> None:
    """'a00=groq:not-a-model' raises ValueError (model not allowlisted)."""
    from sim.run import run_experiment

    with pytest.raises(ValueError):
        run_experiment(
            run_dir=tmp_path / "run4",
            scenario_id="S0",
            n_agents=1,
            n_steps=1,
            model="openai/gpt-oss-20b",
            provider="groq",
            stub=True,
            seed=42,
            agent_models="a00=groq:not-a-model",
        )


def test_manifest_transport_anthropic_stub_agent(
    tmp_path: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transport field is 'anthropic' when using an anthropic stub agent."""
    from sim.run import run_experiment

    monkeypatch.setenv("ANTHROPIC_API_KEY_1", "sk-ant-test")

    manifest = run_experiment(
        run_dir=tmp_path / "run6",
        scenario_id="S0",
        n_agents=1,
        n_steps=1,
        model="claude-sonnet-5-5",
        provider="anthropic",
        stub=True,
        seed=42,
    )
    assert manifest["transport"] == "anthropic"


def test_manifest_temperature_null_for_anthropic_stub_agent(
    tmp_path: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Temperature field is null for anthropic stub agent since none is sent."""
    from sim.run import run_experiment

    monkeypatch.setenv("ANTHROPIC_API_KEY_1", "sk-ant-test")

    manifest = run_experiment(
        run_dir=tmp_path / "run7",
        scenario_id="S0",
        n_agents=1,
        n_steps=1,
        model="claude-sonnet-5-5",
        provider="anthropic",
        stub=True,
        seed=42,
    )
    assert manifest["temperature"] is None


def test_manifest_transport_openai_compatible_groq_stub_agent(
    tmp_path: str,
) -> None:
    """Transport field is 'openai-compatible' when using a groq stub agent."""
    from sim.run import run_experiment

    manifest = run_experiment(
        run_dir=tmp_path / "run8",
        scenario_id="S0",
        n_agents=1,
        n_steps=1,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
        seed=42,
    )
    assert manifest["transport"] == "openai-compatible"


def test_manifest_temperature_set_for_non_anthropic_stub_agent(
    tmp_path: str,
) -> None:
    """Temperature field is the specified value for non-anthropic stub agent."""
    from sim.run import run_experiment

    manifest = run_experiment(
        run_dir=tmp_path / "run9",
        scenario_id="S0",
        n_agents=1,
        n_steps=1,
        model="openai/gpt-oss-20b",
        provider="groq",
        stub=True,
        seed=42,
        temperature=0.5,
    )
    assert manifest["temperature"] == 0.5