import numpy as np
from docx import Document
from typer.testing import CliRunner

import provenance.calibrate as cal_mod
from provenance.cli import app
from provenance.docx_io import load
from provenance.integrity import check_docx
from provenance.remediate import (
    build_flags, comment_text, fix_options, html_report, ledger_counts, new_ledger, rescan_ledger,
    replies_by_anchor, save_ledger, text_hash, write_commented_copy,
)
from provenance.scan import run_scan
from provenance.signals.surprisal import TokenNLL


class FakeScorer:
    def score(self, text):
        starts, nll, pos = [], [], 0
        for word in text.split(" "):
            starts.append(pos)
            nll.append(1.0 + len(word.strip()) % 5)
            pos += len(word) + 1
        return TokenNLL(np.array(nll), np.array(starts))


class StubModel:
    """Flags every window (probability 0.99) with fixed reasons; rescoring is patched per test."""

    surprisal_model = None
    lexicon_version = None
    profile = None
    stay = 0.8
    created = "test"
    gates_passed = True
    window_words = 150

    def __init__(self, lexicon_version):
        self.lexicon_version = lexicon_version

    def threshold_for(self, sensitivity):
        return {"strict": 0.95, "balanced": 0.9, "sensitive": 0.8}[sensitivity]

    def probability(self, feats):
        return 0.99

    def reasons(self, feats, top=3):
        return ["the wording is unusually predictable", "very even rhythm from sentence to sentence"]

    def style_percentile(self, dist):
        return None


def _para(d, reviewed, anchor):
    """The python-docx paragraph of ``d`` whose text matches the parsed block with this anchor."""
    text = reviewed.by_anchor()[anchor].text
    return next(p for p in d.paragraphs if p.text == text)


def _scan(book_docx):
    from provenance.signals.lexicon import load_lexicon

    model = StubModel(load_lexicon().version)
    report = run_scan(book_docx, scorer=FakeScorer(), model=model)
    parsed = load(book_docx)
    return model, report, parsed, build_flags(report, parsed, "balanced")


def test_fix_options_follow_the_reasons_and_need_no_key():
    opts = fix_options(["the wording is unusually predictable"], {"ai_vocabulary": 3})
    assert len(opts) == 3 and any("stock phrasing" in o for o in opts)
    assert 2 <= len(fix_options([], {})) <= 3


def test_fix_options_quote_the_passage_itself():
    from provenance.remediate import analyze_passage
    from provenance.signals.lexicon import load_lexicon

    text = (
        "It is imperative that we leverage a robust framework. It is clear that trust matters. It is also true that "
        "places matter. It is worth saying that neighbours matter too. Trust, safety, and fairness all depend on contact. "
        "The result is a community that works."
    )
    f = analyze_passage([text], load_lexicon())
    assert "robust" in f["phrases"] and f["repeated_opener"][0] == "it" and not f["specifics"]
    opts = fix_options([], None, f)
    joined = " ".join(opts)
    assert 3 <= len(opts) <= 4 and "'robust'" in joined
    assert any("open with 'it'" in o for o in opts) or any("Nothing here is specific" in o for o in opts)
    other = analyze_passage(["On 4 March 2019 Dana Okafor opened the Leeds depot and counted 212 parcels."], load_lexicon())
    assert other["specifics"] is True and not other["phrases"]


def test_flags_comments_and_the_commented_copy(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    assert len(flags) == 2 and flags[0]["id"] == "P-001" and flags[0]["status"] == "open"
    text = comment_text(flags[0])
    assert "P-001" in text and "Fix options:" in text and "KEEP" in text and "AI-ASSISTED" in text and "not a verdict" in text
    out = tmp_path / "x.reviewed.docx"
    before = book_docx.read_bytes()
    res = write_commented_copy(book_docx, flags, out)
    assert book_docx.read_bytes() == before  # the manuscript itself is never touched
    assert check_docx(out).ok and len(res.applied) >= 2
    reviewed = load(out)
    comments = list(reviewed.document.comments)
    assert len(comments) == 2 and all(c.author == "Provenance" for c in comments)
    # the commented copy keeps the same text, paragraph for paragraph
    assert [b.text for b in reviewed.blocks] == [b.text for b in parsed.blocks]


def test_rescan_reads_replies_edits_and_removals(book_docx, tmp_path, monkeypatch):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)

    # the author replies KEEP on the first flag and rewrites the paragraphs of the second
    d = Document(str(out))
    reviewed = load(out)
    para = _para(d, reviewed, flags[0]["anchors"][0])
    d.add_comment(runs=[para.runs[0], para.runs[-1]], text="KEEP - this is mine", author="Matt", initials="M")
    p2 = _para(d, reviewed, flags[1]["anchors"][0])
    for r in p2.runs[1:]:
        r._r.getparent().remove(r._r)
    p2.runs[0].text = "A rewritten sentence of my own that says it plainly."
    edited = tmp_path / "edited.docx"
    d.save(str(edited))

    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    model.probability = lambda feats: 0.2  # the rewritten text no longer looks like AI
    counts = rescan_ledger(edited, ledger, model)
    states = {f["id"]: f["status"] for f in ledger["flags"]}
    assert states == {"P-001": "kept", "P-002": "resolved"} and counts["rescored"] == 1
    assert ledger["flags"][1]["history"][-1]["probability"] == 0.2
    assert ledger_counts(ledger) == {"kept": 1, "resolved": 1}

    # an unchanged document leaves open flags open, and a second pass changes nothing
    fresh = new_ledger(report, build_flags(report, parsed, "balanced"), "balanced")
    assert rescan_ledger(out, fresh, model)["rescored"] == 0 and ledger_counts(fresh) == {"open": 2}


def test_ai_assisted_reply_and_still_flagged(book_docx, tmp_path, monkeypatch):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    reviewed = load(out)
    p1 = _para(d, reviewed, flags[0]["anchors"][0])
    d.add_comment(runs=[p1.runs[0], p1.runs[-1]], text="ai-assisted", author="Matt", initials="M")
    p2 = _para(d, reviewed, flags[1]["anchors"][0])
    p2.runs[0].text = p2.runs[0].text + " One more word added."
    edited = tmp_path / "e.docx"
    d.save(str(edited))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    rescan_ledger(edited, ledger, model)  # the stub still says 0.99
    assert {f["id"]: f["status"] for f in ledger["flags"]} == {"P-001": "disclosed", "P-002": "still_flagged"}
    assert "Matt" in {c.author for c in load(edited).document.comments}
    assert replies_by_anchor(load(edited))


def test_html_report_is_self_contained_and_escapes(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    page = html_report(report, ledger, {"P-001": "<script>alert(1)</script> text"}, tmp_path / "r.html")
    h = page.read_text(encoding="utf-8")
    assert "<script>" not in h and "&lt;script&gt;" in h and "P-001" in h and "prefers-color-scheme" in h
    assert "http://" not in h.replace('xmlns', "") and "https://" not in h  # nothing loaded from outside
    assert text_hash(["a  b", "c"]) == text_hash(["a b", "c"])
    save_ledger(ledger, tmp_path / "l.json")
    assert "text" not in str(ledger["flags"]).lower().replace("context", "")  # hashes and scores, no manuscript text


def test_scan_and_rescan_cli_round_trip(book_docx, tmp_path, monkeypatch):
    """The scan command with a calibration writes the commented copy, ledger and report; rescan reads them."""
    import provenance.cli as cli
    from provenance.signals.lexicon import load_lexicon

    model = StubModel(load_lexicon().version)
    monkeypatch.setattr(cli.CalibratedModel if hasattr(cli, "CalibratedModel") else cal_mod.CalibratedModel, "load", classmethod(lambda cls, p: model))
    cal_file = tmp_path / "model.json"
    cal_file.write_text("{}")
    runner = CliRunner()
    out = tmp_path / "out"
    res = runner.invoke(app, ["scan", str(book_docx), "--no-model", "--calibration", str(cal_file), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert (out / "book.ledger.json").exists() and (out / "book.report.html").exists() and (out / "book.reviewed.docx").exists()
    assert "2 comments added" in res.output.replace("\n", " ")
    res = runner.invoke(app, ["rescan", str(out / "book.reviewed.docx"), "--calibration", str(cal_file), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert "open" in res.output and "0 edited passages" not in res.output or "Re-scored 0" in res.output


def test_uncertain_windows_are_listed_in_the_report_not_flagged(book_docx, tmp_path):
    from provenance.remediate import build_uncertain

    model, report, parsed, flags = _scan(book_docx)
    for row in report.windows[:]:
        if row.get("score"):
            row["score"].update({"flagged": False, "label": "uncertain", "probability": 0.62})
    assert build_flags(report, parsed, "balanced") == []
    unc = build_uncertain(report, parsed)
    assert len(unc) == 2 and unc[0]["id"] == "U-001" and unc[0]["probability"] == 0.62
    ledger = new_ledger(report, [], "balanced", unc)
    anchor = unc[0]["anchors"][0]
    h = html_report(report, ledger, {"U-001": "A <b>quoted</b> start"}, tmp_path / "u.html").read_text(encoding="utf-8")
    assert "Worth a look" in h and "U-001" in h and "&lt;b&gt;" in h and anchor not in h


def _open_with_changes(book_docx, tmp_path, flags, edit):
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    edit(d, load(out))
    edited = tmp_path / "edited.docx"
    d.save(str(edited))
    return edited


def test_rescan_survives_word_renumbering_paragraphs(book_docx, tmp_path):
    """Word re-saves with new paragraph IDs and the author may add paragraphs: flags are found through their comments."""
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")

    def edit(d, reviewed):
        first = d.paragraphs[0]
        first.insert_paragraph_before("A new paragraph added above everything, shifting every index in the document.")
        for p in d.paragraphs:
            p._p.set("{http://schemas.microsoft.com/office/word/2010/wordml}paraId", "ABCD0123")

    edited = _open_with_changes(book_docx, tmp_path, flags, edit)
    counts = rescan_ledger(edited, ledger, model)
    assert ledger_counts(ledger) == {"open": 2} and counts["unchanged"] == 2  # nothing is wrongly reported as removed


def test_keep_typed_into_our_own_comment_counts(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")

    def edit(d, reviewed):
        c = list(d.comments)[0]
        c.add_paragraph("KEEP")

    edited = _open_with_changes(book_docx, tmp_path, flags, edit)
    rescan_ledger(edited, ledger, model)
    assert {f["id"]: f["status"] for f in ledger["flags"]} == {"P-001": "kept", "P-002": "open"}  # our own instruction line does not count


def test_deleting_only_the_comment_leaves_an_unchanged_passage_open(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    import zipfile as z
    import re as _re

    edited = tmp_path / "nocomment.docx"
    with z.ZipFile(out) as src, z.ZipFile(edited, "w", z.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                text = data.decode("utf-8")
                first_id = _re.search(r'<w:commentRangeStart w:id="(\d+)"', text).group(1)
                text = _re.sub(rf'<w:commentRangeStart w:id="{first_id}"\s*/>', "", text)
                data = text.encode("utf-8")
            dst.writestr(item, data)
    rescan_ledger(edited, ledger, model)
    assert ledger["flags"][0]["status"] == "open" and ledger["flags"][1]["status"] == "open"  # the passage is still there, unchanged


def _reviewed_with_replies(book_docx, tmp_path, replies):
    """A reviewed copy where the author replied to some flags: {flag index: reply text}."""
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    reviewed = load(out)
    for i, text in replies.items():
        p = _para(d, reviewed, flags[i]["anchors"][0])
        d.add_comment(runs=[p.runs[0], p.runs[-1]], text=text, author="Matt", initials="M")
    edited = tmp_path / "x2.reviewed.docx"
    d.save(str(edited))
    return model, ledger, edited


def test_check_ready_and_disclose_cli(book_docx, tmp_path):
    from provenance.remediate import file_sha256, unresolved

    model, ledger, edited = _reviewed_with_replies(book_docx, tmp_path, {0: "KEEP"})
    out = tmp_path / "reports"
    ledger_file = out / "x.ledger.json"
    save_ledger(ledger, ledger_file)
    runner = CliRunner()
    res = runner.invoke(app, ["check-ready", str(edited), "--ledger", str(ledger_file), "--out", str(out)])
    assert res.exit_code == 1 and "NOT READY" in res.output and "P-002" in res.output  # one flag is still open
    res = runner.invoke(app, ["disclose", str(edited), "--ledger", str(ledger_file), "--out", str(out)])
    assert res.exit_code == 0
    md = (out / "x2.disclosure.md").read_text(encoding="utf-8")
    assert "NOT READY" in md and "Kept: the author states" in md and "P-002" in md and file_sha256(edited) in md

    # settle the second flag as AI-assisted: now ready, and the statement discloses it
    (tmp_path / "b").mkdir()
    model, ledger2, edited2 = _reviewed_with_replies(book_docx, tmp_path / "b", {0: "KEEP", 1: "AI-ASSISTED"})
    ledger_file2 = out / "y.ledger.json"
    save_ledger(ledger2, ledger_file2)
    res = runner.invoke(app, ["check-ready", str(edited2), "--ledger", str(ledger_file2), "--out", str(out)])
    assert res.exit_code == 0 and "READY" in res.output
    runner.invoke(app, ["disclose", str(edited2), "--ledger", str(ledger_file2), "--out", str(out)])
    md2 = (out / "x2.disclosure.md").read_text(encoding="utf-8")
    assert "NOT READY" not in md2 and "written with the assistance of an AI tool: 1 passage" in md2 and "Declared AI-assisted" in md2
    from provenance.remediate import load_ledger

    assert not unresolved(load_ledger(ledger_file2))  # the command settled both flags in the saved ledger


def test_check_ready_asks_for_a_rescan_after_edits(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    p = _para(d, load(out), flags[0]["anchors"][0])
    p.runs[0].text = p.runs[0].text + " edited"
    edited = tmp_path / "e.reviewed.docx"
    d.save(str(edited))
    assert rescan_ledger(edited, ledger, None)["edited_unscored"] == 1


def test_rescan_reports_the_score_before_and_after(book_docx, tmp_path, monkeypatch):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    reviewed = load(out)
    texts = {p.text: p for p in d.paragraphs}
    last = next(a for a in reversed(flags[1]["anchors"]) if reviewed.by_anchor()[a].text in texts)  # a body paragraph, not a table cell
    p = texts[reviewed.by_anchor()[last].text]  # edit only a LATER paragraph of a multi-paragraph flag
    p.runs[0].text = "A different last paragraph."
    edited = tmp_path / "e.docx"
    d.save(str(edited))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    counts = rescan_ledger(edited, ledger, model)
    detail = counts["details"][0]
    assert detail["id"] == "P-002" and detail["before"] == 0.99 and detail["after"] == 0.99 and detail["paragraphs"] == 4
    assert 2 <= len(detail["options"]) <= 3  # still flagged: it says what still stands out
    assert "covers 4 paragraphs" in comment_text(flags[1]) and "covers" not in comment_text({**flags[0], "block_indexes": [1]})


def test_replacing_the_commented_paragraph_is_found_again_by_its_heading(book_docx, tmp_path, monkeypatch):
    """Word deletes a comment with the paragraph it sits on; the passage is then located under its heading."""
    import re as _re
    import zipfile as z

    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    assert flags[0]["heading"] and flags[0]["heading_offset"] >= 1
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    p = _para(d, load(out), flags[0]["anchors"][0])
    cid = _re.search(r'w:id="(\d+)"', p._p.xml).group(1)
    for tag in ("commentRangeStart", "commentRangeEnd"):
        for el in list(p._p.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}" + tag)):
            el.getparent().remove(el)
    for r in list(p._p.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}r")):
        if r.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}commentReference") is not None:
            r.getparent().remove(r)
    for r in p.runs[1:]:
        r._r.getparent().remove(r._r)
    p.runs[0].text = "A completely rewritten paragraph that replaces the commented one."
    edited = tmp_path / "e.docx"
    d.save(str(edited))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    model.probability = lambda feats: 0.2
    rescan_ledger(edited, ledger, model)
    assert ledger["flags"][0]["status"] == "resolved"  # not "removed": it was rescored after being found under its heading


def test_a_flag_whose_heading_and_comment_are_both_gone_is_removed(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    for f in ledger["flags"]:
        f["heading"] = "a heading that does not exist"
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    for c in list(d.comments):
        pass
    import zipfile as z
    import re as _re

    gone = tmp_path / "gone.docx"
    with z.ZipFile(out) as src, z.ZipFile(gone, "w", z.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                data = _re.sub(rb"<w:commentRangeStart[^>]*/>", b"", data)
            dst.writestr(item, data)
    rescan_ledger(gone, ledger, model)
    assert {f["status"] for f in ledger["flags"]} == {"removed"}


def test_a_removed_flag_is_found_again_and_not_logged_twice(book_docx, tmp_path):
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    ledger["flags"][0]["status"] = "removed"  # as an old rescan might have left it
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    rescan_ledger(out, ledger, model)
    assert ledger["flags"][0]["status"] == "open" and ledger["flags"][0]["history"][-1]["event"] == "found again"
    for f in ledger["flags"]:
        f["heading"], f["status"] = "no such heading", "removed"
    bare = tmp_path / "bare.docx"
    Document(str(book_docx)).save(str(bare))  # no comments at all
    rescan_ledger(bare, ledger, model)
    rescan_ledger(bare, ledger, model)
    assert all(f["status"] == "removed" and sum(h["event"].startswith("comment") for h in f["history"]) == 1 for f in ledger["flags"])
    assert "is gone" in ledger["flags"][0]["history"][-1]["event"]  # and the reason says why


def test_a_repeated_heading_picks_the_one_nearest_where_the_flag_was(book_docx, tmp_path, monkeypatch):
    import re as _re

    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    heading_text = next(b.text for b in parsed.blocks if b.heading_level and " ".join(b.text.split()).lower() == flags[0]["heading"])
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    p = _para(d, load(out), flags[0]["anchors"][0])
    W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for tag in ("commentRangeStart", "commentRangeEnd"):
        for el in list(p._p.iter(W_NS + tag)):
            el.getparent().remove(el)
    for r in list(p._p.iter(W_NS + "r")):
        if r.find(W_NS + "commentReference") is not None:
            r.getparent().remove(r)
    p.runs[0].text = "A rewritten paragraph that replaced the commented one entirely."
    d.add_heading(heading_text, 2)  # the same heading appears a second time, later in the book
    d.add_paragraph("Text under the repeated heading.")
    edited = tmp_path / "dup.docx"
    d.save(str(edited))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    model.probability = lambda feats: 0.2
    rescan_ledger(edited, ledger, model)
    assert ledger["flags"][0]["status"] == "resolved", ledger["flags"][0]["history"]


def test_pasted_text_that_took_the_heading_style_is_still_rescored(book_docx, tmp_path, monkeypatch):
    """Word gave the pasted paragraphs the style of the heading above them, and the comment went with the old text."""
    model, report, parsed, flags = _scan(book_docx)
    ledger = new_ledger(report, flags, "balanced")
    out = tmp_path / "x.reviewed.docx"
    write_commented_copy(book_docx, flags, out)
    d = Document(str(out))
    W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for blk in [b for b in load(out).blocks if b.anchor in flags[0]["anchors"]]:
        p = next(x for x in d.paragraphs if x.text == blk.text)
        for tag in ("commentRangeStart", "commentRangeEnd"):
            for el in list(p._p.iter(W_NS + tag)):
                el.getparent().remove(el)
        for r in list(p._p.iter(W_NS + "r")):
            if r.find(W_NS + "commentReference") is not None:
                r.getparent().remove(r)
        for r in p.runs[1:]:
            r._r.getparent().remove(r._r)
        p.runs[0].text = "Pasted replacement prose " * 14  # 42 words: more than a heading could be
        p.style = d.styles["Heading 1"]
    edited = tmp_path / "heading-style.docx"
    d.save(str(edited))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    model.probability = lambda feats: 0.2
    rescan_ledger(edited, ledger, model)
    assert ledger["flags"][0]["status"] == "resolved", ledger["flags"][0]["history"]


def test_a_plain_passage_still_gets_a_full_comment():
    """A flagged passage with no distinctive patterns used to get two general options and no reasons."""
    from provenance.remediate import analyze_passage, measured_line
    from provenance.signals.lexicon import load_lexicon

    text = ("Our town has changed since the mill closed. Shops shut one by one. Families left for other places. "
            "The school lost pupils each year. Fewer people knew their neighbours. The park grew quiet.")
    f = analyze_passage([text], load_lexicon())
    opts = fix_options([], None, f)
    assert 3 <= len(opts) <= 4 and len(set(opts)) == len(opts)
    flag = {"id": "P-009", "probability": 0.91, "sensitivity": "balanced", "reasons": [], "options": opts,
            "measured": measured_line(f), "block_indexes": [1], "words": 40}
    c = comment_text(flag)
    assert "Why: the wording and the sentence rhythm" in c and "Measured: 6 sentences" in c and "no stock phrases" in c
    assert c.count("\n") >= 8 and all(f"{i}. " in c for i in range(1, len(opts) + 1))


def test_second_read_parses_and_shows_in_comment():
    from provenance.remediate import comment_text, second_read

    seen = {}

    def fake(prompt):
        seen["p"] = prompt
        return "WHY: The opener announces instead of saying.\nREWRITE: We argued about the roof for a week."

    got = second_read("Para one text here.\nPara two.", "Para one text here.", fake)
    assert got["why"].startswith("The opener") and got["rewrite"].startswith("We argued")
    assert "Para two." in seen["p"]
    flag = {"id": "P-001", "probability": 0.9, "sensitivity": "balanced", "options": ["a", "b", "c"], "block_indexes": [1],
            "words": 10, "reasons": [], "second_reader": "claude-x", "second_reader_why": got["why"], "rewrite": got["rewrite"]}
    text = comment_text(flag)
    assert "Second reader (claude-x): The opener" in text and "from claude-x" in text


def test_second_read_unusable_reply_is_empty():
    from provenance.remediate import second_read

    assert second_read("a b c", "a b c", lambda p: "I cannot help") == {"why": "", "rewrite": ""}
