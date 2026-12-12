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
