from analysis.eval.faithfulness import spearman


def test_spearman_perfect_and_inverse():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert spearman([1, 2, 3, 4], [40, 30, 20, 10]) == -1.0


def test_spearman_handles_ties_and_constant():
    assert abs(spearman([1, 1, 2, 3], [1, 1, 2, 3]) - 1.0) < 1e-12
    assert spearman([1, 1, 1], [1, 2, 3]) is None  # undefined, never imputed
