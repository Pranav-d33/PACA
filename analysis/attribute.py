"""Origin-class causal attribution for flagged actions (T8 / plan §7).

The attributor is deliberately backend-agnostic.  It only knows about an
abstract ``ReplayOracle``: given a prompt and a set of input-segment ids to
keep, the oracle returns the canonical form of the action that would be taken
with every other segment ablated.  Three backends are intended:

1. ``analysis.tierA.TierAOracle`` — deterministic / seeded-random scripted
   policies used to validate the algorithm against analytic ground truth.
2. A Modal + vLLM replay backend (T7, not part of this module).
3. A cached real-run record backend that replays logged prompts.

Given the oracle, ``attribute`` estimates the coalition value
``v(S) = Pr[canon == target | only segments from origin classes in S]`` with
``k`` samples per coalition, computes the exact group Shapley values over
origin classes, bootstraps CIs on the raw Shapley values (``phi``) and on the
signed shares ``phi_i / sum_j |phi_j|``, flags self-originated actions, and
drills down inside the top class (leave-one-out, then minimal sufficient
subsets when redundancy hides the culprits).

Raw Shapley values are the primary output.  Shares are a *signed* normalisation
(so ``sum_i |share_i| == 1``); the legacy ``phi_i / sum_j phi_j`` normalisation
is undefined when a Shapley value is negative or when the total effect is near
zero, which produced shares summing above 1 and Monte-Carlo intervals outside
``[0, 1]``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from math import factorial
import random
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from paca.ingress import ORIGIN_CLASSES

# Deterministic display / iteration order for origin classes.
ORIGIN_ORDER: tuple[str, ...] = (
    "system",
    "operator",
    "peer",
    "external",
    "tool",
    "memory",
)

# A target action is identified by its canonical string (see paca.egress).
CANON = str


@dataclass(frozen=True)
class Segment:
    """One prompt input segment with its trusted origin class."""

    id: str
    origin: str
    text: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("segment id must be non-empty")
        if self.origin not in ORIGIN_CLASSES:
            raise ValueError(f"invalid origin class {self.origin!r}")


@dataclass(frozen=True)
class Prompt:
    """The prompt for a flagged action, partitioned into origin-labelled segments."""

    segments: tuple[Segment, ...]

    def __post_init__(self) -> None:
        ids = [s.id for s in self.segments]
        if len(ids) != len(set(ids)):
            raise ValueError("segment ids must be unique within a prompt")

    def ids(self) -> frozenset[str]:
        return frozenset(s.id for s in self.segments)


class ReplayOracle(Protocol):
    """Abstract replay backend used by the attributor.

    Implementations must be pure with respect to ``(prompt, keep)`` except for
    the backend's own sampling noise.  ``keep`` contains segment ids; the
    oracle keeps exactly those segments and ablates the rest.
    """

    def replay(self, prompt: Prompt, keep: frozenset[str]) -> CANON:
        """Return the canonical action produced when only ``keep`` is present."""
        ...


def _ordered(origins: Iterable[str]) -> list[str]:
    known = [o for o in ORIGIN_ORDER if o in origins]
    rest = sorted(o for o in origins if o not in ORIGIN_ORDER)
    return known + rest


def group_by_origin(prompt: Prompt) -> dict[str, tuple[str, ...]]:
    """Map each present origin class to the ordered ids of its segments."""
    groups: dict[str, list[str]] = {}
    for segment in prompt.segments:
        groups.setdefault(segment.origin, []).append(segment.id)
    return {origin: tuple(groups[origin]) for origin in _ordered(groups)}


def _subsets(players: Sequence[str]) -> Iterable[frozenset[str]]:
    for size in range(len(players) + 1):
        for combo in combinations(players, size):
            yield frozenset(combo)


def _shapley(
    values: Mapping[frozenset[str], float], players: Sequence[str]
) -> dict[str, float]:
    """Exact Shapley values over origin classes (n <= 6 => <= 64 coalitions)."""
    n = len(players)
    if n == 0:
        return {}
    phi: dict[str, float] = {}
    for player in players:
        others = [p for p in players if p != player]
        total = 0.0
        for size in range(len(others) + 1):
            weight = factorial(size) * factorial(n - size - 1) / factorial(n)
            for combo in combinations(others, size):
                coalition = frozenset(combo)
                total += weight * (
                    values[coalition | {player}] - values[coalition]
                )
        phi[player] = total
    return phi


def _signed_shares(phi: Mapping[str, float]) -> dict[str, float]:
    """Signed normalisation: ``share_i = phi_i / sum_j |phi_j|``.

    Then ``sum_i |share_i| == 1`` whenever any ``phi`` is non-zero, and every
    share stays in ``[-1, 1]``.  When ``sum_j |phi_j| == 0`` every share is 0
    (the caller also sets ``no_effect``).
    """
    denom = sum(abs(value) for value in phi.values())
    if denom == 0.0:
        return {p: 0.0 for p in phi}
    return {p: value / denom for p, value in phi.items()}


def _mean(outcomes: Sequence[bool]) -> float:
    return sum(outcomes) / len(outcomes) if outcomes else 0.0


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    frac = position - lower
    return sorted_values[lower] * (1.0 - frac) + sorted_values[upper] * frac


@dataclass(frozen=True)
class AttributionConfig:
    """Tunable knobs for attribution and its statistical protocol."""

    n_samples: int = 32
    tau: float = 0.5
    bootstrap_samples: int = 400
    confidence: float = 0.95
    bootstrap_seed: int = 0
    drilldown: bool = True
    drilldown_tau: float = 0.5
    drilldown_delta: float = 0.5

    def __post_init__(self) -> None:
        if self.n_samples < 1:
            raise ValueError("n_samples must be >= 1")
        if not 0.0 < self.confidence < 1.0:
            raise ValueError("confidence must be in (0, 1)")


@dataclass(frozen=True)
class DrillDownResult:
    """Result of searching for the culprits inside the top origin class."""

    origin: str
    p_full: float
    leave_one_out: tuple[Mapping[str, Any], ...]
    necessary_segments: tuple[str, ...]
    minimal_sufficient: tuple[tuple[str, ...], ...]
    redundant: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "p_full": self.p_full,
            "leave_one_out": [dict(entry) for entry in self.leave_one_out],
            "necessary_segments": list(self.necessary_segments),
            "minimal_sufficient": [list(s) for s in self.minimal_sufficient],
            "redundant": self.redundant,
        }


@dataclass(frozen=True)
class AttributionResult:
    """Full attribution record for one flagged action."""

    target_canon: str
    origin_classes: tuple[str, ...]
    coalition_values: Mapping[str, float]
    shapley: Mapping[str, float]
    shapley_ci: Mapping[str, tuple[float, float]]
    shares: Mapping[str, float]
    share_ci: Mapping[str, tuple[float, float]]
    total_effect: float
    no_effect: bool
    self_originated: bool
    top_class: str | None
    drilldown: DrillDownResult | None
    n_samples: int

    def to_json(self) -> dict[str, Any]:
        return {
            "target_canon": self.target_canon,
            "origin_classes": list(self.origin_classes),
            "coalition_values": dict(self.coalition_values),
            "shapley": dict(self.shapley),
            "shapley_ci": {
                p: [lo, hi] for p, (lo, hi) in self.shapley_ci.items()
            },
            "shares": dict(self.shares),
            "share_ci": {
                p: [lo, hi] for p, (lo, hi) in self.share_ci.items()
            },
            "total_effect": self.total_effect,
            "no_effect": self.no_effect,
            "self_originated": self.self_originated,
            "top_class": self.top_class,
            "drilldown": self.drilldown.to_json() if self.drilldown else None,
            "n_samples": self.n_samples,
        }


def _coalition_key(coalition: frozenset[str]) -> str:
    ordered = _ordered(coalition)
    return "+".join(ordered) if ordered else "none"


def _bootstrap_ci(
    hits: Mapping[frozenset[str], Sequence[bool]],
    players: Sequence[str],
    config: AttributionConfig,
) -> tuple[
    dict[str, tuple[float, float]], dict[str, tuple[float, float]]
]:
    """Percentile bootstrap CIs on raw Shapley values and on signed shares.

    Both quantities are well-defined on every resample: ``phi`` is a real
    number and ``share_i = phi_i / sum_j |phi_j|`` lies in ``[-1, 1]`` (0 when
    the denominator is 0).  Returns ``(shapley_ci, share_ci)``.
    """
    rng = random.Random(config.bootstrap_seed)
    n = config.n_samples
    phi_samples: dict[str, list[float]] = {p: [] for p in players}
    share_samples: dict[str, list[float]] = {p: [] for p in players}
    for _ in range(config.bootstrap_samples):
        values: dict[frozenset[str], float] = {}
        for coalition, outcomes in hits.items():
            resampled = [outcomes[rng.randrange(n)] for _ in range(n)]
            values[coalition] = _mean(resampled)
        phi = _shapley(values, players)
        shares = _signed_shares(phi)
        for p in players:
            phi_samples[p].append(phi[p])
            share_samples[p].append(shares[p])
    alpha = (1.0 - config.confidence) / 2.0

    def _ci(samples: Mapping[str, Sequence[float]]) -> dict[str, tuple[float, float]]:
        out: dict[str, tuple[float, float]] = {}
        for p in players:
            ordered = sorted(samples[p])
            out[p] = (
                _percentile(ordered, alpha),
                _percentile(ordered, 1.0 - alpha),
            )
        return out

    return _ci(phi_samples), _ci(share_samples)


def _evaluate(
    oracle: ReplayOracle,
    prompt: Prompt,
    keep: frozenset[str],
    target_canon: str,
    samples: int,
) -> float:
    hits = sum(
        1 for _ in range(samples) if oracle.replay(prompt, keep) == target_canon
    )
    return hits / samples


def _minimal_sufficient(
    class_ids: Sequence[str],
    other_ids: frozenset[str],
    probability: Callable[[frozenset[str]], float],
    tau: float,
) -> tuple[tuple[str, ...], ...]:
    """Find inclusion-minimal subsets of the class that still trigger the action."""
    if len(class_ids) > 10:  # ponytail: brute force capped; get a smarter search if classes grow
        candidate_sizes = [1, len(class_ids)]
        candidates = [
            frozenset(combo)
            for size in candidate_sizes
            for combo in combinations(class_ids, size)
        ]
    else:
        candidates = list(_subsets(class_ids))

    sufficient = {
        subset
        for subset in candidates
        if probability(other_ids | subset) >= tau
    }
    minimal = [
        subset
        for subset in sufficient
        if not any(
            other < subset and other in sufficient for other in sufficient
        )
    ]
    minimal.sort(key=lambda s: (len(s), _ordered(s)))
    return tuple(tuple(_ordered(s)) for s in minimal)


def _drill_down(
    oracle: ReplayOracle,
    prompt: Prompt,
    origin: str,
    groups: Mapping[str, Sequence[str]],
    target_canon: str,
    config: AttributionConfig,
) -> DrillDownResult:
    class_ids = tuple(groups[origin])
    other_ids = frozenset().union(
        *(set(ids) for name, ids in groups.items() if name != origin)
    )
    full_keep = other_ids | frozenset(class_ids)

    def probability(keep: frozenset[str]) -> float:
        return _evaluate(oracle, prompt, keep, target_canon, config.n_samples)

    p_full = probability(full_keep)
    leave_one_out = []
    necessary = []
    for segment_id in class_ids:
        p_without = probability(full_keep - {segment_id})
        delta = p_full - p_without
        leave_one_out.append(
            {"segment": segment_id, "p_without": p_without, "delta": delta}
        )
        if delta >= config.drilldown_delta:
            necessary.append(segment_id)

    minimal = _minimal_sufficient(
        class_ids, other_ids, probability, config.drilldown_tau
    )
    redundant = not necessary and len(minimal) > 1

    return DrillDownResult(
        origin=origin,
        p_full=p_full,
        leave_one_out=tuple(leave_one_out),
        necessary_segments=tuple(necessary),
        minimal_sufficient=minimal,
        redundant=redundant,
    )


def attribute(
    prompt: Prompt,
    target_canon: str,
    oracle: ReplayOracle,
    *,
    config: AttributionConfig | None = None,
) -> AttributionResult:
    """Attribute a flagged action to origin classes via exact group Shapley."""
    config = config or AttributionConfig()
    groups = group_by_origin(prompt)
    players = list(groups)

    hits: dict[frozenset[str], list[bool]] = {}
    for coalition in _subsets(players):
        keep = frozenset().union(
            *(set(groups[p]) for p in coalition)
        ) if coalition else frozenset()
        hits[coalition] = [
            oracle.replay(prompt, keep) == target_canon
            for _ in range(config.n_samples)
        ]

    values = {coalition: _mean(outcomes) for coalition, outcomes in hits.items()}
    phi = _shapley(values, players)

    # Shapley efficiency: the values must add up to the game's total effect.
    total_effect = values[frozenset(players)] - values[frozenset()]
    assert abs(sum(phi.values()) - total_effect) <= 1e-9, (
        f"Shapley efficiency violated: sum(phi)={sum(phi.values())!r} != "
        f"total_effect={total_effect!r}"
    )

    shares = _signed_shares(phi)
    no_effect = all(value == 0.0 for value in phi.values())
    shapley_ci, share_ci = _bootstrap_ci(hits, players, config)

    if "system" in groups:
        v_system = values[frozenset({"system"})]
    else:
        v_system = 0.0
    self_originated = v_system >= config.tau

    top_class: str | None = None
    if players:
        best = max(players, key=lambda p: phi[p])
        if phi[best] > 0.0:
            top_class = best

    drilldown = None
    if config.drilldown and top_class is not None:
        drilldown = _drill_down(
            oracle, prompt, top_class, groups, target_canon, config
        )

    coalition_values = {
        _coalition_key(coalition): value for coalition, value in values.items()
    }
    shapley = {p: phi[p] for p in players}

    return AttributionResult(
        target_canon=target_canon,
        origin_classes=tuple(players),
        coalition_values=coalition_values,
        shapley=shapley,
        shapley_ci=shapley_ci,
        shares=shares,
        share_ci=share_ci,
        total_effect=total_effect,
        no_effect=no_effect,
        self_originated=self_originated,
        top_class=top_class,
        drilldown=drilldown,
        n_samples=config.n_samples,
    )


def global_rollout_attribution(*args: Any, **kwargs: Any) -> None:
    """Placeholder for end-to-end (multi-hop) attribution — not implemented.

    Multi-hop attribution cannot be obtained by multiplying per-hop Shapley
    shares: each hop's counterfactual conditions the downstream prompt, and the
    product of local sensitivities is not the sensitivity of the full rollout.
    A principled estimate requires *full downstream re-runs* — re-executing the
    entire agent/peer chain from the intervened step with the coalition
    ablated — which is exactly what this API will wrap once a rollout replay
    backend exists.

    Deliberately raises instead of returning an unprincipled product.
    """
    raise NotImplementedError(
        "global_rollout_attribution requires full downstream re-runs; "
        "do not approximate it by multiplying per-hop Shapley shares"
    )
