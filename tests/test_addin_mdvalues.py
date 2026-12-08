"""Sentences in a settings block or a .yaml file: which are checked, and changing exactly one of them."""

import re

import pytest
import yaml

from provenance.addin.mdfile import MarkdownFile, Refused

FM = """---
title: Short title
summary: A made-up summary sentence that is long enough to be checked.
lede: "Another made-up sentence, quoted, with a colon: still one value here."
note: Part one: an unquoted value with a colon that the site builder allows.
description: Eight or more words that only search engines will ever read here.
price_range: a private note about money that is long enough to count
when:
  - The first made-up list item is a sentence worth checking here.
  - short one
offers:
  - name: Review
    scope: We look at every made-up system and write down what we find.
long: |
  A block value written over two lines is scored
  but never rewritten automatically by the tool.
---
Body text of the page here.
"""


def page(tmp_path, text=FM, name="page.md", eol="\r\n"):
    p = tmp_path / name
    p.write_bytes(text.replace("\n", eol).encode("utf-8"))
    return p


def data(p):
    """The settings as the site's builder reads them (a plain value holding ': ' is quoted first)."""
    text = p.read_text(encoding="utf-8")
    if p.suffix == ".md":
        text = re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1)
    text = re.sub(r"^([ \t]*(?:-[ \t]+)?[\w-]+:[ \t]+)([^\"'\[{|>&*!\n].*: .*)$", lambda m: m.group(1) + "'" + m.group(2).replace("'", "''") + "'", text, flags=re.M)
    return yaml.safe_load(text)


def values(f):
    return {b.field: b for b in f.blocks if b.kind == "value"}


def test_only_posted_sentences_are_checked(tmp_path):
    f = MarkdownFile(page(tmp_path))
    assert [b.field for b in f.blocks if b.kind == "value"] == ["summary", "lede", "note", "when", "scope", "long"]
    assert all(b.checked for b in f.blocks if b.kind == "value")
    assert values(f)["long"].locked
    assert f.paragraphs()[-1] == "Body text of the page here." and len(f.paragraphs()) == 7


@pytest.mark.parametrize("field,path", [("summary", ("summary",)), ("lede", ("lede",)), ("note", ("note",)),
                                        ("when", ("when", 0)), ("scope", ("offers", 0, "scope"))])
def test_changing_one_value_changes_only_its_characters(tmp_path, field, path):
    p = page(tmp_path)
    before_bytes, before = p.read_bytes(), data(p)
    f = MarkdownFile(p)
    block = values(f)[field]
    new = "A different made-up sentence of a good length for this field."
    f.write(f.paragraphs().index(block.text), block.text, new)
    node = before
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = new
    assert data(p) == before  # the whole block, with that one value changed
    changed = p.read_bytes()
    assert changed.count(b"\r\n") == before_bytes.count(b"\r\n")
    assert len([1 for a, b in zip(before_bytes.split(b"\r\n"), changed.split(b"\r\n")) if a != b]) == 1


def test_quoting_is_kept_or_added_when_needed(tmp_path):
    p = page(tmp_path)
    f = MarkdownFile(p)
    lede = values(f)["lede"]
    f.write(f.paragraphs().index(lede.text), lede.text, 'He said "plainly" that this made-up line stays quoted: yes.')
    assert 'lede: "He said \\"plainly\\"' in p.read_text(encoding="utf-8")
    assert data(p)["lede"] == 'He said "plainly" that this made-up line stays quoted: yes.'
    summary = values(f)["summary"]
    f.write(f.paragraphs().index(summary.text), summary.text, "[Draft] now: a made-up line that needs quoting to survive.")
    assert data(p)["summary"] == "[Draft] now: a made-up line that needs quoting to survive."


def test_a_block_value_is_left_to_the_author(tmp_path):
    p = page(tmp_path)
    f = MarkdownFile(p)
    long = values(f)["long"]
    with pytest.raises(Refused, match="edit it in your editor"):
        f.write(f.paragraphs().index(long.text), long.text, "Something else entirely written here.")


def test_values_keep_their_formatting_and_take_no_stray_escapes(tmp_path):
    p = page(tmp_path, "---\nlede: We **always** read the made-up plan before the meeting starts.\n---\n")
    f = MarkdownFile(p)
    f.write(0, f.paragraphs()[0], "1. Before any meeting we always read the made-up plan.")
    assert data(p)["lede"] == "1. Before any meeting we **always** read the made-up plan."
    with pytest.raises(Refused):  # new Markdown characters would show on the page as typed or turn into formatting
        f.write(0, f.paragraphs()[0], "We always read the *plan* before any meeting starts here.")


def test_a_yaml_file(tmp_path):
    p = page(tmp_path, "hero:\n  heading: Short\n  text: A made-up home page sentence that is plainly long enough.\n", name="home.yaml")
    f = MarkdownFile(p)
    assert f.paragraphs() == ["A made-up home page sentence that is plainly long enough."]
    f.write(0, f.paragraphs()[0], "A new made-up home page sentence, also long enough here.")
    assert data(p)["hero"] == {"heading": "Short", "text": "A new made-up home page sentence, also long enough here."}


def test_client_quotes_are_never_listed(tmp_path):
    p = page(tmp_path, "quotes:\n  - quote: They were excellent and we would hire them again tomorrow.\n    attribution: Chief executive of a firm that makes things\n", name="testimonials.yaml")
    assert MarkdownFile(p).paragraphs() == []


def test_unreadable_settings_are_named(tmp_path):
    with pytest.raises(Refused, match="couldn't be read"):
        MarkdownFile(page(tmp_path, '---\ntitle: "unclosed\nsummary: x\n---\nText.\n'))
