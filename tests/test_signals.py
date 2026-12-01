import math
import random

import numpy as np
import pytest

from provenance.signals.lexicon import lexicon_features, load_lexicon
from provenance.signals.style import FEATURE_NAMES, StyleProfile, style_features
from provenance.signals.surprisal import TokenNLL, surprisal_features, token_nll


# ---------------------------------------------------------------- lexicon

def test_lexicon_counts_phrases_and_structures_per_thousand_words():
    lex = load_lexicon()
    text = (
        "Moreover, we delve into a tapestry of ideas. It is important to note that this isn't just a plan, "
        "it's a promise—a bold one. We need speed, trust, and focus."
    )
    f = lexicon_features(text, words=1000, lex=lex)  # 1000 words => rates equal raw counts
    assert f["ai_vocabulary"] == 2  # delve, tapestry
    assert f["stock_transitions"] == 2  # moreover, it is important to note
    assert f["em_dash"] == 1
    assert f["contrast_frame"] >= 1
    assert f["triplet_series"] >= 1
    assert f["total"] == pytest.approx(sum(v for k, v in f.items() if k != "total"))


def test_lexicon_is_quiet_on_plain_text_and_scales_with_length():
    lex = load_lexicon()
    plain = "The cat sat on the mat. The dog barked at the mailman."
    assert lexicon_features(plain, 11, lex)["total"] == 0
    a = lexicon_features("We delve here.", 100, lex)["ai_vocabulary"]
    b = lexicon_features("We delve here.", 200, lex)["ai_vocabulary"]
    assert a == pytest.approx(2 * b)


# ---------------------------------------------------------------- style

def _window(rng, kind):
    """Window of synthetic prose: 'long' = long, comma- and semicolon-rich sentences; 'short' = choppy."""
    sents = []
    for _ in range(12):
        if kind == "long":
            sents.append(
                "However, the committee, which had met twice that quarter, concluded that the proposal "
                f"was sound; the {rng.choice(['budget','timeline','scope'])} would, in due course, be revisited."
            )
        else:
            sents.append(f"We ship {rng.choice(['fast','now','daily'])}. It works! Why wait?")
    return " ".join(sents), sents


def _features(kind, seed):
    text, sents = _window(random.Random(seed), kind)
    return style_features(text, sents)


def test_style_features_have_the_documented_names():
    assert set(_features("long", 0)) == set(FEATURE_NAMES)


def test_style_distance_is_smaller_for_the_authors_own_style(tmp_path):
    profile = StyleProfile.fit([_features("long", s) for s in range(8)])
    own, other = profile.distance(_features("long", 99)), profile.distance(_features("short", 99))
    assert own < other / 3
    profile.save(tmp_path / "p.json")
    again = StyleProfile.load(tmp_path / "p.json")
    assert again.distance(_features("short", 99)) == pytest.approx(other)


def test_style_profile_needs_enough_windows():
    with pytest.raises(ValueError):
        StyleProfile.fit([_features("long", s) for s in range(3)])


# ---------------------------------------------------------------- surprisal

def test_token_nll_matches_a_hand_computed_softmax():
    logits = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]])
    nll = token_nll(logits, np.array([2, 0]))
    assert nll[0] == pytest.approx(math.log(3))
    assert nll[1] == pytest.approx(math.log(1 + 2 * math.exp(-10)))


def test_token_nll_is_stable_for_huge_logits():
    nll = token_nll(np.array([[1000.0, 0.0]]), np.array([0]))
    assert np.isfinite(nll).all() and nll[0] == pytest.approx(0.0, abs=1e-9)


def test_surprisal_features_aggregate_by_sentence():
    # three sentences of 6 tokens each, with means 1.0, 2.0 and 4.0
    nll = np.array([1.0] * 6 + [2.0] * 6 + [4.0] * 6)
    starts = np.arange(18) * 5
    spans = [(0, 30), (30, 60), (60, 90)]
    f = surprisal_features(TokenNLL(nll, starts), spans)
    assert f["nll_mean"] == pytest.approx(7 / 3)
    assert f["nll_sentence_sd"] == pytest.approx(np.std([1, 2, 4], ddof=1))
    assert (f["n_tokens"], f["n_sentences_scored"]) == (18, 3)


def test_surprisal_features_degrade_gracefully():
    tok = TokenNLL(np.ones(12), np.arange(12) * 5)
    assert surprisal_features(tok, [(0, 30), (30, 60)])["nll_sentence_sd"] is None  # under 3 sentences
    assert surprisal_features(TokenNLL(np.ones(3), np.arange(3)), [(0, 15)]) is None  # too few tokens


def test_hf_scorer_end_to_end_with_a_tiny_local_model(tmp_path):
    """Exercises the real model path offline: a tiny random GPT-2 and a tokenizer built on the spot."""
    pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from tokenizers import Tokenizer, models, pre_tokenizers, trainers

    corpus = ["the cat sat on the mat and the dog ran home"] * 20
    tk = Tokenizer(models.WordLevel(unk_token="<unk>"))
    tk.pre_tokenizer = pre_tokenizers.Whitespace()
    tk.train_from_iterator(corpus, trainers.WordLevelTrainer(special_tokens=["<unk>", "<s>"]))
    fast = transformers.PreTrainedTokenizerFast(tokenizer_object=tk, unk_token="<unk>", bos_token="<s>")
    cfg = transformers.GPT2Config(vocab_size=len(fast), n_embd=16, n_layer=1, n_head=2, n_positions=64)
    transformers.GPT2LMHeadModel(cfg).save_pretrained(tmp_path / "m")
    fast.save_pretrained(tmp_path / "m")

    from provenance.signals.surprisal import HFScorer

    scorer = HFScorer(str(tmp_path / "m"), max_tokens=32)
    text = "the cat sat on the mat and the dog ran home"
    out = scorer.score(text)
    assert len(out.nll) == 11 and (out.nll > 0).all()
    assert list(out.starts[:3]) == [0, 4, 8]  # character offsets of 'the', 'cat', 'sat'
    again = scorer.score(text)
    assert np.allclose(out.nll, again.nll)  # deterministic
