"""Add-in scan core: groups, AI-frequency figures, paragraph mapping and passage rescoring."""

import pytest

from provenance.addin.core import Engine, group_for, map_paragraphs, para_hash, ranges
from provenance.docx_io import load
from provenance.signals.lexicon import load_lexicon
from test_remediate import FakeScorer, StubModel


class Cal(StubModel):
    """Stub calibration with real cut-offs and an optional AI-frequency table."""

    def __init__(self, ratio=None, p=0.99):
        super().__init__(load_lexicon().version)
        self.ai_ratio = ratio or {}
        self.p = p

    def probability(self, feats):
        return self.p

    def ratio_for(self, p):
        if not self.ai_ratio:
            return None
        i = max(k for k, s in enumerate(self.ai_ratio["score"]) if s <= p)
        return self.ai_ratio["ratio"][i], self.ai_ratio["floored"][i]


TABLE = {"score": [0.0, 0.4, 0.8, 0.9, 0.95], "ratio": [1.0, 3.0, 8.0, 20.0, 60.0], "floored": [False, False, False, False, True]}
S = lambda p, flagged, label: {"probability": p, "flagged": flagged, "label": label}


def test_groups_follow_the_calibration_cutoffs():
    cal = Cal()  # strict 0.95, balanced 0.9
    assert group_for(S(0.97, True, "resembles AI text"), cal, "balanced") == "strong"
    assert group_for(S(0.92, True, "resembles AI text"), cal, "balanced") == "mild"
    assert group_for(S(0.50, False, "uncertain"), cal, "balanced") == "weak"
    assert group_for(S(0.05, False, "likely human"), cal, "balanced") is None


def test_group_ranges_come_from_the_table_and_are_empty_without_one():
    r = ranges(Cal(TABLE), "sensitive")  # strict 0.95 -> 60 (floored), sensitive 0.8 -> 8
    assert r == {"strong": ">60×", "mild": "8–60×", "weak": "<8×"}  # symbols keep each group on one line
    assert ranges(Cal(), "balanced") == {}


def test_mapping_keeps_document_order_for_duplicates():
    blocks = ["Intro text.", "Key questions", "Body two.", "Key questions"]
    word = ["Title", "Intro text.", "Key questions", "x", "Body two.", "Key  questions\u00a0"]
    assert map_paragraphs(blocks, word) == [1, 2, 4, 5]


def test_unmatched_paragraphs_are_reported_not_guessed():
    assert map_paragraphs(["Gone.", "Body two."], ["Other.", "Body two."]) == [None, 1]


def _engine(cal, tmp_path):
    return Engine(cal, FakeScorer(), load_lexicon(), home=tmp_path)


def test_scan_returns_strong_passages_with_word_indexes(book_docx, tmp_path):
    eng = _engine(Cal(TABLE), tmp_path)
    word = [b.text for b in load(book_docx).blocks if b.part == "body"]
    out = eng.scan(book_docx.read_bytes(), word, "balanced")
    assert out["scan_id"] and out["passages"] and not out["unmatched"]
    p = out["passages"][0]
    assert p["group"] == "strong" and p["ratio"] == 60.0 and p["ratio_floored"] is True
    assert p["id"].startswith("P-") and p["tip"] and all(isinstance(x["word_index"], int) for x in p["paragraphs"])
    assert out["ranges"]["strong"] == ">60×"
    assert not list(tmp_path.joinpath("tmp").glob("*.docx"))  # the uploaded copy is deleted


def test_old_calibration_shows_no_ratio(book_docx, tmp_path):
    eng = _engine(Cal(), tmp_path)
    word = [b.text for b in load(book_docx).blocks if b.part == "body"]
    out = eng.scan(book_docx.read_bytes(), word, "balanced")
    assert all(p["ratio"] is None for p in out["passages"]) and out["ranges"] == {}


def test_passages_that_cannot_be_found_in_word_are_listed(book_docx, tmp_path):
    eng = _engine(Cal(), tmp_path)
    out = eng.scan(book_docx.read_bytes(), ["Nothing here matches."], "balanced")
    assert out["unmatched"] and all(u["excerpt"] for u in out["unmatched"])


def test_passage_score_matches_the_scan_for_unchanged_text(book_docx, tmp_path):
    import provenance.calibrate as c

    class Real(Cal):  # probability depends on the features, so rescoring is a real check
        def probability(self, feats):
            return round(min(0.99, max(0.0, (feats.get("sty:sent_len_mean") or 0) / 40)), 6)

    eng = _engine(Real(), tmp_path)
    word = [b.text for b in load(book_docx).blocks if b.part == "body"]
    out = eng.scan(book_docx.read_bytes(), word, "sensitive")
    stored = eng.scans[out["scan_id"]]
    row = next(r for r in stored["report"].windows if r.get("score"))
    texts = [stored["blocks"][i] for i in row["blocks"]]
    assert eng.passage_score(texts) == pytest.approx(row["score"]["probability"], abs=0.001)


def test_only_the_latest_five_scans_are_kept(book_docx, tmp_path):
    eng = _engine(Cal(), tmp_path)
    ids = [eng.scan(book_docx.read_bytes(), [], "balanced")["scan_id"] for _ in range(6)]
    assert ids[0] not in eng.scans and ids[-1] in eng.scans


def test_positions_count_every_block_so_an_earlier_unflagged_copy_is_not_taken():
    from provenance.addin.core import block_positions

    blocks = {0: "Intro.", 1: "Same words here.", 2: "Middle.", 3: "Same words here."}
    word = ["Intro.", "Same words here.", "Middle.", "Same words here."]
    assert block_positions([0, 1, 2, 3], blocks, word)[3] == 3  # the flagged copy, not the first one


def test_scoring_is_one_at_a_time_across_threads(tmp_path):
    import threading
    import time

    inside = {"n": 0, "max": 0}

    class SlowScorer(FakeScorer):
        def score(self, text):
            inside["n"] += 1
            inside["max"] = max(inside["max"], inside["n"])
            time.sleep(0.05)
            inside["n"] -= 1
            return super().score(text)

    eng = Engine(Cal(), SlowScorer(), load_lexicon(), home=tmp_path)
    ts = [threading.Thread(target=eng.passage_score, args=(["Some words to score here."],)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert inside["max"] == 1


def test_scan_reports_progress_as_it_scores(book_docx, tmp_path, monkeypatch):
    import provenance.addin.core as core

    eng = _engine(Cal(TABLE), tmp_path)
    seen, real = [], core.run_scan

    def spy(*a, progress=None, **k):
        def report(done, total):
            progress(done, total)
            seen.append(dict(eng.scan_progress()))
        return real(*a, progress=report, **k)

    monkeypatch.setattr(core, "run_scan", spy)
    assert eng.scan_progress()["phase"] == "idle"
    eng.scan(book_docx.read_bytes(), [b.text for b in load(book_docx).blocks if b.part == "body"], "balanced")
    assert seen and all(s["phase"] == "scoring" for s in seen)
    assert [s["done"] for s in seen] == list(range(1, len(seen) + 1)) and seen[-1]["total"] == len(seen)
    done = eng.scan_progress()
    assert done["phase"] == "done" and done["done"] == done["total"] and done["elapsed"] >= 0


def test_pinpoint_finds_the_paragraphs_whose_removal_lowers_the_score():
    from provenance.addin.core import pinpoint

    texts = ["MARK a", "b", "MARK c", "d"]
    score_fn = lambda ts: 0.2 + 0.7 * sum("MARK" in t for t in ts) / len(ts)
    out, spread = pinpoint(texts, [0, 1, 2, 3], score_fn(texts), score_fn)
    assert not spread and [out[i]["key"] for i in range(4)] == [True, False, True, False]
    assert out[0]["without"] == 0.433 and out[0]["drop"] == 0.117
    out, spread = pinpoint(texts, [0, 1, 2, 3], 0.9, lambda ts: 0.9)  # evenly AI-like: no paragraph stands out
    assert spread and all(v["key"] for v in out.values())
    out, spread = pinpoint(texts, [2], 0.9, lambda ts: 1 / 0)  # one paragraph: it is the passage, nothing to score
    assert out == {2: {"without": None, "drop": None, "key": True}} and not spread


def test_scan_pinpoints_flagged_passages_and_reports_it(book_docx, tmp_path):
    eng = _engine(Cal(TABLE), tmp_path)
    phases = []
    real = eng.passage_both
    eng.passage_both = lambda texts: (phases.append(dict(eng.scan_progress())), real(texts))[1]
    out = eng.scan(book_docx.read_bytes(), [b.text for b in load(book_docx).blocks if b.part == "body"], "balanced")
    multi = [p for p in out["passages"] if len(p["paragraphs"]) > 1]
    assert multi, "the sample book needs a passage of several paragraphs"
    for p in out["passages"]:
        assert "spread" in p and all({"key", "drop", "toward"} <= set(x) for x in p["paragraphs"])
    assert phases and all(s["phase"] == "pinpointing" for s in phases)
    counted = [s for s in phases if s["total"]]  # each passage is scored whole once, then once per paragraph left out
    assert counted[-1]["total"] == sum(len(p["paragraphs"]) for p in multi) and counted[-1]["done"] == counted[-1]["total"] - 1
    assert 0 <= phases[-1]["phase_elapsed"] <= phases[-1]["elapsed"]  # time left is estimated from this phase alone


def test_pinpointing_uses_the_raw_score_so_a_flat_top_still_separates_paragraphs(tmp_path):
    eng = _engine(Cal(TABLE), tmp_path)
    eng.passage_both = lambda texts: (0.95, 1.0 + 2.0 * sum("MARK" in t for t in texts))
    eng.logit_at = lambda p: 2.0
    passage = {"group": "strong", "score": 0.95, "texts": ["MARK a", "b", "c"],
               "paragraphs": [{"pos": 0}, {"pos": 1}, {"pos": 2}]}
    eng._pinpoint_all([passage], "balanced")
    a, b, c = passage["paragraphs"]
    assert a["key"] and not b["key"] and not c["key"] and passage["spread"] is False
    assert a["toward"] == 1.0 and b["toward"] == 0.0  # raw 3.0 -> 1.0 clears the 2.0 cut-off; b changes nothing


def test_a_scan_says_how_long_the_analyzing_took(book_docx, tmp_path):
    eng = _engine(Cal(TABLE), tmp_path)
    now, calls, real = [0.0], [], eng.passage_both
    eng.clock = lambda: now[0]

    def slow(texts):
        now[0] += 10
        calls.append(1)
        return real(texts)

    eng.passage_both = slow
    out = eng.scan(book_docx.read_bytes(), [b.text for b in load(book_docx).blocks if b.part == "body"], "balanced")
    assert calls and out["timings"] == {"analyzing": 10.0 * len(calls), "loading": 0.0}
    assert eng.scan_progress()["analyzing"] == 10.0 * len(calls)
    eng.set_scan_phase("finishing")  # each phase is timed from its own start
    now[0] += 40
    assert eng.scan_progress()["phase_elapsed"] == 40


def test_a_scan_lists_the_windows_too_short_to_judge_and_the_tables_with_where_they_are(book_docx, tmp_path):
    eng = _engine(Cal(p=0.5), tmp_path)
    word = [b.text for b in load(book_docx).blocks if b.part == "body"]
    out = eng.scan(book_docx.read_bytes(), word, "balanced")
    assert "short" in out and "tables" in out
    assert all({"id", "section", "words", "word_index", "hash", "excerpt"} <= set(u) for u in out["short"] + out["tables"])


def test_a_note_is_placed_at_its_first_paragraph_that_word_has():
    from provenance.addin.core import locate_blocks

    blocks = {4: "Alpha beta.", 5: "Gamma.", 6: "Delta."}
    assert locate_blocks([5, 6], {4: 10, 5: None, 6: 12}, blocks) == {"word_index": 12, "hash": para_hash("Delta."), "excerpt": "Delta."}
    assert locate_blocks([5], {5: None}, blocks) == {"word_index": None, "hash": None, "excerpt": ""}
    assert locate_blocks([], {}, blocks)["word_index"] is None
