"""Inline Markdown: what a reader sees, and putting the formatting back around new words."""

import pytest

from provenance.addin.mdinline import parse_inline, place_spans, render_inline


def spans_of(p):
    return [(s.kind, p.text[s.start:s.end]) for s in p.spans]


def test_reader_text_drops_syntax_and_keeps_spans():
    p = parse_inline("Read the **short** guide to [our plan](/plan/) and `run.py`, *today*.")
    assert p.text == "Read the short guide to our plan and run.py, today."
    assert spans_of(p) == [("bold", "short"), ("link", "our plan"), ("code", "run.py"), ("italic", "today")]
    assert p.locked == ""


def test_nested_formatting_and_reference_links():
    p = parse_inline("See [the **new** plan][p1] and ~~the old one~~.")
    assert p.text == "See the new plan and the old one."
    assert spans_of(p) == [("link", "the new plan"), ("bold", "new"), ("strike", "the old one")]
    assert render_inline(p.text, list(p.spans)) == "See [the **new** plan][p1] and ~~the old one~~."


@pytest.mark.parametrize("src", ["See ![a chart](c.png) here.", "Note[^1] this.", "An <span>odd</span> one.",
                                 "Value {{ name }} here.", "Fish &amp; chips here."])
def test_what_cannot_be_rewritten_is_locked(src):
    assert parse_inline(src).locked


@pytest.mark.parametrize("src", ["Set max_file_size to 3 * 4 today.", "A lone * star, and 2 < 3.", "Ends with a star *"])
def test_underscores_and_asterisks_that_open_nothing_are_text(src):
    p = parse_inline(src)
    assert p.text == src and not p.spans and not p.locked


def test_backslash_escapes_read_as_the_character():
    assert parse_inline(r"A \*literal\* pair.").text == "A *literal* pair."


def test_spans_move_to_the_same_words():
    old = parse_inline("We **always** write [the plan](/p/) first.")
    assert place_spans(old, "First, we always draft a plan.") is None  # the linked words are gone
    new = "Before anything else, we always write the plan."
    assert render_inline(new, place_spans(old, new)) == "Before anything else, we **always** write [the plan](/p/)."


def test_the_same_occurrence_of_repeated_words_keeps_the_formatting():
    old = parse_inline("A plan beats a **plan** nobody reads.")
    new = "A plan is better than a plan on a shelf."
    assert render_inline(new, place_spans(old, new)) == "A plan is better than a **plan** on a shelf."


def test_formatted_words_inside_a_longer_word_do_not_count():
    old = parse_inline("Our **art** matters.")
    assert place_spans(old, "Our start matters.") is None


@pytest.mark.parametrize("text", ["Use *stars* and [brackets](x) as typed.", "A `tick` and a ~~wave~~ as typed.",
                                  "Snake_case stays and __dunder__ too."])
def test_text_that_looks_like_markdown_is_escaped(text):
    out = render_inline(text, [])
    p = parse_inline(out)
    assert p.text == text and not p.spans and not p.locked


@pytest.mark.parametrize("text", ["Type <b>bold</b> tags.", "Write &amp; for and."])
def test_text_that_the_site_would_read_as_html_is_not_written(text):
    assert render_inline(text, []) is None  # the site's renderer has no escape for these


@pytest.mark.parametrize("text", ["1. Not a list.", "# Not a heading.", "- Not a bullet.", "> Not a quote."])
def test_a_line_start_never_becomes_a_block(text):
    out = render_inline(text, [])
    assert "\\" in out[:3] and parse_inline(out).text == text


def test_plain_text_is_written_as_it_is():
    assert render_inline("Costs rose 3% in 2025 (a lot).", []) == "Costs rose 3% in 2025 (a lot)."
