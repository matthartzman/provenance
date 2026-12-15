"""Phrase hints: stock AI phrasing marked in the text, only where it is clearly rarer in the author's own writing."""

import re

from provenance.addin.phrases import find_phrases, phrase_patterns, phrase_table

PATTERNS = {
    "delve": ("delve", re.compile(r"\bdelve\b", re.I)),
    "moreover": ("moreover", re.compile(r"\bmoreover\b", re.I)),
    "it is important to note": ("it is important to note", re.compile(r"\bit is important to note\b", re.I)),
    "important": ("important", re.compile(r"\bimportant\b", re.I)),
}


def test_patterns_come_from_the_lexicon_with_plain_labels():
    pats = phrase_patterns()
    assert "delve" in pats and pats["delve"][0] == "delve"
    assert "contrast_frame" in pats and "not just" in pats["contrast_frame"][0]


def test_only_phrases_clearly_rarer_in_your_writing_are_kept():
    own = ["Moreover the barn needs a roof. " * 2 + "word " * 96] * 10   # moreover: 20 hits in 1,000 words
    ai = ["We delve deeper. Moreover it is key. " + "word " * 93] * 10    # delve 10, moreover 10 in 1,000 words
    table = phrase_table(own, ai, PATTERNS)
    assert set(table) == {"delve"}  # moreover is yours; the others never appear in the AI samples
    assert table["delve"]["own_hits"] == 0 and table["delve"]["ai_hits"] == 10 and table["delve"]["ratio"] >= 2


def test_a_phrase_needs_a_few_ai_hits_before_it_counts():
    table = phrase_table(["word " * 1000], ["We delve once. " + "word " * 997], PATTERNS)
    assert table == {}


def test_find_marks_each_phrase_once_and_prefers_the_longer_one():
    table = {k: {"ratio": 5.0, "own_hits": 0, "ai_hits": 9, "label": PATTERNS[k][0]} for k in ("delve", "it is important to note", "important")}
    text = "It is important to note that we delve. An important point."
    hits = find_phrases(text, PATTERNS, table)
    assert [(text[h["start"] : h["start"] + h["length"]], h["phrase"]) for h in hits] == [
        ("It is important to note", "it is important to note"), ("delve", "delve"), ("important", "important")]
    assert all(h["ratio"] == 5.0 and h["own_hits"] == 0 for h in hits)


def test_a_habit_of_yours_is_not_marked_even_if_ai_overuses_it_more():
    own = ["Moreover it rains. " + "word " * 996] * 10   # 10 per 10,000 words: a habit
    ai = ["Moreover it rains. " * 10 + "word " * 970] * 10  # 100 per 10,000 words
    assert phrase_table(own, ai, PATTERNS) == {}


def test_an_em_dash_mark_takes_the_spaces_around_it():
    pats = {"em_dash": ("an em dash", re.compile("—"))}
    table = {"em_dash": {"ratio": 3.0, "own_hits": 0, "ai_hits": 9, "label": "an em dash"}}
    text = "One — two—three."
    hits = find_phrases(text, pats, table)
    assert [text[h["start"]: h["start"] + h["length"]] for h in hits] == [" — ", "—"]


def test_each_hint_says_which_kind_of_check_it_belongs_to():
    from provenance.addin.phrases import hint_kind

    assert [hint_kind(k) for k in ("em_dash", "markdown_emphasis", "colon_lead_in", "template_placeholder")] == ["symbols"] * 4
    assert [hint_kind(k) for k in ("contrast_frame", "triplet_series", "while_opening", "three_adjectives")] == ["patterns"] * 4
    assert [hint_kind(k) for k in ("delve", "robust", "ever-evolving")] == ["words"] * 3
    assert [hint_kind(k) for k in ("it is important to note", "paradigm shift")] == ["phrases"] * 2
    assert all(h["kind"] == "words" for h in find_phrases("We delve.", PATTERNS, {"delve": {"ratio": 5.0, "own_hits": 0, "ai_hits": 9, "label": "delve"}}))
