"""A Markdown file as blocks: what is checked, the document built for the scan, and writing changes back."""

import os
import stat

import pytest

from provenance.addin.mdfile import MarkdownFile, Refused
from provenance.docx_io import load

SAMPLE = "\n".join([
    "# A made-up heading",
    "",
    "A paragraph wrapped over",
    "two source lines.",
    "",
    "## Details",
    "",
    "- first bullet with **bold** words",
    "- second bullet that runs",
    "  onto a second line",
    "",
    "1. numbered item one",
    "",
    "> Quoted line from somebody.",
    "",
    "```",
    "code inside a fence",
    "",
    "```",
    "",
    "    indented code line",
    "",
    "| a | b |",
    "|---|---|",
    "| 1 | 2 |",
    "",
    '<div class="box">',
    "<p>raw html words</p>",
    "</div>",
    "",
    "[ref]: https://example.com/page",
    "",
    "## Sources",
    "",
    "A cited source that is not checked.",
    "",
    "### A sub-part of the sources",
    "",
    "Still part of the sources.",
    "",
    "## Next",
    "",
    "Text after the sources part.",
    "",
])


def write(tmp_path, text, name="page.md", eol="\n", bom=b""):
    p = tmp_path / name
    p.write_bytes(bom + text.replace("\n", eol).encode("utf-8"))
    return p


def test_blocks_and_what_is_checked(tmp_path):
    f = MarkdownFile(write(tmp_path, SAMPLE))
    checked = [b.text for b in f.blocks if b.checked]
    assert checked == ["A paragraph wrapped over two source lines.", "first bullet with bold words",
                       "second bullet that runs onto a second line", "numbered item one", "Text after the sources part."]
    kinds = {b.text: b.kind for b in f.blocks}
    assert kinds["A made-up heading"] == "heading" and kinds["Quoted line from somebody."] == "quote"
    others = " ".join(b.text for b in f.blocks if b.kind == "other")
    assert all(x in others for x in ("code inside a fence", "indented code line", "| 1 | 2 |", "raw html words", "[ref]:"))
    assert "code inside a fence" not in " ".join(f.paragraphs())
    assert "A cited source that is not checked." in f.paragraphs()  # shown and listed, just not scored


@pytest.mark.parametrize("eol,bom", [("\r\n", b""), ("\n", b""), ("\r\n", b"\xef\xbb\xbf")])
def test_only_the_changed_characters_differ(tmp_path, eol, bom):
    src = "---\ntitle: T\n---\n\nFirst paragraph here.\n\n- **Bold** item stays.\n"
    p = write(tmp_path, src, eol=eol, bom=bom)
    f = MarkdownFile(p)
    f.write(f.paragraphs().index("First paragraph here."), "First paragraph here.", "A new first paragraph.")
    assert p.read_bytes() == bom + src.replace("First paragraph here.", "A new first paragraph.").replace("\n", eol).encode()
    assert "A new first paragraph." in f.paragraphs()


def test_a_non_utf8_file_keeps_its_encoding(tmp_path):
    p = tmp_path / "old.md"
    p.write_bytes("Café paragraph here.\n".encode("cp1252"))
    f = MarkdownFile(p)
    f.write(0, "Café paragraph here.", "The café paragraph, changed.")
    assert p.read_bytes() == "The café paragraph, changed.\n".encode("cp1252")


def test_the_copy_shown_is_the_one_changed(tmp_path):
    p = write(tmp_path, "Same line here.\n\nMiddle.\n\nSame line here.\n")
    MarkdownFile(p).write(2, "Same line here.", "Second one changed.")
    assert p.read_text(encoding="utf-8") == "Same line here.\n\nMiddle.\n\nSecond one changed.\n"


def test_list_markers_headings_and_formatting_stay(tmp_path):
    p = write(tmp_path, "- we **always** read [the plan](/p/) twice\n1. numbered item stays\n")
    f = MarkdownFile(p)
    f.write(0, "we always read the plan twice", "twice over, we always read the plan")
    assert p.read_text(encoding="utf-8") == "- twice over, we **always** read [the plan](/p/)\n1. numbered item stays\n"


def test_a_hard_wrapped_paragraph_is_wrapped_to_its_old_width(tmp_path):
    p = write(tmp_path, "- an item that was wrapped by hand\n  over two lines of the file\n")
    f = MarkdownFile(p)
    new = "a replacement that is a good deal longer than the item it replaces, so it needs three lines"
    f.write(0, f.paragraphs()[0], new)
    lines = p.read_text(encoding="utf-8").rstrip("\n").split("\n")
    assert lines[0].startswith("- ") and all(x.startswith("  ") for x in lines[1:]) and len(lines) >= 3
    assert max(len(x) for x in lines) <= len("- an item that was wrapped by hand")
    assert f.paragraphs() == [new]


def test_line_breaks_and_markers_in_a_rewrite_stay_one_block(tmp_path):
    p = write(tmp_path, "Intro paragraph here.\n\nLast one.\n")
    f = MarkdownFile(p)
    f.write(0, "Intro paragraph here.", "1. One.\n\n# Two")
    assert f.paragraphs() == ["1. One. # Two", "Last one."]
    assert [b.kind for b in f.blocks] == ["paragraph", "paragraph"]


def test_dropping_a_link_is_refused_and_nothing_is_written(tmp_path):
    p = write(tmp_path, "Read [our plan](/p/) today.\n")
    before = p.read_bytes()
    f = MarkdownFile(p)
    with pytest.raises(Refused, match="our plan"):
        f.preview("Read our plan today.", "Read it today.")
    with pytest.raises(Refused, match="our plan"):
        f.write(0, "Read our plan today.", "Read it today.")
    assert p.read_bytes() == before


def test_a_locked_paragraph_is_left_to_the_author(tmp_path):
    p = write(tmp_path, "A chart ![c](c.png) sits here.\n")
    f = MarkdownFile(p)
    with pytest.raises(Refused, match="edit it in your editor"):
        f.write(0, f.paragraphs()[0], "A chart sits here now.")


def test_a_stale_paragraph_is_refused(tmp_path):
    p = write(tmp_path, "The text as scanned.\n")
    f = MarkdownFile(p)
    p.write_text("The text as the author just saved it.\n", encoding="utf-8")
    with pytest.raises(Refused, match="changed since the scan"):
        f.write(0, "The text as scanned.", "A rewrite.")
    assert p.read_text(encoding="utf-8") == "The text as the author just saved it.\n"


def test_a_read_only_file_gives_a_plain_error(tmp_path):
    p = write(tmp_path, "Locked down text.\n")
    f = MarkdownFile(p)
    os.chmod(p, stat.S_IREAD)
    try:
        with pytest.raises(Refused, match="could not be saved"):
            f.write(0, "Locked down text.", "New text.")
        assert p.read_text(encoding="utf-8") == "Locked down text.\n"
        assert [x.name for x in tmp_path.iterdir()] == [p.name]
    finally:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)


@pytest.mark.parametrize("src", ["", "---\ntitle: T\n---\n", "\n\n\n"])
def test_nothing_to_check_does_not_crash(tmp_path, src):
    f = MarkdownFile(write(tmp_path, src))
    assert not [b for b in f.blocks if b.checked]
    assert load(_saved(tmp_path, f.docx_bytes())).blocks


def test_an_unclosed_settings_block_is_named(tmp_path):
    with pytest.raises(Refused, match="never closes"):
        MarkdownFile(write(tmp_path, "---\ntitle: T\n"))


def _saved(tmp_path, data):
    out = tmp_path / "scan.docx"
    out.write_bytes(data)
    return out


def test_docx_for_scanning(tmp_path):
    f = MarkdownFile(write(tmp_path, SAMPLE))
    blocks = load(_saved(tmp_path, f.docx_bytes())).blocks
    assert [b.text for b in blocks] == ["This page", *f.paragraphs()]
    by_text = {b.text: b for b in blocks}
    assert by_text["Details"].heading_level == 3 and by_text["Sources"].heading_level == 3
    assert by_text["Quoted line from somebody."].style_name == "Quote"
    assert by_text["A cited source that is not checked."].style_name == "Quote"
    assert by_text["Text after the sources part."].style_name != "Quote"


def test_view_lists_every_block_with_its_place(tmp_path):
    f = MarkdownFile(write(tmp_path, "Some **bold** text here.\n\n```\nx\n```\n"))
    v = f.view()
    assert v["name"] == "page.md" and v["paragraphs"] == ["Some bold text here."] and v["version"] == f.version
    first, code = v["items"]
    assert first == {"kind": "paragraph", "text": "Some bold text here.", "spans": [{"kind": "bold", "start": 5, "end": 9}],
                     "field": "", "checked": True, "index": 0}
    assert code["kind"] == "other" and code["index"] is None


# ---------------------------------------------------------------- what the site posts


def _page(tmp_path, source, name="p.md"):
    path = tmp_path / name
    path.write_bytes(source.encode("utf-8"))
    return MarkdownFile(path)


def test_dashes_read_as_the_site_posts_them(tmp_path):
    page = _page(tmp_path, "Bread---still warm -- sells out. Run `build --serve` first.\n\nA ---- line.\n")
    assert page.paragraphs() == ["Bread—still warm – sells out. Run build --serve first.", "A ---- line."]


def test_a_change_keeps_the_dashes_as_they_were_typed(tmp_path):
    page = _page(tmp_path, "Bread---still warm---sells out -- fast.\n")
    page.write(0, page.paragraphs()[0], "Bread, still warm—sells out – fast.")
    assert page.path.read_text(encoding="utf-8") == "Bread, still warm---sells out -- fast.\n"


def test_a_literal_dash_stays_literal(tmp_path):
    page = _page(tmp_path, "Bread — warm — sells.\n")
    page.write(0, page.paragraphs()[0], "Bread, warm — sells.")
    assert page.path.read_text(encoding="utf-8") == "Bread, warm — sells.\n"


def test_two_hyphens_in_a_rewrite_are_written_not_refused(tmp_path):
    page = _page(tmp_path, "We sell bread daily.\n")
    page.write(0, "We sell bread daily.", "We sell bread -- daily.")
    assert page.paragraphs() == ["We sell bread – daily."]
    assert page.path.read_text(encoding="utf-8").strip() == "We sell bread – daily."  # the same on the site


def test_a_style_note_in_braces_is_not_read_and_not_rewritten(tmp_path):
    page = _page(tmp_path, "Order [online](/order){: .button } today.\n{: .lead }\n")
    assert page.paragraphs() == ["Order online today."]
    with pytest.raises(Refused, match="braces"):
        page.write(0, "Order online today.", "Order online now.")


def test_a_utf16_file_is_refused_rather_than_damaged(tmp_path):
    path = tmp_path / "p.md"
    path.write_bytes("Hello there.\r\n".encode("utf-16"))
    with pytest.raises(Refused, match="UTF-8"):
        MarkdownFile(path)
