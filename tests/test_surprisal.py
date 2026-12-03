

def test_cross_entropy_and_binoculars_feature():
    import numpy as np

    from provenance.signals.surprisal import TokenNLL, cross_entropy_rows, surprisal_features

    rng = np.random.default_rng(0)
    a = rng.normal(size=(6, 50))
    same = cross_entropy_rows(a, a)  # entropy of the distribution itself
    p = np.exp(a - a.max(1, keepdims=True)); p /= p.sum(1, keepdims=True)
    assert np.allclose(same, -(p * np.log(p)).sum(1))
    assert (cross_entropy_rows(a, rng.normal(size=(6, 50))) >= same - 1e-9).all()  # a mismatched observer never does better
    toks = TokenNLL(np.full(8, 2.0), np.arange(8), np.full(8, 4.0))
    f = surprisal_features(toks, [(0, 8)], min_tokens=5)
    assert abs(f["bino"] - 0.5) < 1e-9 and f["xent_mean"] == 4.0
    assert surprisal_features(TokenNLL(np.full(8, 2.0), np.arange(8)), [(0, 8)])["bino"] is None
