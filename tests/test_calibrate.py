import json
from dataclasses import asdict

import numpy as np
import pytest
from docx import Document
from typer.testing import CliRunner

from provenance.calibrate import (
    CalibratedModel, CalibrationError, FeatureCache, build_rows, expected_calibration_error, extract_features,
    ai_ratio_table, fit_and_evaluate, smooth, wilson_upper,
)
from provenance.cli import app
from provenance.corpus import Sample
from provenance.scan import run_scan
from provenance.signals.lexicon import load_lexicon
from provenance.signals.surprisal import TokenNLL

SYL = ["ka", "lo", "mi", "ra", "te", "su", "vo", "ni", "pa", "do"]
VOCAB = sorted({a + b + c for a in SYL for b in SYL for c in ("", "n", "s", "r")})[:300]
AI_WORDS = {"moreover", "delve", "tapestry", "pivotal", "multifaceted"}


def human_text(rng, n_sentences=12):
    out = []
    for _ in range(n_sentences):
        n = int(rng.integers(4, 32))
        words = [VOCAB[int(rng.integers(len(VOCAB)))] for _ in range(n)]
        words[0] = words[0].capitalize()
        if n > 12:
            words[n // 2] = words[n // 2] + ","
        out.append(" ".join(words) + rng.choice([".", ".", ".", "?", ";"][:3]))
    return " ".join(out)


def ai_text(rng, n_sentences=11):
    out = []
    for i in range(n_sentences):
        words = [VOCAB[int(rng.integers(len(VOCAB)))] for _ in range(13)]
        words[0] = "Moreover," if i % 2 == 0 else words[0].capitalize()
        if i % 3 == 0:
            words[5] = "delve"
        if i % 4 == 0:
            words[8] = "tapestry"
        out.append(" ".join(words) + ".")
    return " ".join(out)


class FakeScorer:
    """AI-flavoured words are predictable (low surprisal); everything else is not."""

    def score(self, text):
        starts, nll, pos = [], [], 0
        for w in text.replace("\n", " ").split(" "):
            starts.append(pos)
            base = 1.0 if w.strip(",.;?").lower() in AI_WORDS else 3.0 + (sum(map(ord, w)) % 50) / 50
            nll.append(base)
            pos += len(w) + 1
        return TokenNLL(np.array(nll), np.array(starts))


def samples(seed=0, hard=False):
    rng = np.random.default_rng(seed)
    gen = human_text if not hard else (lambda r: human_text(r))
    mk = lambda stratum, group, text, **meta: Sample(stratum, group, None, text, len(text.split()), meta)
    own = [mk(s, f"{s}{g}", human_text(rng)) for s, groups in (("A", 4), ("B", 3), ("D", 4)) for g in range(groups) for _ in range(6)]
    other = [mk("E", f"book{g}", human_text(rng)) for g in range(4) for _ in range(5)]
    ai = []
    for model in ("m1", "m2", "m3"):
        for level, count in (("unedited", 8), ("light", 4), ("heavy", 2)):
            for _ in range(count):
                ai.append(mk("AI", f"{model}-{level}", (gen if hard else ai_text)(rng), edit_level=level, model=model))
    return own, other, ai


def fitted(scorer=FakeScorer(), seed=0, hard=False):
    own, other, ai = samples(seed, hard)
    lex = load_lexicon()
    rows = build_rows(own, other, ai, scorer, lex)
    return fit_and_evaluate(rows, "fake" if scorer else None, lex.version, seed=seed), lex


def test_smoother_merges_isolated_flags_but_keeps_runs():
    post = smooth([0.05, 0.05, 0.6, 0.05, 0.05, 0.9, 0.95, 0.9, 0.95], threshold=0.5)
    assert post[2] < 0.5 and (post[5:] >= 0.5).all() and (post[:2] < 0.5).all()
    assert len(smooth([], 0.5)) == 0


def test_smoothing_can_add_flags_but_never_removes_one():
    """A lone window above the threshold among your own text is exactly what an AI paragraph pasted into
    a chapter looks like; the smoother called a 0.95 window there noise. The calibrated false-flag budget is
    measured on windows before smoothing, so keeping them costs nothing it promised."""
    from provenance.calibrate import window_flags

    p = [0.02, 0.02, 0.95, 0.02, 0.02, 0.6, 0.97, 0.98, 0.6, 0.02]
    flags = window_flags(p, threshold=0.65, stay=0.8)
    assert flags[2]  # the lone high window stays flagged
    assert list(flags[6:8]) == [True, True]
    assert not flags[0] and not flags[-1]
    assert smooth(p, 0.65, 0.8)[2] < 0.5  # (the smoother alone would have dropped it)


def test_wilson_bound_and_ece():
    assert wilson_upper(0, 200) == pytest.approx(0.019, abs=0.002)  # 0 of 200 is not "0%": up to about 1.9%
    assert wilson_upper(0, 0) == 1.0
    assert expected_calibration_error(np.array([0.9] * 10), np.array([1] * 9 + [0])) == pytest.approx(0.0, abs=1e-9)
    assert expected_calibration_error(np.array([0.9] * 10), np.zeros(10)) == pytest.approx(0.9)


def test_calibration_on_separable_data_passes_every_gate():
    cal, lex = fitted()
    assert cal.gates_passed, cal.gates
    m = cal.metrics
    assert m["auroc"]["all"] > 0.95 and cal.threshold >= 0.3
    assert m["false_flags"]["own"]["rate"] <= 0.01 and m["recall"]["unedited"]["rate"] >= 0.85
    assert "heavy" in m["recall"] and m["splice_f1"]["smoothed"] >= 0.8
    assert m["auroc_unseen_generator"]  # each generator ranked after training without it
    assert set(m["false_flags"]) == {"A", "B", "D", "E", "longform", "own"} and cal.own_distance_q["99"] >= cal.own_distance_q["50"]


def test_probabilities_order_and_reasons_make_sense():
    cal, lex = fitted()
    rng = np.random.default_rng(99)
    f_ai = extract_features(ai_text(rng), FakeScorer(), lex)
    f_h = extract_features(human_text(rng), FakeScorer(), lex)
    assert cal.probability(f_ai) > cal.threshold > cal.probability(f_h)
    assert cal.reasons(f_ai) and not cal.reasons(f_h)
    assert cal.style_percentile(None) is None and cal.style_percentile(0.0) == "within your usual range"


def test_model_round_trips_through_json(tmp_path):
    cal, lex = fitted()
    back = CalibratedModel.load(cal.save(tmp_path / "m.json"))
    f = extract_features(ai_text(np.random.default_rng(5)), FakeScorer(), lex)
    assert back.probability(f) == pytest.approx(cal.probability(f)) and back.gates_passed
    text = (tmp_path / "m.json").read_text()
    assert "Moreover" not in text and "delve" not in text  # numbers only, never calibration text


def test_indistinguishable_classes_are_reported_as_a_failure():
    cal, _ = fitted(hard=True)
    assert not cal.gates_passed
    assert cal.metrics["auroc"]["all"] < 0.75


def test_too_little_data_is_refused():
    own, other, ai = samples()
    lex = load_lexicon()
    rows = build_rows(own[:5], [], ai[:5], FakeScorer(), lex)
    with pytest.raises(CalibrationError, match="at least"):
        fit_and_evaluate(rows, "fake", lex.version)


def test_feature_cache_skips_recomputing_and_stores_no_text(tmp_path):
    own, other, ai = samples()
    lex = load_lexicon()
    calls = []

    class Counting(FakeScorer):
        def score(self, text):
            calls.append(1)
            return super().score(text)

    path = tmp_path / "cache.jsonl"
    build_rows(own[:3], [], [], Counting(), lex, FeatureCache(path, "salt"))
    first = len(calls)
    build_rows(own[:3], [], [], Counting(), lex, FeatureCache(path, "salt"))
    assert first == 3 and len(calls) == 3  # second run read everything from the cache
    assert own[0].text.split()[0] not in path.read_text() or len(own[0].text.split()[0]) < 3
    assert "Moreover" not in path.read_text()
    build_rows(own[:1], [], [], Counting(), lex, FeatureCache(path, "other salt"))
    assert len(calls) == 4  # a different model or lexicon version never reuses the cache


def chapter_docx(tmp_path, rng):
    d = Document()
    d.add_heading("Chapter 1: Human", 2)
    for _ in range(8):
        d.add_paragraph(human_text(rng, 7))
    d.add_heading("Chapter 2: Machine", 2)
    for _ in range(8):
        d.add_paragraph(ai_text(rng, 7))
    path = tmp_path / "book.docx"
    d.save(path)
    return path


def test_scan_flags_only_the_ai_like_chapter(tmp_path):
    cal, _ = fitted()
    report = run_scan(chapter_docx(tmp_path, np.random.default_rng(3)), scorer=FakeScorer(), model=cal)
    scored = [w for w in report.windows if not w["insufficient"]]
    assert scored and all("score" in w for w in scored)
    flagged = [w for w in scored if w["score"]["flagged"]]
    assert flagged and all(w["section"].startswith("Chapter 2") for w in flagged)
    assert all(not w["score"]["flagged"] for w in scored if w["section"].startswith("Chapter 1"))
    assert all(w["score"]["reasons"] for w in flagged)
    assert report.meta["calibration"]["gates_passed"] and report.meta["signals"]["calibrated"]


def test_scan_refuses_a_model_that_needs_the_language_model_when_none_is_given(tmp_path):
    cal, _ = fitted()
    with pytest.raises(ValueError, match="same model"):
        run_scan(chapter_docx(tmp_path, np.random.default_rng(3)), model=cal)


def test_scan_cli_uses_a_calibration_without_surprisal(tmp_path):
    cal, _ = fitted(scorer=None)
    path = cal.save(tmp_path / "model.json")
    book = chapter_docx(tmp_path, np.random.default_rng(4))
    res = CliRunner().invoke(app, ["scan", str(book), "--calibration", str(path), "--out", str(tmp_path / "r")])
    assert res.exit_code == 0, res.output
    out = " ".join(res.output.split())
    assert "Calibrated scan:" in out and "not verdicts" in out
    report = json.loads((tmp_path / "r" / "book.signals.json").read_text(encoding="utf-8"))
    assert any(w.get("score", {}).get("flagged") for w in report["windows"])
    assert CliRunner().invoke(app, ["scan", str(book), "--calibration", str(tmp_path / "nope.json")]).exit_code == 1


def test_threshold_holds_the_false_flag_rate_when_your_own_text_looks_ai_like():
    """About one in ten of your windows uses stock phrasing; the threshold must sit above them, not at 0.5."""
    own, other, ai = samples(seed=2)
    rng = np.random.default_rng(11)
    own = [Sample(s.stratum, s.source_id, None, ai_text(rng) if i % 10 == 0 else s.text, 0, {}) for i, s in enumerate(own)]
    lex = load_lexicon()
    rows = build_rows(own, other, ai, FakeScorer(), lex)
    cal = fit_and_evaluate(rows, "fake", lex.version, seed=2)
    own_rate = cal.metrics["false_flags"]["own"]
    # held-out folds: with 66 windows one stray flag is 1.5%, so the claim is "very few", and the report says so
    assert own_rate["flagged"] <= 1 and own_rate["upper95"] > 0.05
    assert cal.threshold > 0.5
    # the deployed threshold, applied to your own windows, leaves (almost) none flagged; a naive 0.5 would flag the stock-phrased ones
    own_probs = [cal.probability(r.feats) for r in rows if r.stratum in ("A", "B", "D")]
    assert np.mean(np.array(own_probs) > cal.threshold) <= 0.03
    assert np.mean(np.array(own_probs) > 0.5) > 0.05
    # staying quiet on your windows costs recall: the tool says so instead of hiding it
    assert cal.metrics["recall"]["unedited"]["rate"] < 1.0 or not cal.gates_passed


def test_calibration_error_is_measured_on_held_out_folds_not_in_sample():
    """An isotonic fit scored on its own data has an error of exactly zero; that is not evidence of anything."""
    cal, _ = fitted(hard=True)  # AI and human are indistinguishable, so no honest calibration can be perfect
    assert cal.metrics["ece"] > 0.01
    assert "held-out" in cal.metrics["evaluation"]



def test_formal_human_prose_flagged_as_ai_shows_up_in_the_long_form_figure_even_when_email_passes():
    """The trap: casual mail and formal AI text are easy to separate by register alone."""
    own, other, ai = samples(seed=4)
    rng = np.random.default_rng(21)
    formal = lambda stratum, group: Sample(stratum, group, None, ai_text(rng), 0, {})  # human, but formal and stock-phrased
    own = [s for s in own if s.stratum != "D"] + [formal("D", f"doc{i % 4}") for i in range(24)]
    other = [formal("E", f"book{i % 4}") for i in range(20)]
    lex = load_lexicon()
    cal = fit_and_evaluate(build_rows(own, other, ai, FakeScorer(), lex), "fake", lex.version, seed=4)
    assert cal.metrics["false_flags"]["A"]["rate"] <= 0.01  # the mail looks fine on its own...
    info = cal.metrics["informational"]["longform_false_flags"]  # ...but the book-like prose exposes it, in the reported figure
    assert info["windows"] >= 20 and max(info["strict"], info["balanced"]) > 0.01
    assert "false-flag rate on long-form human prose (your documents and other people's) <= 1%" not in cal.gates  # reported, not graded


def test_missing_long_form_text_means_no_long_form_figure():
    own, other, ai = samples(seed=5)
    own = [s for s in own if s.stratum != "D"]
    lex = load_lexicon()
    cal = fit_and_evaluate(build_rows(own, [], ai, FakeScorer(), lex), "fake", lex.version, seed=5)
    assert "informational" not in cal.metrics or cal.metrics["informational"]["longform_false_flags"]["windows"] < 20


def test_recall_is_reported_by_register():
    own, other, ai = samples(seed=6)
    ai = [Sample(s.stratum, s.source_id, None, s.text, s.words, {**s.meta, "register": "an email to a colleague" if i % 2 else "a board briefing memo"}) for i, s in enumerate(ai)]
    lex = load_lexicon()
    cal = fit_and_evaluate(build_rows(own, other, ai, FakeScorer(), lex), "fake", lex.version, seed=6)
    assert set(cal.metrics["recall_by_register"]) == {"email", "formal"}


def test_cap_samples_is_even_across_sources_and_repeatable():
    from provenance.calibrate import cap_samples

    own, _, _ = samples(seed=7)
    a = cap_samples(own, 12, seed=1)
    assert a == cap_samples(own, 12, seed=1) and a != cap_samples(own, 12, seed=2)
    for stratum in ("A", "B", "D"):
        picked = [s for s in a if s.stratum == stratum]
        assert len(picked) == 12
        counts = [sum(1 for s in picked if s.source_id == src) for src in {s.source_id for s in picked}]
        assert max(counts) - min(counts) <= 1  # no source dominates
    assert cap_samples(own, None) is own and len(cap_samples(own, 1000)) == len(own)


def test_an_unusual_source_is_exposed_when_it_is_held_out():
    """One document of yours reads like stock AI phrasing. Scored in-sample it hides; held out, it shows."""
    own, other, ai = samples(seed=8)
    rng = np.random.default_rng(31)
    odd = [Sample("D", "odd-document", None, ai_text(rng), 0, {}) for _ in range(6)]
    lex = load_lexicon()
    cal = fit_and_evaluate(build_rows(own + odd, other, ai, FakeScorer(), lex), "fake", lex.version, seed=8)
    d = cal.metrics["false_flags"]["D"]
    assert d["flagged"] >= 3, d  # the 'odd' windows are flagged when their source is held out
    assert any(item["source"] == "D:odd-document" for item in cal.metrics["confirm_authorship"])
    assert not cal.gates_passed
    flagged = [h for h in cal.held_out if h["kind"] == "human window flagged" and h["source"] == "odd-document"]
    assert len(flagged) >= 3 and all(h["snippet"] and h["stratum"] == "D" for h in flagged)
    saved = json.dumps(asdict(cal))
    assert flagged[0]["snippet"][:40] not in saved  # snippets are for the local report only, never the model file


def test_test_only_windows_are_reported_but_never_trained_on_or_counted_as_false_flags():
    own, other, ai = samples(seed=9)
    rng = np.random.default_rng(41)
    # 2022-24 mail that mixes ordinary windows with AI-written ones the author did not know about
    test = [Sample("B", "mail:2023", None, ai_text(rng) if i % 3 == 0 else human_text(rng), 0, {}) for i in range(30)]
    own = [s for s in own if s.stratum != "B"]
    lex = load_lexicon()
    rows = build_rows(own, other, ai, FakeScorer(), lex, test=test)
    cal = fit_and_evaluate(rows, "fake", lex.version, seed=9)
    assert "B" not in cal.metrics["false_flags"]  # not a false-flag stratum: it is not known to be human
    u = cal.metrics["unlabelled"]["B"]
    assert u["windows"] == 30 and 8 <= u["flagged"] <= 12  # the ten AI-written windows, and only those, are found
    kinds = [h["kind"] for h in cal.held_out]
    assert kinds.count("test window flagged") == u["flagged"]
    assert cal.counts.get("B") == 30  # counted as seen, but...
    assert all(r.label is None for r in rows if r.role == "test")  # ...never given a label to train on


def test_role_test_in_sources_sends_text_to_the_test_set(tmp_path, monkeypatch):
    import yaml

    from provenance.sources import collect, load_specs
    from test_mail import eng, message, write_mbox

    monkeypatch.chdir(tmp_path)
    cal = tmp_path / "calibration"
    cal.mkdir()
    write_mbox(cal, [message(eng(130, f"t{i}"), (2023, 1 + i, 5)) for i in range(4)])
    spec = {"sources": [{"id": "m", "stratum": "B", "kind": "email-export", "path": "calibration/sent.mbox", "date_from": "2022-01-01", "date_limit": "2025-01-01", "attested_sole_author": True, "role": "test"}]}
    (cal / "sources.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
    assert load_specs(cal / "sources.yaml")[0].role == "test"
    c = collect(cal / "sources.yaml")
    assert not c.own and c.test and all(s.stratum == "B" for s in c.test)


def test_the_starter_marks_2022_24_mail_as_test_only():
    from pathlib import Path

    from provenance.sources import load_specs

    starter = Path(__file__).resolve().parents[1] / "docs" / "sources.starter.yaml"
    assert {s.id: s.role for s in load_specs(starter)}["mail-2022-2024"] == "test"


def test_feature_cache_is_saved_during_a_long_run(tmp_path):
    from provenance.calibrate import FeatureCache, build_rows
    from provenance.corpus import Sample

    path = tmp_path / "c.jsonl"
    cache = FeatureCache(path, "x")
    samples = [Sample("A", "s", 2019, f"text number {i} " * 30, 90, {}) for i in range(60)]
    seen = []

    def boom(done, total):
        seen.append(path.exists() and len(path.read_text().splitlines()))
        if done == 40:
            raise KeyboardInterrupt

    import provenance.calibrate as cal

    orig = cal.extract_features
    cal.extract_features = lambda *a, **k: {"v": 1.0}
    try:
        try:
            build_rows(samples, [], [], None, None, cache, boom)
        except KeyboardInterrupt:
            pass
    finally:
        cal.extract_features = orig
    assert len(path.read_text().splitlines()) >= 25


def test_generator_weights_balance_generators():
    import numpy as np

    from provenance.calibrate import generator_weights

    y = np.array([0, 0] + [1] * 6)
    models = np.array(["", ""] + ["big"] * 4 + ["small"] * 2)
    w = generator_weights(y, models)
    assert w[0] == w[1] == 1
    assert abs(w[2:6].sum() - w[6:].sum()) < 1e-9  # each generator carries the same total weight
    assert abs(w[2:].sum() - 6) < 1e-9
    assert (generator_weights(y, np.array([""] * 8)) == 1).all()


def test_cache_holds_only_model_scores_so_lexicon_edits_stay_free(tmp_path):
    import provenance.calibrate as cal
    from provenance.corpus import Sample
    from provenance.signals.lexicon import load_lexicon

    lex = load_lexicon()
    text = "It is imperative that we leverage a robust framework. " * 12
    cache = cal.FeatureCache(tmp_path / "c.jsonl", "m|lex1")
    cache.put(text, {"surp:nll_mean": 1.5, "lex:stale_category": 9.0, "sty:sent_len_mean": 1.0})
    rows = cal.build_rows([Sample("A", "s", 2019, text, 100, {})], [], [], None, lex, cache)
    f = rows[0].feats
    assert f["surp:nll_mean"] == 1.5 and "lex:stale_category" not in f
    assert f["lex:ai_vocabulary"] > 0 and f["lex:stock_transitions"] > 0


def test_lexicon_v2_structures():
    from provenance.signals.lexicon import lexicon_features, load_lexicon

    lex = load_lexicon()
    t = "Hi [Colleague's Name],\n1. Cybersecurity Strategy: what is *key*?\n- a bullet\n"
    f = lexicon_features(t, 20, lex)
    assert f["template_placeholder"] > 0 and f["numbered_item"] > 0 and f["markdown_emphasis"] > 0 and f["bullet_item"] > 0


def test_cap_does_not_always_cut_the_last_sources():
    from provenance.calibrate import cap_samples
    from provenance.corpus import Sample

    samples = [Sample("AI", f"file{i}", None, f"t{i}", 10, {}) for i in range(20)]
    kept_last = [any(s.source_id == "file19" for s in cap_samples(samples, 5, seed)) for seed in range(30)]
    assert any(kept_last) and not all(kept_last)
    assert all(len(cap_samples(samples, 5, seed)) == 5 for seed in range(3))


def test_recall_tradeoff_is_reported():
    import numpy as np

    from provenance.calibrate import STYLE_ALL, Row, fit_and_evaluate

    rng = np.random.default_rng(1)

    def feats(shift):
        f = {f"sty:{n}": float(rng.normal(10, 2)) for n in STYLE_ALL}
        f["sty:sent_len_mean"] += shift
        f["sty:sent_len_sd"] -= shift / 2
        return f

    rows = [Row("A", f"s{i % 8}", 0, "", "", feats(0), "", "", "x") for i in range(120)]
    rows += [Row("AI", f"g{i % 6}", 1, "unedited", f"gen{i % 3}", feats(4), "", "", "x") for i in range(60)]
    cal = fit_and_evaluate(rows, None, 1)
    t = cal.metrics["recall_tradeoff"]
    assert list(t) == ["1%", "2%", "3%", "4%", "5%", "10%"]
    assert t["10%"]["recall"] >= t["1%"]["recall"] and set(t["5%"]["by_generator"]) == {"gen0", "gen1", "gen2"}


def test_sensitivity_settings_are_ordered_and_old_models_fall_back():
    import numpy as np

    from provenance.calibrate import STYLE_ALL, CalibratedModel, Row, fit_and_evaluate

    rng = np.random.default_rng(2)

    def feats(shift):
        f = {f"sty:{n}": float(rng.normal(10, 2)) for n in STYLE_ALL}
        f["sty:sent_len_mean"] += shift
        return f

    rows = [Row("A", f"s{i % 8}", 0, "", "", feats(0), "", "", "x") for i in range(200)]
    rows += [Row("AI", f"g{i % 6}", 1, "unedited", f"gen{i % 3}", feats(3), "", "", "x") for i in range(80)]
    cal = fit_and_evaluate(rows, None, 1)
    t = cal.thresholds
    assert t["strict"] >= t["balanced"] >= t["sensitive"] and cal.threshold == t["strict"]
    assert cal.threshold_for("balanced") == t["balanced"]
    m = cal.metrics["modes"]
    assert m["sensitive"]["recall"] >= m["strict"]["recall"] and set(m) == {"strict", "balanced", "sensitive"}
    cal.thresholds = {}
    assert cal.threshold_for("balanced") == cal.threshold


def test_recall_gates_are_judged_at_the_balanced_setting():
    from provenance.calibrate import G_LIGHT, G_UNEDITED

    cal, _ = fitted()
    rb = cal.metrics["recall_balanced"]
    assert "unedited" in rb and cal.gates[G_UNEDITED] == (rb["unedited"]["rate"] >= 0.85)
    assert "(at the balanced setting)" in G_UNEDITED and "(at the balanced setting)" in G_LIGHT
    assert rb["unedited"]["rate"] >= cal.metrics["recall"]["unedited"]["rate"] - 1e-9  # balanced never catches less than strict


def test_settings_use_their_whole_false_flag_budget_despite_isotonic_steps():
    """A step-shaped calibration ties many of your windows at one probability, and `>` then skips the whole tie,
    so a setting flags fewer of your windows (and catches less AI text) than its budget allows.
    The deployed probability must rise strictly with the score, so each setting lands on its budget;
    and the tilt must not pull probabilities off 0 and 1, which the passage smoother relies on."""
    from provenance.calibrate import STYLE_ALL, MODES, Row, fit_and_evaluate

    rng = np.random.default_rng(5)

    def feats(shift):
        f = {f"sty:{n}": float(rng.normal(10, 2)) for n in STYLE_ALL}
        f["sty:sent_len_mean"] += shift
        return f

    rows = [Row("A", f"s{i % 10}", 0, "", "", feats(0), "", "", "x") for i in range(400)]
    rows += [Row("AI", f"g{i % 8}", 1, "unedited", f"gen{i % 4}", feats(2.5), "", "", "x") for i in range(200)]
    cal = fit_and_evaluate(rows, None, 1)
    own = np.array([cal.probability(r.feats) for r in rows if r.label == 0])
    # thresholds come from held-out scores and the deployed model is refit on everything, so the share lands
    # near the budget rather than exactly on it; the staircase left balanced at 0.75% here
    for name, rate in MODES.items():
        flagged = float(np.mean(own > cal.threshold_for(name)))
        assert rate - 0.01 <= flagged <= rate + 0.01, (name, flagged)
    # no plateau: distinct logits in the scored range give distinct probabilities
    logits = np.linspace(np.min(cal.iso_x), np.max(cal.iso_x), 50)
    probs = np.interp(logits, cal.iso_x, cal.iso_y)
    assert np.all(np.diff(probs) > 0)
    # the staircase's own values survive to within a millionth, so 0s and 1s stay 0s and 1s for the smoother
    from sklearn.isotonic import IsotonicRegression
    from provenance.calibrate import _calibrate, _calibration_curve

    scores = np.r_[rng.normal(-2, 1, 300), rng.normal(2, 1, 100)]
    labels = np.r_[np.zeros(300), np.ones(100)]
    plain = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip").fit(scores, labels).predict(scores)
    assert np.max(np.abs(_calibrate(_calibration_curve(scores, labels), scores) - plain)) <= 1e-6


# ---------------------------------------------------------------- how much more common in AI text


def test_ai_ratio_table_counts_shares_and_floors_thin_tails():
    p_own = np.array([0.1] * 90 + [0.5] * 8 + [0.95] * 2)  # 100 own windows
    p_ai = np.array([0.2] * 10 + [0.6] * 40 + [0.97] * 50)  # 100 AI windows
    t = ai_ratio_table(p_own, p_ai)
    i = t["score"].index(0.95)
    assert t["floored"][i] is True  # only 2 own windows score 0.95 or more: counted as 5
    assert t["ratio"][i] == pytest.approx(0.90 / 0.05)  # carried up from the 0.60 step: it never falls
    j = t["score"].index(0.5)
    assert t["ratio"][j] == pytest.approx(1.00 / 0.10) and t["floored"][j] is False  # from the 0.20 step
    assert all(a <= b for a, b in zip(t["ratio"], t["ratio"][1:]))  # never falls as the score rises


def test_ratio_for_uses_the_step_at_or_below_the_score_and_old_models_have_none():
    cal, _ = fitted()
    assert cal.ai_ratio  # a new calibration carries the table
    cal.ai_ratio = {}
    assert cal.ratio_for(0.9) is None
    cal.ai_ratio = {"score": [0.0, 0.5, 0.9], "ratio": [1.0, 4.0, 30.0], "floored": [False, False, True]}
    assert cal.ratio_for(0.93) == (30.0, True)
    assert cal.ratio_for(0.62) == (4.0, False)


def test_old_model_json_without_ai_ratio_still_loads(tmp_path):
    cal, _ = fitted()
    data = asdict(cal)
    data.pop("ai_ratio")
    (tmp_path / "old.json").write_text(json.dumps(data), encoding="utf-8")
    assert CalibratedModel.load(tmp_path / "old.json").ratio_for(0.9) is None


def _with_files(ai):
    for i, s in enumerate(ai):
        s.meta["files"] = [f"{s.meta['model']}-{i}.txt"]
    return ai


def test_paired_figures_for_the_candidate_match_its_own_figures():
    from provenance.recalibrate import summary

    own, other, ai = samples(11)
    ai = _with_files(ai)
    lex = load_lexicon()
    everything = {f for s in ai for f in s.meta["files"]}
    cal = fit_and_evaluate(build_rows(own, other, ai, FakeScorer(), lex), "fake", lex.version, seed=11, baseline_files=everything)
    mine, paired = summary(asdict(cal)), cal.metrics["paired"]
    for key in ("gates", "recall", "recall_strict", "own_strict", "by_source", "ece", "splice_f1"):
        assert paired["candidate"][key] == pytest.approx(mine[key]), key
    assert paired["installed"] == paired["candidate"]  # the installed one had every file: the same model on the same folds


def test_the_installed_side_is_trained_only_on_the_files_it_had_and_scored_on_the_same_windows():
    own, other, ai = samples(12)
    ai = _with_files(ai)
    lex = load_lexicon()
    had = {f for s in ai if s.meta["model"] != "m3" for f in s.meta["files"]}
    cal = fit_and_evaluate(build_rows(own, other, ai, FakeScorer(), lex), "fake", lex.version, seed=12, baseline_files=had)
    p = cal.metrics["paired"]
    assert p["installed"]["ai_windows"] < p["candidate"]["ai_windows"]
    assert set(p["installed"]["by_source"]) == set(p["candidate"]["by_source"]) == {"m1", "m2", "m3"}  # m3 is scored though unseen
    assert "paired" not in fit_and_evaluate(build_rows(own, other, ai, FakeScorer(), lex), "fake", lex.version, seed=12).metrics


def _one_feature(name, coef):
    return CalibratedModel(version=1, surprisal_model=None, lexicon_version=3, feature_names=[name], impute=[1.0], mean=[1.0],
                           scale=[1.0], coef=[coef], intercept=0.0, iso_x=[-5.0, 5.0], iso_y=[0.0, 1.0], threshold=0.5)


def test_a_style_reason_says_which_way_the_passage_differs():
    # AI text uses fewer parentheses: a passage with none scores higher, and the reason must say "none", not "unusual"
    assert _one_feature("sty:paren_rate", -1.0).reasons({"sty:paren_rate": 0.0}) == ["few or no parentheses, as in AI text"]
    assert _one_feature("sty:semicolon_rate", 1.0).reasons({"sty:semicolon_rate": 3.0}) == ["many semicolons, as in AI text"]
    assert _one_feature("sty:sent_len_mean", -1.0).reasons({"sty:sent_len_mean": 0.0}) == ["short sentences, as in AI text"]
    assert _one_feature("sty:mattr", -1.0).reasons({"sty:mattr": 0.0}) == ["limited word variety, as in AI text"]


def test_family_weighting_gives_each_maker_one_share_however_many_models_it_has():
    from provenance.calibrate import family_of, generator_weights

    assert [family_of(m) for m in ("claude", "claude-opus-5-5", "claude-sonnet-5-5", "chatgpt", "gpt-4o", "gemini",
                                   "perplexity", "gemma4:latest", "qwen2.5:7b", "llama3.1:8b")] == [
        "claude", "claude", "claude", "openai", "openai", "google", "perplexity", "local", "local", "local"]
    y = np.array([0] + [1] * 9)
    models = np.array([""] + ["claude"] * 2 + ["claude-opus-5-5"] * 2 + ["claude-sonnet-5-5"] * 2 + ["chatgpt"] * 3)
    w = generator_weights(y, models, by="family")
    assert w[0] == 1 and abs(w[1:7].sum() - w[7:].sum()) < 1e-9  # three Claude models together weigh as much as ChatGPT
    assert abs(w[1:3].sum() - w[3:5].sum()) < 1e-9  # and share it equally
    assert abs(w[1:].sum() - 9) < 1e-9
    assert (generator_weights(y, models) == generator_weights(y, models, by="generator")).all()


def test_a_calibration_records_its_weighting_and_the_installed_side_keeps_its_own():
    own, other, ai = samples(13)
    ai = _with_files(ai)
    lex = load_lexicon()
    rows = build_rows(own, other, ai, FakeScorer(), lex)
    every = {f for s in ai for f in s.meta["files"]}
    same = fit_and_evaluate(rows, "fake", lex.version, seed=13, baseline_files=every, weighting="family", baseline_weighting="family")
    assert same.weighting == "family" and same.metrics["paired"]["installed"] == same.metrics["paired"]["candidate"]
    old = fit_and_evaluate(rows, "fake", lex.version, seed=13, baseline_files=every, weighting="generator")
    mixed = fit_and_evaluate(rows, "fake", lex.version, seed=13, baseline_files=every, weighting="family", baseline_weighting="generator")
    assert mixed.metrics["paired"]["installed"] == old.metrics["paired"]["candidate"]  # the installed one as it was fitted
