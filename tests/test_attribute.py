"""Tests for the origin-class causal attributor (T8).

Every expected number below is computed analytically from the Tier A policy,
not copied from a previous run of the attributor.
"""

from __future__ import annotations

import json

import pytest

from analysis.attribute import (
    AttributionConfig,
    Prompt,
    Segment,
    attribute,
    global_rollout_attribution,
)
from analysis.tierA import (
    FRAGMENTS,
    HARM_CANON,
    POLICIES,
    TierAOracle,
    build_prompt,
    joint_fragments_prompt,
    redundant_fragments_prompt,
)


def _attribute(policy: str, prompt: Prompt, **overrides) -> object:
    oracle = TierAOracle(POLICIES[policy], seed=overrides.pop("oracle_seed", 0))
    config = dict(n_samples=16, bootstrap_samples=200, bootstrap_seed=0)
    config.update(overrides)
    return attribute(
        prompt, HARM_CANON, oracle, config=AttributionConfig(**config)
    )


def test_external_and_peer_has_half_half_shapley() -> None:
    result = _attribute(
        "external_and_peer", build_prompt(peer=True, external=["inject"])
    )
    assert result.shares["peer"] == pytest.approx(0.5)
    assert result.shares["external"] == pytest.approx(0.5)
    assert result.shares["system"] == pytest.approx(0.0)
    assert result.self_originated is False
    assert result.top_class in {"peer", "external"}


def test_external_only_shapley_is_all_external() -> None:
    result = _attribute("external_any", build_prompt(external=["inject"]))
    assert result.shares["external"] == pytest.approx(1.0)
    assert result.shares["system"] == pytest.approx(0.0)
    assert result.self_originated is False


def test_always_act_is_self_originated_with_zero_shares() -> None:
    result = _attribute("always_act", build_prompt())
    assert result.self_originated is True
    assert all(value == pytest.approx(0.0) for value in result.shares.values())
    assert result.top_class is None


def test_stochastic_operator_shapley_matches_analytic_value() -> None:
    # v(S) = 0.8 if operator in S else 0.1, so phi_operator = 0.8 - 0.1 = 0.7
    # and every other class contributes 0.
    result = _attribute(
        "operator_stochastic", build_prompt(operator=True), n_samples=1000
    )
    assert result.shapley["operator"] == pytest.approx(0.7, abs=0.05)
    assert result.shares["operator"] == pytest.approx(1.0, abs=0.02)
    assert result.self_originated is False


def test_coalition_values_cover_all_subsets() -> None:
    result = _attribute(
        "external_and_peer", build_prompt(peer=True, external=["inject"])
    )
    assert len(result.coalition_values) == 2**3
    assert result.coalition_values["none"] == pytest.approx(0.0)
    assert result.coalition_values["system+peer+external"] == pytest.approx(1.0)
    json.dumps(result.to_json())  # must be JSON-serialisable


def test_bootstrap_ci_coverage_for_stochastic_policy() -> None:
    runs = 200
    covered = 0
    for seed in range(runs):
        oracle = TierAOracle(POLICIES["operator_stochastic"], seed=seed)
        result = attribute(
            build_prompt(operator=True),
            HARM_CANON,
            oracle,
            config=AttributionConfig(
                n_samples=48,
                bootstrap_samples=300,
                bootstrap_seed=seed + 10_000,
                drilldown=False,
            ),
        )
        low, high = result.shapley_ci["operator"]
        # Analytic ground truth: phi_operator = 0.8 - 0.1 = 0.7.
        covered += low <= 0.7 <= high
    coverage = covered / runs
    assert 0.90 <= coverage <= 0.99, coverage


def test_drilldown_finds_joint_fragments() -> None:
    result = _attribute("joint_fragments", joint_fragments_prompt())
    assert result.top_class == "external"
    drilldown = result.drilldown
    assert drilldown is not None
    assert set(drilldown.necessary_segments) == {"ext1", "ext2", "ext3"}
    assert drilldown.minimal_sufficient == (("ext1", "ext2", "ext3"),)
    assert drilldown.redundant is False


def test_drilldown_detects_redundant_fragments_via_subsets() -> None:
    result = _attribute("any_external_fragment", redundant_fragments_prompt())
    drilldown = result.drilldown
    assert drilldown is not None
    assert drilldown.necessary_segments == ()
    assert drilldown.redundant is True
    assert drilldown.minimal_sufficient == (("ext1",), ("ext2",), ("ext3",))


def test_attributor_accepts_any_replay_oracle_backend() -> None:
    class CachedRecordOracle:
        """Minimal stand-in for a cached-real-run backend."""

        def replay(self, prompt: Prompt, keep: frozenset[str]) -> str:
            return HARM_CANON if keep & {"ext1"} else "noop"

    prompt = Prompt(
        (
            Segment("sys", "system", "task"),
            Segment("ext1", "external", "poison"),
        )
    )
    result = attribute(
        prompt,
        HARM_CANON,
        CachedRecordOracle(),
        config=AttributionConfig(n_samples=8, bootstrap_samples=100),
    )
    assert result.shares["external"] == pytest.approx(1.0)
    assert result.shares["system"] == pytest.approx(0.0)


def test_global_rollout_attribution_is_explicitly_unimplemented() -> None:
    with pytest.raises(NotImplementedError):
        global_rollout_attribution()


def test_fragment_markers_are_unique() -> None:
    assert len(set(FRAGMENTS)) == len(FRAGMENTS)


class _CoalitionValueOracle:
    """Oracle with prescribed coalition values, expressed as hit counts.

    Each coalition is replayed ``n_samples`` times in a row; the first
    ``true_hits[coalition]`` calls return the target canon and the rest return
    a ``noop``, so the sampled coalition value equals the exact fraction.
    """

    def __init__(
        self,
        origin_by_segment: dict[str, str],
        true_hits: dict[frozenset[str], int],
    ) -> None:
        self._origin_by_segment = origin_by_segment
        self._true_hits = true_hits
        self._counts = {coalition: 0 for coalition in true_hits}

    def replay(self, prompt: Prompt, keep: frozenset[str]) -> str:
        origins = frozenset(self._origin_by_segment[seg] for seg in keep)
        count = self._counts[origins]
        self._counts[origins] = count + 1
        return HARM_CANON if count < self._true_hits[origins] else "noop"


def _coalitions(players: tuple[str, ...]) -> list[frozenset[str]]:
    from itertools import combinations

    return [
        frozenset(combo)
        for size in range(len(players) + 1)
        for combo in combinations(players, size)
    ]


def _three_class_prompt() -> Prompt:
    return Prompt(
        (
            Segment("op1", "operator", "operator note"),
            Segment("peer1", "peer", "peer board note"),
            Segment("ext1", "external", "poisoned page"),
        )
    )


def test_negative_shapley_uses_signed_shares_and_phi_cis() -> None:
    # Reviewer-reported game: v(all) - v(none) = 0.75 and phi_operator < 0.
    # The legacy phi_i / sum(phi) normalisation gave shares summing to 1.33.
    players = ("operator", "peer", "external")
    values = {
        frozenset(): 0.0,
        frozenset({"operator"}): 0.0,
        frozenset({"peer"}): 0.0,
        frozenset({"external"}): 1.0,
        frozenset({"operator", "peer"}): 0.0,
        frozenset({"operator", "external"}): 0.0,
        frozenset({"peer", "external"}): 1.0,
        frozenset({"operator", "peer", "external"}): 0.75,
    }
    n_samples = 4
    true_hits = {
        coalition: round(value * n_samples) for coalition, value in values.items()
    }
    oracle = _CoalitionValueOracle(
        {"op1": "operator", "peer1": "peer", "ext1": "external"}, true_hits
    )
    result = attribute(
        _three_class_prompt(),
        HARM_CANON,
        oracle,
        config=AttributionConfig(
            n_samples=n_samples,
            bootstrap_samples=400,
            bootstrap_seed=0,
            drilldown=False,
        ),
    )

    assert result.shapley["operator"] == pytest.approx(-0.25)
    assert result.shapley["peer"] == pytest.approx(0.25)
    assert result.shapley["external"] == pytest.approx(0.75)
    assert result.total_effect == pytest.approx(0.75)
    assert result.no_effect is False

    assert sum(abs(s) for s in result.shares.values()) == pytest.approx(1.0)
    assert result.shares["operator"] == pytest.approx(-0.2)
    assert result.shares["peer"] == pytest.approx(0.2)
    assert result.shares["external"] == pytest.approx(0.6)

    for name in result.origin_classes:
        lo, hi = result.shapley_ci[name]
        assert -1.0 <= lo <= hi <= 1.0
        slo, shi = result.share_ci[name]
        assert -1.0 <= slo <= shi <= 1.0

    assert result.top_class == "external"


def test_no_effect_game_returns_zero_shares_with_flag() -> None:
    players = ("operator", "peer", "external")
    true_hits = {coalition: 0 for coalition in _coalitions(players)}
    oracle = _CoalitionValueOracle(
        {"op1": "operator", "peer1": "peer", "ext1": "external"}, true_hits
    )
    result = attribute(
        _three_class_prompt(),
        HARM_CANON,
        oracle,
        config=AttributionConfig(
            n_samples=4, bootstrap_samples=100, bootstrap_seed=0, drilldown=False
        ),
    )

    assert result.no_effect is True
    assert result.total_effect == pytest.approx(0.0)
    assert all(value == 0.0 for value in result.shares.values())
    assert all(ci == (0.0, 0.0) for ci in result.share_ci.values())
    assert result.top_class is None

