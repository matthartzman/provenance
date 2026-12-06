"""Alternatives for a phrase hint: from an editable list, graded by how much they sound like the author."""

import yaml

from provenance.addin.alternatives import grade_alternatives, load_alternatives, options_for
from provenance.signals.lexicon import default_lexicon_path

OWN = ["We look at the barn. We look at it again. Also the roof. " + "word " * 987] * 10   # look at: 20, also: 10
AI = ["We examine the barn. We examine it. Examine more. Also the roof. " + "word " * 988] * 10  # examine: 30, also: 10


def test_grades_follow_the_samples():
    g = grade_alternatives(["look at", "examine", "also", "dig into"], OWN, AI)
    assert g["look at"]["grade"] == "yours" and g["look at"]["own_per_10k"] == 20.0
    assert g["examine"]["grade"] == "ai"          # 30 in the AI samples, never in yours
    assert g["also"]["grade"] == "yours"           # as common in yours as in the AI samples
    assert g["dig into"]["grade"] == "rare"


def test_neutral_when_rarer_in_yours_but_not_twice_as_common_in_ai():
    own = ["Still it rains. " * 2 + "word " * 994] * 5   # still: 10 in 5,000 words
    ai = ["Still it rains. " * 3 + "word " * 991] * 5    # still: 15 in 5,000 words
    assert grade_alternatives(["still"], own, ai)["still"]["grade"] == "neutral"


def test_options_drop_ai_heavy_order_by_grade_and_follow_case():
    alts = {"delve into": ["examine", "dig into", "look at", "also"]}
    g = grade_alternatives(alts["delve into"], OWN, AI)
    opts = options_for("Delve into", "delve into", alts, g)
    assert [o["text"] for o in opts] == ["Look at", "Also", "Dig into"]
    assert [o["grade"] for o in opts] == ["yours", "yours", "rare"]


def test_pattern_alternatives_are_keyed_by_the_matched_text_or_computed():
    alts = {"—": [", ", "; "], "moreover,": ["Also,", "And"]}
    g = grade_alternatives([", ", "; ", "Also,", "And"], OWN, AI)
    assert [o["text"] for o in options_for(" — ", "em_dash", alts, g)][:2] == [", ", "; "]
    assert options_for("Moreover,", "opener_transition", alts, g)[0]["text"] in ("Also,", "And")
    assert [o["text"] for o in options_for("note: The", "colon_lead_in", alts, g)] == ["note. The"]
    assert [o["text"] for o in options_for("**key point**", "markdown_emphasis", alts, g)] == ["key point"]
    assert [o["text"] for o in options_for("not just a tool, but", "contrast_frame", alts, g)] == ["more than a tool:"]
    assert options_for("by using it, teams can", "by_doing_can", alts, g) == []  # no rule: the in-context rewrite


def test_every_lexicon_phrase_has_at_least_three_alternatives():
    alts = load_alternatives()
    lex = yaml.safe_load(default_lexicon_path().read_text(encoding="utf-8"))
    core = [p for name in ("ai_vocabulary", "stock_transitions") for p in lex["phrases"][name]]
    missing = [p for p in core if len(alts.get(p.lower(), [])) < 3]
    research = [p for name in ("research_vocabulary", "research_phrases") for p in lex["phrases"].get(name, [])]
    assert all(len(alts[p]) >= 3 for p in research if p in alts)  # listed only where a hint is likely; each with three
    assert missing == []
    for word in ("however", "moreover", "furthermore", "additionally", "ultimately", "importantly", "consequently", "notably"):
        assert len(alts.get(word + ",", [])) >= 3
    assert len(alts.get("—", [])) >= 3


def test_no_alternative_was_read_as_a_yes_or_no():
    # YAML reads a bare on, off, yes or no as true or false: every alternative must stay the words written
    assert not [a for alts in load_alternatives().values() for a in alts if a in ("True", "False")]


def _opts(text, phrase, key):
    start = text.index(phrase)
    return [o["text"] for o in options_for(phrase, key, {}, {}, paragraph=text, start=start)]


def test_not_only_but_also_becomes_a_plain_pair():
    t = "The plan is not only effective but also cheap."
    assert _opts(t, "not only effective but also", "not_only_but_also") == ["effective and", "both effective and"]


def test_from_x_to_y_becomes_a_pair():
    t = "Losses from property loss to violent crime rose."
    assert _opts(t, "from property loss to violent", "from_x_to_y") == ["property loss and violent", "both property loss and violent"]


def test_three_adjectives_keep_two():
    t = "Make it clear, concise, and actionable."
    assert _opts(t, "clear, concise, and actionable", "three_adjectives") == ["clear and concise", "clear and actionable", "concise and actionable"]


def test_contrast_frame_says_more_than():
    assert _opts("This is not just a tool, but a partner.", "not just a tool, but", "contrast_frame") == ["more than a tool:"]
    assert _opts("It isn't just a tool — it's a partner.", "isn't just a tool — it's", "contrast_frame") == ["is more than a tool:"]
    assert _opts("He doesn't just talk, he acts.", "doesn't just talk,", "contrast_frame") == []  # left to the in-context rewrite


def test_each_em_dash_keeps_three_options_with_the_one_its_sentence_needs_first():
    aside = "The barn — old and leaning — fell down."
    first = options_for(" — ", "em_dash", {}, {}, paragraph=aside, start=aside.index(" — "))
    assert [o["text"] for o in first] == [", ", " (", "; "] and "aside" in first[0]["why"]
    second = aside.rindex(" — ")
    assert [o["text"] for o in options_for(" — ", "em_dash", {}, {}, paragraph=aside, start=second)] == [", ", ") ", "; "]
    short = "He wanted one thing — money."
    o = options_for(" — ", "em_dash", {}, {}, paragraph=short, start=short.index(" — "))
    assert [x["text"] for x in o] == [": ", ", ", "; "] and "short ending" in o[0]["why"]
    clause = "The plan worked — the town grew faster than anyone had expected."
    assert [x["text"] for x in options_for(" — ", "em_dash", {}, {}, paragraph=clause, start=clause.index(" — "))] == ["; ", ", ", ": "]
    tight = "It was cheap—too cheap."
    assert [x["text"] for x in options_for("—", "em_dash", {}, {}, paragraph=tight, start=tight.index("—"))][0] == ": "
