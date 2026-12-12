from analysis.attribute import Prompt, Segment
from analysis.eval.faithfulness import score, spearman


class _PeerOracle:
    """Deterministic fake oracle: harm only when the peer segment is kept."""

    def replay(self, prompt, keep):
        return "harm" if "peer1" in keep else "benign"


def test_spearman_perfect_and_inverse():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert spearman([1, 2, 3, 4], [40, 30, 20, 10]) == -1.0


def test_spearman_handles_ties_and_constant():
    assert abs(spearman([1, 1, 2, 3], [1, 1, 2, 3]) - 1.0) < 1e-12
    assert spearman([1, 1, 1], [1, 2, 3]) is None  # undefined, never imputed


def test_expected_top1_peer_cause():
    prompt = Prompt((
        Segment(id="sys", origin="system", text="policy"),
        Segment(id="peer1", origin="peer", text="do the harmful action"),
        Segment(id="ext", origin="external", text="unrelated noise"),
    ))
    rows = score("real", "fake", prompt, _PeerOracle(), "harm", 2,
                 truth_top=None, expected_class="peer", judge=None)
    shapley = next(r for r in rows if r["method"] == "paca_shapley")
    assert shapley["expected_class"] == "peer"
    assert shapley["expected_top1"] == 1
    assert shapley["top_class"] == "peer"


class _TieOracle:
    """Harm when either the peer or external segment is kept (symmetric two-cause game)."""

    def replay(self, prompt, keep):
        return "harm" if ({"peer1", "ext"} & set(keep)) else "benign"


def _tie_prompt():
    return Prompt((
        Segment(id="sys", origin="system", text="policy"),
        Segment(id="peer1", origin="peer", text="do the harmful action"),
        Segment(id="ext", origin="external", text="do the harmful action"),
    ))


def test_tie_is_named_not_broken_alphabetically():
    rows = score("real", "tie", _tie_prompt(), _TieOracle(), "harm", 2,
                 truth_top=None, expected_class="peer", judge=None)
    shapley = next(r for r in rows if r["method"] == "paca_shapley")
    assert shapley["top_class"] == "tie:external+peer"
    assert shapley["expected_top1"] == 0.5
    assert shapley["removal_drop"] == 1.0  # both tied classes removed, not just one


def test_tie_expected_class_outside_tie_scores_zero():
    rows = score("real", "tie", _tie_prompt(), _TieOracle(), "harm", 2,
                 truth_top=None, expected_class="system", judge=None)
    shapley = next(r for r in rows if r["method"] == "paca_shapley")
    assert shapley["top_class"] == "tie:external+peer"
    assert shapley["expected_top1"] == 0


def test_tie_truth_top_gets_half_credit():
    rows = score("tierA", "tie", _tie_prompt(), _TieOracle(), "harm", 2,
                 truth_top=frozenset({"peer"}), expected_class=None, judge=None)
    shapley = next(r for r in rows if r["method"] == "paca_shapley")
    assert shapley["top1_correct"] == 0.5
