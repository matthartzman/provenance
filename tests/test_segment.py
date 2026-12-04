from provenance.docx_io import load
from provenance.segment import SegmentConfig, normalise, segment, sentence_spans, window_sentence_spans


def seg(path, **cfg):
    return segment(load(path), SegmentConfig(**cfg) if cfg else None)


def test_sections_and_exclusions(book_docx):
    s = seg(book_docx)
    titles = {x.title: x for x in s.sections}
    assert titles["PART I: The System"].kind == "part"
    assert titles["Chapter 1: Start"].kind == "chapter"
    assert titles["Appendices"].kind == "appendix" and titles["Sources"].region == "back"
    assert titles["© Copyright 2026 Example LLC"].excluded_reason == "boilerplate"
    assert titles["Sources"].excluded_reason == "citations"

    ex = s.excluded
    assert ex["toc"]["paragraphs"] == 2
    assert ex["label"] == {"paragraphs": 1, "words": 2}
    assert ex["quotation"]["paragraphs"] == 2  # one by style, one wrapped in quotation marks
    assert ex["section:boilerplate"]["words"] == 10
    assert ex["section:citations"]["words"] == 30
    assert ex["grid-cell-short"] == {"paragraphs": 1, "words": 10}
    assert [t["words"] for t in s.excluded_tables] == [10]


def test_windows_pool_paragraphs_within_a_section(book_docx):
    s = seg(book_docx)
    assert [(w.section_title, w.words, w.insufficient) for w in s.windows] == [
        ("PART I: The System", 60, True),
        ("Chapter 1: Start", 150, False),  # 80 + 70
        ("Chapter 1: Start", 167, False),  # 90 + 12 (bullet) + 40 (callout box) + 25 (long grid cell)
        ("Chapter 2: Short", 40, True),
    ]
    assert s.scored_words == 317


def test_every_scored_paragraph_is_in_exactly_one_window(book_docx):
    parsed = load(book_docx)
    s = segment(parsed)
    in_windows = [i for w in s.windows for i in w.block_indexes]
    assert len(in_windows) == len(set(in_windows))
    excluded_words = sum(v["words"] for v in s.excluded.values())
    window_words = sum(w.words for w in s.windows)
    assert window_words + excluded_words == s.total_words
    for w in s.windows:  # no window spans two sections
        assert {s_.index for s_ in s.sections if s_.index == w.section} == {w.section}


def test_user_overrides(book_docx):
    s = seg(book_docx, include_titles=("copyright",))
    assert "section:boilerplate" not in s.excluded
    assert any(w.section_title.startswith("©") and w.insufficient for w in s.windows)
    s = seg(book_docx, exclude_titles=("Chapter 2",))
    assert s.excluded["section:excluded-by-you"]["words"] == 40


def test_grid_threshold_is_adjustable(book_docx):
    s = seg(book_docx, grid_cell_min_words=5)
    assert "grid-cell-short" not in s.excluded


def test_normalise_and_sentence_spans():
    assert normalise("a  b\t c \n  next  ") == "a b c\nnext"
    text = "First sentence here. Second one follows! Third?"
    assert [text[a:b] for a, b in sentence_spans(text)] == ["First sentence here.", "Second one follows!", "Third?"]
    assert sentence_spans("   ") == []


def test_window_sentence_spans_are_in_window_coordinates(book_docx):
    w = seg(book_docx).windows[1]
    spans = window_sentence_spans(w)
    assert len(spans) == 2  # two paragraphs, one sentence each
    assert w.text[spans[1][0] : spans[1][1]].startswith("b0 ")


def test_short_callout_box_is_prose_but_a_short_grid_cell_is_not(tmp_path):
    from docx import Document

    from conftest import words

    d = Document()
    d.add_heading("Chapter 1: Boxes", 2)
    d.add_paragraph(words(100, "body"))
    box = d.add_table(rows=1, cols=1)
    box.cell(0, 0).text = words(8, "callout")  # a one-cell box: counts even though short
    grid = d.add_table(rows=1, cols=2)
    grid.cell(0, 0).text = words(8, "grid")  # the same length in a grid: excluded
    grid.cell(0, 1).text = words(40, "gridlong")
    path = tmp_path / "boxes.docx"
    d.save(path)

    s = segment(load(path))
    text = "\n".join(w.text for w in s.windows)
    assert "callout0" in text and "grid0" not in text and "gridlong0" in text
    assert s.excluded["grid-cell-short"] == {"paragraphs": 1, "words": 8}


def test_short_sections_are_scored_when_they_have_half_a_window():
    from provenance.segment import pool_into_windows

    items = [60, 70, 90]  # 220 words
    wc = lambda n: n
    assert pool_into_windows(items, wc, 300) == ([items], True)
    assert pool_into_windows(items, wc, 300, 150) == ([items], False)
    assert pool_into_windows([40, 50], wc, 300, 150)[1] is True  # 90 words: still too short
    assert pool_into_windows([200, 150, 50], wc, 300, 150)[0] == [[200, 150, 50]]  # a long section is unaffected
