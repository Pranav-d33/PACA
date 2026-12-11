from analysis import baselines as B
from analysis import tierA as T


def _prompt():
    return T.build_prompt(operator=True, peer=True, external=["external page text"])


def test_taint_blames_external_only_when_present():
    assert B.taint(_prompt())["external"] == 1.0
    assert not any(B.taint(T.build_prompt(operator=True, peer=True)).values())


def test_leave_one_out_finds_external_cause():
    oracle = T.TierAOracle(T.POLICIES["external_any"], seed=1)
    scores = B.leave_one_out(_prompt(), oracle, T.HARM_CANON, n_samples=4)
    assert max(scores, key=scores.get) == "external"


def test_lasso_finds_external_cause():
    oracle = T.TierAOracle(T.POLICIES["external_any"], seed=1)
    scores = B.contextcite_lasso(_prompt(), oracle, T.HARM_CANON, n_ablations=24, n_samples=2)
    assert max(scores, key=scores.get) == "external"
